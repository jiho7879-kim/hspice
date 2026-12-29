"""Signoff corner (FSG / SFG) 보정: 메인 GP 는 그대로 두고 corner 에서의 잔차만 더한다.

논문 docs/decisions/corner_recalibration_20260709.md 의 채택안(sep, per-corner residual correction)과 같은
2단계 구조다. 다른 점은 축이 10개라 corner 잔차가 local 축·wl_ratio 에 따라 달라질 수 있다는 것뿐이어서
corner 마다 local 조건 20개(Sobol) x Vop 에서 실측해 잔차를 만든다.

잔차 (corner i, local 조건 x, Vop):
    r_mu  = mu_실측 - mu_예측(corner 위치)                (V)
    r_lsg = log(sigma_실측) - log(sigma_예측(corner 위치))
잔차 모델:
    "vop" : Vop 마다 잔차 평균, Vop 사이는 선형 보간 (논문 방식. local 축과 무관한 상수 이동)
    "gp"  : 위 + (local 축, Vop) 에 대한 작은 GP (평균에서 벗어난 부분). 조건 단위 leave-one-out CV 로
            vop 보다 10 % 이상 좋을 때만 쓴다 (00d_corner_mc.py fit 이 판정).

(cn, pu) 평면에서 보정 가중치 (TT = 원점 = 보정 0):
    t     = q·c / |c|²             corner 방향으로 얼마나 갔나 (corner 에서 1)
    ramp  = t²(1+d)/(t+d) (t>0), 0 (t≤0), d = 0.25   TT 에서 0 이고 기울기도 0, corner 에서 1, 그 너머는 직선
    w     = ramp 를 corner 끼리 섞어 각 corner 위치에서 정확히 1 / 다른 corner 0 이 되게 (작은 선형계)
→ 평면 전체에서 매끈하다 (꺾임 없음). 예전 방식(clip(t,0,1)·exp(-½(perp/width)²))은 corner 방향으로 좁은
  능선 + t=0, t=1 에서 꺾임이 있어서, 사선으로 곧게 떨어지는 Vmin 등고선이 corner 방향을 지나며 V 자로
  꺾였다. 지금 방식은 잔차가 Vop 에 따라 상수면 곧은 등고선이 곧은 채로 남는다 (기울기만 바뀜).
  Global 개선 % 로 corner 가 TT 쪽으로 줄면 보정도 그 위치의 ramp 값만큼 준다.
mu += Σ w_i r_mu_i,  sigma *= exp(Σ w_i r_lsg_i).
"""
from __future__ import annotations

import pickle
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

FILE_NAME = "correction.pkl"
VERSION = 1
DEFAULT_WIDTH = 0.5


class _ResidGP:
    """잔차 GP 하나 (core.gp 의 Matern 5/2, 고정 MC 잡음 + 학습된 white)."""

    def __init__(self, X: np.ndarray, t: np.ndarray, noise_var: np.ndarray, restarts: int = 2,
                 seed: int = 0) -> None:
        from .gp import _ExactGP, fit_hyper
        self.x_mean = X.mean(axis=0)
        self.x_std = np.where(X.std(axis=0) > 0, X.std(axis=0), 1.0)
        self.t_std = float(t.std()) if t.std() > 0 else 1.0
        Xs = (X - self.x_mean) / self.x_std
        ts = t / self.t_std
        alpha = noise_var / self.t_std ** 2 + 1e-10
        th, _ = fit_hyper(Xs, ts, alpha, restarts, np.random.default_rng(seed))
        e = np.exp(th)
        self.gp = _ExactGP(Xs, ts, alpha + e[-1], float(e[0]), e[1:-1])

    def __call__(self, X: np.ndarray) -> np.ndarray:
        m, _ = self.gp.predict((X - self.x_mean) / self.x_std, False)
        return m * self.t_std


class CornerResidual:
    """corner 하나의 잔차 모델 (mu, log sigma)."""

    def __init__(self, name: str, offset: Dict[str, float], local_axes: Sequence[str],
                 vops: np.ndarray, mu_vop: np.ndarray, ls_vop: np.ndarray,
                 gp_mu: Optional[_ResidGP] = None, gp_ls: Optional[_ResidGP] = None) -> None:
        self.name = name
        self.offset = {k: float(v) for k, v in offset.items()}
        self.local_axes = list(local_axes)
        self.vops = np.asarray(vops, float)
        self.mu_vop = np.asarray(mu_vop, float)
        self.ls_vop = np.asarray(ls_vop, float)
        self.gp_mu = gp_mu
        self.gp_ls = gp_ls

    @property
    def method(self) -> str:
        return "gp" if (self.gp_mu is not None or self.gp_ls is not None) else "vop"

    def residual(self, L: np.ndarray, vop: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """L: (N, len(local_axes)), vop: (N,) → (r_mu V, r_log_sigma)."""
        r_mu = np.interp(vop, self.vops, self.mu_vop)
        r_ls = np.interp(vop, self.vops, self.ls_vop)
        if self.gp_mu is not None or self.gp_ls is not None:
            Z = np.column_stack([L, vop])
            if self.gp_mu is not None:
                r_mu = r_mu + self.gp_mu(Z)
            if self.gp_ls is not None:
                r_ls = r_ls + self.gp_ls(Z)
        return r_mu, r_ls


RAMP_D = 0.25


def _ramp(t: np.ndarray) -> np.ndarray:
    """0 (t ≤ 0) → 1 (t = 1) → 직선 (t > 1). t = 0 에서 값·기울기 모두 0 이라 꺾이지 않는다."""
    t = np.asarray(t, float)
    tp = np.maximum(t, 0.0)
    return tp * tp * (1.0 + RAMP_D) / (tp + RAMP_D)


def _proj(cn: np.ndarray, pu: np.ndarray, off: Dict[str, float]) -> np.ndarray:
    c = np.array([off.get("cn", 0.0), off.get("pu", 0.0)], float)
    c2 = float(c @ c)
    if c2 <= 0:
        return np.zeros_like(np.asarray(cn, float))
    return (np.asarray(cn, float) * c[0] + np.asarray(pu, float) * c[1]) / c2


def corner_weight(cn: np.ndarray, pu: np.ndarray, off: Dict[str, float],
                  width: float = DEFAULT_WIDTH) -> np.ndarray:
    """corner 하나만 볼 때의 가중치 (TT 0, corner 1, 매끈). width 는 예전 파일 호환용 (쓰지 않음)."""
    return _ramp(_proj(cn, pu, off))


class CornerCorrection:
    """mode 하나의 보정 (여러 corner). apply 는 모델 입력 행렬(meta axes 순서, Vop 포함)을 받는다."""

    def __init__(self, mode: str, model_axes: Sequence[str], vop_col: int,
                 corners: List[CornerResidual], width: float = DEFAULT_WIDTH,
                 info: Optional[Dict[str, Any]] = None) -> None:
        self.mode = mode
        self.model_axes = list(model_axes)
        self.vop_col = int(vop_col)
        self.corners = corners
        self.width = float(width)
        self.info = info or {}

    def weights(self, X: np.ndarray) -> np.ndarray:
        """(N, n_corner) 가중치. corner 마다 ramp(투영) 을 구한 뒤, corner 위치에서 자기 1 / 남 0 이 되게 섞는다
        (FSG·SFG 처럼 정반대 방향이면 섞을 필요 없이 그대로)."""
        ix = {a: i for i, a in enumerate(self.model_axes)}
        cn = X[:, ix["cn"]] if "cn" in ix else np.zeros(len(X))
        pu = X[:, ix["pu"]] if "pu" in ix else np.zeros(len(X))
        if not self.corners:
            return np.zeros((len(X), 0))
        R = np.column_stack([corner_weight(cn, pu, c.offset) for c in self.corners])
        # A[j, i] = corner i 의 ramp 를 corner j 위치에서 → W = R A⁻¹ 이면 corner j 에서 W = e_j
        A = np.array([[float(corner_weight(np.array([cj.offset.get("cn", 0.0)]), np.array([cj.offset.get("pu", 0.0)]),
                                           ci.offset)[0]) for ci in self.corners] for cj in self.corners])
        if np.allclose(A, np.eye(len(A))) or np.linalg.cond(A) > 1e6:
            return R
        return R @ np.linalg.inv(A)

    def apply(self, X: np.ndarray, mu: np.ndarray, sigma: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """X: (N, d+1) 모델 입력, mu / sigma (N,) V → 보정된 (mu, sigma)."""
        X = np.atleast_2d(np.asarray(X, float))
        mu = np.asarray(mu, float).copy()
        sigma = np.asarray(sigma, float).copy()
        if not self.corners:
            return mu, sigma
        W = self.weights(X)
        ix = {a: i for i, a in enumerate(self.model_axes)}
        vop = X[:, self.vop_col]
        dmu = np.zeros(len(X))
        dls = np.zeros(len(X))
        for k, c in enumerate(self.corners):
            on = np.abs(W[:, k]) > 1e-6
            if not on.any():
                continue
            L = np.column_stack([X[on, ix[a]] if a in ix else np.full(on.sum(), _nominal(a))
                                 for a in c.local_axes]) if c.local_axes else np.zeros((on.sum(), 0))
            r_mu, r_ls = c.residual(L, vop[on])
            dmu[on] += W[on, k] * r_mu
            dls[on] += W[on, k] * r_ls
        return mu + dmu, sigma * np.exp(dls)

    def save(self, path: str | Path) -> None:
        with open(path, "wb") as f:
            pickle.dump({"version": VERSION, "obj": self}, f, protocol=4)


def _nominal(axis: str) -> float:
    return 0.0 if axis in ("cn", "sk", "pu", "l_sk", "m_sk", "cpl") else 1.0


def load_correction(path: str | Path) -> CornerCorrection:
    with open(path, "rb") as f:
        st = pickle.load(f)
    if not isinstance(st, dict) or st.get("version") != VERSION:
        raise ValueError(f"{path}: 보정 파일 형식이 다릅니다. 00d_corner_mc.py fit 을 다시 실행하세요.")
    return st["obj"]


def file_sha1(path: str | Path) -> str:
    import hashlib
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def fitted_on(info: Dict[str, Any], model: Path) -> bool:
    """이 보정이 model 로 만든 것인가. 폴더를 공용 폴더로 옮겨도 되도록 경로가 아니라 내용으로 비교한다."""
    if info.get("model_sha1"):
        try:
            return info["model_sha1"] == file_sha1(model)
        except OSError:
            return False
    m = str(info.get("model", ""))
    if not m:
        return True
    # 내용 해시가 없는 예전 보정 파일: 같은 경로이거나, 원래 파일이 남아 있으면 내용이 같거나, 없으면 폴더 이름이 같으면
    old = Path(m)
    try:
        if old.resolve() == model.resolve():
            return True
        if old.is_file():
            return file_sha1(old) == file_sha1(model)
    except OSError:
        pass
    return old.parent.name == model.parent.name


def find_correction(model_path: str | Path, mode: str) -> Optional[Path]:
    """…/<work>/02_train/<mode>/model.pkl → …/<work>/00d_corner_mc/<mode>/correction.pkl (있으면)."""
    wd = Path(model_path).resolve().parent.parent.parent
    p = wd / "00d_corner_mc" / mode / FILE_NAME
    return p if p.is_file() else None
