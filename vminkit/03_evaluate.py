"""3단계: 모델의 hold-out 정확도 (논문 manuscript/code/v_b_forward.py 의 평가와 같은 지표).

    python vminkit/03_evaluate.py --config vminkit/configs/my_node.json
    python vminkit/03_evaluate.py --config ... --mode read --tag all

입력: work_dir/02_train/<mode>[_<tag>]/ (model.pkl, split.csv) + 학습에 쓴 dataset csv
지표:
  - mu / sigma: hold-out 행의 RMSE (mV), R²
  - Vmin: hold-out 조건마다 실측 z = mu/sigma 와 예측 z 로 각각 Vmin 을 구해 비교
          (가장 낮은 Vop 에서 이미 목표 z 를 넘는 censored 조건은 점수에서 뺌)
          RMSE, |오차| P50 / P90 / 최대, Vmin <= 0.7 V 구간 RMSE
  - wl_ratio = 1 인 조건과 아닌 조건을 나눠서도 Vmin RMSE

출력 (work_dir/03_evaluate/<mode>[_<tag>]/): eval.md, eval.json, holdout_predictions.csv,
  holdout_vmin.csv, parity.png
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import os

# numpy 를 불러오기 전에 BLAS 스레드 수를 정한다 (공용 서버에서 코어를 전부 잡으면 감시 프로그램이 죽이기도 함).
# --threads N 으로 바꾼다. 기본 4.
_THREADS = "4"
for _i, _a in enumerate(sys.argv):
    if _a == "--threads" and _i + 1 < len(sys.argv):
        _THREADS = sys.argv[_i + 1]
    elif _a.startswith("--threads="):
        _THREADS = _a.split("=", 1)[1]
for _k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[_k] = _THREADS

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.config import ConfigError, load_config  # noqa: E402

STEP_DIR = "03_evaluate"


def rmse_r2(pred: np.ndarray, true: np.ndarray):
    r = pred - true
    rmse = float(np.sqrt(np.mean(r ** 2)))
    ss = float(np.sum((true - true.mean()) ** 2))
    return rmse, float(1 - np.sum(r ** 2) / ss) if ss > 0 else float("nan")


def evaluate_mode(cfg: Dict[str, Any], mode: str, a) -> None:
    import pandas as pd
    from core.gp import MODEL_FILE, Surrogate
    from core.vmin import vmin_from_z

    name = mode + (f"_{a.tag}" if a.tag else "")
    mdir = Path(cfg["work_dir"]) / "02_train" / name
    if not (mdir / MODEL_FILE).exists():
        raise SystemExit(f"{mdir}/{MODEL_FILE} 가 없습니다. 02_train.py 를 먼저 실행하세요.")
    out_dir = Path(cfg["work_dir"]) / STEP_DIR / name
    if (out_dir / "eval.json").exists() and not a.force:
        raise SystemExit(f"{out_dir}/eval.json 이 이미 있습니다. 덮어쓰려면 --force")
    out_dir.mkdir(parents=True, exist_ok=True)

    surr, meta = Surrogate.load(mdir / MODEL_FILE)
    ds = Path(meta["dataset"])
    if not ds.exists():
        raise SystemExit(f"학습에 쓴 데이터셋이 없습니다: {ds}")
    if hashlib.sha256(ds.read_bytes()).hexdigest()[:16] != meta["dataset_sha256_16"]:
        print(f"  [주의] {ds} 가 학습 뒤에 바뀌었습니다. hold-out 은 split.csv 의 덱 기준으로 평가합니다.")

    df = pd.read_csv(ds)
    if "wl_ratio" not in df.columns:
        df["wl_ratio"] = 1.0
    if "cpl" not in df.columns:
        df["cpl"] = 0.0
    split = pd.read_csv(mdir / "split.csv")
    ho_decks = set(split.loc[split["split"] == "holdout", "deck"].astype(str))
    ho = df[df["deck"].astype(str).isin(ho_decks)].copy()
    if len(ho) == 0:
        raise SystemExit("hold-out 행이 없습니다 (--holdout 0 으로 학습한 모델은 평가할 수 없음)")

    sc = meta.get("sigma_col", "sigma_mV")
    ho["sigma_true_mV"] = ho[sc]
    cols = meta["axes"]
    X = ho[cols].to_numpy(float)
    t0 = time.time()
    mu, mu_sd, sg, sg_sd = surr.predict(X)
    ho["mu_pred_mV"], ho["mu_sd_mV"] = mu * 1e3, mu_sd * 1e3
    ho["sigma_pred_mV"], ho["sigma_sd_mV"] = sg * 1e3, sg_sd * 1e3
    mu_rmse, mu_r2 = rmse_r2(ho["mu_pred_mV"].to_numpy(), ho["mu_mV"].to_numpy())
    sg_rmse, sg_r2 = rmse_r2(ho["sigma_pred_mV"].to_numpy(), ho["sigma_true_mV"].to_numpy())
    ho["sigma_rel_err"] = ho["sigma_pred_mV"] / ho["sigma_true_mV"] - 1
    ho["mu_err_mV"] = ho["mu_pred_mV"] - ho["mu_mV"]
    by_vop = []
    for v, g in ho.groupby("vop"):
        by_vop.append({"vop": float(v), "n": int(len(g)),
                       "mu_rmse_mV": float(np.sqrt(np.mean(g["mu_err_mV"] ** 2))),
                       "sigma_rmse_mV": float(np.sqrt(np.mean((g["sigma_pred_mV"] - g["sigma_true_mV"]) ** 2))),
                       "sigma_rel_p50": float(g["sigma_rel_err"].abs().median()),
                       "sigma_rel_p90": float(g["sigma_rel_err"].abs().quantile(0.9)),
                       "sigma_true_mean": float(g["sigma_true_mV"].mean())})

    zt = meta["z_target"]
    vrows = []
    for cid, g in ho.groupby("cond_id"):
        g = g.sort_values("vop")
        if len(g) < 2:
            continue
        vops = g["vop"].to_numpy()
        mt, st = g["mu_mV"].to_numpy(), g["sigma_true_mV"].to_numpy()
        mp, sp = g["mu_pred_mV"].to_numpy(), g["sigma_pred_mV"].to_numpy()
        a_, ca = vmin_from_z((mt / st)[None], zt, vops)
        b_, cb = vmin_from_z((mp / sp)[None], zt, vops)
        c_, _ = vmin_from_z((mp / st)[None], zt, vops)     # mu 만 예측값 → mu 오차의 몫
        d_, _ = vmin_from_z((mt / sp)[None], zt, vops)     # sigma 만 예측값 → sigma 오차의 몫
        vrows.append({"cond_id": cid, "wl_ratio": float(g["wl_ratio"].iloc[0]),
                      "cpl": float(g["cpl"].iloc[0]), "n_vop": len(g),
                      "vmin_true": a_[0], "vmin_pred": b_[0], "censored": bool(ca[0]),
                      "pred_censored": bool(cb[0]), "vmin_mu_only": c_[0], "vmin_sigma_only": d_[0],
                      "sigma_true_by_vop": " ".join(f"{x:.2f}" for x in st),
                      "sigma_pred_by_vop": " ".join(f"{x:.2f}" for x in sp),
                      "mu_true_by_vop": " ".join(f"{x:.1f}" for x in mt),
                      "mu_pred_by_vop": " ".join(f"{x:.1f}" for x in mp)})
    vm = pd.DataFrame(vrows)
    scored = (~vm["censored"]) & vm["vmin_true"].notna() & vm["vmin_pred"].notna()
    err = (vm.loc[scored, "vmin_pred"] - vm.loc[scored, "vmin_true"]).to_numpy() * 1e3
    vm["err_mV"] = np.where(scored, (vm["vmin_pred"] - vm["vmin_true"]) * 1e3, np.nan)

    def r(e):
        e = e[~np.isnan(e)]
        return float(np.sqrt(np.mean(e ** 2))) if len(e) else float("nan")

    pred_fail = (~vm["censored"]) & vm["vmin_true"].notna() & vm["vmin_pred"].isna()
    e_mu = ((vm.loc[scored, "vmin_mu_only"] - vm.loc[scored, "vmin_true"]) * 1e3).to_numpy()
    e_sg = ((vm.loc[scored, "vmin_sigma_only"] - vm.loc[scored, "vmin_true"]) * 1e3).to_numpy()

    band = scored & (vm["vmin_true"] <= 0.7)
    one = scored & (np.abs(vm["wl_ratio"] - 1) < 1e-9)
    assist = scored & ~(np.abs(vm["wl_ratio"] - 1) < 1e-9)
    cpl_on = scored & (vm["cpl"] > 1e-9)
    res = {
        "node": cfg["node"], "mode": mode, "tag": a.tag, "metric": meta["metric"],
        "model": str(mdir / MODEL_FILE), "z_target": zt,
        "n_holdout_rows": int(len(ho)), "n_holdout_conditions": int(ho["cond_id"].nunique()),
        "mu_rmse_mV": mu_rmse, "mu_r2": mu_r2, "sigma_rmse_mV": sg_rmse, "sigma_r2": sg_r2,
        "vmin_rmse_mV": r(err),
        "vmin_abs_err_p50_mV": float(np.percentile(np.abs(err), 50)) if len(err) else float("nan"),
        "vmin_abs_err_p90_mV": float(np.percentile(np.abs(err), 90)) if len(err) else float("nan"),
        "vmin_abs_err_max_mV": float(np.abs(err).max()) if len(err) else float("nan"),
        "vmin_rmse_mV_band_0p7": r(vm.loc[band, "err_mV"].to_numpy()),
        "vmin_conditions_scored": int(scored.sum()), "vmin_conditions_censored": int(vm["censored"].sum()),
        "vmin_conditions_fail": int(vm["vmin_true"].isna().sum()),
        "vmin_conditions_band_0p7": int(band.sum()),
        "vmin_rmse_mV_wl1": r(vm.loc[one, "err_mV"].to_numpy()), "n_wl1": int(one.sum()),
        "vmin_rmse_mV_wl_assist": r(vm.loc[assist, "err_mV"].to_numpy()), "n_wl_assist": int(assist.sum()),
        "vmin_rmse_mV_cpl": r(vm.loc[cpl_on, "err_mV"].to_numpy()), "n_cpl": int(cpl_on.sum()),
        "vmin_rmse_mV_mu_error_only": r(e_mu), "vmin_rmse_mV_sigma_error_only": r(e_sg),
        "vmin_conditions_pred_fail": int(pred_fail.sum()),
        "sigma_col": sc, "by_vop": by_vop,
        "predict_seconds": round(time.time() - t0, 1),
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    (out_dir / "eval.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    ho.to_csv(out_dir / "holdout_predictions.csv", index=False)
    vm.to_csv(out_dir / "holdout_vmin.csv", index=False)
    plot(ho, vm, scored, res, out_dir / "parity.png")
    write_report(res, meta, out_dir / "eval.md", vm)
    print(f"[{name}] mu {mu_rmse:.3f} mV (R² {mu_r2:.4f}) | sigma {sg_rmse:.3f} mV (R² {sg_r2:.4f}) | "
          f"Vmin RMSE {res['vmin_rmse_mV']:.2f} mV ({res['vmin_conditions_scored']}조건) → {out_dir}/eval.md")


def plot(ho, vm, scored, res, path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(1, 4, figsize=(17, 4))
    for a_, t, p, lab in ((ax[0], ho["mu_mV"], ho["mu_pred_mV"], "mu (mV)"),
                          (ax[1], ho["sigma_true_mV"], ho["sigma_pred_mV"], "sigma (mV)")):
        a_.scatter(t, p, s=5, alpha=0.5)
        lo, hi = float(min(t.min(), p.min())), float(max(t.max(), p.max()))
        a_.plot([lo, hi], [lo, hi], "k--", lw=0.8)
        a_.set_xlabel(f"simulated {lab}"); a_.set_ylabel(f"predicted {lab}")
    ax[0].set_title(f"mu RMSE {res['mu_rmse_mV']:.2f} mV")
    ax[1].set_title(f"sigma RMSE {res['sigma_rmse_mV']:.3f} mV")
    s = vm[scored]
    sc = ax[2].scatter(s["vmin_true"], s["vmin_pred"], s=8, c=s["wl_ratio"], cmap="viridis")
    if len(s):
        lo, hi = float(min(s["vmin_true"].min(), s["vmin_pred"].min())), \
            float(max(s["vmin_true"].max(), s["vmin_pred"].max()))
        ax[2].plot([lo, hi], [lo, hi], "k--", lw=0.8)
    fig.colorbar(sc, ax=ax[2], label="wl_ratio")
    ax[2].set_xlabel("Vmin from simulation (V)"); ax[2].set_ylabel("Vmin predicted (V)")
    ax[2].set_title(f"Vmin RMSE {res['vmin_rmse_mV']:.2f} mV (n={len(s)})")
    ax[3].scatter(s["wl_ratio"], s["err_mV"], s=8)
    ax[3].axhline(0, color="k", lw=0.8)
    ax[3].set_xlabel("wl_ratio"); ax[3].set_ylabel("Vmin error (mV)")
    ax[3].set_title("Vmin error vs wl_ratio")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def write_report(res: Dict[str, Any], meta: Dict[str, Any], path: Path, vm=None) -> None:
    f = lambda v, d=2: "-" if v != v else f"{v:.{d}f}"  # noqa: E731  (NaN → -)
    lines = [
        f"# 03_evaluate · {res['node']} · {res['mode']}{'_' + res['tag'] if res['tag'] else ''} ({res['metric']})",
        "",
        f"- 모델: `{res['model']}` (학습 {meta['created']}, train {meta['n_train']}행)",
        f"- hold-out: {res['n_holdout_rows']}행, {res['n_holdout_conditions']}조건, 목표 z {res['z_target']:.4f}",
        "",
        "| 지표 | 값 |",
        "| --- | --- |",
        f"| mu RMSE | {f(res['mu_rmse_mV'], 3)} mV (R² {f(res['mu_r2'], 4)}) |",
        f"| sigma RMSE | {f(res['sigma_rmse_mV'], 3)} mV (R² {f(res['sigma_r2'], 4)}) |",
        f"| Vmin RMSE | {f(res['vmin_rmse_mV'])} mV ({res['vmin_conditions_scored']}조건) |",
        f"| Vmin 오차 P50 / P90 / 최대 | {f(res['vmin_abs_err_p50_mV'])} / {f(res['vmin_abs_err_p90_mV'])} / "
        f"{f(res['vmin_abs_err_max_mV'])} mV |",
        f"| Vmin RMSE, Vmin ≤ 0.7 V | {f(res['vmin_rmse_mV_band_0p7'])} mV ({res['vmin_conditions_band_0p7']}조건) |",
        f"| Vmin RMSE, wl_ratio = 1 | {f(res['vmin_rmse_mV_wl1'])} mV ({res['n_wl1']}조건) |",
        f"| Vmin RMSE, wl_ratio < 1 | {f(res['vmin_rmse_mV_wl_assist'])} mV ({res['n_wl_assist']}조건) |",
        f"| Vmin RMSE, CPL > 0 | {f(res['vmin_rmse_mV_cpl'])} mV ({res['n_cpl']}조건) |",
        "",
        f"점수에서 뺀 조건: censored {res['vmin_conditions_censored']}개 (가장 낮은 Vop 에서 이미 목표 z 초과), "
        f"fail {res['vmin_conditions_fail']}개 (가장 높은 Vop 에서도 미달).",
        "",
        "참고: 논문 모델의 hold-out Vmin RMSE 는 read 4.04 mV, write 7.21 mV 였다 (9D, 다른 노드).",
        "",
        "## Vmin 오차가 어디서 오는가",
        "",
        "한쪽만 예측값으로 바꾸고 나머지는 시뮬레이션 값을 넣어 Vmin 을 다시 구한 것:",
        "",
        f"- mu 만 예측값: Vmin RMSE {f(res['vmin_rmse_mV_mu_error_only'])} mV",
        f"- sigma 만 예측값: Vmin RMSE {f(res['vmin_rmse_mV_sigma_error_only'])} mV",
        f"- 시뮬레이션으로는 Vmin 이 있는데 예측은 범위 안에서 목표 z 에 못 미친 조건: "
        f"{res['vmin_conditions_pred_fail']}개 (점수에서 빠짐)",
        f"- sigma 값: `{res['sigma_col']}`",
        "",
        "| Vop (V) | 행 | mu RMSE (mV) | sigma 평균 (mV) | sigma RMSE (mV) | sigma 상대오차 P50 / P90 |",
        "| --- | --- | --- | --- | --- | --- |",
    ] + [f"| {b['vop']:g} | {b['n']} | {b['mu_rmse_mV']:.2f} | {b['sigma_true_mean']:.2f} | "
         f"{b['sigma_rmse_mV']:.3f} | {b['sigma_rel_p50']:.1%} / {b['sigma_rel_p90']:.1%} |"
         for b in res["by_vop"]] + [
        "",
    ]
    if vm is not None and vm["err_mV"].notna().any():
        w = vm[vm["err_mV"].notna()].reindex(vm["err_mV"].abs().sort_values(ascending=False).index)
        w = w[w["err_mV"].notna()].head(10)
        lines += ["### Vmin 오차가 가장 큰 조건 10개 (값은 Vop 낮은 것부터)", "",
                  "| cond | 오차 (mV) | sigma 시뮬 | sigma 예측 | mu 시뮬 | mu 예측 |",
                  "| --- | --- | --- | --- | --- | --- |"]
        lines += [f"| {int(r_['cond_id'])} | {r_['err_mV']:.1f} | {r_['sigma_true_by_vop']} | "
                  f"{r_['sigma_pred_by_vop']} | {r_['mu_true_by_vop']} | {r_['mu_pred_by_vop']} |"
                  for _, r_ in w.iterrows()]
        lines += ["", "sigma 시뮬 값이 Vop 에 따라 들쭉날쭉하면 데이터 문제(튀는 MC 표본 등)이고, "
                  "매끈한데 예측이 어긋나면 모델 문제다.", ""]
    lines += [
        "그림 `parity.png`, 조건별 결과 `holdout_vmin.csv`, 행별 예측 `holdout_predictions.csv`.",
        "",
        "## 다음 단계",
        "",
        "정확도가 괜찮으면 전체 데이터로 다시 학습해서 (`02_train.py --holdout 0 --tag all`)",
        "그 모델을 04_studio(GUI)에서 쓴다. 오차가 큰 조건은 `holdout_vmin.csv` 에서 찾아 01_extract QC 와 대조한다.",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="3단계: 모델 hold-out 평가")
    ap.add_argument("--config", required=True)
    ap.add_argument("--mode", default="all")
    ap.add_argument("--tag", default="")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--threads", default="4", help="CPU 스레드 수 (기본 4)")
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.config)
    except ConfigError as e:
        raise SystemExit(f"설정 오류: {e}")
    names = list(cfg["modes"]) if a.mode == "all" else [a.mode]
    for n in names:
        evaluate_mode(cfg, n, a)
    print("\n완료. eval.md 를 확인하세요.")


if __name__ == "__main__":
    main()
