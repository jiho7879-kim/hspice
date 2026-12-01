"""Global corner (FFG / SSG / FSG / SFG) → 모델 축(cn, pu) 오프셋. Vtsat 시뮬레이션 기반.

    python vminkit/00c_corners.py --config vminkit/configs/my_node.json gen       # Vtsat 덱 5개 (25 °C)
    (덱을 시뮬레이션)
    python vminkit/00c_corners.py --config vminkit/configs/my_node.json extract   # corners.json 쓰기

생각
  - Sobol(MC) 덱은 local 변동만 MC 로 돌리고, global 변동은 cn(NFET Vt shift)·pu(PFET Vt shift) 축이
    맡는다 (논문 §V-D 와 같은 방식: corner = (cn, pu) 한 점, 나머지 축은 nominal).
  - corner 의 위치는 corner 모델의 Vtsat 와 TT Vtsat 의 차이로 정한다.
      cn = Vtsat_N(corner) - Vtsat_N(TT)            (mV, 양수 = NFET 느림)
      pu = |Vtsat_P(corner)| - |Vtsat_P(TT)|        (mV, 양수 = PFET 느림)
  - GUI 는 이 4점(× (1 - Global 개선 %))을 Contour 에 box 로 그리고, 가장 나쁜 corner 의 Vmin 으로 판별한다.
  - Fixed corner 모델로 25 °C 에서 한 번만 뽑는다. cn·pu 축(Contour 의 x, y)도 25 °C Vt 기준이라
    read(125 °C)·write(-40 °C) 모델 모두 같은 corner 좌표를 쓴다. Global 개선 % 도 이 25 °C corner
    범위에 곱한다.

설정 (노드 설정 JSON 의 "corners"):
  "corners": {
    "template": "/path/to/vtsat.tpl",        Vtsat 측정 템플릿 (#이름# 자리표시자)
    "use_include": true,                     deck_template.include 를 앞에 붙일지
    "names": ["TT", "FFG", "SSG", "FSG", "SFG"],
    "corner_values": {"TT": "tt", ...},      #CORNER# 에 들어갈 fixed corner 이름 (기본: 이름 소문자)
    "temperature_C": 25,                     Vtsat 를 뽑을 온도 (#TEMP#)
    "vdd": 0.75,                             VDDA / VOP 로 쓸 전압 (기본: doe.vops 최댓값)
    "values": {"ARE_YOU_MONTE": 0, "TR_DELTAL_PU_NM": 0, ...}
                                             그 밖에 이 덱에만 쓸 값 (deck_template.values 위에 덮어씀)
    "deck_out_dir": "/path/to/vtsat_decks",  덱 쓸 폴더 (기본 work_dir/00c_corners/decks)
    "sim_dirs": ["/path/to/vtsat_decks"],    결과 찾을 폴더 (기본 deck_out_dir)
    "result": {"pattern": "{stem}.md0", "pu": "vtsat1_pu", "pg": "vtsat1_pg", "pd": "vtsat1_pd",
               "unit": "V"}
  PG·PD Vtsat 를 따로 재므로 덱 정의(PG = cn + sk, PD = cn - sk)를 그대로 거꾸로 쓴다:
      cn = (dPG + dPD) / 2,  sk = (dPG - dPD) / 2,  pu = d|PU|   (d = corner - TT, mV)
  }

출력: work_dir/00c_corners/corners.json  (GUI 가 읽음, read·write 공통), corners.md

온도별로 따로 뽑을 때 (예: read worst = 125 °C FSG, write worst = -40 °C SFG):
    python vminkit/00c_corners.py --config ... gen --temp 125      # 덱 VTSAT_T125_<corner>.in
    python vminkit/00c_corners.py --config ... extract --temp 125  # → 00c_corners/T125/corners.json
    (-40 °C 는 --temp -40 → VTSAT_Tm40_*, 00c_corners/Tm40/corners.json)
GUI 는 모델의 temperature_C 와 같은 온도의 corners.json 을 고르고, 없으면 25 °C 공통 파일을 쓴다.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import primesim  # noqa: E402
from core import template as tpl_mod  # noqa: E402
from core.config import ConfigError, load_config  # noqa: E402

STEP_DIR = "00c_corners"
DEFAULT_NAMES = ["TT", "FFG", "SSG", "FSG", "SFG"]
# nominal 조건 (TT 위치): Vt shift 0, local / mobility 배율 1
NOMINAL = {**{f"VTMSKEW_{d}": 0 for d in ("PU", "PG", "PD")},
           **{f"VTSLSKEW_{d}": 1 for d in ("PU", "PG", "PD")},
           **{f"MOMSKEW_{d}": 1 for d in ("PU", "PG", "PD")}}


def _ccfg(cfg: Dict[str, Any]) -> Dict[str, Any]:
    c = cfg.get("corners")
    if not c:
        raise SystemExit('설정에 "corners" 항목이 없습니다 (00c_corners.py 맨 위 설명 참고)')
    c = dict(c)
    c.setdefault("names", DEFAULT_NAMES)
    if "TT" not in c["names"]:
        raise SystemExit('corners.names 에 기준인 "TT" 가 있어야 합니다')
    c.setdefault("use_include", True)
    c.setdefault("corner_values", {})
    c.setdefault("values", {})
    c.setdefault("vdd", max(cfg["doe"]["vops"]))
    c.setdefault("temperature_C", 25)
    c.setdefault("deck_out_dir", str(Path(cfg["work_dir"]) / STEP_DIR / "decks"))
    c.setdefault("sim_dirs", [c["deck_out_dir"]])
    r = dict(c.get("result") or {})
    r.setdefault("pattern", "{stem}.md0")
    r.setdefault("pu", "vtsat1_pu")
    r.setdefault("pg", "vtsat1_pg")
    r.setdefault("pd", "vtsat1_pd")
    r.setdefault("unit", "V")
    c["result"] = r
    return c


def temp_tag(t: Optional[float]) -> str:
    """--temp 125 → 'T125', -40 → 'Tm40', 기본(없음) → ''."""
    if t is None:
        return ""
    v = f"{float(t):g}".replace("-", "m").replace(".", "p")
    return f"T{v}"


def deck_name(corner: str, tag: str = "") -> str:
    return f"VTSAT_{tag + '_' if tag else ''}{corner}.in"


def gen(cfg: Dict[str, Any], force: bool) -> None:
    c = _ccfg(cfg)
    if not c.get("template") or not Path(c["template"]).is_file():
        raise SystemExit(f"corners.template 파일이 없습니다: {c.get('template')}")
    text = Path(c["template"]).read_text(errors="replace")
    if c["use_include"]:
        inc = (cfg.get("deck_template") or {}).get("include")
        if not inc or not Path(inc).is_file():
            raise SystemExit(f"deck_template.include 파일이 없습니다: {inc} (안 쓰려면 corners.use_include false)")
        it = Path(inc).read_text(errors="replace")
        text = it + ("" if it.endswith("\n") else "\n") + text
    out = Path(c["deck_out_dir"])
    out.mkdir(parents=True, exist_ok=True)
    base = {k: v for k, v in ((cfg.get("deck_template") or {}).get("values") or {}).items()
            if not k.startswith("_")}
    vdd = float(c["vdd"])
    temp = c["temperature_C"]
    for name in c["names"]:
        v = dict(base)
        v.update(NOMINAL)
        v.update({"VDDA": vdd, "VWL": vdd, "TEMP": temp,
                  "CORNER": c["corner_values"].get(name, name.lower())})
        v.update({k: val for k, val in c["values"].items() if not k.startswith("_")})
        todo = [k for k in tpl_mod.todo_keys(v) if k in tpl_mod.tokens(text)]
        if todo:
            raise SystemExit(f"설정에 아직 \"TODO\" 인 값: {', '.join(todo)}")
        p = out / deck_name(name, c.get("_tag", ""))
        if p.exists() and not force:
            raise SystemExit(f"{p} 가 이미 있습니다. 덮어쓰려면 --force")
        p.write_text(tpl_mod.fill(text, v, vdd, f"corners {name}"))
    print(f"Vtsat 덱 {len(c['names'])}개 → {out}  (corner {c['names']}, {temp} °C, VDD {vdd:g} V)")
    print("시뮬레이션이 끝나면: python vminkit/00c_corners.py --config <설정> extract")


def _value(path: Path, measure: str) -> float:
    cols, order = primesim.parse_mt0_wrapped(path)
    vals = np.asarray(primesim._pick_measure(cols, order, measure), dtype=float)
    vals = vals[np.isfinite(vals)]
    if not len(vals):
        raise ValueError(f"{path.name}: {measure} 값이 없음")
    return float(np.mean(vals))   # MC 가 아니면 한 행


def extract(cfg: Dict[str, Any]) -> None:
    c = _ccfg(cfg)
    r = c["result"]
    scale = 1000.0 if r["unit"] == "V" else 1.0
    if True:  # corner 한 세트 (25 °C)
        vt: Dict[str, Dict[str, float]] = {}
        files: Dict[str, str] = {}
        for name in c["names"]:
            stem = deck_name(name, c.get("_tag", ""))[:-3]
            hits = [h for d in c["sim_dirs"] for h in sorted(Path(d).glob(r["pattern"].format(stem=stem)))]
            if not hits:
                raise SystemExit(f"{name}: 결과 파일이 없습니다 ({r['pattern'].format(stem=stem)}, "
                                 f"찾은 폴더 {c['sim_dirs']})")
            vt[name] = {d: _value(hits[0], r[d]) * scale for d in ("pg", "pd", "pu")}
            files[name] = str(hits[0])
        tt = vt["TT"]
        corners: Dict[str, Dict[str, float]] = {}
        warns: List[str] = []
        for name in c["names"]:
            if name == "TT":
                continue
            dpg = vt[name]["pg"] - tt["pg"]
            dpd = vt[name]["pd"] - tt["pd"]
            cn, sk = (dpg + dpd) / 2, (dpg - dpd) / 2
            pu = abs(vt[name]["pu"]) - abs(tt["pu"])
            corners[name] = {"cn": round(cn, 3), "sk": round(sk, 3), "pu": round(pu, 3)}
            # 이름 규칙: 첫 글자 NFET, 둘째 PFET. F = 빠름(Vt 낮음, 음수), S = 느림(양수)
            if len(name) >= 2 and name[0] in "FS" and name[1] in "FS":
                for lab, val, ch in (("cn", cn, name[0]), ("pu", pu, name[1])):
                    if (ch == "F" and val > 0) or (ch == "S" and val < 0):
                        warns.append(f"{name} 의 {lab} = {val:+.1f} mV 가 이름({ch})과 부호가 반대 "
                                     f"(측정 이름 pu/pg/pd 가 바뀌었거나 부호 규칙 확인 필요)")
        t = c["temperature_C"]
        res = {"node": cfg["node"], "temperature_C": t, "reference": "TT", "source": "Vtsat",
               "vdd": float(c["vdd"]), "unit": "mV", "corners": corners,
               "vtsat_mV": {k: {kk: round(vv, 3) for kk, vv in v.items()} for k, v in vt.items()},
               "files": files, "warnings": warns, "created": time.strftime("%Y-%m-%d %H:%M:%S")}
        out = Path(cfg["work_dir"]) / STEP_DIR / c.get("_tag", "")
        out.mkdir(parents=True, exist_ok=True)
        (out / "corners.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
        write_md(res, cfg, out / "corners.md")
        print(f"{t} °C: " + ", ".join(f"{k} (cn {v['cn']:+.1f}, sk {v['sk']:+.1f}, pu {v['pu']:+.1f})"
                                               for k, v in corners.items()) + f" mV → {out}/corners.json")
        for w in warns:
            print(f"  [주의] {w}")


def write_md(res: Dict[str, Any], cfg: Dict[str, Any], path: Path) -> None:
    r = cfg["doe"]["ranges"]
    lines = [f"# 00c_corners · {res['node']} (fixed corner, {res['temperature_C']} °C)", "",
             f"Vtsat 기준 corner 위치 (TT 대비, mV). VDD {res['vdd']:g} V. read·write 모델 공통 "
             "(cn·pu 축이 25 °C Vt 기준).", "",
             "| corner | PG Vtsat | PD Vtsat | PU Vtsat | cn (NFET Vt shift) | sk (PD,PG skew) | pu (PFET Vt shift) |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    vt = res["vtsat_mV"]
    lines.append(f"| TT | {vt['TT']['pg']:.2f} | {vt['TT']['pd']:.2f} | {vt['TT']['pu']:.2f} | 0 | 0 | 0 |")
    for k, v in res["corners"].items():
        lines.append(f"| {k} | {vt[k]['pg']:.2f} | {vt[k]['pd']:.2f} | {vt[k]['pu']:.2f} | "
                     f"{v['cn']:+.2f} | {v['sk']:+.2f} | {v['pu']:+.2f} |")
    out = [k for k, v in res["corners"].items()
           if not (r["cn"][0] <= v["cn"] <= r["cn"][1] and r["pu"][0] <= v["pu"] <= r["pu"][1]
                   and r["sk"][0] <= v["sk"] <= r["sk"][1])]
    lines += ["", f"학습 범위: cn {r['cn']}, sk {r['sk']}, pu {r['pu']} mV. "
              + (f"**범위 밖 corner: {out}** → 모델이 외삽하므로 doe.ranges 를 넓혀야 한다." if out
                 else "모든 corner 가 학습 범위 안에 있다.")]
    lines += [f"- [주의] {w}" for w in res["warnings"]]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="Global corner → (cn, pu) 오프셋 (Vtsat)")
    ap.add_argument("action", choices=["gen", "extract"])
    ap.add_argument("--config", required=True)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--temp", type=float, default=None,
                    help="이 온도(°C)로 따로 뽑기. 덱 이름과 출력 폴더에 T<온도> 가 붙는다 (예: 125, -40)")
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.config)
    except ConfigError as e:
        raise SystemExit(f"설정 오류: {e}")
    if a.temp is not None:
        cfg.setdefault("corners", {})
        t = int(a.temp) if float(a.temp).is_integer() else a.temp
        cfg["corners"] = dict(cfg["corners"], temperature_C=t, _tag=temp_tag(a.temp))
    if a.action == "gen":
        gen(cfg, a.force)
    else:
        extract(cfg)


if __name__ == "__main__":
    main()
