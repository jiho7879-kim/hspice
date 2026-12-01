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
    perp  = |q - t c| / |c|         corner 방향에서 옆으로 벗어난 정도
    w     = clip(t, 0, 1) · exp(-½ (perp / width)²)
→ TT 에서 0, corner 에서 1, TT→corner 직선 위에서는 거리에 비례 (Global 개선 % 로 corner box 가
  줄면 보정도 같은 비율로 준다), 옆으로 멀어지면 0 으로 사라진다. corner 너머(t > 1)는 1 로 고정.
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


def corner_weight(cn: np.ndarray, pu: np.ndarray, off: Dict[str, float],
                  width: float = DEFAULT_WIDTH) -> np.ndarray:
    c = np.array([off.get("cn", 0.0), off.get("pu", 0.0)], float)
    c2 = float(c @ c)
    if c2 <= 0:
        return np.zeros_like(np.asarray(cn, float))
    q = np.column_stack([np.asarray(cn, float), np.asarray(pu, float)])
    t = q @ c / c2
    perp = np.linalg.norm(q - t[:, None] * c[None, :], axis=1) / np.sqrt(c2)
    return np.clip(t, 0.0, 1.0) * np.exp(-0.5 * (perp / width) ** 2)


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
        """(N, n_corner) 가중치 (합이 1 을 넘으면 1 로 나눔)."""
        ix = {a: i for i, a in enumerate(self.model_axes)}
        cn = X[:, ix["cn"]] if "cn" in ix else np.zeros(len(X))
        pu = X[:, ix["pu"]] if "pu" in ix else np.zeros(len(X))
        W = np.column_stack([corner_weight(cn, pu, c.offset, self.width) for c in self.corners]) \
            if self.corners else np.zeros((len(X), 0))
        s = W.sum(axis=1, keepdims=True)
        return np.where(s > 1.0, W / np.maximum(s, 1e-12), W)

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
            on = W[:, k] > 1e-6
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
    return 0.0 if axis in ("cn", "sk", "pu", "l_sk", "m_sk") else 1.0


def load_correction(path: str | Path) -> CornerCorrection:
    with open(path, "rb") as f:
        st = pickle.load(f)
    if not isinstance(st, dict) or st.get("version") != VERSION:
        raise ValueError(f"{path}: 보정 파일 형식이 다릅니다. 00d_corner_mc.py fit 을 다시 실행하세요.")
    return st["obj"]


def find_correction(model_path: str | Path, mode: str) -> Optional[Path]:
    """…/<work>/02_train/<mode>/model.pkl → …/<work>/00d_corner_mc/<mode>/correction.pkl (있으면)."""
    wd = Path(model_path).resolve().parent.parent.parent
    p = wd / "00d_corner_mc" / mode / FILE_NAME
    return p if p.is_file() else None
