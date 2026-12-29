"""Signoff corner(FSG / SFG) MC 덱 → 메인 모델 보정 (논문 per-corner residual correction).

    python vminkit/00d_corner_mc.py --config vminkit/configs/my_node.json gen            # 덱 만들기
    (덱을 PrimeSim 으로 시뮬레이션)
    python vminkit/00d_corner_mc.py --config ... extract                                 # mu / sigma 뽑기
    python vminkit/00d_corner_mc.py --config ... fit                                     # 보정 파일 correction.pkl (02_train 뒤, model.pkl 은 그대로)
    --mode read / write 로 한 mode 만. 기본은 설정의 모든 mode.

왜
  학습 덱은 TT 모델 + VTMSKEW(cn, pu) 로 global 을 흉내 낸다. 실제 corner 모델은 Vt 말고도 mobility,
  DIBL 등이 같이 변해서, corner 위치(cn, pu)에서의 예측이 실제 corner MC 와 어긋날 수 있다
  (논문: FSG Vmin +23 mV). signoff 는 FSG / SFG 로 하므로 그 두 corner 를 실제 모델로 MC 해서
  메인 GP 는 그대로 두고 corner 잔차만 더한다 (docs/decisions/corner_recalibration_20260709.md,
  50배 복제는 Contour 를 왜곡해서 버린 방식).

덱 (gen)
  - mode 의 include + template 그대로, #CORNER# 만 corner 모델 (corners.corner_values, 기본 소문자)
  - VTMSKEW = 0 (global 은 corner 모델이 맡음), local 은 학습 덱처럼 MC
  - local 조건 n_points 개 (기본 10): 1번 = nominal (local 1, skew 0, mobility 1, WLUD 1.0),
    나머지는 Sobol 로 lpu, l_com, l_sk, mpu, m_com, m_sk, wl_ratio (doe.ranges 안)
  - 같은 local 조건을 모든 corner·Vop 에 쓴다. corner 2 x Vop 5 x 10 = mode 당 100 덱 (fit 리포트의 "local 조건 수를 줄인다면" 표로 조정)
  - 이름: {metric}_{CORNER}-{번호}_{vop}V.in  (예: SNMR_FSG-7_0.6V.in)
  - 기본 폴더: work_dir/00d_corner_mc/<mode>/decks. 학습 덱 폴더(sim_dirs)와 섞지 말 것
    (섞으면 01_extract 가 학습 데이터로 읽는다).

보정 (fit) — 02_train 이 끝난 모델이 있어야 한다. 메인 모델(model.pkl)은 다시 학습하지도 덮어쓰지도 않는다.
  - 대상 모델: 02_train/<mode>_all/model.pkl (Studio 가 여는 모델), 없으면 02_train/<mode>/model.pkl (--model 로 지정 가능)
  - corner 위치(cn, sk, pu)는 00c_corners/corners.json (25 °C) 에서 읽는다. corners.per_temperature 가
    true 면 mode 온도의 파일(00c_corners/T125/corners.json 등)을 먼저 쓴다.
  - 잔차 = 실측 - 예측 (mu, log sigma), Vop 마다 평균 → "vop" 보정 (논문 방식)
  - local 축에 따라 잔차가 달라지면 작은 GP 를 더한다 ("gp"). 조건 단위 leave-one-out CV 에서
    vop 보다 10 % 이상 좋을 때만 쓴다. 사용자가 고를 것은 없다 (자동).
  - 출력: work_dir/00d_corner_mc/<mode>/correction.pkl (별도 파일. Studio 가 자동으로 읽고 보정 전/후 전환 가능),
          fit_<mode>.md (보정 전/후 corner Vmin 오차), residuals_<mode>.csv

설정 (선택, 없으면 기본값):
  "corner_mc": {
    "corners": ["FSG", "SFG"],               또는 {"read": [...], "write": [...]}
    "n_points": 10,
    "seed": 2031,
    "deck_out_dir": {"read": "/path/a", "write": "/path/b"},   (기본 work_dir/00d_corner_mc/<mode>/decks)
    "sim_dirs": {"read": ["/path/a"], "write": ["/path/b"]},   (기본 deck_out_dir)
    "width": 0.5                             (cn, pu) 평면에서 보정이 옆으로 퍼지는 폭 (corner 거리 대비)
  }
"""
from __future__ import annotations

import argparse
import csv
import importlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# numpy 전에 BLAS 스레드 수 (02_train 과 같음, --threads N, 기본 4)
_THREADS = "4"
for _i, _a in enumerate(sys.argv):
    if _a == "--threads" and _i + 1 < len(sys.argv):
        _THREADS = sys.argv[_i + 1]
    elif _a.startswith("--threads="):
        _THREADS = _a.split("=", 1)[1]
for _k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_k, _THREADS)

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.axes import AXES, MODEL_AXES, WL_AXIS  # noqa: E402
from core.config import ConfigError, load_config  # noqa: E402
from core import corner_correction as cc  # noqa: E402

STEP_DIR = "00d_corner_mc"
LOCAL_AXES = ["lpu", "l_com", "l_sk", "mpu", "m_com", "m_sk", WL_AXIS]
NOMINAL_LOCAL = {"lpu": 1.0, "l_com": 1.0, "l_sk": 0.0, "mpu": 1.0, "m_com": 1.0, "m_sk": 0.0, WL_AXIS: 1.0}
CV_GAIN = 0.10


def _gen_mod():
    return importlib.import_module("00_gen_decks")


def _mcfg(cfg: Dict[str, Any], mode: str) -> Dict[str, Any]:
    c = dict(cfg.get("corner_mc") or {})
    cs = c.get("corners", ["FSG", "SFG"])
    if isinstance(cs, dict):
        cs = cs.get(mode, ["FSG", "SFG"])
    base = Path(cfg["work_dir"]) / STEP_DIR / mode

    def per_mode(key, default):
        v = c.get(key)
        if isinstance(v, dict):
            v = v.get(mode)
        return v if v else default

    out_dir = Path(per_mode("deck_out_dir", str(base / "decks")))
    sims = per_mode("sim_dirs", [str(out_dir)])
    if isinstance(sims, str):
        sims = [sims]
    cvals = dict((cfg.get("corners") or {}).get("corner_values") or {})
    cvals.update(c.get("corner_values") or {})
    return {"corners": list(cs), "n_points": int(c.get("n_points", 10)), "seed": int(c.get("seed", 2031)),
            "deck_out_dir": out_dir, "sim_dirs": [Path(s) for s in sims], "base": base,
            "corner_values": cvals, "width": float(c.get("width", cc.DEFAULT_WIDTH))}


def default_model(cfg: Dict[str, Any], mode: str) -> Path:
    """보정할 메인 모델: Studio 가 여는 전체 데이터 모델(02_train/<mode>_all)이 있으면 그것, 없으면 02_train/<mode>.
    잔차는 '그 모델' 의 예측과의 차이라 Studio 에서 여는 모델과 같아야 한다."""
    root = Path(cfg["work_dir"]) / "02_train"
    for d in (f"{mode}_all", mode):
        if (root / d / "model.pkl").is_file():
            return root / d / "model.pkl"
    return root / mode / "model.pkl"


def local_points(cfg: Dict[str, Any], n: int, seed: int) -> List[Dict[str, float]]:
    """1번 nominal + Sobol (n-1)개. 반올림은 00_gen_decks 와 같다."""
    r = cfg["doe"]["ranges"]
    wl = (cfg["doe"].get("wl_ratio") or {})
    wl_rng = wl.get("range") or [1.0, 1.0]
    spans = {"lpu": r["loc"], "l_com": r["loc"], "l_sk": r["l_sk"], "mpu": r["mom"], "m_com": r["mom"],
             "m_sk": r["m_sk"], WL_AXIS: wl_rng}
    pts = [dict(NOMINAL_LOCAL)]
    if n > 1:
        from scipy.stats import qmc
        s = qmc.Sobol(d=len(LOCAL_AXES), scramble=True, seed=seed)
        u = s.random_base2(m=int(np.ceil(np.log2(n - 1))) if n > 2 else 1)[: n - 1]
        for row in u:
            p = {}
            for j, a in enumerate(LOCAL_AXES):
                lo, hi = spans[a]
                nd = int(wl.get("decimals", 3)) if a == WL_AXIS else 2
                p[a] = round(float(lo) + (float(hi) - float(lo)) * float(row[j]), nd) + 0.0
            pts.append(p)
    return pts


# ---------------------------------------------------------------------------
# gen
# ---------------------------------------------------------------------------
def gen(cfg: Dict[str, Any], mode: str, force: bool, preview: bool) -> None:
    g = _gen_mod()
    m = cfg["modes"][mode]
    if not m.get("template"):
        raise SystemExit(f"[{mode}] 자리표시자 template 방식(modes.{mode}.template)만 지원합니다")
    mc = _mcfg(cfg, mode)
    inc, tpl, values, inc_path, tpl_path = g._placeholder_setup(cfg, mode)
    if "CORNER" not in values:
        raise SystemExit("template 에 #CORNER# 자리표시자가 없습니다 (corner 모델을 바꿀 곳)")
    pts = local_points(cfg, mc["n_points"], mc["seed"])
    vth_unit = cfg["deck"]["vth_unit"]
    out = mc["deck_out_dir"]
    sims = [str(p.resolve()) for p in map(Path, cfg["modes"][mode].get("sim_dirs") or [])]
    if str(out.resolve()) in sims:
        raise SystemExit(f"[{mode}] corner 덱 폴더가 학습 sim_dirs 와 같습니다: {out}\n"
                         "  → 섞이면 01_extract 가 corner 덱을 학습 데이터로 읽습니다. corner_mc.deck_out_dir 를 바꾸세요.")
    map_path = out / f"corner_conditions_{mode}.csv"
    if map_path.exists() and not force and not preview:
        raise SystemExit(f"{map_path} 가 이미 있습니다. 덮어쓰려면 --force")
    print(f"[{mode}] corner {mc['corners']} x Vop {cfg['doe']['vops']} x local {len(pts)}개 "
          f"= {len(mc['corners']) * len(cfg['doe']['vops']) * len(pts)} 덱  (include {inc_path.name}, "
          f"template {tpl_path.name})")
    rows = []
    for corner in mc["corners"]:
        cval = mc["corner_values"].get(corner, corner.lower())
        v = dict(values)
        v["CORNER"] = cval
        doe = dict(cfg["doe"], deck_prefix=corner)
        for vop in cfg["doe"]["vops"]:
            for i, p in enumerate(pts):
                rec: Dict[str, Any] = {"deck_no": i + 1, "deck_id": f"{corner}-{i + 1}", "vop": float(vop),
                                       "cn": 0, "sk": 0, "pu": 0}
                rec.update(p)
                rec["VWL"] = round(float(vop) * rec[WL_AXIS], 6)
                fn = g._placeholder_name(m, rec, doe)
                text = g._placeholder_deck(inc, tpl, v, rec, vth_unit, tpl_path.name)
                if preview:
                    print(f"\n--- preview: {fn} (CORNER={cval}) ---")
                    print("  local: " + ", ".join(f"{a}={rec[a]}" for a in LOCAL_AXES))
                    return
                rows.append((fn, text, corner, cval, rec))
    names = [r[0] for r in rows]
    if len(set(names)) != len(names):
        raise SystemExit("덱 이름이 겹칩니다 (modes.<mode>.deck_name 에 {prefix} {no} {vop} 를 넣으세요)")
    out.mkdir(parents=True, exist_ok=True)
    with open(map_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["deck_file", "corner", "corner_model", "deck_no", "vop"] + LOCAL_AXES + ["VWL"])
        for fn, text, corner, cval, rec in rows:
            (out / fn).write_text(text, encoding="utf-8")
            w.writerow([fn, corner, cval, rec["deck_no"], rec["vop"]] + [rec[a] for a in LOCAL_AXES] + [rec["VWL"]])
    print(f"[{mode}] 덱 {len(rows)}개 → {out.resolve()}")
    print(f"  시뮬레이션이 끝나면: python vminkit/00d_corner_mc.py --config <설정> extract --mode {mode}")


# ---------------------------------------------------------------------------
# extract
# ---------------------------------------------------------------------------
def extract(cfg: Dict[str, Any], mode: str, workers: int) -> None:
    import pandas as pd
    from core.worker import process_deck

    m = cfg["modes"][mode]
    mc = _mcfg(cfg, mode)
    cond_files = [d / f"corner_conditions_{mode}.csv" for d in mc["sim_dirs"] + [mc["deck_out_dir"]]]
    cond_files = [f for f in cond_files if f.exists()]
    if not cond_files:
        raise SystemExit(f"[{mode}] corner_conditions_{mode}.csv 가 없습니다 (gen 을 먼저)")
    cond = pd.read_csv(cond_files[0])
    cond["deck"] = cond["deck_file"].str.replace(r"\.in$", "", regex=True)
    cond = cond.set_index("deck")
    vscale = 1.0 if m["value_unit"] == "V" else 1e-3        # 내부는 V
    floor = None if m.get("snm_floor_mV") is None else float(m["snm_floor_mV"]) * 1e-3 / vscale
    jobs = []
    for d in mc["sim_dirs"]:
        for deck in cond.index:
            p = d / f"{deck}.in"
            if p.exists():
                jobs.append((str(p), str(d), m["result"], cfg["deck"]["vth_unit"], False, floor))
    if not jobs:
        raise SystemExit(f"[{mode}] {mc['sim_dirs']} 에서 corner 덱을 못 찾았습니다")
    if workers > 1:
        from multiprocessing import Pool
        with Pool(workers) as pool:
            res = list(pool.imap(process_deck, jobs, chunksize=8))
    else:
        res = [process_deck(j) for j in jobs]
    out_rows, problems = [], []
    for r in res:
        d = r["deck"]
        if "mu" not in r:
            problems.append(f"{d}: " + "; ".join(f"{k} {v}" for k, v in r["issues"]))
            continue
        c = cond.loc[d]
        row = {"deck": d, "corner": c["corner"], "point": int(c["deck_no"]), "vop": float(c["vop"])}
        row.update({a: float(c[a]) for a in LOCAL_AXES})
        row.update({"mu_mV": r["mu"] * vscale * 1e3, "sigma_mV": r["sigma"] * vscale * 1e3,
                    "sigma_robust_mV": r.get("sigma_robust", np.nan) * vscale * 1e3, "n_mc": r["n_mc"]})
        out_rows.append(row)
    if not out_rows:
        raise SystemExit(f"[{mode}] 결과를 하나도 못 읽었습니다. 예: " + " / ".join(problems[:3]))
    mc["base"].mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(out_rows).sort_values(["corner", "point", "vop"])
    path = mc["base"] / f"dataset_{mode}.csv"
    df.to_csv(path, index=False)
    print(f"[{mode}] {len(df)}/{len(cond)} 덱 → {path}")
    if problems:
        print(f"  [주의] 결과를 못 읽은 덱 {len(problems)}개:")
        for p in problems[:10]:
            print("   " + p)
    print(f"  다음: python vminkit/00d_corner_mc.py --config <설정> fit --mode {mode}")


# ---------------------------------------------------------------------------
# fit
# ---------------------------------------------------------------------------
def find_corners_json(cfg: Dict[str, Any], mode: str) -> Tuple[Path, List[str]]:
    from importlib import import_module
    tag = import_module("00c_corners").temp_tag
    t = cfg["modes"][mode].get("temperature_C")
    root = Path(cfg["work_dir"]) / "00c_corners"
    warns = []
    from core.pipeline import per_temperature
    if t is not None and per_temperature(cfg):      # 기본은 25 °C corner 위치 하나 (corners.per_temperature)
        p = root / tag(t) / "corners.json"
        if p.is_file():
            return p, warns
        warns.append(f"{p} 가 없어 25 °C 공통 corners.json 을 씀 (mode 온도 {t} °C)")
    p = root / "corners.json"
    if not p.is_file():
        raise SystemExit(f"corners.json 이 없습니다 ({root}). 00c_corners.py extract 를 먼저 실행하세요.")
    return p, warns


def _vmin(mu: np.ndarray, sg: np.ndarray, z: float, vops: np.ndarray) -> float:
    from core.vmin import vmin_from_z
    v, cen = vmin_from_z((mu / sg)[None], z, vops)
    return float(v[0])


def fit(cfg: Dict[str, Any], mode: str, method: str, model_path: Optional[str]) -> None:
    import pandas as pd
    from core.gp import Surrogate

    mc = _mcfg(cfg, mode)
    dpath = mc["base"] / f"dataset_{mode}.csv"
    if not dpath.is_file():
        raise SystemExit(f"{dpath} 가 없습니다 (extract 를 먼저)")
    df = pd.read_csv(dpath)
    mp = Path(model_path) if model_path else default_model(cfg, mode)
    if not mp.is_file():
        raise SystemExit(f"모델이 없습니다: {mp} (02_train.py 를 먼저)")
    cj, warns = find_corners_json(cfg, mode)
    offsets = json.loads(cj.read_text(encoding="utf-8"))["corners"]
    print(f"[{mode}] 모델 {mp}\n  corner 위치 {cj}")
    for w in warns:
        print(f"  [주의] {w}")
    t0 = time.time()
    print(f"  [1/3] 메인 모델 불러오기 (보정은 메인 모델을 다시 학습하지 않음. 처음 한 번은 학습 행 수에 따라 "
          f"수십 초, 그 뒤로는 studio_cache 에서 1초 안팎)")
    from core.studio_engine import _load_surrogate
    surr, meta = _load_surrogate(mp, True, lambda m: print(f"        {m}"))
    print(f"        완료 {time.time() - t0:.0f}s")
    print(f"  [2/3] corner 위치에서 메인 모델 예측 + 잔차 모델 (corner 마다 local 조건 단위 교차검증)")
    axes = list(meta["axes"])
    vc = int(meta.get("vop_col", len(axes) - 1))
    sig_col = "sigma_robust_mV" if meta.get("sigma_col") == "sigma_robust_mV" else "sigma_mV"
    z = float(meta.get("z_target", cfg["z_target"]))
    vops = np.array(sorted(df["vop"].unique()), float)

    residuals, models, report, curve = [], [], [], []
    for corner in [c for c in mc["corners"] if c in set(df["corner"])]:
        if corner not in offsets:
            raise SystemExit(f"{cj} 에 {corner} 가 없습니다")
        off = offsets[corner]
        d = df[df["corner"] == corner].copy()
        X = np.zeros((len(d), len(axes)))
        for j, a in enumerate(axes):
            if j == vc:
                X[:, j] = d["vop"]
            elif a in off:
                X[:, j] = off[a]
            elif a in d.columns:
                X[:, j] = d[a]
            else:
                X[:, j] = cc._nominal(a)
        mu_p, _, sg_p, _ = surr.predict(X, with_std=False)
        mu_m = d["mu_mV"].to_numpy() * 1e-3
        sg_m = d[sig_col].to_numpy() * 1e-3
        n = d["n_mc"].to_numpy(float)
        d["r_mu_mV"] = (mu_m - mu_p) * 1e3
        d["r_lsg"] = np.log(sg_m / sg_p)
        d["mu_pred_mV"], d["sigma_pred_mV"] = mu_p * 1e3, sg_p * 1e3
        noise_mu = (sg_m / np.sqrt(n)) ** 2
        noise_ls = 1.0 / (2.0 * n)
        L = d[LOCAL_AXES].to_numpy(float)
        groups = d["point"].to_numpy()
        print(f"    {corner}: 실측 {len(d)}행")
        res = _fit_corner(corner, off, L, d["vop"].to_numpy(), d["r_mu_mV"].to_numpy() * 1e-3,
                          d["r_lsg"].to_numpy(), noise_mu, noise_ls, groups, vops, method)
        models.append(res["model"])
        # Vmin: 실측 / 보정 전 / 보정 후 (in-sample) / 보정 후 (LOO)
        for pt, g in d.groupby("point"):
            g = g.sort_values("vop")
            if len(g) != len(vops):
                continue
            i = g.index
            vm_true = _vmin(g["mu_mV"].to_numpy() * 1e-3, g[sig_col].to_numpy() * 1e-3, z, vops)
            vm_raw = _vmin(g["mu_pred_mV"].to_numpy() * 1e-3, g["sigma_pred_mV"].to_numpy() * 1e-3, z, vops)
            rm, rl = res["model"].residual(g[LOCAL_AXES].to_numpy(float), g["vop"].to_numpy())
            vm_fix = _vmin(g["mu_pred_mV"].to_numpy() * 1e-3 + rm, g["sigma_pred_mV"].to_numpy() * 1e-3 * np.exp(rl),
                           z, vops)
            lm, ll = res["loo"][pt]
            vm_loo = _vmin(g["mu_pred_mV"].to_numpy() * 1e-3 + lm, g["sigma_pred_mV"].to_numpy() * 1e-3 * np.exp(ll),
                           z, vops)
            report.append({"corner": corner, "point": pt, "vmin_true": vm_true, "vmin_raw": vm_raw,
                           "vmin_fixed": vm_fix, "vmin_loo": vm_loo})
        curve += point_curve(corner, d, res, groups, vops, z, sig_col)
        residuals.append(d)
        print(f"  {corner}: 방법 {res['model'].method} (CV RMSE vop / gp: mu {res['cv']['mu'][0]:.2f} / "
              f"{res['cv']['mu'][1]:.2f} mV, log sigma {res['cv']['ls'][0]:.4f} / {res['cv']['ls'][1]:.4f})")

    print(f"  [3/3] 저장 + 리포트 (전체 {time.time() - t0:.0f}s)")
    corr = cc.CornerCorrection(mode, axes, vc, models, width=mc["width"],
                               info={"model": str(mp), "model_sha1": cc.file_sha1(mp), "corners_json": str(cj), "dataset": str(dpath),
                                     "created": time.strftime("%Y-%m-%d %H:%M:%S"), "z_target": z})
    out = mc["base"]
    corr.save(out / cc.FILE_NAME)
    pd.concat(residuals).to_csv(out / f"residuals_{mode}.csv", index=False)
    rep = pd.DataFrame(report)
    write_fit_md(out / f"fit_{mode}.md", mode, corr, pd.concat(residuals), rep, vops, offsets, warns,
                 pd.DataFrame(curve), mc)
    print(f"[{mode}] → {out / cc.FILE_NAME}, fit_{mode}.md")


def _fit_corner(name, off, L, vop, r_mu, r_ls, n_mu, n_ls, groups, vops, method) -> Dict[str, Any]:
    def vop_means(mask):
        mm = np.array([r_mu[mask & (vop == v)].mean() for v in vops])
        ml = np.array([r_ls[mask & (vop == v)].mean() for v in vops])
        return mm, ml

    Z = np.column_stack([L, vop])

    def build(mask, use_gp):
        mm, ml = vop_means(mask)
        gm = gl = None
        if use_gp and mask.sum() >= 10:
            base_m = np.interp(vop[mask], vops, mm)
            base_l = np.interp(vop[mask], vops, ml)
            gm = cc._ResidGP(Z[mask], r_mu[mask] - base_m, n_mu[mask])
            gl = cc._ResidGP(Z[mask], r_ls[mask] - base_l, np.full(mask.sum(), n_ls) if np.isscalar(n_ls)
                             else n_ls[mask])
        return cc.CornerResidual(name, off, LOCAL_AXES, vops, mm, ml, gm, gl)

    # leave-one-condition-out CV
    ug = np.unique(groups)
    err = {"vop": [[], []], "gp": [[], []]}
    loo = {"vop": {}, "gp": {}}
    kinds = ("vop", "gp") if method != "vop" else ("vop",)
    total, n_done, t0 = len(kinds) * len(ug), 0, time.time()
    for kind in kinds:
        for gid in ug:
            n_done += 1
            el = time.time() - t0
            if kind == "gp" and (n_done % 5 == 0 or n_done == total):
                eta = el / max(n_done - len(ug), 1) * (total - n_done)
                print(f"      {name} 교차검증 {n_done}/{total} ({100 * n_done / total:.0f} %) · 경과 {el:.0f}s · 남은 약 {eta:.0f}s")
            te = groups == gid
            mdl = build(~te, kind == "gp")
            pm, pl = mdl.residual(L[te], vop[te])
            err[kind][0] += list(pm - r_mu[te])
            err[kind][1] += list(pl - r_ls[te])
            order = np.argsort(vop[te])
            loo[kind][gid] = (pm[order], pl[order])
    rmse = {k: (float(np.sqrt(np.mean(np.square(v[0])))) * 1e3 if v[0] else np.nan,
                float(np.sqrt(np.mean(np.square(v[1])))) if v[1] else np.nan) for k, v in err.items()}
    if method == "auto":
        better = (rmse["gp"][0] < (1 - CV_GAIN) * rmse["vop"][0]) or (rmse["gp"][1] < (1 - CV_GAIN) * rmse["vop"][1])
        use = "gp" if better else "vop"
    else:
        use = method
    model = build(np.ones(len(vop), bool), use == "gp")
    return {"model": model, "loo": loo[use], "build": build, "use": use,
            "cv": {"mu": (rmse["vop"][0], rmse["gp"][0]), "ls": (rmse["vop"][1], rmse["gp"][1])}}


CURVE_SIZES = (3, 5, 8, 10, 15)


def point_curve(corner, d, res, groups, vops, z, sig_col) -> List[Dict[str, Any]]:
    """local 조건을 앞 k 개만 썼다면: k 개로 만든 보정으로 나머지(k+1 ~ n번) 조건의 corner Vmin 을 예측한 오차.
    덱 번호 순서 = gen 순서라 corner_mc.n_points 를 k 로 줄인 것과 같은 덱이다."""
    n_pts = int(groups.max())
    out = []
    for k in [k for k in CURVE_SIZES if k < n_pts]:
        mask = groups <= k
        row = {"corner": corner, "k": k, "decks_per_corner": k * len(vops), "test_points": int(n_pts - k)}
        for kind in ("vop", "gp"):
            mdl = res["build"](mask, kind == "gp")
            errs = []
            for pt, g in d[~mask].groupby("point"):
                g = g.sort_values("vop")
                if len(g) != len(vops):
                    continue
                rm, rl = mdl.residual(g[LOCAL_AXES].to_numpy(float), g["vop"].to_numpy())
                vt = _vmin(g["mu_mV"].to_numpy() * 1e-3, g[sig_col].to_numpy() * 1e-3, z, vops)
                vp = _vmin(g["mu_pred_mV"].to_numpy() * 1e-3 + rm, g["sigma_pred_mV"].to_numpy() * 1e-3 * np.exp(rl),
                           z, vops)
                errs.append(abs(vp - vt) * 1e3)
            e = np.array(errs, float)
            e = e[np.isfinite(e)]
            row[f"{kind}_mean_mV"] = float(e.mean()) if len(e) else np.nan
            row[f"{kind}_max_mV"] = float(e.max()) if len(e) else np.nan
        out.append(row)
    return out


def write_fit_md(path: Path, mode: str, corr, res, rep, vops, offsets, warns, curve=None, mc=None) -> None:
    lines = [f"# 00d_corner_mc fit · {mode}", "",
             f"- 모델: `{corr.info['model']}`", f"- corner 위치: `{corr.info['corners_json']}`",
             f"- z 목표 {corr.info['z_target']:.3f}, 생성 {corr.info['created']}", ""]
    lines += [f"- [주의] {w}" for w in warns]
    lines += ["", "## corner 위치에서 메인 모델 잔차 (실측 - 예측, local 조건 평균)", "",
              "| corner | (cn, sk, pu) mV | 방법 | " + " | ".join(f"mu {v:g} V" for v in vops) + " | "
              + " | ".join(f"sigma {v:g} V" for v in vops) + " |",
              "| --- | --- | --- | " + " | ".join("---" for _ in range(2 * len(vops))) + " |"]
    for c in corr.corners:
        o = c.offset
        lines.append(f"| {c.name} | ({o.get('cn', 0):+.1f}, {o.get('sk', 0):+.1f}, {o.get('pu', 0):+.1f}) | "
                     f"{c.method} | " + " | ".join(f"{x * 1e3:+.2f} mV" for x in c.mu_vop) + " | "
                     + " | ".join(f"{(np.exp(x) - 1) * 100:+.1f} %" for x in c.ls_vop) + " |")
    lines += ["", "잔차가 local 조건마다 얼마나 다른가 (Vop 평균을 뺀 뒤 표준편차):", ""]
    for cn_, g in res.groupby("corner"):
        dm = g["r_mu_mV"] - g.groupby("vop")["r_mu_mV"].transform("mean")
        dl = g["r_lsg"] - g.groupby("vop")["r_lsg"].transform("mean")
        lines.append(f"- {cn_}: mu {dm.std():.2f} mV, sigma {dl.std() * 100:.1f} %")
    if len(rep):
        lines += ["", "## corner Vmin (local 조건마다)", "",
                  "| corner | 보정 전 오차 평균 | 보정 전 최대 오차 | 보정 후 (LOO) 평균 | 보정 후 (LOO) 최대 오차 | 보정 후 (학습) 최대 오차 |",
                  "| --- | --- | --- | --- | --- | --- |"]
        for cn_, g in rep.groupby("corner"):
            e0 = (g["vmin_raw"] - g["vmin_true"]) * 1e3
            e1 = (g["vmin_loo"] - g["vmin_true"]) * 1e3
            e2 = (g["vmin_fixed"] - g["vmin_true"]) * 1e3
            lines.append(f"| {cn_} | {e0.mean():+.2f} mV | {e0.abs().max():.2f} mV | {e1.mean():+.2f} mV | "
                         f"{e1.abs().max():.2f} mV | {e2.abs().max():.2f} mV |")
        lines += ["", "LOO = 그 local 조건을 빼고 만든 보정으로 예측 (처음 보는 조건에서의 오차). "
                  "censored / fail 은 NaN 이라 평균에서 빠진다."]
    if curve is not None and len(curve):
        n_pts = int(res["point"].max())
        lines += ["", "## local 조건 수를 줄인다면 (corner_mc.n_points)", "",
                  f"지금은 corner 마다 local 조건 {n_pts}개 x Vop {len(vops)}개. 앞 k 개 조건만으로 보정을 만들고 나머지 조건의 "
                  "corner Vmin 을 예측한 오차 (처음 보는 조건 기준). 'Vop 평균' = 논문 방식, '축 의존' = local 축에 따른 차이까지.", "",
                  "| corner | k (조건 수) | corner 당 덱 | Vop 평균: 평균 / 최대 오차 | 축 의존: 평균 / 최대 오차 | 시험 조건 |",
                  "| --- | --- | --- | --- | --- | --- |"]
        for r in curve.itertuples():
            lines.append(f"| {r.corner} | {r.k} | {r.decks_per_corner} | {r.vop_mean_mV:.2f} / {r.vop_max_mV:.2f} mV | "
                         f"{r.gp_mean_mV:.2f} / {r.gp_max_mV:.2f} mV | {r.test_points} |")
        lines += ["", "오차가 k 를 늘려도 더 줄지 않는 가장 작은 k 를 `corner_mc.n_points` 로 쓰면 된다 "
                  "(덱 수 = corner 수 x Vop 수 x k). 앞 k 개는 지금 덱과 같은 조건이라 이미 돌린 결과를 그대로 쓸 수 있다."]
    lines += ["", "## 적용 방식", "",
              "메인 GP(model.pkl)는 바꾸지 않고, 이 correction.pkl 에 잔차만 저장한다. Studio 가 (cn, pu) 평면에서 "
              "TT=0, corner=1 인 매끈한 가중치로 잔차를 더한다 (corner 방향 투영, 꺾임 없음). "
              "Global 개선 % 로 corner 가 TT 쪽으로 줄면 보정도 그만큼 준다."]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="Signoff corner MC → 메인 모델 보정")
    ap.add_argument("action", choices=["gen", "extract", "fit"])
    ap.add_argument("--config", required=True)
    ap.add_argument("--mode", default="all")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--preview", action="store_true", help="gen: 첫 덱 조건만 보여주고 파일은 안 씀")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--threads", default="4", help="CPU 스레드 수 (기본 4)")
    ap.add_argument("--method", choices=["auto", "vop", "gp"], default="auto", help=argparse.SUPPRESS)  # 개발·비교용
    ap.add_argument("--model", default=None, help="fit: model.pkl 경로 (기본 work_dir/02_train/<mode>_all/model.pkl, 없으면 <mode>/model.pkl)")
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.config)
    except ConfigError as e:
        raise SystemExit(f"설정 오류: {e}")
    modes = list(cfg["modes"]) if a.mode == "all" else [a.mode]
    for md in modes:
        if md not in cfg["modes"]:
            raise SystemExit(f"설정에 mode '{md}' 가 없습니다")
        if a.action == "gen":
            gen(cfg, md, a.force, a.preview)
        elif a.action == "extract":
            extract(cfg, md, a.workers)
        else:
            fit(cfg, md, a.method, a.model)


if __name__ == "__main__":
    main()
