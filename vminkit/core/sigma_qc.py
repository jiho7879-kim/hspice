"""sigma 데이터 검사 (논문 python/src/final_data.py 2026-08-30 audit 규칙을 자동화).

논문 데이터는 sigma 가 Vop 에 따라 매끈하게 변했다 (같은 조건의 Vop 5점이 2차식 위에 MC 잡음
안쪽으로 놓임). 그 추세에서 크게 벗어난 칸은 손상된 값으로 보고 고치거나 뺐다.
sigma 가 25% 틀리면 z 가 25% 틀리고, Vmin 은 수십 mV 틀린다. 그래서 학습 전에 뺀다.

규칙은 trend_outliers 설명 참고. 조건마다 최대 2점까지, 남은 점이 4개 이상일 때만 표시한다.
"""
from __future__ import annotations

from typing import Tuple

import numpy as np


def _fit_rss(x, y, deg):
    c = np.polyfit(x, y, deg)
    return float(np.sum((np.polyval(c, x) - y) ** 2)), c


def _pred_gain(xo, xi, deg):
    """xo 로 맞춘 deg 차 다항식의 xi 예측값이 잡음을 몇 배로 키우는지 (예측 가중치의 크기)."""
    V = np.vander(xo, deg + 1)
    w = np.vander(np.array([xi]), deg + 1) @ np.linalg.pinv(V)
    return float(np.sqrt(1.0 + np.sum(w ** 2)))


def trend_outliers(vop: np.ndarray, val: np.ndarray, sem: np.ndarray,
                   rel: float = 0.08, k_sem: float = 4.0, max_drop: int = 2) -> Tuple[np.ndarray, np.ndarray]:
    """한 조건의 Vop 곡선. → (이탈 여부 bool, 추세 예측값).

    log sigma 로 본다 (sigma 의 MC 잡음은 값에 비례하므로).
    1) 어느 점이 의심스러운가: 점 하나씩 빼 보고, 남은 점들이 가장 매끈하게 맞는(2차식 잔차 최소,
       남은 점이 3개면 직선) 경우의 그 점 (논문 2026-08-30 규칙).
    2) 정말 벗어났는가: 그 점을 빼고 맞춘 2차식 예측과의 차이가
       max(k_sem x 상대 MC 표준오차 x 예측 잡음 배율, rel) 보다 큰가.
    매끈한 곡선(평평, 직선, 지수꼴)에서는 잘못 뺄 확률이 사실상 0 이고, 25% 튄 칸은 약 94% 잡는다.
    """
    lv = np.log(val)
    ls = sem / val
    n = len(vop)
    bad = np.zeros(n, bool)
    pred = np.full(n, np.nan)
    for _ in range(max_drop):
        keep = np.where(~bad)[0]
        if len(keep) < 4:
            break
        deg_id = 2 if len(keep) >= 5 else 1
        rss = [_fit_rss(vop[keep[keep != i]], lv[keep[keep != i]], deg_id)[0] for i in keep]
        i = int(keep[int(np.argmin(rss))])
        o = keep[keep != i]
        deg = min(2, len(o) - 2)
        p = float(np.polyval(np.polyfit(vop[o], lv[o], deg), vop[i]))
        tol = max(k_sem * ls[i] * _pred_gain(vop[o], vop[i], deg), np.log1p(rel))
        if abs(lv[i] - p) <= tol:
            break
        bad[i] = True
        pred[i] = float(np.exp(p))
    return bad, pred


def flag_sigma(df, col: str = "sigma_mV", rel: float = 0.08, k_sem: float = 4.0):
    """dataset DataFrame → (이탈 여부 bool 배열, 추세 예측값 배열). 행 순서 그대로."""
    bad = np.zeros(len(df), bool)
    pred = np.full(len(df), np.nan)
    pos = {k: i for i, k in enumerate(df.index)}
    for _, g in df.groupby("cond_id"):
        if len(g) < 4:
            continue
        g = g.sort_values("vop")
        v, s = g["vop"].to_numpy(float), g[col].to_numpy(float)
        sem = s / np.sqrt(2 * np.clip(g["n_mc"].to_numpy(float), 2, None))
        b, p = trend_outliers(v, s, sem, rel, k_sem)
        idx = [pos[k] for k in g.index]
        bad[idx] = b
        pred[idx] = p
    return bad, pred
