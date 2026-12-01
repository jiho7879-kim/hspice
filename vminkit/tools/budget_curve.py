"""Vop 당 덱 수를 줄여도 되는지: 이미 돌린 덱으로 학습 조건 수를 줄여 가며 정확도를 잰다.

    python vminkit/tools/budget_curve.py --config vminkit/configs/my_node.json --mode read
    python vminkit/tools/budget_curve.py --config ... --mode write --sizes 250,500,1000,2000

방법
  - hold-out 은 02_train 과 같다 (조건 단위 15 %, seed 42). 모든 크기에서 같은 hold-out 으로 평가한다.
  - 덱 수 N 은 "00_gen_decks --limit N" 으로 만들었을 덱, 즉 deck_no 가 앞쪽 N 개인 조건이다
    (conditions_<mode>.csv 로 덱 번호를 찾음. 없으면 조건을 무작위로 N 개 고름).
    그중 hold-out 조건을 뺀 나머지로 학습한다 (train 조건 ≈ 0.85 N).
  - 크기마다 02_train 과 같은 GP 를 학습하고 mu / sigma / Vmin 오차를 잰다.

출력 (work_dir/02b_budget/<mode>/): budget.csv, budget.png, budget.md
권장 N: Vmin |오차| P90 이 전체 덱을 쓴 경우보다 max(10 %, 0.5 mV) 이상 나빠지지 않는 가장 작은 N.
(RMSE 는 조건 한두 개의 큰 오차에 크게 흔들려서 판단 기준으로 쓰지 않는다. 표에는 함께 남긴다.)
"""
from __future__ import annotations

import os
import sys

# numpy 를 불러오기 전에 BLAS 스레드 수를 정한다 (02_train 과 같음)
_THREADS = "4"
for _i, _a in enumerate(sys.argv):
    if _a == "--threads" and _i + 1 < len(sys.argv):
        _THREADS = sys.argv[_i + 1]
for _k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[_k] = _THREADS

import argparse  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any, Dict, List, Optional  # noqa: E402

import numpy as np  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.axes import MODEL_AXES  # noqa: E402
from core.conditions import load_conditions  # noqa: E402
from core.config import ConfigError, load_config  # noqa: E402
from core.gp import Surrogate, grouped_split  # noqa: E402
from core.vmin import vmin_from_z  # noqa: E402


def _train_module():
    spec = importlib.util.spec_from_file_location("train02", ROOT / "02_train.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def vmin_errors(ho, mu_p, sg_p, sig_col: str, zt: float, box=None) -> np.ndarray:
    """hold-out 조건별 Vmin 오차 (mV), censored·fail 제외. box = (cn_lo, cn_hi, pu_lo, pu_hi) 면 그 안만."""
    ho = ho.assign(_mp=mu_p, _sp=sg_p)
    if box is not None:
        ho = ho[(ho["cn"] >= box[0]) & (ho["cn"] <= box[1]) & (ho["pu"] >= box[2]) & (ho["pu"] <= box[3])]
    err = []
    for _, g in ho.groupby("cond_id"):
        g = g.sort_values("vop")
        if len(g) < 2:
            continue
        v = g["vop"].to_numpy()
        a, ca = vmin_from_z((g["mu_mV"] / g[sig_col]).to_numpy()[None], zt, v)
        b, _ = vmin_from_z((g["_mp"] / g["_sp"]).to_numpy()[None], zt, v)
        if not ca[0] and np.isfinite(a[0]) and np.isfinite(b[0]):
            err.append((b[0] - a[0]) * 1e3)
    return np.array(err)


def run(cfg: Dict[str, Any], mode: str, a) -> None:
    import pandas as pd

    out_dir = Path(cfg["work_dir"]) / "02b_budget" / mode
    out_dir.mkdir(parents=True, exist_ok=True)
    tr_mod = _train_module()
    df, n_raw, notes, _, _ = tr_mod.load_dataset(cfg, mode, a.exclude)
    sig_col = "sigma_mV"
    if a.sigma_qc == "drop":
        from core.sigma_qc import flag_sigma
        bad, _ = flag_sigma(df, col=sig_col, rel=a.sigma_tol)
        df = df[~bad].copy()
        notes.append(f"sigma 추세 이탈 {int(bad.sum())}행 제외 (02_train 과 같은 규칙)")

    # 조건 → 덱 번호 (00_gen_decks --limit N 이 만드는 덱과 같은 순서)
    c, files = load_conditions(cfg, mode)
    cond_no = None
    if c is not None and "deck_no" in c.columns:
        no = df["deck"].map(c["deck_no"])
        if no.notna().all():
            cond_no = no.groupby(df["cond_id"]).min()
    if cond_no is None:
        rng = np.random.default_rng(a.seed)
        u = np.unique(df["cond_id"])
        cond_no = pd.Series(rng.permutation(len(u)), index=u)
        notes.append("conditions 표에서 덱 번호를 못 찾아 조건을 무작위 순서로 줄임")
    else:
        notes.append(f"덱 번호 순서로 줄임 (`00_gen_decks --limit N` 과 같은 덱): {', '.join(map(str, files))}")
    rank = cond_no.rank(method="first").astype(int)          # 1 = 가장 앞 덱 번호
    n_all = len(rank)

    groups = df["cond_id"].to_numpy()
    test = grouped_split(groups, a.holdout, a.seed)
    ho = df[test].copy()
    cols = MODEL_AXES + ["vop"]
    Xh = ho[cols].to_numpy(float)
    zt = cfg["z_target"]
    box = None
    cj = Path(cfg["work_dir"]) / "00c_corners" / mode / "corners.json"
    if cj.exists():
        cc = json.loads(cj.read_text(encoding="utf-8"))["corners"].values()
        box = (min(v["cn"] for v in cc), max(v["cn"] for v in cc),
               min(v["pu"] for v in cc), max(v["pu"] for v in cc))
        notes.append(f"corner box (cn {box[0]:+.0f}~{box[1]:+.0f}, pu {box[2]:+.0f}~{box[3]:+.0f} mV, "
                     f"`{cj}`) 안의 hold-out 조건만 따로 P90 을 잰다")
    sizes = sorted({min(int(s), n_all) for s in a.sizes.split(",")} | {n_all})
    print(f"[{mode}] 조건 {n_all}개, hold-out {len(np.unique(groups[test]))}조건 고정, 크기 {sizes}")

    rows: List[Dict[str, Any]] = []
    for n in sizes:
        keep = df["cond_id"].map(rank).to_numpy() <= n
        tr = keep & ~test
        X = df.loc[tr, cols].to_numpy(float)
        y = df.loc[tr, ["mu_mV", sig_col]].to_numpy(float) * 1e-3
        n_mc = np.clip(df.loc[tr, "n_mc"].to_numpy(float), 2, None)
        yn = np.column_stack([np.maximum(y[:, 1] / np.sqrt(n_mc), 1e-9),
                              np.maximum(y[:, 1] / np.sqrt(2 * n_mc), 1e-9)])
        t0 = time.time()
        s = Surrogate()
        s.fit(X, y, yn, fit_rows=a.fit_rows, restarts=a.restarts, seed=a.seed, log=lambda m: None)
        mu, _, sg, _ = s.predict(Xh, with_std=False)
        dt = time.time() - t0
        e = vmin_errors(ho, mu * 1e3, sg * 1e3, sig_col, zt)
        r = {"decks_per_vop": n, "train_conditions": int(len(np.unique(groups[tr]))),
             "train_rows": int(tr.sum()),
             "mu_rmse_mV": float(np.sqrt(np.mean((mu * 1e3 - ho["mu_mV"]) ** 2))),
             "sigma_rmse_mV": float(np.sqrt(np.mean((sg * 1e3 - ho[sig_col]) ** 2))),
             "vmin_rmse_mV": float(np.sqrt(np.mean(e ** 2))) if len(e) else float("nan"),
             "vmin_p50_mV": float(np.percentile(np.abs(e), 50)) if len(e) else float("nan"),
             "vmin_p90_mV": float(np.percentile(np.abs(e), 90)) if len(e) else float("nan"),
             "vmin_max_mV": float(np.abs(e).max()) if len(e) else float("nan"),
             "vmin_scored": int(len(e)), "seconds": round(dt, 1)}
        if box is not None:
            eb = vmin_errors(ho, mu * 1e3, sg * 1e3, sig_col, zt, box)
            r["box_vmin_p90_mV"] = float(np.percentile(np.abs(eb), 90)) if len(eb) else float("nan")
            r["box_scored"] = int(len(eb))
        rows.append(r)
        print(f"  N={n:5d} (train {r['train_conditions']}조건): mu {r['mu_rmse_mV']:.3f} | sigma "
              f"{r['sigma_rmse_mV']:.3f} | Vmin RMSE {r['vmin_rmse_mV']:.2f} P90 {r['vmin_p90_mV']:.2f} mV "
              f"({dt:.0f}s)")
        pd.DataFrame(rows).to_csv(out_dir / "budget.csv", index=False)   # 중간에 멈춰도 남게

    res = pd.DataFrame(rows)
    best = res.iloc[-1]["vmin_p90_mV"]
    tol = max(0.10 * best, 0.5)
    ok = res[res["vmin_p90_mV"] <= best + tol]
    rec = int(ok["decks_per_vop"].min()) if len(ok) else n_all
    plot(res, mode, rec, out_dir / "budget.png")
    write_md(res, mode, rec, best, tol, notes, cfg, out_dir / "budget.md")
    print(f"[{mode}] 권장 Vop 당 덱 수: {rec} (Vmin |오차| P90 이 {n_all}개일 때 {best:.2f} mV 보다 "
          f"{tol:.2f} mV 이내) → {out_dir}/budget.md")


def plot(res, mode: str, rec: int, path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(1, 3, figsize=(14, 3.8))
    for a_, k, t in ((ax[0], "mu_rmse_mV", "mu RMSE (mV)"), (ax[1], "sigma_rmse_mV", "sigma RMSE (mV)"),
                     (ax[2], "vmin_rmse_mV", "Vmin RMSE (mV)")):
        a_.plot(res["decks_per_vop"], res[k], "o-")
        a_.axvline(rec, color="gray", ls="--", lw=0.8)
        a_.set_xlabel("decks per Vop"); a_.set_title(t)
    ax[2].plot(res["decks_per_vop"], res["vmin_p90_mV"], "s--", label="|err| P90")
    ax[2].legend()
    fig.suptitle(f"{mode}: accuracy vs decks per Vop (same hold-out)")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def write_md(res, mode, rec, best, tol, notes, cfg, path: Path) -> None:
    n_vop = len(cfg["doe"]["vops"]) if "doe" in cfg and "vops" in cfg["doe"] else 5
    lines = [f"# 02b_budget · {cfg['node']} · {mode}", ""] + [f"- {n}" for n in notes] + [
        "", "| Vop 당 덱 | train 조건 | mu RMSE | sigma RMSE | Vmin RMSE | Vmin |오차| P50 / P90 / 최대 | 학습 시간 |",
        "| --- | --- | --- | --- | --- | --- | --- |"]
    lines += [f"| {int(r.decks_per_vop)} | {int(r.train_conditions)} | {r.mu_rmse_mV:.3f} | "
              f"{r.sigma_rmse_mV:.3f} | {r.vmin_rmse_mV:.2f} | {r.vmin_p50_mV:.2f} / {r.vmin_p90_mV:.2f} / {r.vmin_max_mV:.1f} | "
              f"{r.seconds:.0f} s |" for r in res.itertuples()]
    if "box_vmin_p90_mV" in res.columns:
        lines += ["", "corner box 안의 hold-out 조건만 본 Vmin |오차| P90 (mV): " + ", ".join(
            f"{int(r.decks_per_vop)}개 {r.box_vmin_p90_mV:.2f} ({int(r.box_scored)}조건)" for r in res.itertuples())]
    lines += ["", f"**권장: Vop 당 {rec}개** (총 {rec * n_vop}개 시뮬레이션). 가장 많이 쓴 경우의 Vmin |오차| P90 "
              f"{best:.2f} mV 보다 {tol:.2f} mV (10 % 또는 0.5 mV 중 큰 값) 이상 나빠지지 않는 가장 작은 덱 수. 단위 mV. RMSE 는 오차가 큰 조건 몇 개에 크게 흔들리니 P90 을 기준으로 본다.",
              "", "다음 노드에서는 설정의 doe.n_cond 를 그대로 두고 `00_gen_decks.py --limit <권장 수>` 로 "
              "앞쪽 덱만 만들면 이 평가와 같은 조건이 된다. 그림 `budget.png`."]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="Vop 당 덱 수 대비 정확도")
    ap.add_argument("--config", required=True)
    ap.add_argument("--mode", default="all")
    ap.add_argument("--sizes", default="250,500,750,1000,1250,1500,2000",
                    help="Vop 당 덱 수 목록 (쉼표). 전체 조건 수는 항상 포함")
    ap.add_argument("--holdout", type=float, default=0.15)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--fit-rows", type=int, default=3000)
    ap.add_argument("--restarts", type=int, default=0, help="L-BFGS 재시작 (기본 0, 빠르게)")
    ap.add_argument("--exclude", default=None)
    ap.add_argument("--sigma-qc", default="drop", choices=["drop", "keep"])
    ap.add_argument("--sigma-tol", type=float, default=0.08)
    ap.add_argument("--threads", default="4")
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.config)
    except ConfigError as e:
        raise SystemExit(f"설정 오류: {e}")
    names = list(cfg["modes"]) if a.mode == "all" else [a.mode]
    for n in names:
        run(cfg, n, a)


if __name__ == "__main__":
    main()
