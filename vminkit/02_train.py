"""2단계: 학습 데이터셋 → GP 모델 (논문 manuscript/code/v_b_forward.py 와 같은 방식).

    python vminkit/02_train.py --config vminkit/configs/my_node.json
    python vminkit/02_train.py --config ... --mode read --device cuda
    python vminkit/02_train.py --config ... --exclude my_excluded_decks.csv
    python vminkit/02_train.py --config ... --holdout 0 --tag all     # 평가 끝난 뒤 전체 데이터로

입력: work_dir/01_extract/dataset_<mode>.csv
모델: 입력 = 10축(cn, sk, pu, lpu, l_com, l_sk, mpu, m_com, m_sk, wl_ratio) + Vop
      출력 = mu, sigma (V). mu 는 ExactGP, sigma 는 log sigma ExactGP, 둘 다 Matern 5/2 + ARD.
      MC 잡음(sigma/√N, sigma/√(2N))을 고정 잡음으로 반영. Adam lr 0.1, 150 iter.
      (논문과 다른 점: float64 + 출력 표준화라 MC 잡음이 gpytorch 하한(10 mV)으로 올려지지 않음)
분할: 조건 단위 hold-out 15 %, seed 42 (같은 조건의 Vop 들은 한쪽에만).

출력 (work_dir/02_train/<mode>[_<tag>]/):
  model.pt        모델 bundle (03_evaluate, 04_studio 가 읽음)
  meta.json       축, 범위, 데이터 해시, 분할, 학습 설정, lengthscale
  split.csv       조건별 train / holdout
  train.md        사람이 보는 요약 (loss 곡선 그림 train_loss.png)

다음 단계는 자동으로 실행하지 않는다. 03_evaluate.py 로 hold-out 정확도를 확인한다.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.axes import MODEL_AXES  # noqa: E402
from core.config import ConfigError, load_config  # noqa: E402

STEP_DIR = "02_train"


def load_dataset(cfg: Dict[str, Any], mode: str, exclude: Optional[str]):
    import pandas as pd

    path = Path(cfg["work_dir"]) / "01_extract" / f"dataset_{mode}.csv"
    if not path.exists():
        raise SystemExit(f"{path} 가 없습니다. 01_extract.py 를 먼저 실행하세요.")
    df = pd.read_csv(path)
    n_raw = len(df)
    notes: List[str] = []

    if "wl_ratio" not in df.columns:  # wl_ratio 이전에 뽑은 데이터셋
        df["wl_ratio"] = 1.0
        notes.append("데이터셋에 wl_ratio 열이 없어 1.0 으로 채움")

    if exclude:
        ex = pd.read_csv(exclude) if exclude.endswith(".csv") else \
            pd.DataFrame({"deck": [l.strip() for l in open(exclude, encoding="utf-8") if l.strip()]})
        if "deck" not in ex.columns:
            raise SystemExit(f"{exclude} 에 'deck' 열이 없습니다 (qc_issues_*.csv 형식 그대로 써도 됨)")
        bad = set(ex["deck"].astype(str))
        before = len(df)
        df = df[~df["deck"].astype(str).isin(bad)]
        notes.append(f"제외 목록 {exclude}: {before - len(df)}행 제외")

    ok = df["mu_mV"].notna() & df["sigma_mV"].notna() & df["n_mc"].notna() & (df["sigma_mV"] > 0)
    for c in MODEL_AXES + ["vop"]:
        ok &= df[c].notna()
    if (~ok).sum():
        notes.append(f"값이 없거나 sigma<=0 인 {int((~ok).sum())}행 제외")
    df = df[ok].copy()
    if len(df) < 10:
        raise SystemExit(f"학습에 쓸 행이 {len(df)}개뿐입니다")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    return df, n_raw, notes, path, digest


def train_mode(cfg: Dict[str, Any], mode: str, a) -> None:
    import pandas as pd
    import torch
    from core.gp import Surrogate, grouped_split, pick_device

    out_dir = Path(cfg["work_dir"]) / STEP_DIR / (mode + (f"_{a.tag}" if a.tag else ""))
    if (out_dir / "model.pt").exists() and not a.force:
        raise SystemExit(f"{out_dir}/model.pt 가 이미 있습니다. 덮어쓰려면 --force (또는 --tag 로 다른 이름)")
    out_dir.mkdir(parents=True, exist_ok=True)
    log_f = open(out_dir / "train_log.txt", "w", encoding="utf-8")

    def log(msg: str) -> None:
        print(msg)
        log_f.write(msg + "\n")
        log_f.flush()

    device = pick_device(a.device)
    torch.manual_seed(a.seed)
    df, n_raw, notes, ds_path, digest = load_dataset(cfg, mode, a.exclude)
    m = cfg["modes"][mode]
    log(f"[{mode}] {m['metric']}  데이터 {len(df)}/{n_raw}행, 조건 {df['cond_id'].nunique()}개, "
        f"device={device}" + (f" ({torch.cuda.get_device_name(0)})" if device.startswith("cuda") else ""))
    for n in notes:
        log(f"  - {n}")

    cols = MODEL_AXES + ["vop"]
    X = df[cols].to_numpy(float)
    y = df[["mu_mV", "sigma_mV"]].to_numpy(float) * 1e-3              # mV → V
    n_mc = np.clip(df["n_mc"].to_numpy(float), 2, None)
    y_noise = np.column_stack([np.maximum(y[:, 1] / np.sqrt(n_mc), 1e-9),
                               np.maximum(y[:, 1] / np.sqrt(2 * n_mc), 1e-9)])
    groups = df["cond_id"].to_numpy()
    test = grouped_split(groups, a.holdout, a.seed) if a.holdout > 0 else np.zeros(len(df), bool)
    tr = ~test
    log(f"  분할: train {tr.sum()}행 ({len(np.unique(groups[tr]))}조건) / "
        f"hold-out {test.sum()}행 ({len(np.unique(groups[test]))}조건), seed {a.seed}")
    if tr.sum() > 15000:
        log(f"  [주의] exact GP 학습 행이 {tr.sum()}개라 메모리·시간이 많이 듭니다 (GPU 권장)")

    const = [c for c, s in zip(cols, X[tr].std(axis=0)) if s == 0]
    if const:
        log(f"  상수 축 (모델에 영향 없음): {const}")

    surr = Surrogate(device)
    t0 = time.time()
    hist = surr.fit(X[tr], y[tr], y_noise[tr], n_iter=a.n_iter, lr=a.lr, log=log)
    dt = time.time() - t0
    log(f"  학습 완료 {dt:.0f}s")
    clamp = surr.clamped_fraction()
    if max(clamp.values()) > 0:
        notes.append(f"[주의] MC 잡음 일부가 gpytorch 하한에 걸림: mu {clamp['mu']:.1%}, "
                     f"sigma {clamp['sigma']:.1%}")
        log(f"  {notes[-1]}")
    else:
        log("  MC 잡음: 하한에 걸린 점 없음 (실제 잡음 그대로 학습)")
    noise_mu = surr.noise_sd_physical() * 1e3
    extra_mu = float(np.sqrt(surr.mu_gp.likelihood.second_noise.item()) * surr.t_std[0] * 1e3)

    ls_mu, ls_sg = surr.lengthscales("mu"), surr.lengthscales("sigma")
    meta = {
        "node": cfg["node"], "mode": mode, "metric": m["metric"],
        "temperature_C": m.get("temperature_C"),
        "axes": cols, "vop_col": len(cols) - 1, "constant_axes": const,
        "units": {"x": "cn/sk/pu mV, 나머지 배율, wl_ratio = VWL/VDDA, vop V", "y": "V"},
        "ranges": {c: [float(X[tr, j].min()), float(X[tr, j].max())] for j, c in enumerate(cols)},
        "vops": sorted(float(v) for v in np.unique(X[:, -1])),
        "z_target": cfg["z_target"], "yield_target": cfg["yield_target"],
        "dataset": str(ds_path.resolve()), "dataset_sha256_16": digest,
        "n_rows": int(len(df)), "n_train": int(tr.sum()), "n_holdout": int(test.sum()),
        "holdout": a.holdout, "seed": a.seed, "n_iter": a.n_iter, "lr": a.lr,
        "exclude": a.exclude, "notes": notes, "device": device, "train_seconds": round(dt, 1),
        "final_loss": {k: v[-1] for k, v in hist.items()},
        "noise": {"mu_mc_sd_mV_median": float(np.median(noise_mu)),
                  "mu_extra_noise_sd_mV": extra_mu,
                  "sigma_extra_noise_sd_log": float(np.sqrt(surr.sigma_gp.likelihood.second_noise.item())
                                                    * surr.t_std[1]),
                  "clamped_fraction": clamp, "dtype": "float64", "targets": "standardized"},
        "lengthscale_mu": dict(zip(cols, map(float, ls_mu))),
        "lengthscale_sigma": dict(zip(cols, map(float, ls_sg))),
        "versions": {"python": platform.python_version(), "torch": torch.__version__,
                     "gpytorch": __import__("gpytorch").__version__, "numpy": np.__version__},
        "created": time.strftime("%Y-%m-%d %H:%M:%S"), "config": cfg["_path"],
    }
    surr.save(out_dir / "model.pt", meta)
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    pd.DataFrame({"cond_id": groups, "deck": df["deck"].to_numpy(),
                  "split": np.where(test, "holdout", "train")}).to_csv(out_dir / "split.csv", index=False)
    plot_loss(hist, out_dir / "train_loss.png")
    write_report(meta, cols, out_dir)
    log(f"[{mode}] → {out_dir}/model.pt")
    log_f.close()


def plot_loss(hist, path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(1, 2, figsize=(9, 3.2))
    for a_, (k, v) in zip(ax, hist.items()):
        a_.plot(v)
        a_.set_title(f"{k} GP: -MLL")
        a_.set_xlabel("iter")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def write_report(meta: Dict[str, Any], cols: List[str], out_dir: Path) -> None:
    lines = [
        f"# 02_train · {meta['node']} · {meta['mode']} ({meta['metric']})",
        "",
        f"- 생성: {meta['created']}, device {meta['device']}, 학습 {meta['train_seconds']} s",
        f"- 데이터: `{meta['dataset']}` (sha256 {meta['dataset_sha256_16']})",
        f"- 행: 전체 {meta['n_rows']}, train {meta['n_train']}, hold-out {meta['n_holdout']} "
        f"(조건 단위 {meta['holdout']:.0%}, seed {meta['seed']})",
        f"- 학습: Adam lr {meta['lr']}, {meta['n_iter']} iter, 마지막 loss mu {meta['final_loss']['mu']:.4f} "
        f"/ sigma {meta['final_loss']['sigma']:.4f} (`train_loss.png`)",
        f"- MC 잡음 (mu): 고정 {meta['noise']['mu_mc_sd_mV_median']:.3f} mV (중앙값) + 학습된 추가 잡음 "
        f"{meta['noise']['mu_extra_noise_sd_mV']:.3f} mV, 하한에 걸린 비율 {meta['noise']['clamped_fraction']}",
    ] + [f"- {n}" for n in meta["notes"]] + [
        "",
        "## 축별 범위와 lengthscale (표준화된 축 기준, 작을수록 그 축에 민감)",
        "",
        "| 축 | 최소 | 최대 | mu | sigma |",
        "| --- | --- | --- | --- | --- |",
    ] + [f"| {c} | {meta['ranges'][c][0]:g} | {meta['ranges'][c][1]:g} | "
         f"{meta['lengthscale_mu'][c]:.3f} | {meta['lengthscale_sigma'][c]:.3f} |" for c in cols] + [
        "",
        "## 다음 단계",
        "",
        "loss 가 수렴했는지 (`train_loss.png` 끝부분이 평평한지) 보고,",
        f"`python vminkit/03_evaluate.py --config <설정> --mode {meta['mode']}` 로 hold-out 정확도를 확인한다.",
    ]
    if meta["constant_axes"]:
        lines.insert(7, f"- 상수 축: {meta['constant_axes']} (이 데이터로는 그 축의 영향을 알 수 없음)")
    (out_dir / "train.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="2단계: 데이터셋 → GP 모델")
    ap.add_argument("--config", required=True)
    ap.add_argument("--mode", default="all", help="read / write / all")
    ap.add_argument("--device", default="auto", help="auto / cpu / cuda / cuda:1 ...")
    ap.add_argument("--n-iter", type=int, default=150)
    ap.add_argument("--lr", type=float, default=0.1)
    ap.add_argument("--holdout", type=float, default=0.15, help="조건 단위 hold-out 비율 (0 = 전체 학습)")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--exclude", default=None,
                    help="학습에서 뺄 덱 목록 (deck 열이 있는 csv, 또는 한 줄에 덱 하나인 txt)")
    ap.add_argument("--tag", default="", help="결과 폴더 이름 뒤에 붙일 이름 (예: all)")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.config)
    except ConfigError as e:
        raise SystemExit(f"설정 오류: {e}")
    names = list(cfg["modes"]) if a.mode == "all" else [a.mode]
    for n in names:
        if n not in cfg["modes"]:
            raise SystemExit(f"설정에 mode '{n}' 이 없습니다")
    for n in names:
        train_mode(cfg, n, a)
    print("\n완료. train.md 를 확인한 뒤 03_evaluate.py 를 실행하세요.")


if __name__ == "__main__":
    main()
