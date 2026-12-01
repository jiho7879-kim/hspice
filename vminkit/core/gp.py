"""GP surrogate (numpy + scipy, CPU). 논문 python/src/surrogate.py 와 같은 모델 구조.

mu    : GP, Matern 5/2 + ARD (모든 입력축)
sigma : log sigma 에 GP, Matern 5/2 + ARD (논문 D-16)
MC 잡음 반영: 덱마다 sem_mu = sigma/√N, sem_sigma = sigma/√(2N) 를 고정 잡음으로 주고,
추가 잡음(white)은 학습한다. 커널 k = c · Matern52(r), r² = Σ_k (Δx_k / l_k)².

논문 코드(gpytorch)와 다른 점
  - 하이퍼파라미터(c, l_1..l_d, white)를 Adam 150 iter 대신 L-BFGS-B 로 찾는다 (log marginal likelihood).
  - 하이퍼파라미터는 일부 행(fit_rows, 기본 3000)으로 찾고, 찾은 값으로 전체 행을 넣어 최종 모델
    (exact GP) 을 만든다.
  - 두 출력(mu, log sigma)을 내부에서 표준화한다. gpytorch 처럼 잡음 하한(10 mV)에 깎이는 일이 없다.

메모리: 기울기를 축 하나씩이 아니라 행렬 곱으로 한 번에 계산해서 (행 수)² 배열 몇 개만 쓴다
(scikit-learn 은 (행 수)² x (파라미터 수) 배열을 만들어 3000행에서 3.5 GB 를 썼다).
  하이퍼파라미터: 약 7 x fit_rows² x 8 byte (3000행 ≈ 0.5 GB)
  최종 모델: 출력당 N² x 8 byte 를 들고 있다 (8500행 ≈ 0.58 GB x 2)

입력 X 는 내부에서 표준화한다 (호출하는 쪽은 원래 단위 그대로). 입출력 y 는 V.
저장 파일(model.pkl)에는 학습 데이터와 하이퍼파라미터만 넣고, 불러올 때 최종 모델을 다시
만든다 (Cholesky 한 번, 8500행이면 수 초). 사내 로컬 파일 전용 (pickle 이므로 남이 준 파일은 열지 말 것).
"""
from __future__ import annotations

import pickle
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
from scipy.linalg import cho_solve, solve_triangular
from scipy.linalg.lapack import dpotrf
from scipy.optimize import minimize
from scipy.spatial.distance import cdist

from .gp_common import StandardScaler, grouped_split  # noqa: F401

BACKEND = "numpy"
MODEL_FILE = "model.pkl"
BUNDLE_VERSION = 4
SIGMA_MODEL = "log_full_ard"

BOUNDS_C = (1e-3, 1e3)
BOUNDS_L = (1e-2, 1e3)
BOUNDS_W = (1e-10, 1e1)
SQ5 = np.sqrt(5.0)


def _mem() -> str:
    """지금까지 최대 메모리 (리눅스). 어디서 죽었는지 로그로 알 수 있게."""
    try:
        import resource
        return f"최대 메모리 {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6:.1f} GB"
    except Exception:
        return ""


def _matern(A: np.ndarray, B: np.ndarray, ls: np.ndarray, c: float, block: int = 1024) -> np.ndarray:
    """c · Matern52 (len(A), len(B)). 행 블록 단위로 만들어 임시 배열을 작게 유지."""
    out = np.empty((len(A), len(B)))
    Bs = B / ls
    for s in range(0, len(A), block):
        r = cdist(A[s:s + block] / ls, Bs, "sqeuclidean")
        np.multiply(r, 5.0, out=r)
        np.sqrt(r, out=r)                       # r = √5 · dist
        e = np.exp(-r)
        r *= (r / 3.0 + 1.0)
        r += 1.0                                # 1 + r + r²/3
        r *= e
        out[s:s + block] = r
    out *= c
    return out


def _chol_inplace(K: np.ndarray) -> Optional[np.ndarray]:
    """K (C 순서, 대칭) 를 그 자리에서 아래 삼각 L 로 바꾼다. 실패하면 None."""
    U, info = dpotrf(K.T, lower=0, clean=1, overwrite_a=1)   # K.T 는 Fortran 순서 → 복사 없음
    if info != 0:
        return None
    return U.T   # 복사가 없었다면 K 와 같은 메모리


def _nll_and_grad(theta: np.ndarray, X: np.ndarray, t: np.ndarray, alpha: np.ndarray):
    """음의 log marginal likelihood 와 log 파라미터에 대한 기울기. theta = log [c, l_1..l_d, w]."""
    n, d = X.shape
    c, ls, w = np.exp(theta[0]), np.exp(theta[1:1 + d]), np.exp(theta[-1])
    r = cdist(X / ls, X / ls, "sqeuclidean")
    np.multiply(r, 5.0, out=r)
    np.sqrt(r, out=r)
    E = np.exp(-r)
    Q = (r + 1.0) * E                           # (1 + r) e^-r      : 길이 기울기용
    r *= (r / 3.0 + 1.0)
    r += 1.0
    r *= E                                      # Matern 값 M
    M = r
    del E
    K = M * c
    K[np.diag_indices(n)] += alpha + w
    L = _chol_inplace(K)
    if L is None:
        return 1e25, np.zeros_like(theta)
    a = cho_solve((L, True), t, check_finite=False)
    nll = 0.5 * t @ a + np.log(np.diag(L)).sum() + 0.5 * n * np.log(2 * np.pi)
    W = cho_solve((L, True), np.eye(n), overwrite_b=True, check_finite=False)   # K^-1
    del L, K
    W *= -1.0
    W += np.outer(a, a)                         # W = a aᵀ - K^-1 ; dLML/dθ = ½ tr(W dK/dθ)
    g = np.empty_like(theta)
    g[0] = 0.5 * c * np.einsum("ij,ij->", W, M)
    g[-1] = 0.5 * w * np.trace(W)
    del M
    Q *= W                                      # W∘(1+r)e^-r
    del W
    # Σ_ij Q_ij (x_ik - x_jk)² = 2 Σ_i x_ik² rowsum_i - 2 Σ_i x_ik (Q x)_ik  (Q 대칭)
    rs = Q.sum(axis=1)
    QX = Q @ X
    s = 2.0 * (X ** 2).T @ rs - 2.0 * np.einsum("ik,ik->k", X, QX)
    g[1:1 + d] = 0.5 * c * (5.0 / 3.0) * s / ls ** 2
    if not np.isfinite(nll):
        return 1e25, np.zeros_like(theta)
    return float(nll), -g


def fit_hyper(X: np.ndarray, t: np.ndarray, alpha: np.ndarray, restarts: int, rng,
              log: Optional[Callable[[str], None]] = None, label: str = "",
              every_s: float = 30.0) -> Tuple[np.ndarray, float]:
    """L-BFGS-B 로 하이퍼파라미터 찾기. log 를 주면 every_s 초마다 진행 상황(시작점, 반복, 경과)을 찍는다.
    L-BFGS 는 끝나는 반복 수를 미리 알 수 없어서 %/ETA 대신 반복 수와 개선 정도를 보여 준다."""
    d = X.shape[1]
    lo = np.log([BOUNDS_C[0]] + [BOUNDS_L[0]] * d + [BOUNDS_W[0]])
    hi = np.log([BOUNDS_C[1]] + [BOUNDS_L[1]] * d + [BOUNDS_W[1]])
    starts = [np.log(np.r_[1.0, np.ones(d), 1e-3])] + [rng.uniform(lo, hi) for _ in range(restarts)]
    best = None
    t0 = time.time()
    for k, th0 in enumerate(starts, 1):
        st = {"it": 0, "nfev": 0, "f": np.inf, "last": time.time()}

        def fun(th, *args, st=st):
            f, g = _nll_and_grad(th, *args)
            st["nfev"] += 1
            st["f"] = min(st["f"], f)
            return f, g

        def cb(_xk, st=st, k=k):
            st["it"] += 1
            if log is not None and time.time() - st["last"] >= every_s:
                st["last"] = time.time()
                log(f"    {label} 시작점 {k}/{len(starts)} · 반복 {st['it']} · 계산 {st['nfev']}회 · "
                    f"-LML {st['f']:.1f} · 경과 {_fmt_s(time.time() - t0)}")

        res = minimize(fun, th0, args=(X, t, alpha), jac=True, method="L-BFGS-B",
                       bounds=list(zip(lo, hi)), callback=cb)
        if log is not None and len(starts) > 1:
            log(f"    {label} 시작점 {k}/{len(starts)} 끝 (반복 {res.nit}, 경과 {_fmt_s(time.time() - t0)})")
        if best is None or res.fun < best.fun:
            best = res
    assert best is not None
    return best.x, -float(best.fun)


def _fmt_s(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 60}분 {sec % 60:02d}초" if sec >= 60 else f"{sec}초"


class _ExactGP:
    """학습된 하이퍼파라미터로 만든 최종 모델 (최적화 없음)."""

    def __init__(self, X: np.ndarray, t: np.ndarray, alpha: np.ndarray, c: float, ls: np.ndarray) -> None:
        self.X, self.c, self.ls = X, c, ls
        K = _matern(X, X, ls, c)
        K[np.diag_indices(len(X))] += alpha
        L = _chol_inplace(K)
        if L is None:
            raise np.linalg.LinAlgError("최종 GP 의 Cholesky 실패 (잡음이 너무 작음)")
        self.L = L
        self.a = cho_solve((L, True), t, check_finite=False)

    def predict(self, Xq: np.ndarray, with_std: bool) -> Tuple[np.ndarray, Optional[np.ndarray]]:
        Ks = _matern(Xq, self.X, self.ls, self.c)
        mean = Ks @ self.a
        if not with_std:
            return mean, None
        v = solve_triangular(self.L, Ks.T, lower=True, check_finite=False)
        var = np.clip(self.c - np.einsum("ij,ij->j", v, v), 0, None)
        return mean, np.sqrt(var)


class Surrogate:
    def __init__(self) -> None:
        self.scaler = StandardScaler()
        self.x_train: Optional[np.ndarray] = None
        self.y_train: Optional[np.ndarray] = None
        self.y_noise: Optional[np.ndarray] = None
        self.t_mean = np.zeros(2)  # 내부 목표 [mu, log sigma] 표준화
        self.t_std = np.ones(2)
        self.theta: List[Optional[np.ndarray]] = [None, None]   # log [c, l_1..l_d, white]
        self.models: List[Optional[_ExactGP]] = [None, None]

    # -- 내부 ---------------------------------------------------------------
    def _targets(self) -> np.ndarray:
        assert self.y_train is not None
        return np.column_stack([self.y_train[:, 0], np.log(self.y_train[:, 1])])

    def noise_sd(self, col: int) -> np.ndarray:
        """내부(표준화) 단위의 고정 잡음 SD. col 0: mu, col 1: log sigma."""
        assert self.y_train is not None
        if self.y_noise is None:
            return np.zeros(len(self.y_train))
        if col == 0:
            return self.y_noise[:, 0] / self.t_std[0]
        return self.y_noise[:, 1] / self.y_train[:, 1] / self.t_std[1]  # sd(log s) = sd(s)/s

    def noise_sd_physical(self) -> np.ndarray:
        """mu 의 고정 MC 잡음 SD (V)."""
        assert self.y_noise is not None
        return self.y_noise[:, 0]

    def _parts(self, col: int) -> Tuple[float, np.ndarray, float]:
        th = self.theta[col]
        assert th is not None
        e = np.exp(th)
        return float(e[0]), e[1:-1], float(e[-1])

    def _final(self, col: int) -> _ExactGP:
        c, ls, w = self._parts(col)
        Xs = self.scaler.transform(self.x_train)
        t = (self._targets()[:, col] - self.t_mean[col]) / self.t_std[col]
        return _ExactGP(Xs, t, self.noise_sd(col) ** 2 + w + 1e-10, c, ls)

    # -- 학습 ---------------------------------------------------------------
    def fit(self, X: np.ndarray, y: np.ndarray, y_noise: Optional[np.ndarray] = None,
            fit_rows: int = 3000, restarts: int = 1, seed: int = 0,
            log: Callable[[str], None] = print) -> Dict[str, List[float]]:
        """X: (N, d) 원래 단위, y: (N, 2) [mu, sigma] (V), y_noise: (N, 2) [sem_mu, sem_sigma]."""
        y = np.asarray(y, dtype=np.float64)
        if not (np.all(np.isfinite(y)) and np.all(y[:, 1] > 0)):
            raise ValueError("y 에 NaN/inf 가 있거나 sigma <= 0 인 행이 있습니다")
        self.x_train = np.asarray(X, dtype=np.float64).copy()
        self.y_train = y.copy()
        self.y_noise = None if y_noise is None else np.asarray(y_noise, dtype=np.float64).copy()
        self.scaler.fit(self.x_train)
        t = self._targets()
        self.t_mean = t.mean(axis=0)
        self.t_std = np.where(t.std(axis=0) > 0, t.std(axis=0), 1.0)

        n, d = self.x_train.shape
        rng = np.random.default_rng(seed)
        sub = np.sort(rng.choice(n, size=min(n, fit_rows), replace=False))
        Xs = self.scaler.transform(self.x_train)
        ts = (t - self.t_mean) / self.t_std
        log(f"  하이퍼파라미터 학습: {len(sub)}/{n}행 사용 (메모리 약 {7 * len(sub) ** 2 * 8 / 1e9:.1f} GB), "
            f"L-BFGS, 재시작 {restarts}회")

        hist: Dict[str, List[float]] = {}
        for col, name in ((0, "mu"), (1, "sigma")):
            log(f"  [{name}] 하이퍼파라미터 찾는 중...")
            t0 = time.time()
            self.theta[col], lml = fit_hyper(Xs[sub], ts[sub, col], self.noise_sd(col)[sub] ** 2 + 1e-10,
                                             restarts, rng, log=log, label=f"[{name}]")
            hist[name] = [lml]
            log(f"  [{name}] 하이퍼파라미터 {time.time() - t0:.0f}s, log marginal likelihood {lml:.1f}, {_mem()}")
            log(f"  [{name}] 전체 {n}행 최종 모델 만드는 중 (약 {n ** 2 * 8 / 1e9:.1f} GB 필요)...")
            t0 = time.time()
            self.models[col] = self._final(col)
            log(f"  [{name}] 전체 {n}행 최종 모델 {time.time() - t0:.0f}s "
                f"{_mem()}")
        return hist

    # -- 예측 ---------------------------------------------------------------
    def predict(self, X: np.ndarray, batch: int = 1024,
                with_std: bool = True) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """→ mu_mean, mu_std, sigma_mean, sigma_std (V). with_std=False 면 std 는 NaN."""
        assert self.models[0] is not None and self.models[1] is not None
        Xs = self.scaler.transform(np.asarray(X, dtype=np.float64))
        n = len(Xs)
        out = [np.full(n, np.nan) for _ in range(4)]
        m0, s0 = self.t_mean[0], self.t_std[0]
        m1, s1 = self.t_mean[1], self.t_std[1]
        for s in range(0, n, batch):
            e = min(n, s + batch)
            a, sa = self.models[0].predict(Xs[s:e], with_std)
            b, sb = self.models[1].predict(Xs[s:e], with_std)
            out[0][s:e] = a * s0 + m0
            sg = np.exp(b * s1 + m1)
            out[2][s:e] = sg
            if with_std:
                out[1][s:e] = sa * s0
                out[3][s:e] = sg * sb * s1
        return out[0], out[1], out[2], out[3]

    def extra_noise_sd(self) -> Tuple[float, float]:
        """학습된 추가 잡음 SD: (mu 단위 V, log sigma 단위)."""
        return (float(np.sqrt(self._parts(0)[2]) * self.t_std[0]),
                float(np.sqrt(self._parts(1)[2]) * self.t_std[1]))

    def lengthscales(self, which: str = "mu") -> np.ndarray:
        return self._parts(0 if which == "mu" else 1)[1].astype(float)

    # -- 저장 / 불러오기 ------------------------------------------------------
    def save(self, path: str | Path, meta: Dict[str, Any]) -> None:
        with open(path, "wb") as f:
            pickle.dump({
                "backend": BACKEND, "bundle_version": BUNDLE_VERSION, "sigma_model": SIGMA_MODEL,
                "x_train": self.x_train, "y_train": self.y_train, "y_noise": self.y_noise,
                "scaler_mean": self.scaler.mean_, "scaler_std": self.scaler.std_,
                "t_mean": self.t_mean, "t_std": self.t_std,
                "theta": [np.asarray(t) for t in self.theta], "meta": meta,
            }, f, protocol=4)

    @classmethod
    def load(cls, path: str | Path) -> Tuple["Surrogate", Dict[str, Any]]:
        with open(path, "rb") as f:
            st = pickle.load(f)
        if st.get("backend") != BACKEND or st.get("bundle_version") != BUNDLE_VERSION:
            raise ValueError(f"{path}: 모델 형식이 다릅니다. 02_train.py 로 다시 학습하세요.")
        s = cls()
        s.x_train, s.y_train, s.y_noise = st["x_train"], st["y_train"], st["y_noise"]
        s.scaler.mean_, s.scaler.std_ = st["scaler_mean"], st["scaler_std"]
        s.t_mean, s.t_std = np.asarray(st["t_mean"]), np.asarray(st["t_std"])
        s.theta = [np.asarray(t) for t in st["theta"]]
        s.models = [s._final(0), s._final(1)]
        return s, st["meta"]
