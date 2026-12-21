"""02_train 시험: 해석식으로 만든 가짜 dataset_read.csv 로 학습 → 저장 → 다시 불러오기.

    python vminkit/tests/test_train.py
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

spec = importlib.util.spec_from_file_location("train", ROOT / "02_train.py")
train = importlib.util.module_from_spec(spec)
spec.loader.exec_module(train)  # type: ignore[union-attr]
spec2 = importlib.util.spec_from_file_location("evaluate", ROOT / "03_evaluate.py")
evaluate = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(evaluate)  # type: ignore[union-attr]

from core.axes import MODEL_AXES  # noqa: E402
from core.gp import Surrogate  # noqa: E402

VOPS = [0.4, 0.5, 0.6, 0.7, 0.8]


def truth(c, vop):
    """mu, sigma (mV). Vop·cn·pu·wl_ratio 에 따라 변하는 매끈한 함수."""
    mu = 250 * vop - 0.6 * c["cn"] + 0.4 * c["pu"] - 80 * (1 - c["wl_ratio"]) + 5 * (c["l_com"] - 1)
    sg = 12 * (0.7 + 0.5 * c["l_com"]) * (1 + 0.003 * c["pu"]) * (1.1 - 0.2 * vop)
    return mu, sg


def make_dataset(n_cond, rng):
    rows = []
    for cid in range(n_cond):
        c = dict(cn=float(rng.integers(-60, 61)), sk=float(rng.integers(-20, 21)),
                 pu=float(rng.integers(-60, 61)), lpu=rng.uniform(0.7, 1.3), l_com=rng.uniform(0.7, 1.3),
                 l_sk=rng.uniform(-0.075, 0.075), mpu=rng.uniform(0.7, 1.3), m_com=rng.uniform(0.7, 1.3),
                 m_sk=rng.uniform(-0.075, 0.075),
                 wl_ratio=1.0 if cid % 5 == 0 else round(rng.uniform(0.8, 1.0), 3))
        for v in VOPS:
            mu, sg = truth(c, v)
            n = 5000
            rows.append(dict(cond_id=cid, deck=f"d{cid}_{v}", **c, vop=v, temp=125,
                             mu_mV=mu + rng.normal(0, sg / np.sqrt(n)),
                             sigma_mV=sg * (1 + rng.normal(0, 1 / np.sqrt(2 * n))),
                             median_mV=mu, sigma_robust_mV=sg, n_outlier=0, skew=0.0, n_mc=n, n_nan=0, sim_dir="x", result_file="x"))
    return pd.DataFrame(rows)


def main():
    rng = np.random.default_rng(0)
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        cfg = json.load(open(ROOT / "configs" / "example_node.json", encoding="utf-8"))
        cfg["work_dir"] = str(tmp / "work")
        cfg["yield_target"] = {"z": 12.0}   # 가짜 데이터에서 Vmin 이 Vop 범위 안에 들어오도록
        cp = tmp / "node.json"
        cp.write_text(json.dumps(cfg))
        (tmp / "work" / "01_extract").mkdir(parents=True)
        df = make_dataset(160, rng)
        # 손상된 sigma 칸 8개 (튀는 MC 표본 흉내): 02_train 이 추세 검사로 빼야 한다
        bad_idx = rng.choice(np.where(~df["cond_id"].isin([3]))[0], size=8, replace=False)
        bad_idx = bad_idx[np.unique(df.loc[bad_idx, "cond_id"], return_index=True)[1]]
        df.loc[bad_idx, "sigma_mV"] *= 1.6
        df.to_csv(tmp / "work" / "01_extract" / "dataset_read.csv", index=False)
        (tmp / "ex.csv").write_text("deck\nd3_0.4\nd3_0.5\n")

        train.main(["--config", str(cp), "--mode", "read", "--exclude", str(tmp / "ex.csv")])
        out = tmp / "work" / "02_train" / "read"
        meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
        assert meta["axes"] == MODEL_AXES + ["vop"]
        dropped = pd.read_csv(out / "sigma_dropped.csv")
        assert set(dropped["deck"]) == set(df.loc[bad_idx, "deck"]), (sorted(dropped["deck"]), sorted(df.loc[bad_idx, "deck"]))
        df = df.drop(index=bad_idx)
        assert meta["n_rows"] == 798 - len(bad_idx) and meta["n_holdout"] in range(110, 121), (meta["n_rows"], meta["n_holdout"])
        split = pd.read_csv(out / "split.csv")
        assert split.groupby("cond_id")["split"].nunique().max() == 1   # 조건이 양쪽에 걸치지 않음

        surr, meta2 = Surrogate.load(out / "model.pkl")
        assert meta2["dataset_sha256_16"] == meta["dataset_sha256_16"]
        ho = df[df["cond_id"].isin(split[split["split"] == "holdout"]["cond_id"])]
        ho = ho.assign(cpl=0.0)          # CPL 이전 데이터셋 (cpl 열 없음) → 02_train 이 0 으로 채움
        assert meta["ranges"]["cpl"] == [0.0, 0.0] and "cpl" in meta["constant_axes"]
        X = ho[MODEL_AXES + ["vop"]].to_numpy(float)
        mu, mu_sd, sg, _ = surr.predict(X)
        err_mu = np.sqrt(np.mean((mu * 1e3 - ho["mu_mV"]) ** 2))
        err_sg = np.sqrt(np.mean((sg * 1e3 - ho["sigma_mV"]) ** 2))
        print(f"  hold-out RMSE  mu {err_mu:.2f} mV (값 범위 {np.ptp(ho['mu_mV']):.0f} mV), "
              f"sigma {err_sg:.3f} mV")
        assert err_mu < 3.0 and err_sg < 0.5, (err_mu, err_sg)
        assert meta["lengthscale_mu"]["wl_ratio"] < meta["lengthscale_mu"]["m_sk"]  # wl_ratio 가 영향 있는 축
        assert (out / "train.md").exists()

        try:
            train.main(["--config", str(cp), "--mode", "read"])
            raise AssertionError("--force 없이 덮어씀")
        except SystemExit as e:
            assert "--force" in str(e)
        print((out / "train.md").read_text(encoding="utf-8"))

        evaluate.main(["--config", str(cp), "--mode", "read"])
        ev = json.loads((tmp / "work" / "03_evaluate" / "read" / "eval.json").read_text(encoding="utf-8"))
        assert ev["vmin_conditions_scored"] >= 10, ev
        assert ev["vmin_rmse_mV"] < 10, ev["vmin_rmse_mV"]
        assert abs(ev["mu_rmse_mV"] - err_mu) < 0.3  # 제외한 덱 2개만큼 hold-out 행이 다름
        print((tmp / "work" / "03_evaluate" / "read" / "eval.md").read_text(encoding="utf-8"))
    print("OK test_train")


if __name__ == "__main__":
    main()
