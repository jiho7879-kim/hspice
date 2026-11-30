"""GP surrogate (scikit-learn, CPU). 논문 python/src/surrogate.py 와 같은 모델 구조.

mu    : GP, Matern 5/2 + ARD (모든 입력축)
sigma : log sigma 에 GP, Matern 5/2 + ARD (논문 D-16)
MC 잡음 반영: 덱마다 sem_mu = sigma/√N, sem_sigma = sigma/√(2N) 를 고정 잡음(alpha)으로 주고,
추가 잡음(WhiteKernel)은 학습한다.

논문 코드(gpytorch)와 다른 점
  - 하이퍼파라미터를 Adam 150 iter 대신 L-BFGS 로 찾는다.
  - sklearn 은 학습 기울기 계산에 (행 수)² x (파라미터 수) 배열을 만들어서, 8500행을 전부 쓰면 7 GB 를
    넘는다. 그래서 하이퍼파라미터는 일부 행(fit_rows, 기본 3000)으로 찾고, 찾은 값으로 전체 행을 넣어
    최종 모델을 만든다 (최종 모델은 전체 데이터를 그대로 쓰는 exact GP).
  - 두 출력(mu, log sigma)을 내부에서 표준화한다. gpytorch 처럼 잡음 하한(10 mV)에 깎이는 일이 없다.

입력 X 는 내부에서 표준화한다 (호출하는 쪽은 원래 단위 그대로). 입출력 y 는 V.
저장 파일(model.pkl)에는 학습 데이터와 커널 하이퍼파라미터만 넣고, 불러올 때 최종 모델을 다시
만든다 (Cholesky 한 번, 8500행이면 수 초). 사내 로컬 파일 전용 (pickle 이므로 남이 준 파일은 열지 말 것).
"""
from __future__ import annotations

import pickle
import time
import warnings
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
from sklearn.exceptions import ConvergenceWarning
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import ConstantKernel, Matern, WhiteKernel

from .gp_common import StandardScaler, grouped_split  # noqa: F401

BACKEND = "sklearn"
MODEL_FILE = "model.pkl"
BUNDLE_VERSION = 3
SIGMA_MODEL = "log_full_ard"


class Surrogate:
    def __init__(self) -> None:
        self.scaler = StandardScaler()
        self.x_train: Optional[np.ndarray] = None
        self.y_train: Optional[np.ndarray] = None
        self.y_noise: Optional[np.ndarray] = None
        self.t_mean = np.zeros(2)  # 내부 목표 [mu, log sigma] 표준화
        self.t_std = np.ones(2)
        self.kernels: List[Any] = [None, None]     # 학습된 C x Matern (WhiteKernel 제외)
        self.white = [0.0, 0.0]                    # 학습된 추가 잡음 분산 (표준화 단위)
        self.models: List[Optional[GaussianProcessRegressor]] = [None, None]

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

    def clamped_fraction(self) -> Dict[str, float]:
        """sklearn 은 잡음 하한이 없다 (호환용)."""
        return {"mu": 0.0, "sigma": 0.0}

    def _final(self, col: int) -> GaussianProcessRegressor:
        """학습된 하이퍼파라미터로 전체 행 exact GP (최적화 없음)."""
        Xs = self.scaler.transform(self.x_train)
        t = (self._targets()[:, col] - self.t_mean[col]) / self.t_std[col]
        alpha = self.noise_sd(col) ** 2 + self.white[col] + 1e-10
        gp = GaussianProcessRegressor(kernel=self.kernels[col], alpha=alpha, optimizer=None,
                                      normalize_y=False, copy_X_train=False)
        return gp.fit(Xs, t)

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
        log(f"  하이퍼파라미터 학습: {len(sub)}/{n}행 사용, L-BFGS, 재시작 {restarts}회")

        hist: Dict[str, List[float]] = {}
        for col, name in ((0, "mu"), (1, "sigma")):
            kernel = (ConstantKernel(1.0, (1e-3, 1e3))
                      * Matern(length_scale=np.ones(d), length_scale_bounds=(1e-2, 1e3), nu=2.5)
                      + WhiteKernel(1e-3, (1e-10, 1e1)))
            gp = GaussianProcessRegressor(kernel=kernel, alpha=self.noise_sd(col)[sub] ** 2 + 1e-10,
                                          n_restarts_optimizer=restarts, normalize_y=False,
                                          random_state=seed)
            t0 = time.time()
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", ConvergenceWarning)
                gp.fit(Xs[sub], ts[sub, col])
            self.kernels[col] = gp.kernel_.k1
            self.white[col] = float(gp.kernel_.k2.noise_level)
            hist[name] = [float(gp.log_marginal_likelihood_value_)]
            log(f"  [{name}] 하이퍼파라미터 {time.time() - t0:.0f}s, "
                f"log marginal likelihood {hist[name][0]:.1f}")
            t0 = time.time()
            self.models[col] = self._final(col)
            log(f"  [{name}] 전체 {n}행 최종 모델 {time.time() - t0:.0f}s")
        return hist

    # -- 예측 ---------------------------------------------------------------
    def predict(self, X: np.ndarray, batch: int = 2048,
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
            if with_std:
                a, sa = self.models[0].predict(Xs[s:e], return_std=True)
                b, sb = self.models[1].predict(Xs[s:e], return_std=True)
            else:
                a, b = self.models[0].predict(Xs[s:e]), self.models[1].predict(Xs[s:e])
            out[0][s:e] = a * s0 + m0
            sg = np.exp(b * s1 + m1)
            out[2][s:e] = sg
            if with_std:
                out[1][s:e] = sa * s0
                out[3][s:e] = sg * sb * s1
        return out[0], out[1], out[2], out[3]

    def extra_noise_sd(self) -> Tuple[float, float]:
        """학습된 추가 잡음 SD: (mu 단위 V, log sigma 단위)."""
        return (float(np.sqrt(self.white[0]) * self.t_std[0]),
                float(np.sqrt(self.white[1]) * self.t_std[1]))

    def lengthscales(self, which: str = "mu") -> np.ndarray:
        k = self.kernels[0 if which == "mu" else 1]
        return np.atleast_1d(k.k2.length_scale).astype(float)

    # -- 저장 / 불러오기 ------------------------------------------------------
    def save(self, path: str | Path, meta: Dict[str, Any]) -> None:
        with open(path, "wb") as f:
            pickle.dump({
                "backend": BACKEND, "bundle_version": BUNDLE_VERSION, "sigma_model": SIGMA_MODEL,
                "x_train": self.x_train, "y_train": self.y_train, "y_noise": self.y_noise,
                "scaler_mean": self.scaler.mean_, "scaler_std": self.scaler.std_,
                "t_mean": self.t_mean, "t_std": self.t_std,
                "kernels": self.kernels, "white": self.white, "meta": meta,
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
        s.kernels, s.white = st["kernels"], st["white"]
        s.models = [s._final(0), s._final(1)]
        return s, st["meta"]
