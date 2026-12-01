"""sigma 가 입력 축으로 설명되는지 빠르게 확인 (학습 없이 몇 초).

    python vminkit/tools/diagnose_sigma.py work/<노드>/01_extract/dataset_read.csv [conditions_read.csv]

1) log sigma 를 입력 축(10축 + Vop)에 직선으로 맞춘 R² 와 축별 상관.
   논문 데이터: R² 0.963, l_com 상관 0.894 (sigma 는 거의 local sigma 배율 l_com 으로 정해짐).
   R² 가 훨씬 낮거나 l_com 상관이 약하면, 덱에서 읽은 축 값이 실제 시뮬레이션 조건과 어긋난 것이다.
2) conditions_<mode>.csv (00_gen_decks 가 덱과 함께 쓴 파일)를 주면, 덱에서 다시 읽은 축 값이
   생성할 때 값과 같은지 축마다 비교한다.
"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

AX = ["cn", "sk", "pu", "lpu", "l_com", "l_sk", "mpu", "m_com", "m_sk", "wl_ratio", "vop"]


def main() -> None:
    d = pd.read_csv(sys.argv[1])
    d = d[d["sigma_mV"] > 0].copy()
    ax = [c for c in AX if c in d.columns and d[c].std() > 0]
    y = np.log(d["sigma_mV"].to_numpy(float))
    X = np.column_stack([d[ax].to_numpy(float), np.ones(len(d))])
    b, *_ = np.linalg.lstsq(X, y, rcond=None)
    r2 = 1 - np.var(y - X @ b) / np.var(y)
    print(f"행 {len(d)}, 조건 {d['cond_id'].nunique()}")
    print(f"log sigma 직선 R²: {r2:.3f}   (논문 데이터 0.963)")
    print("축별 상관 (log sigma), 논문: l_com 0.894, lpu 0.357, 나머지 |r| < 0.11")
    for c in ax:
        print(f"  {c:9s} {np.corrcoef(d[c], y)[0, 1]:+.3f}   범위 {d[c].min():g} ~ {d[c].max():g}")
    # 같은 조건 안에서 Vop 에 따라 sigma 가 얼마나 흔들리는가 (논문: 조건 안 변동이 작음)
    within = d.groupby("cond_id")["sigma_mV"].transform(lambda s: s - s.mean())
    print(f"sigma 전체 표준편차 {d['sigma_mV'].std():.2f} mV, 같은 조건 안(Vop 간) 표준편차 {within.std():.2f} mV")

    if len(sys.argv) > 2:
        c = pd.read_csv(sys.argv[2])
        c["deck"] = c["deck_file"].str.replace(r"\.in$", "", regex=True)
        m = d.merge(c, on="deck", suffixes=("", "_gen"))
        print(f"\nconditions 파일과 이름이 맞은 덱 {len(m)}/{len(d)}")
        for a in [x for x in AX if x + "_gen" in m.columns]:
            diff = np.abs(m[a] - m[a + "_gen"])
            print(f"  {a:9s} 최대 차이 {diff.max():.4g}  (다른 덱 {(diff > 1e-6).sum()}개)")


if __name__ == "__main__":
    main()
