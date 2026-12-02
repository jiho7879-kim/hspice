"""'남은 단계 한번에 진행' (start.py): 진행 순서대로 무엇이 끝났는지 보고, 안 끝난 것만 차례로 실행한다.

순서 (덱을 먼저 전부 만들고, 시뮬레이션은 한꺼번에 제출해서 한 번만 기다린다):
  1. 덱 생성        학습 덱(mode 마다) · Vtsat corner 덱(25 °C + mode 온도) · signoff corner MC 덱(mode 마다)
  2. 시뮬레이션     위 덱 중 결과가 없는 것만 primesim_sub 로 제출 → 결과가 다 나올 때까지 기다림
  3. 결과 추출      01_extract (mode 마다) · 00c_corners extract (온도마다) · 00d_corner_mc extract
  4. 학습           02_train (mode 마다, 검증용 15 % hold-out)
  5. 평가           03_evaluate
  6. corner 보정    00d_corner_mc fit
corner 단계는 설정의 corners.template 파일이 있을 때만 넣는다.

끝났는지 판단 (파일이 있으면 끝난 것으로 본다):
  덱 생성      conditions_<mode>.csv / VTSAT_*.in / corner_conditions_<mode>.csv
  시뮬레이션   폴더의 모든 덱에 결과(.mt0/.md0 ...)가 있음
  추출         dataset_<mode>.csv / corners.json / 00d_corner_mc/<mode>/dataset_<mode>.csv
  학습         02_train/<mode>/model.pkl
  평가         03_evaluate/<mode>/eval.md
  보정         00d_corner_mc/<mode>/correction.pkl
다시 하고 싶은 단계는 그 결과 파일을 지우거나 단계별 메뉴에서 --force 로 실행한다.
"""
from __future__ import annotations

import importlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


def _mod(name: str):
    return importlib.import_module(name)


@dataclass
class Step:
    group: str                     # 덱 생성 / 시뮬레이션 / ...
    label: str
    script: str = ""               # 실행할 스크립트 (시뮬레이션 대기는 "")
    args: List[str] = field(default_factory=list)
    done: Callable[[], bool] = lambda: False
    sim_dirs: List[Path] = field(default_factory=list)   # 시뮬레이션 단계: 기다릴 폴더


def per_temperature(cfg: Dict[str, Any]) -> bool:
    """corners.per_temperature (기본 false): true 면 mode 온도(125 / -40 °C)에서도 Vtsat 를 뽑아 그 mode 에 쓴다.
    기본은 25 °C 하나 (cn·pu 축, Contour, Global 개선 % 가 모두 25 °C 기준이고, signoff corner 의 실제 온도 효과는
    00d_corner_mc 보정이 corner MC 실측으로 맞춘다)."""
    return bool((cfg.get("corners") or {}).get("per_temperature", False))


def corner_temps(cfg: Dict[str, Any]) -> List[Optional[float]]:
    """Vtsat 를 뽑을 온도: 25 °C (corners.temperature_C) 하나. per_temperature 면 mode 온도들도."""
    out: List[Optional[float]] = [None]
    if not per_temperature(cfg):
        return out
    base = (cfg.get("corners") or {}).get("temperature_C", 25)
    for m in cfg["modes"].values():
        t = m.get("temperature_C")
        if t is not None and float(t) != float(base) and t not in out:
            out.append(t)
    return out


def corners_enabled(cfg: Dict[str, Any]) -> bool:
    t = (cfg.get("corners") or {}).get("template")
    return bool(t) and Path(t).is_file()


def deck_status(d: Path, pattern: str) -> Dict[str, int]:
    sim = _mod("00s_simulate")
    decks = sorted(d.glob(pattern)) if d.is_dir() else []
    return {"decks": len(decks), "done": sum(1 for p in decks if sim.has_result(p))}


def build_plan(cfg: Dict[str, Any], cfg_path: str) -> List[Step]:
    wd = Path(cfg["work_dir"])
    c = ["--config", cfg_path]
    modes = list(cfg["modes"])
    pat = cfg["deck"]["pattern"]
    steps: List[Step] = []
    use_corner = corners_enabled(cfg)
    cor = _mod("00c_corners") if use_corner else None
    cmc = _mod("00d_corner_mc") if use_corner else None

    def deck_dir(m: str) -> Path:
        return Path(cfg["modes"][m].get("deck_out_dir") or wd / "00_gen_decks" / m)

    # 1. 덱 생성
    for m in modes:
        f = deck_dir(m) / f"conditions_{m}.csv"
        steps.append(Step("덱 생성", f"{m} 학습 덱", "00_gen_decks.py", c + ["--mode", m], lambda f=f: f.exists()))
    sim_dirs: List[Path] = [deck_dir(m) for m in modes]
    if use_corner:
        cc = cor._ccfg(cfg)
        vt_dir = Path(cc["deck_out_dir"])
        for t in corner_temps(cfg):
            tag = cor.temp_tag(t)
            lab = f"{t:g} °C" if t is not None else f"{cc['temperature_C']} °C"
            files = [vt_dir / cor.deck_name(n, tag) for n in cc["names"]]
            steps.append(Step("덱 생성", f"Vtsat corner 덱 ({lab})", "00c_corners.py",
                              ["gen"] + c + ([] if t is None else ["--temp", f"{t:g}"]),
                              lambda files=files: all(p.exists() for p in files)))
        sim_dirs.append(vt_dir)
        for m in modes:
            mc = cmc._mcfg(cfg, m)
            f = mc["deck_out_dir"] / f"corner_conditions_{m}.csv"
            steps.append(Step("덱 생성", f"{m} signoff corner MC 덱 ({', '.join(mc['corners'])})", "00d_corner_mc.py",
                              ["gen"] + c + ["--mode", m], lambda f=f: f.exists()))
            sim_dirs.append(mc["deck_out_dir"])

    # 2. 시뮬레이션 (제출 + 대기)
    uniq: List[Path] = []
    for d in sim_dirs:
        if d not in uniq:
            uniq.append(d)

    def sim_done(dirs=uniq) -> bool:
        for d in dirs:
            s = deck_status(d, pat)
            if s["decks"] == 0 or s["done"] < s["decks"]:
                return False
        return True

    args = c[:]
    for d in uniq:
        args += ["--dir", str(d)]
    steps.append(Step("시뮬레이션", "PrimeSim 제출 + 결과 기다리기", "00s_simulate.py", args, sim_done, uniq))

    # 3. 결과 추출
    for m in modes:
        f = wd / "01_extract" / f"dataset_{m}.csv"
        steps.append(Step("결과 추출", f"{m} 결과 추출 + QC", "01_extract.py", c + ["--mode", m, "--workers", "8"],
                          lambda f=f: f.exists()))
    if use_corner:
        for t in corner_temps(cfg):
            f = wd / "00c_corners" / cor.temp_tag(t) / "corners.json"
            steps.append(Step("결과 추출", f"corner 위치 ({'기본' if t is None else f'{t:g} °C'})", "00c_corners.py",
                              ["extract"] + c + ([] if t is None else ["--temp", f"{t:g}"]), lambda f=f: f.exists()))
        for m in modes:
            f = wd / "00d_corner_mc" / m / f"dataset_{m}.csv"
            steps.append(Step("결과 추출", f"{m} corner MC 결과", "00d_corner_mc.py", ["extract"] + c + ["--mode", m],
                              lambda f=f: f.exists()))

    # 4. 학습, 5. 평가
    for m in modes:
        f = wd / "02_train" / m / "model.pkl"
        steps.append(Step("학습", f"{m} 학습 (15 % hold-out)", "02_train.py", c + ["--mode", m], lambda f=f: f.exists()))
    for m in modes:
        f = wd / "03_evaluate" / m / "eval.md"
        steps.append(Step("평가", f"{m} 평가", "03_evaluate.py", c + ["--mode", m], lambda f=f: f.exists()))

    # 6. corner 보정
    if use_corner:
        for m in modes:
            f = wd / "00d_corner_mc" / m / "correction.pkl"
            steps.append(Step("corner 보정", f"{m} signoff corner 보정", "00d_corner_mc.py", ["fit"] + c + ["--mode", m],
                              lambda f=f: f.exists()))
    for s in steps:   # 안 끝난 단계만 실행하므로 남은 찌꺼기(실패한 이전 실행의 폴더 등)는 덮어쓴다
        if s.script and s.script != "00s_simulate.py":
            s.args.append("--force")
    return steps
