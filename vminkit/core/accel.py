"""Vmin Studio 계산 가속: GPU(torch CUDA)가 있으면 GP 예측과 처음 여는 모델의 Cholesky 를 GPU 에서.

- torch 가 없거나 CUDA 가 없으면 아무 것도 하지 않는다 (numpy CPU 경로 그대로).
- 정밀도는 float64 그대로 (alpha = K⁻¹t 의 크기가 커서 float32 는 mu 가 수십 mV 틀어진다).
- 환경 변수 VMINKIT_DEVICE: auto(기본, CUDA 있으면 GPU) / cpu(GPU 끔) / cuda / torch-cpu(시험용: torch 를 CPU 에서).
"""
from __future__ import annotations

import os
from typing import Any, Optional, Tuple

import numpy as np

_DEV: Any = "unset"
_WHY = ""


def device() -> Any:
    """torch.device 또는 None (numpy CPU). 한 번만 판단한다."""
    global _DEV, _WHY
    if _DEV != "unset":
        return _DEV
    want = os.environ.get("VMINKIT_DEVICE", "auto").strip().lower()
    _DEV = None
    if want == "cpu":
        _WHY = "CPU (VMINKIT_DEVICE=cpu)"
        return None
    try:
        import torch
    except Exception:  # noqa: BLE001
        _WHY = "CPU (torch 없음)"
        return None
    if want == "torch-cpu":
        _DEV = torch.device("cpu")
        _WHY = "torch CPU (시험용)"
        return _DEV
    try:
        if torch.cuda.is_available():
            _DEV = torch.device("cuda")
            _WHY = f"GPU ({torch.cuda.get_device_name(0)})"
            return _DEV
    except Exception:  # noqa: BLE001
        pass
    _WHY = "CPU (CUDA GPU 없음)"
    return None


def describe() -> str:
    device()
    if _DEV is None:
        return f"{_WHY}, 스레드 {os.cpu_count()}"
    return _WHY


def disable(reason: str) -> None:
    """GPU 계산이 실패하면(메모리 부족 등) 이후로는 CPU 로."""
    global _DEV, _WHY
    _DEV = None
    _WHY = f"CPU (GPU 실패: {reason})"


def _t(x: np.ndarray, dev) -> Any:
    import torch
    return torch.tensor(np.asarray(x, dtype=np.float64), dtype=torch.float64, device=dev)   # 복사


def _kern(A, B, bb, block_out=None):
    """A (m, d), B (n, d) 는 길이척도로 나눈 값, bb = |B|². → Matern 5/2 (c 는 밖에서)."""
    import torch
    r = (A * A).sum(1)[:, None] + bb[None, :] - 2.0 * (A @ B.T)
    r.clamp_(min=0.0).mul_(5.0).sqrt_()
    e = torch.exp(-r)
    return (1.0 + r + r * r / 3.0) * e


class TorchGP:
    """GP 하나(mu 또는 log sigma)의 예측을 GPU 에서. L 은 std 가 필요할 때 처음 한 번만 올린다."""

    def __init__(self, g, dev) -> None:
        self.dev = dev
        self.g = g
        self.ls = _t(np.asarray(g.ls, float), dev)
        self.B = _t(g.X / g.ls, dev)
        self.bb = (self.B * self.B).sum(1)
        self.ca = _t(np.ravel(g.a) * g.c, dev)
        self.L = None

    def predict(self, Xs: np.ndarray, with_std: bool, block: int = 4096) -> Tuple[np.ndarray, Optional[np.ndarray]]:
        import torch
        X = _t(Xs, self.dev)
        mean, var = [], []
        if with_std and self.L is None:
            self.L = _t(self.g.L, self.dev)
        for s in range(0, len(X), block):
            A = X[s:s + block] / self.ls
            K = _kern(A, self.B, self.bb)
            mean.append(K @ self.ca)
            if with_std:
                v = torch.linalg.solve_triangular(self.L, (K * self.g.c).T, upper=False)
                var.append((self.g.c - (v * v).sum(0)).clamp_(min=0.0))
        m = torch.cat(mean).cpu().numpy()
        return m, (torch.cat(var).sqrt().cpu().numpy() if with_std else None)


def final_gp(X: np.ndarray, t: np.ndarray, alpha: np.ndarray, c: float, ls: np.ndarray, dev) -> Tuple[np.ndarray, np.ndarray]:
    """_ExactGP 와 같은 L (아래 삼각), a = K⁻¹t 를 GPU 에서 → numpy (L, a)."""
    import torch
    B = _t(X / ls, dev)
    bb = (B * B).sum(1)
    n = len(X)
    K = torch.empty((n, n), dtype=torch.float64, device=dev)
    for s in range(0, n, 2048):
        K[s:s + 2048] = _kern(B[s:s + 2048], B, bb)
    K.mul_(c)
    K.diagonal().add_(_t(np.broadcast_to(np.asarray(alpha, float), (n,)), dev))
    L, info = torch.linalg.cholesky_ex(K)
    del K
    if int(info) != 0:
        raise np.linalg.LinAlgError("최종 GP 의 Cholesky 실패 (잡음이 너무 작음)")
    a = torch.cholesky_solve(_t(t, dev)[:, None], L)[:, 0]
    return L.cpu().numpy(), a.cpu().numpy()
