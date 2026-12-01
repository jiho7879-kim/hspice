"""GP 학습 보조: 입력 표준화, 조건 단위 분할."""
from __future__ import annotations

from typing import Optional

import numpy as np


class StandardScaler:
    def __init__(self) -> None:
        self.mean_: Optional[np.ndarray] = None
        self.std_: Optional[np.ndarray] = None

    def fit(self, X: np.ndarray) -> "StandardScaler":
        self.mean_ = X.mean(axis=0)
        std = X.std(axis=0, ddof=0)
        std[std == 0] = 1.0  # 상수 축 (예: wl_ratio 를 안 쓰는 노드)
        self.std_ = std
        return self

    def transform(self, X: np.ndarray) -> np.ndarray:
        assert self.mean_ is not None and self.std_ is not None
        return (X - self.mean_) / self.std_


def grouped_split(groups: np.ndarray, test_frac: float, seed: int) -> np.ndarray:
    """조건(cond_id) 단위 hold-out. 같은 조건의 모든 Vop 는 같은 쪽 (논문과 같은 방식).
    → test 여부 bool 배열."""
    rng = np.random.default_rng(seed)
    uniq = np.unique(groups)
    rng.shuffle(uniq)
    n_test = int(round(len(uniq) * test_frac))
    test = set(uniq[:n_test].tolist())
    return np.array([g in test for g in groups])
