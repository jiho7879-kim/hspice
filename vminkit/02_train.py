"""2단계: 학습 데이터셋 → GP 모델 (논문 manuscript/code/v_b_forward.py 와 같은 방식).

    python vminkit/02_train.py --config vminkit/configs/my_node.json
    python vminkit/02_train.py --config ... --mode read --fit-rows 4000
    python vminkit/02_train.py --config ... --exclude my_excluded_decks.csv
    python vminkit/02_train.py --config ... --holdout 0 --tag all     # 평가 끝난 뒤 전체 데이터로

입력: work_dir/01_extract/dataset_<mode>.csv
모델: 입력 = 10축(cn, sk, pu, lpu, l_com, l_sk, mpu, m_com, m_sk, wl_ratio) + Vop
      출력 = mu, sigma (V). mu 는 GP, sigma 는 log sigma GP, 둘 다 Matern 5/2 + ARD (numpy + scipy, CPU).
      MC 잡음(sigma/√N, sigma/√(2N))을 고정 잡음으로 반영하고, 추가 잡음은 학습.
      하이퍼파라미터는 train 행 일부(--fit-rows, 기본 3000)로 L-BFGS 로 찾고, 최종 모델은 train 전체 exact GP.
분할: 조건 단위 hold-out 15 %, seed 42 (같은 조건의 Vop 들은 한쪽에만).

출력 (work_dir/02_train/<mode>[_<tag>]/):
  model.pkl       모델 bundle (03_evaluate, 04_studio 가 읽음)
  meta.json       축, 범위, 데이터 해시, 분할, 학습 설정, lengthscale
  split.csv       조건별 train / holdout
  train.md        사람이 보는 요약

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
    if "cpl" not in df.columns:  # CPL 이전에 뽑은 데이터셋
        df["cpl"] = 0.0
        notes.append("데이터셋에 cpl 열이 없어 0 으로 채움 (CPL 없음)")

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


def _mem_limit() -> str:
    try:
        import resource
        v = resource.getrlimit(resource.RLIMIT_AS)[0]
        return "없음 (ulimit -v unlimited)" if v == resource.RLIM_INFINITY else f"ulimit -v {v / 1e9:.1f} GB"
    except Exception:
        return "알 수 없음"


def train_mode(cfg: Dict[str, Any], mode: str, a) -> None:
    import pandas as pd
    from core.gp import MODEL_FILE, Surrogate, grouped_split

    out_dir = Path(cfg["work_dir"]) / STEP_DIR / (mode + (f"_{a.tag}" if a.tag else ""))
    if (out_dir / MODEL_FILE).exists() and not a.force:
        raise SystemExit(f"{out_dir}/{MODEL_FILE} 가 이미 있습니다. 덮어쓰려면 --force (또는 --tag 로 다른 이름)")
    out_dir.mkdir(parents=True, exist_ok=True)
    log_f = open(out_dir / "train_log.txt", "w", encoding="utf-8")

    def log(msg: str) -> None:
        print(msg)
        log_f.write(msg + "\n")
        log_f.flush()

    df, n_raw, notes, ds_path, digest = load_dataset(cfg, mode, a.exclude)
    m = cfg["modes"][mode]
    log(f"[{mode}] {m['metric']}  데이터 {len(df)}/{n_raw}행, 조건 {df['cond_id'].nunique()}개")
    log(f"  CPU 스레드 {os.environ.get('OMP_NUM_THREADS')}, 메모리 제한 {_mem_limit()}")
    sig_col = "sigma_robust_mV" if a.sigma == "robust" else "sigma_mV"
    if sig_col not in df.columns:
        raise SystemExit("데이터셋에 sigma_robust_mV 가 없습니다. 01_extract.py --force 로 다시 뽑으세요.")
    df = df[df[sig_col].notna() & (df[sig_col] > 0)].copy()
    notes.append(f"sigma 값: {sig_col}" + (" (분위수 sigma, 꼬리에 튀는 표본 영향 없음)"
                                           if a.sigma == "robust" else " (표준편차, 논문과 같음)"))
    if a.sigma_qc == "drop":
        from core.sigma_qc import flag_sigma
        bad, pred = flag_sigma(df, col=sig_col, rel=a.sigma_tol)
        if bad.any():
            dropped = df[bad].assign(sigma_trend_mV=pred[bad])
            dropped[["cond_id", "deck", "vop", "mu_mV", sig_col, "sigma_trend_mV"]].to_csv(
                out_dir / "sigma_dropped.csv", index=False)
            notes.append(f"sigma 가 Vop 추세에서 {a.sigma_tol:.0%} 넘게 벗어난 {int(bad.sum())}행 제외 "
                         f"(`sigma_dropped.csv`, 끄려면 --sigma-qc keep)")
            df = df[~bad].copy()
        else:
            notes.append("sigma Vop 추세 검사: 벗어난 행 없음")
    for n in notes:
        log(f"  - {n}")

    cols = MODEL_AXES + ["vop"]
    X = df[cols].to_numpy(float)
    y = df[["mu_mV", sig_col]].to_numpy(float) * 1e-3              # mV → V
    n_mc = np.clip(df["n_mc"].to_numpy(float), 2, None)
    y_noise = np.column_stack([np.maximum(y[:, 1] / np.sqrt(n_mc), 1e-9),
                               np.maximum(y[:, 1] / np.sqrt(2 * n_mc), 1e-9)])
    groups = df["cond_id"].to_numpy()
    test = grouped_split(groups, a.holdout, a.seed) if a.holdout > 0 else np.zeros(len(df), bool)
    tr = ~test
    log(f"  분할: train {tr.sum()}행 ({len(np.unique(groups[tr]))}조건) / "
        f"hold-out {test.sum()}행 ({len(np.unique(groups[test]))}조건), seed {a.seed}")
    if tr.sum() > 15000:
        log(f"  [주의] exact GP 학습 행이 {tr.sum()}개라 메모리가 많이 듭니다 (행렬 하나 {tr.sum() ** 2 * 8 / 1e9:.1f} GB)")

    const = [c for c, s in zip(cols, X[tr].std(axis=0)) if s == 0]
    if const:
        log(f"  상수 축 (학습 데이터에서 값이 하나뿐 → 이 모델은 그 축의 영향을 모름): {const}")
        if "cpl" in const:
            from core.doe import cpl_enabled
            if cpl_enabled(cfg["doe"], mode):
                log(f"  [주의] {mode} 는 doe.cpl.modes 에 있는데 데이터셋의 cpl 이 모두 {X[tr, cols.index('cpl')][0]:g} 입니다."
                    f" CPL 덱이 아니거나 (CPL 추가 전에 만든 덱 / conditions_{mode}.csv 에 cpl 열 없음) 추출이 잘못됐을 수"
                    f" 있습니다 → 01_extract/dataset_{mode}.csv 의 cpl 열을 확인하세요")
            else:
                log(f"  (cpl: 정상. CPL 은 doe.cpl.modes {(cfg['doe'].get('cpl') or {}).get('modes')} 덱에만 있고"
                    f" {mode} 덱은 0 → Studio 에서 {mode} Vmin 에는 CPL 미반영)")

    surr = Surrogate()
    t0 = time.time()
    hist = surr.fit(X[tr], y[tr], y_noise[tr], fit_rows=a.fit_rows, restarts=a.restarts,
                    seed=a.seed, log=log)
    dt = time.time() - t0
    log(f"  학습 완료 {dt:.0f}s")
    noise_mu = surr.noise_sd_physical() * 1e3
    extra_mu, extra_sg = surr.extra_noise_sd()
    extra_mu *= 1e3

    ls_mu, ls_sg = surr.lengthscales("mu"), surr.lengthscales("sigma")
    meta = {
        "node": cfg["node"], "target": cfg.get("target"), "mode": mode, "metric": m["metric"],
        "temperature_C": m.get("temperature_C"),
        "axes": cols, "vop_col": len(cols) - 1, "constant_axes": const,
        "units": {"x": "cn/sk/pu mV, 나머지 배율, wl_ratio = VWL/Vop, cpl % (VDDA = Vop x (1 - cpl/100)), vop V", "y": "V"},
        "ranges": {c: [float(X[tr, j].min()), float(X[tr, j].max())] for j, c in enumerate(cols)},
        "vops": sorted(float(v) for v in np.unique(X[:, -1])),
        "z_target": cfg["z_target"], "yield_target": cfg["yield_target"],
        "dataset": str(ds_path.resolve()), "dataset_sha256_16": digest,
        "n_rows": int(len(df)), "n_train": int(tr.sum()), "n_holdout": int(test.sum()),
        "holdout": a.holdout, "seed": a.seed, "fit_rows": a.fit_rows, "restarts": a.restarts,
        "exclude": a.exclude, "sigma_col": sig_col, "sigma_qc": a.sigma_qc,
        "sigma_tol": a.sigma_tol, "notes": notes, "backend": "numpy", "train_seconds": round(dt, 1),
        "log_marginal_likelihood": {k: v[-1] for k, v in hist.items()},
        "noise": {"mu_mc_sd_mV_median": float(np.median(noise_mu)),
                  "mu_extra_noise_sd_mV": extra_mu,
                  "sigma_extra_noise_sd_log": extra_sg,
                  "dtype": "float64", "targets": "standardized"},
        "lengthscale_mu": dict(zip(cols, map(float, ls_mu))),
        "lengthscale_sigma": dict(zip(cols, map(float, ls_sg))),
        "versions": {"python": platform.python_version(), "scipy": __import__("scipy").__version__,
                     "numpy": np.__version__},
        "created": time.strftime("%Y-%m-%d %H:%M:%S"), "config": cfg["_path"],
    }
    surr.save(out_dir / MODEL_FILE, meta)
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    pd.DataFrame({"cond_id": groups, "deck": df["deck"].to_numpy(),
                  "split": np.where(test, "holdout", "train")}).to_csv(out_dir / "split.csv", index=False)
    write_report(meta, cols, out_dir)
    log(f"[{mode}] → {out_dir}/{MODEL_FILE}")
    log_f.close()


def write_report(meta: Dict[str, Any], cols: List[str], out_dir: Path) -> None:
    lines = [
        f"# 02_train · {meta['node']} · {meta['mode']} ({meta['metric']})",
        "",
        f"- 생성: {meta['created']}, numpy/scipy GP (CPU), 학습 {meta['train_seconds']} s",
        f"- 데이터: `{meta['dataset']}` (sha256 {meta['dataset_sha256_16']})",
        f"- 행: 전체 {meta['n_rows']}, train {meta['n_train']}, hold-out {meta['n_holdout']} "
        f"(조건 단위 {meta['holdout']:.0%}, seed {meta['seed']})",
        f"- 학습: 하이퍼파라미터 L-BFGS (train 중 {meta['fit_rows']}행, 재시작 {meta['restarts']}회), "
        f"최종 모델 train 전체 exact GP. log marginal likelihood mu "
        f"{meta['log_marginal_likelihood']['mu']:.1f} / sigma {meta['log_marginal_likelihood']['sigma']:.1f}",
        f"- MC 잡음 (mu): 고정 {meta['noise']['mu_mc_sd_mV_median']:.3f} mV (중앙값) + 학습된 추가 잡음 "
        f"{meta['noise']['mu_extra_noise_sd_mV']:.3f} mV",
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
        f"`python vminkit/03_evaluate.py --config <설정> --mode {meta['mode']}` 로 hold-out 정확도를 확인한다.",
    ]
    if meta["constant_axes"]:
        lines.insert(7, f"- 상수 축: {meta['constant_axes']} (이 데이터로는 그 축의 영향을 알 수 없음)")
    (out_dir / "train.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="2단계: 데이터셋 → GP 모델")
    ap.add_argument("--config", required=True)
    ap.add_argument("--mode", default="all", help="read / write / all")
    ap.add_argument("--fit-rows", type=int, default=3000,
                    help="하이퍼파라미터 학습에 쓸 train 행 수 (메모리 ≈ 행² x 7 x 8 byte; 3000 이면 약 0.5 GB)")
    ap.add_argument("--restarts", type=int, default=1, help="L-BFGS 재시작 횟수 (0 = 한 번만)")
    ap.add_argument("--holdout", type=float, default=0.15, help="조건 단위 hold-out 비율 (0 = 전체 학습)")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--exclude", default=None,
                    help="학습에서 뺄 덱 목록 (deck 열이 있는 csv, 또는 한 줄에 덱 하나인 txt)")
    ap.add_argument("--sigma", default="std", choices=["std", "robust"],
                    help="학습할 sigma: std = 표준편차 (논문), robust = 분위수 sigma (튀는 표본에 강함)")
    ap.add_argument("--sigma-qc", default="drop", choices=["drop", "keep"],
                    help="sigma 가 Vop 추세에서 벗어난 행을 뺄지 (기본 drop, 논문 audit 규칙)")
    ap.add_argument("--sigma-tol", type=float, default=0.08,
                    help="추세 이탈 기준 (상대값, 기본 0.08 = 8%%)")
    ap.add_argument("--tag", default="", help="결과 폴더 이름 뒤에 붙일 이름 (예: all)")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--threads", default="4", help="CPU 스레드 수 (기본 4)")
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
