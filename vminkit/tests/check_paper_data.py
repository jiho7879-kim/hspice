"""논문 데이터(python/data/sheet_final_snmr_seed2027.xlsx, 2000조건 x 5 Vop)를 vminkit 으로 학습·평가.

vminkit 코드가 논문 결과(hold-out mu 2.50 mV, sigma 0.097 mV, Vmin 3.98 mV)를 재현하는지 확인한다.
2026-12-01 결과: mu 1.65 mV, sigma 0.110 mV, Vmin 4.21 mV (fit-rows 3000, restarts 0, 4 스레드 약 2분).

    python vminkit/tests/check_paper_data.py [작업 폴더]
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent
sys.path.insert(0, str(REPO / "python"))
sys.path.insert(0, str(ROOT))


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def main() -> None:
    from src.final_data import Audit, load_final_snmr   # 논문 QC 를 거친 데이터
    work = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp())
    df = load_final_snmr(Audit())
    ax = ["cn", "sk", "pu", "lpu", "l_com", "l_sk", "mpu", "m_com", "m_sk"]
    out = pd.DataFrame({"cond_id": df["deck_no"].astype(int),
                        "deck": df["deck_id"].astype(str) + "_" + df["vop"].astype(str)})
    for c in ax:
        out[c] = df[c].astype(float)
    out["wl_ratio"] = 1.0
    out["vop"] = df["vop"].astype(float)
    out["temp"] = 125
    out["mu_mV"], out["sigma_mV"], out["median_mV"] = df["snmr_avg"], df["snmr_std"], df["snmr_avg"]
    out["sigma_robust_mV"], out["n_outlier"], out["skew"] = df["snmr_std"], 0, 0.0
    out["n_mc"], out["n_nan"], out["sim_dir"], out["result_file"] = df["n_mc"], 0, "x", "x"
    (work / "01_extract").mkdir(parents=True, exist_ok=True)
    out.to_csv(work / "01_extract" / "dataset_read.csv", index=False)

    cfg = json.load(open(ROOT / "configs" / "example_node.json", encoding="utf-8"))
    cfg["modes"] = {"read": cfg["modes"]["read"]}
    cfg["work_dir"] = str(work)
    cp = work / "paper.json"
    cp.write_text(json.dumps(cfg))
    _load("train", "02_train.py").main(["--config", str(cp), "--mode", "read", "--sigma-qc", "keep",
                                        "--restarts", "0", "--force"])
    _load("evaluate", "03_evaluate.py").main(["--config", str(cp), "--mode", "read", "--force"])
    print("논문: mu 2.50 mV, sigma 0.097 mV, Vmin 3.98 mV")


if __name__ == "__main__":
    main()
