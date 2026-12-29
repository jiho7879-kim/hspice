"""start.py 의 5단계: 단계마다 무슨 일이 있고, 무엇이 끝났고, 무엇을 다시 해야 하는지.

  1 덱 생성      학습 덱(mode 마다) · Vtsat corner 덱 · signoff corner MC 덱(mode 마다)
  2 시뮬레이션   위 덱 폴더마다 PrimeSim
  3 결과 추출    01_extract(mode 마다) · corner 위치(corners.json) · corner MC 결과
  4 학습         검증용(조건 15 % hold-out) · 최종(전체 데이터, <mode>_all) · corner 보정
  5 검증         03_evaluate (검증용 모델)
corner 항목은 설정의 corners.template 파일이 있을 때만 넣는다.

상태 (Step.state)
  done   결과 파일이 있고 재료보다 새것
  todo   아직 안 함 (덱을 일부만 만든 것도)
  stale  결과는 있지만 재료(앞 단계 결과)가 더 새것이거나 다시 만들어야 함 → 다시 필요
  fail   start.py 에서 실행했는데 실패했거나 중단됨 (그 뒤 결과 파일이 바뀌면 지워짐)
시뮬레이션이 일부 비어 있는 것만으로는 뒤 단계를 stale 로 보지 않는다 (수렴 안 되는 덱을 빼고 진행했거나, 추출 뒤
덱을 지운 경우). 새 결과가 나오면 그때 추출부터 stale 이 된다.

실패 기록과 시뮬레이션 집계는 work_dir/.vminkit_steps.json 에 둔다. 지워도 된다 (다시 집계한다).
"""
from __future__ import annotations

import importlib
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

STAGES = ["덱 생성", "시뮬레이션", "결과 추출", "학습", "검증"]
DECK, SIM, EXTRACT, TRAIN, EVAL = STAGES
MARK = {"done": "✓", "todo": "○", "stale": "△", "fail": "✗"}
RECORD = ".vminkit_steps.json"
RECHECK_SEC = 60                       # 덜 끝난 시뮬레이션을 다시 집계하는 간격
OPTS = {"workers": 8, "threads": 4, "fit_rows": 3000, "save_samples": False}


def _mod(name: str):
    return importlib.import_module(name)


def _mtime(p: Path) -> int:
    try:
        return p.stat().st_mtime_ns
    except OSError:
        return 0


class Record:
    """work_dir/.vminkit_steps.json: 실패 기록(fail)과 시뮬레이션 집계(sim)."""

    def __init__(self, wd: Path):
        self.path = wd / RECORD
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        d = d if isinstance(d, dict) else {}
        self.fail: Dict[str, Any] = d.get("fail") or {}
        self.sim: Dict[str, Any] = d.get("sim") or {}

    def save(self) -> None:
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"fail": self.fail, "sim": self.sim}, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass


def sim_text(cs: List[Optional[Dict[str, Any]]]) -> str:
    """시뮬레이션 집계들의 합계."""
    cs = [c for c in cs if c]
    t = [f"결과 {sum(c['done'] for c in cs)}/{sum(c['total'] for c in cs)}"]
    for k in sorted({k for c in cs for k in c["stat"]}, key=lambda k: (k != "RUN", k != "PEND", k)):
        n = sum(c["stat"].get(k, 0) for c in cs)
        t += [f"{k} {n}"] if n else []
    for k, lab in (("failed", "실패"), ("changed", "덱 바뀜"), ("unknown", "상태 모름")):
        n = sum(c[k] for c in cs)
        t += [f"{lab} {n}"] if n else []
    return " · ".join(t)


@dataclass
class Step:
    stage: str
    label: str                                           # 단계 안에서의 이름
    script: str
    args: List[str]
    out: List[Path] = field(default_factory=list)        # 결과 파일
    deps: List["Step"] = field(default_factory=list)     # 재료가 되는 앞 항목
    sim_dir: Optional[Path] = None                       # 시뮬레이션: 덱 폴더
    rows: int = 0                                        # 학습 덱: 있어야 할 덱 수
    preview: bool = False                                # 덱 미리보기를 지원
    rec: Optional[Record] = None
    cfg: Optional[Dict[str, Any]] = None

    @property
    def key(self) -> str:
        return f"{self.stage}/{self.label}"

    def _sig(self) -> List[int]:
        return [_mtime(p) for p in self.out]

    def finish(self, rc: int) -> None:
        """실행 결과를 기록한다."""
        r = self.rec
        if rc:
            r.fail[self.key] = {"rc": rc, "sig": self._sig()}
        else:
            r.fail.pop(self.key, None)
        r.save()

    def state(self) -> Tuple[str, str]:
        """→ (상태, 짧은 설명)."""
        if self.stage == SIM:
            return self._sim_state()
        f = self.rec.fail.get(self.key)
        if f and f.get("sig") == self._sig():
            return "fail", "중단됨" if f.get("rc") == 130 else "실패"
        if not all(p.is_file() for p in self.out):
            return "todo", ""
        if self.rows:
            with open(self.out[0], "rb") as fh:
                n = sum(1 for ln in fh if ln.strip()) - 1
            if n < self.rows:
                return "todo", f"{n}/{self.rows}개만 있음"
        mine = min(self._sig())
        for d in self.deps:
            if d.stage == DECK:
                continue
            if d.stage == SIM:
                if (d.counts() or {}).get("newest", 0) > mine:
                    return "stale", "다시 필요"
            elif d.state()[0] != "done" or max(d._sig()) > mine:
                return "stale", "다시 필요"
        return "done", ""

    # -- 시뮬레이션 ----------------------------------------------------------
    def counts(self) -> Optional[Dict[str, Any]]:
        """마지막 집계. 덱이나 폴더가 바뀌었거나 덜 끝났으면 다시 센다."""
        d = self.sim_dir
        if not d.is_dir():
            return None
        c = self.rec.sim.get(str(d))
        seen = [_mtime(d)] + [_mtime(p) for s in self.deps for p in s.out]
        if c:
            moved, busy = c["seen"] != seen, c["done"] < c["total"] or c["unsettled"]
            if not moved and not busy or (c["active"] or not moved) and time.time() - c["t"] < RECHECK_SEC:
                return c
        return self.recount()

    def recount(self) -> Optional[Dict[str, Any]]:
        """덱 폴더를 실제로 확인하고, 끝난 덱의 부산물을 정리한다."""
        d = self.sim_dir
        if not d.is_dir():
            return None
        tty = sys.stdout.isatty()
        if tty:
            print(f"  시뮬레이션 상태 확인 중 ({self.label}) ...", end="\r", flush=True)
        sim = _mod("00s_simulate")
        tr = sim.make_tracker(self.cfg, [d])
        cl = sim.check(tr)
        if tty:
            print("\x1b[2K", end="\r", flush=True)
        seen = [_mtime(d)] + [_mtime(p) for s in self.deps for p in s.out]
        c = {k: len(cl[k]) for k in ("done", "active", "failed", "changed", "unknown", "new")}
        c.update(total=sum(c.values()), stat=cl["stat"], t=time.time(), seen=seen, unsettled=tr.unsettled)
        c["newest"] = max([r[1] for f in tr.folders for p in f.decks
                           for r in (f.rec.get(p.name, {}).get("res") or {}).values()] or [0])
        self.rec.sim[str(d)] = c
        self.rec.save()
        return c

    def forget(self) -> None:
        """다음에 볼 때 다시 세게 한다 (제출하거나 덱을 만든 뒤)."""
        if self.rec.sim.pop(str(self.sim_dir), None):
            self.rec.save()

    def _sim_state(self) -> Tuple[str, str]:
        c = self.counts()
        if not c or not c["total"]:
            return "todo", ""
        if c["done"] == c["total"]:
            return "done", f"{c['total']}개"
        bad = not c["active"] and (c["failed"] or c["unknown"])
        return ("fail" if bad else "stale" if c["changed"] and not c["active"] else "todo"), sim_text([c])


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


def build_plan(cfg: Dict[str, Any], cfg_path: str, opts: Optional[Dict[str, Any]] = None) -> List[Step]:
    """진행 순서대로. 실행은 항상 덮어쓰기(--force)로 한다."""
    o = dict(OPTS, **(opts or {}))
    wd = Path(cfg["work_dir"])
    rec = Record(wd)
    c = ["--config", cfg_path]
    modes = list(cfg["modes"])
    use_corner = corners_enabled(cfg)
    cor = _mod("00c_corners") if use_corner else None
    cmc = _mod("00d_corner_mc") if use_corner else None
    threads = ["--threads", str(o["threads"])]
    steps: List[Step] = []

    def add(stage: str, label: str, script: str, args: List[str], out=(), deps=(), **kw) -> Step:
        s = Step(stage, label, script, args + (["--force"] if stage != SIM else []), list(out), list(deps),
                 rec=rec, cfg=cfg, **kw)
        steps.append(s)
        return s

    # 1. 덱 생성. folders = (이름, 폴더, 그 폴더의 덱 항목들)
    folders: List[Tuple[str, Path, List[Step]]] = []
    for m in modes:
        d = Path(cfg["modes"][m].get("deck_out_dir") or wd / "00_gen_decks" / m)
        s = add(DECK, m, "00_gen_decks.py", c + ["--mode", m], [d / f"conditions_{m}.csv"],
                rows=int(cfg["doe"]["n_cond"]) * len(cfg["doe"]["vops"]), preview=True)
        folders.append((m, d, [s]))
    temps = corner_temps(cfg) if use_corner else []
    tnames = {t: "Vtsat" + (f" {t:g} °C" if t is not None else "") for t in temps}
    if use_corner:
        cc = cor._ccfg(cfg)
        vt_dir, vt = Path(cc["deck_out_dir"]), []
        for t in temps:
            vt.append(add(DECK, tnames[t], "00c_corners.py", ["gen"] + c + ([] if t is None else ["--temp", f"{t:g}"]),
                          [vt_dir / cor.deck_name(n, cor.temp_tag(t)) for n in cc["names"]]))
        folders.append(("Vtsat", vt_dir, vt))
        for m in modes:
            d = cmc._mcfg(cfg, m)["deck_out_dir"]
            s = add(DECK, f"{m} corner MC", "00d_corner_mc.py", ["gen"] + c + ["--mode", m],
                    [d / f"corner_conditions_{m}.csv"], preview=True)
            folders.append((f"{m} corner MC", d, [s]))

    # 2. 시뮬레이션: 폴더마다. 제출만 하고, 기다리기와 부산물 정리는 start.py 가 한꺼번에 한다
    sims: Dict[str, Step] = {}
    by_dir: Dict[str, Step] = {}
    for name, d, decks in folders:
        k = str(d.resolve())
        if k in by_dir:                       # 설정에서 두 mode 가 같은 폴더를 쓰는 경우
            by_dir[k].deps += decks
        else:
            by_dir[k] = add(SIM, name, "00s_simulate.py", c + ["--no-wait", "--dir", str(d)], deps=decks, sim_dir=d)
        sims[name] = by_dir[k]

    # 3. 결과 추출
    data, pos, cdata = {}, {}, {}
    for m in modes:
        data[m] = add(EXTRACT, m, "01_extract.py", c + ["--mode", m, "--workers", str(o["workers"])]
                      + (["--save-samples"] if o["save_samples"] else []),
                      [wd / "01_extract" / f"dataset_{m}.csv"], [sims[m]])
    if use_corner:
        for t in temps:
            pos[t] = add(EXTRACT, tnames[t].replace("Vtsat", "corner 위치 (Vtsat)"), "00c_corners.py",
                         ["extract"] + c + ([] if t is None else ["--temp", f"{t:g}"]),
                         [wd / "00c_corners" / cor.temp_tag(t) / "corners.json"], [sims["Vtsat"]])
        for m in modes:
            cdata[m] = add(EXTRACT, f"{m} corner MC", "00d_corner_mc.py",
                           ["extract"] + c + ["--mode", m, "--workers", str(o["workers"])],
                           [wd / "00d_corner_mc" / m / f"dataset_{m}.csv"], [sims[f"{m} corner MC"]])

    # 4. 학습. corner 보정은 최종 모델에 맞춘다 (00d_corner_mc.default_model)
    fit_rows = ["--fit-rows", str(o["fit_rows"])]
    held = {m: add(TRAIN, f"{m} 검증용", "02_train.py", c + ["--mode", m] + threads + fit_rows,
                   [wd / "02_train" / m / "model.pkl"], [data[m]]) for m in modes}
    final = {m: add(TRAIN, f"{m} 최종", "02_train.py",
                    c + ["--mode", m, "--holdout", "0", "--tag", "all"] + threads + fit_rows,
                    [wd / "02_train" / f"{m}_all" / "model.pkl"], [data[m]]) for m in modes}
    if use_corner:
        for m in modes:
            add(TRAIN, f"{m} corner 보정", "00d_corner_mc.py", ["fit"] + c + ["--mode", m] + threads,
                [wd / "00d_corner_mc" / m / "correction.pkl"], [final[m], cdata[m]] + list(pos.values()))

    # 5. 검증
    for m in modes:
        add(EVAL, m, "03_evaluate.py", c + ["--mode", m] + threads, [wd / "03_evaluate" / m / "eval.md"], [held[m]])
    return steps
