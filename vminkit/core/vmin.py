"""z = mu / sigma → Vmin (논문 python/src/physics_layer.py compute_vmin_from_z 와 같은 규칙).

Vop 격자에서 z 가 목표 z 를 처음 넘는 지점을 선형 보간한다.
  - 가장 낮은 Vop 에서 이미 넘으면: 왼쪽 censored (값은 vops[0] - 0.05, 측정값 아님)
  - 가장 높은 Vop 에서도 못 넘으면: NaN (fail)
"""
from __future__ import annotations

from typing import Tuple

import numpy as np


def vmin_from_z(z: np.ndarray, z_target: float, vops: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """z: (N, n_vop), vops: (n_vop,) 오름차순 → (vmin (N,), censored (N,) bool)."""
    z = np.atleast_2d(np.asarray(z, dtype=np.float64))
    vops = np.asarray(vops, dtype=np.float64)
    n = z.shape[0]
    vmin = np.full(n, np.nan)
    cens = np.zeros(n, dtype=bool)
    for i in range(n):
        zi = z[i]
        if zi[0] > z_target:
            vmin[i] = vops[0] - 0.05
            cens[i] = True
            continue
        if zi[-1] < z_target:
            continue
        for j in range(len(vops) - 1):
            if zi[j] <= z_target <= zi[j + 1]:
                t = (z_target - zi[j]) / (zi[j + 1] - zi[j] + 1e-12)
                vmin[i] = vops[j] + t * (vops[j + 1] - vops[j])
                break
    return vmin, cens
