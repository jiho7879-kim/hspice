"""노드 설정 INI: cell 파일 + PDK 파일 → 모든 단계가 읽는 config.json.

    nodes/
      common.ini                공용 기본값 (template 경로, 측정 이름, OFFSET ...)
      8nm/
        cells/HD.ini  HC.ini    거의 안 바뀌는 cell 설정 (크기, fin 수, 온도, Vop, 공정 변동 범위)
        pdk/LPP_v1.1.ini        자주 바뀌는 PDK 정보 (SPICE_LIB, corner). 파일 이름 = PLATFORM_VERSION

nodes/ 는 두 곳에서 찾는다: 현재 작업 폴더의 nodes/ 와 공용 폴더(이 코드가 있는 vminkit 폴더)의 nodes/.
같은 이름의 파일이 양쪽에 있으면 작업 폴더 것을 쓴다.

값의 우선순위 (뒤에 오는 것이 덮는다):
  프로그램 기본값 < 공용 common.ini < 작업 폴더 common.ini < cell 파일 < PDK 파일 < PDK 파일의 [HD], [HD.PU] ...

실행 대상은 "8nm/HD/LPP_v1.1" 로 적는다. 결과는 현재 작업 폴더의 work/8nm/HD/LPP_v1.1/ 이고,
그 안의 config.json 에 합쳐진 최종값을 저장한다. 이미 저장된 값과 INI 가 달라졌으면 다른 항목을 보여 주고 멈춘다.

경로 규칙: INI 에 적는 입력 파일(template)은 상대경로면 그 INI 파일이 있는 폴더 기준,
출력(work/, DECK_DIR)은 상대경로면 현재 작업 폴더 기준.
"""
from __future__ import annotations

import configparser
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from . import template as tpl_mod

KIT = Path(__file__).resolve().parent.parent
CONFIG_NAME = "config.json"
DEVS = ("PU", "PG", "PD")
NAME_RE = re.compile(r"^[^\s/\\:*?\"<>|\[\]]+$")
NUM_RE = re.compile(r"^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$")

Flat = Dict[Tuple[str, str], str]          # (section, key) → 적힌 그대로의 값


class NodeConfError(ValueError):
    pass


class Target(NamedTuple):
    node: str
    cell: str
    pdk: str

    @property
    def spec(self) -> str:
        return "/".join(self)


# ---------------------------------------------------------------------------
# 기본값과 새 파일 양식 (양식이 곧 기본값이라 둘이 어긋나지 않는다)
# ---------------------------------------------------------------------------
COMMON_TEXT = """# 공용 기본값. 모든 node / cell / PDK 에 적용되고, cell·PDK 파일에 같은 항목을 적으면 그 값이 이긴다.
# '#' 뒤는 설명. 경로가 상대경로면 이 파일이 있는 폴더 기준.

[TEMPLATE]
# 덱 template 파일. INCLUDE = include.param.tpl, VTSAT 은 corner 위치용 (없으면 비워 둔다)
INCLUDE = TODO
READ = TODO
WRITE = TODO
VTSAT =

[MEASURE]
# 결과 파일에서 읽을 측정 이름과 결과 파일 이름 ({stem} = 덱 이름)
READ = snmr_diagonal
READ_FILE = {stem}.md0
READ_METRIC = SNMR
WRITE = bwrm_min
WRITE_FILE = {stem}.mt0
WRITE_METRIC = Vtrip

[TARGET]
# 수율 목표
ARRAY_MB = 128
YIELD = 0.99

[DECK]
# Vop 당 덱 수 (줄이면 앞에서부터 N개)
N_COND = 2000
# 덱과 시뮬레이션 결과를 다른 디스크에 둘 때만 적는다 (비우면 work/<node>/<cell>/<PDK>/ 아래)
DECK_DIR =

[CORNER]
# Vtsat 을 뽑는 전압 V (비우면 가장 높은 Vop)
VTSAT_VDD =
VTSAT_TEMP = 25

[VALUES]
# template 의 #이름# 에 그대로 들어가는 값. =VOP 는 그 덱의 Vop
ARE_YOU_MONTE = 1
MONTE_EVENT = 5000
VSSA = 0
VBL = =VOP
VPW = 0
TONSKEW = 0
TOPSKEW = 0
SZOFFSET_PUW = 0
SZOFFSET_PUL = 0
SZOFFSET_PGW = 0
SZOFFSET_PGL = 0
SZOFFSET_PDW = 0
SZOFFSET_PDL = 0
OFFSET_TEMP = 0
OFFSET_VDDA = 0
OFFSET_VTMSKEW_PU = 0
OFFSET_VTMSKEW_PG = 0
OFFSET_VTMSKEW_PD = 0
OFFSET_VTSLSKEW_PU = 0
OFFSET_VTSLSKEW_PG = 0
OFFSET_VTSLSKEW_PD = 0
VTSGSKEW_PU = 1
VTSGSKEW_PG = 1
VTSGSKEW_PD = 1
OFFSET_VTSGSKEW_PU = 0
OFFSET_VTSGSKEW_PG = 0
OFFSET_VTSGSKEW_PD = 0
OFFSET_MOMSKEW_PU = 0
OFFSET_MOMSKEW_PG = 0
OFFSET_MOMSKEW_PD = 0

[VALUES.VTSAT]
# Vtsat 덱에서만 다른 값
ARE_YOU_MONTE = 0
TR_DELTAL_PU_NM = 0
TR_DELTAL_PG_NM = 0
TR_DELTAL_PD_NM = 0
"""

CELL_TEXT = """# cell 설정: 크기, fin 수, 온도, Vop, 공정 변동 범위. PDK 가 바뀌어도 이 파일은 그대로 쓴다.
# '#' 뒤는 설명. TODO 를 모두 채운다.

[CONDITION]
# 온도 (°C)
READ_TEMP = 125
WRITE_TEMP = -40
# 시뮬레이션할 Vop (V)
VOP = 0.4, 0.5, 0.6, 0.7, 0.8

[VARIATION]
# 공정 변동 범위: 최소, 최대
# Vt shift (mV). PGPD_VT_SKEW 는 PG 와 PD 차이의 절반
NFET_VT = -60, 60
PFET_VT = -60, 60
PGPD_VT_SKEW = -20, 20
# 배율 (1 = 모델 그대로)
LOCAL = 0.7, 1.3
MOBILITY = 0.7, 1.3
PGPD_LOCAL_SKEW = -0.075, 0.075
PGPD_MOBILITY_SKEW = -0.075, 0.075
# assist: WL 전압 / Vop 비율, CPL (%). 안 쓰면 OFF
WL_RATIO = 0.8, 1.0
CPL = 0, 20

# 트랜지스터. 아래 이름 말고 template 의 다른 #이름# 도 그대로 적을 수 있다
[PU]
MODEL = TODO
W = TODO
L = TODO
NFIN = TODO

[PG]
MODEL = TODO
W = TODO
L = TODO
NFIN = TODO
PGR_NFIN = TODO

[PD]
MODEL = TODO
W = TODO
L = TODO
NFIN = TODO
PDR_NFIN = TODO
"""

PDK_TEXT = """# PDK 설정. 파일 이름은 <PLATFORM>_<VERSION>.ini. PDK 가 바뀌면 이 파일만 새로 만든다.

[PDK]
PLATFORM = TODO
VERSION = TODO
SPICE_LIB = TODO
CORNER = TODO
GLOBAL = TODO
LOCAL_RDF = TODO
LOCAL_GEO = TODO

# 특정 cell 만 다를 때: [cell] 또는 [cell.트랜지스터] 로 그 값만 적는다. 예:
# [ULL]
# SPICE_LIB = /pdk/ull.lib
# [ULL.PU]
# MODEL = pch_ull
"""

# INI 이름 → doe.ranges 의 축 이름
RANGE_KEYS = {"NFET_VT": "cn", "PFET_VT": "pu", "PGPD_VT_SKEW": "sk", "LOCAL": "loc", "MOBILITY": "mom",
              "PGPD_LOCAL_SKEW": "l_sk", "PGPD_MOBILITY_SKEW": "m_sk"}
KNOWN = {
    "TEMPLATE": {"INCLUDE", "READ", "WRITE", "VTSAT"},
    "MEASURE": {"READ", "READ_FILE", "READ_METRIC", "WRITE", "WRITE_FILE", "WRITE_METRIC"},
    "TARGET": {"ARRAY_MB", "YIELD", "Z"},
    "DECK": {"N_COND", "DECK_DIR"},
    "CORNER": {"VTSAT_VDD", "VTSAT_TEMP"},
    "CONDITION": {"READ_TEMP", "WRITE_TEMP", "VOP", "MODES"},
    "VARIATION": set(RANGE_KEYS) | {"WL_RATIO", "CPL"},
}
# 아무 이름이나 받는 section (template 의 #이름#). ADVANCED 는 config 의 점 경로 = JSON 값
FREE = {"PDK", "PU", "PG", "PD", "VALUES", "VALUES.READ", "VALUES.WRITE", "VALUES.VTSAT", "ADVANCED"}
SECTIONS = set(KNOWN) | FREE


def _short(dev: str) -> Dict[str, Tuple[str, ...]]:
    return {"MODEL": (f"SPICE_MODEL_{dev}1", f"SPICE_MODEL_{dev}2"), "MODEL1": (f"SPICE_MODEL_{dev}1",),
            "MODEL2": (f"SPICE_MODEL_{dev}2",), "W": (f"{dev}_W",), "L": (f"{dev}_L",), "NFIN": (f"NFIN_{dev}",)}


def _where(var: str) -> str:
    """template 변수 이름 → 적을 곳 (빠진 값 안내용)."""
    for d in DEVS:
        for k, vs in _short(d).items():
            if var in vs and k in ("MODEL", "W", "L", "NFIN"):
                return f"cell 파일 [{d}] {k}"
    if var == "PGR_NFIN":
        return "cell 파일 [PG] PGR_NFIN"
    if var == "PDR_NFIN":
        return "cell 파일 [PD] PDR_NFIN"
    if var in ("SPICE_LIB", "CORNER", "GLOBAL", "LOCAL_RDF", "LOCAL_GEO"):
        return f"PDK 파일 [PDK] {var}"
    return f"common.ini [VALUES] {var}"


# ---------------------------------------------------------------------------
# INI 읽기
# ---------------------------------------------------------------------------
def parse_text(text: str, src: str) -> Flat:
    p = configparser.ConfigParser(delimiters=("=",), comment_prefixes=("#", ";"), inline_comment_prefixes=("#",),
                                  interpolation=None, strict=True, default_section="\0")
    p.optionxform = str  # type: ignore[assignment,method-assign]
    try:
        # 앞 공백을 지운다: configparser 는 들여쓴 줄을 앞 값의 이어짐으로 읽어서 값이 조용히 섞인다
        p.read_string("\n".join(ln.strip() for ln in text.splitlines()), source=src)
    except configparser.DuplicateOptionError as e:
        raise NodeConfError(f"{src} {e.lineno}행: [{e.section}] {e.option} 이 두 번 있습니다")
    except configparser.DuplicateSectionError as e:
        raise NodeConfError(f"{src} {e.lineno}행: [{e.section}] 이 두 번 있습니다")
    except configparser.MissingSectionHeaderError as e:
        raise NodeConfError(f"{src} {e.lineno}행: 첫 항목 위에 [이름] 줄이 있어야 합니다")
    except configparser.ParsingError as e:
        raise NodeConfError(f"{src}: '이름 = 값' 형식이 아닌 줄: "
                            + ", ".join(f"{n}행 {str(s).strip()}" for n, s in e.errors))
    out: Flat = {}
    for sec in p.sections():
        for k, v in p.items(sec):
            out[(sec.strip(), k.strip())] = (v or "").strip()
    return out


def read_text(path: Path) -> str:
    for enc in ("utf-8-sig", "cp949"):       # cp949: 윈도우 메모장에서 저장한 한글 주석
        try:
            return path.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
        except OSError as e:
            raise NodeConfError(f"{path} 를 읽지 못했습니다: {e}")
    raise NodeConfError(f"{path}: 글자 인코딩을 읽지 못했습니다 (UTF-8 로 저장하세요)")


def read_ini(path: Path) -> Flat:
    return parse_text(read_text(path), str(path))


def read_layer(path: Path) -> Flat:
    """공용 / cell 파일 하나를 검사 없이 (이름 정리, template 경로는 절대경로로)."""
    return _check_layer(read_ini(path), str(path), [])


def _check_layer(flat: Flat, src: str, errs: List[str]) -> Flat:
    """section / 항목 이름 검사. 상대경로 template 은 이 파일 폴더 기준 절대경로로."""
    out: Flat = {}
    for (sec, k), v in flat.items():
        S = sec.upper()
        if S not in SECTIONS:
            errs.append(f"{src}: 모르는 [{sec}] (쓸 수 있는 이름: {', '.join(sorted(SECTIONS))})")
            continue
        if S in KNOWN:
            k = k.upper()
            if k not in KNOWN[S]:
                errs.append(f"{src}: [{sec}] 에 모르는 항목 {k} (쓸 수 있는 항목: {', '.join(sorted(KNOWN[S]))})")
                continue
        if S == "TEMPLATE" and v and v.upper() != "TODO":
            p = Path(os.path.expandvars(v)).expanduser()
            v = str(p if p.is_absolute() else Path(os.path.normpath(Path(src).parent / p)))
        out[(S, k)] = v
    return out


# ---------------------------------------------------------------------------
# 파일 찾기
# ---------------------------------------------------------------------------
def shared_root() -> Path:
    """공용 폴더 (nodes/, models/ 가 있는 곳). 기본은 이 코드 폴더, 환경변수 VMINKIT_SHARED 로 바꿀 수 있다."""
    e = os.environ.get("VMINKIT_SHARED")
    return Path(e).expanduser() if e else KIT


def node_roots(cwd: Optional[Path] = None) -> List[Tuple[str, Path]]:
    """[(표시 이름, nodes 폴더)]. 앞의 것이 우선."""
    mine = (Path(cwd) if cwd else Path.cwd()) / "nodes"
    sh = shared_root() / "nodes"
    out = [("내 폴더", mine)]
    if mine.resolve() != sh.resolve():
        out.append(("공용", sh))
    return out


def list_nodes(cwd: Optional[Path] = None) -> List[str]:
    names = {d.name for _, r in node_roots(cwd) if r.is_dir() for d in r.iterdir()
             if (d / "cells").is_dir() or (d / "pdk").is_dir()}
    return sorted(names, key=natural)


def list_files(node: str, kind: str, cwd: Optional[Path] = None) -> Dict[str, Tuple[str, Path]]:
    """kind = 'cells' | 'pdk' → {이름: (내 폴더 / 공용, 경로)}."""
    out: Dict[str, Tuple[str, Path]] = {}
    for lab, r in node_roots(cwd):
        for p in sorted((r / node / kind).glob("*.ini")):
            out.setdefault(p.stem, (lab, p))
    return dict(sorted(out.items(), key=lambda kv: natural(kv[0])))


def natural(s: str) -> List[Any]:
    """v1.10 > v1.9 가 되는 정렬 key."""
    return [(1, int(x), "") if x.isdigit() else (0, 0, x.lower()) for x in re.split(r"(\d+)", s) if x]


def parse_spec(s: str) -> Optional[Target]:
    parts = str(s).strip().strip("/").split("/")
    if len(parts) == 3 and all(NAME_RE.match(x) and x not in (".", "..") for x in parts):
        return Target(*parts)
    return None


def work_dir(t: Target, cwd: Optional[Path] = None) -> Path:
    return (Path(cwd) if cwd else Path.cwd()) / "work" / t.node / t.cell / t.pdk


# ---------------------------------------------------------------------------
# 합치기 → config
# ---------------------------------------------------------------------------
def merge(t: Target, cwd: Optional[Path] = None) -> Tuple[Flat, List[str], List[str]]:
    """→ (합친 값, 읽은 파일들, 오류들)."""
    errs: List[str] = []
    flat = _check_layer(parse_text(COMMON_TEXT, "기본값"), "기본값", errs)
    cell_defaults = parse_text(CELL_TEXT, "기본값")
    flat.update({k: v for k, v in cell_defaults.items() if v != "TODO"})
    srcs: List[str] = []

    def add(p: Path) -> None:
        flat.update(_check_layer(read_ini(p), str(p), errs))
        srcs.append(str(p))
    for _, r in reversed(node_roots(cwd)):
        if (r / "common.ini").is_file():
            add(r / "common.ini")
    cells, pdks = list_files(t.node, "cells", cwd), list_files(t.node, "pdk", cwd)
    if t.cell not in cells:
        raise NodeConfError(f"cell 파일이 없습니다: nodes/{t.node}/cells/{t.cell}.ini (있는 cell: {', '.join(cells) or '없음'})")
    if t.pdk not in pdks:
        raise NodeConfError(f"PDK 파일이 없습니다: nodes/{t.node}/pdk/{t.pdk}.ini (있는 PDK: {', '.join(pdks) or '없음'})")
    add(cells[t.cell][1])

    pp = pdks[t.pdk][1]
    raw = read_ini(pp)
    srcs.append(str(pp))
    base: Flat = {}
    over: Flat = {}
    for (sec, k), v in raw.items():
        if sec.upper() in SECTIONS:
            base[(sec, k)] = v
            continue
        head, _, tail = sec.partition(".")
        if head not in cells:
            errs.append(f"{pp}: [{sec}] 의 '{head}' 는 cell 이름이 아닙니다 (있는 cell: {', '.join(cells)})")
        elif head == t.cell:
            over[(tail or "PDK", k)] = v
    flat.update(_check_layer(base, str(pp), errs))
    over = _check_layer(over, str(pp), errs)
    # [HD.PU] MODEL 은 cell 파일이 MODEL1 / MODEL2 로 나눠 적었어도 둘 다 바꾼다
    for d in DEVS:
        if (d, "MODEL") in over:
            for k in ("MODEL1", "MODEL2"):
                flat.pop((d, k), None)
    flat.update(over)

    want = f"{flat.get(('PDK', 'PLATFORM'), '')}_{flat.get(('PDK', 'VERSION'), '')}"
    if want != t.pdk:
        errs.append(f"{pp}: 파일 이름은 <PLATFORM>_<VERSION>.ini 여야 합니다. 안에 적힌 값은 {want} 입니다 "
                    "(PDK 를 복사한 뒤 VERSION 을 안 바꿨는지 확인)")
    return flat, srcs, errs


def _num(s: str) -> Any:
    f = float(s)
    return int(s) if re.match(r"^[-+]?\d+$", s) else f


class _Get:
    def __init__(self, flat: Flat, errs: List[str]) -> None:
        self.flat, self.errs = flat, errs

    def s(self, sec: str, k: str) -> str:
        return self.flat.get((sec, k), "")

    def num(self, sec: str, k: str, default: Any = None) -> Any:
        v = self.s(sec, k)
        if not v:
            if default is None:
                self.errs.append(f"[{sec}] {k} 가 비어 있습니다")
            return default
        if not NUM_RE.match(v):
            self.errs.append(f"[{sec}] {k} = {v} : 숫자가 아닙니다")
            return default
        return _num(v)

    def nums(self, sec: str, k: str) -> List[Any]:
        xs = [x.strip() for x in self.s(sec, k).split(",") if x.strip()]
        if not xs or not all(NUM_RE.match(x) for x in xs):
            self.errs.append(f"[{sec}] {k} = {self.s(sec, k)} : 쉼표로 나눈 숫자여야 합니다")
            return []
        return [_num(x) for x in xs]

    def rng(self, sec: str, k: str) -> Optional[List[float]]:
        if self.s(sec, k).upper() in ("OFF", "NONE", ""):
            return None
        xs = self.nums(sec, k)
        if xs and (len(xs) != 2 or xs[0] > xs[1]):
            self.errs.append(f"[{sec}] {k} = {self.s(sec, k)} : '최소, 최대' 두 숫자여야 합니다")
            return None
        return [float(x) for x in xs] if xs else None


def _values(flat: Flat, errs: List[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for (sec, k), v in flat.items():
        if sec == "VALUES" and v:
            out[k] = v
    for (sec, k), v in flat.items():
        if sec == "PDK" and k not in ("PLATFORM", "VERSION") and v:
            out[k] = v
    for d in DEVS:
        short = _short(d)
        # MODEL 을 먼저 넣고 MODEL1 / MODEL2 가 덮는다
        for (sec, k), v in sorted(((kk, vv) for kk, vv in flat.items() if kk[0] == d),
                                  key=lambda x: x[0][1] in ("MODEL1", "MODEL2")):
            if not v:
                continue
            ku = k.upper()
            if ku in ("W", "L", "NFIN") and v.upper() != "TODO" and not re.match(r"^[-+.\d]", v):
                errs.append(f"[{d}] {k} = {v} : 숫자가 아닙니다")
            for name in short.get(ku, (k,)):
                out[name] = v
    # 정수는 숫자로 (다른 단계가 MC 횟수 등을 숫자로 읽는다). 소수는 적힌 그대로 덱에 들어가게 글자로 둔다
    return {k: int(v) if re.match(r"^-?(0|[1-9]\d*)$", v) else v for k, v in out.items()}


def _set_path(cfg: Dict[str, Any], dotted: str, val: Any) -> None:
    ks = dotted.split(".")
    d = cfg
    for k in ks[:-1]:
        if not isinstance(d.get(k), dict):
            d[k] = {}
        d = d[k]
    d[ks[-1]] = val


def build(t: Target, flat: Flat, wd: Path, errs: List[str], cwd: Optional[Path] = None) -> Dict[str, Any]:
    g = _Get(flat, errs)
    vals = _values(flat, errs)
    bad = tpl_mod.conflicting(vals)
    if bad:
        errs.append(f"{', '.join(bad)} 는 덱마다 자동으로 채우는 값이라 INI 에서 빼야 합니다")
    ranges = {ax: r for k, ax in RANGE_KEYS.items() for r in [g.rng("VARIATION", k)] if r is not None}
    for k, ax in RANGE_KEYS.items():
        if ax not in ranges and g.s("VARIATION", k).upper() in ("", "OFF", "NONE"):
            errs.append(f"[VARIATION] {k} 에 '최소, 최대' 를 적으세요 (변동을 안 줄 때는 같은 값 두 개)")
    dd = g.s("DECK", "DECK_DIR")
    droot = None
    if dd:
        p = Path(os.path.expandvars(dd)).expanduser()
        droot = (p if p.is_absolute() else (Path(cwd) if cwd else Path.cwd()) / p) / t.node / t.cell / t.pdk
    modes: Dict[str, Any] = {}
    use = [x.strip().lower() for x in (g.s("CONDITION", "MODES") or "read, write").split(",") if x.strip()]
    if not use or any(m not in ("read", "write") for m in use):
        errs.append("[CONDITION] MODES 는 read, write 중에서 적습니다")
        use = [m for m in use if m in ("read", "write")]
    for m in use:
        M = m.upper()
        temp = g.num("CONDITION", f"{M}_TEMP")
        d = str(droot / m) if droot else str(wd / "00_gen_decks" / m)
        v = {k: x for (sec, k), x in flat.items() if sec == f"VALUES.{M}" and x}
        v.setdefault("TEMP", temp)
        modes[m] = {"metric": g.s("MEASURE", f"{M}_METRIC"), "temperature_C": temp,
                    "template": g.s("TEMPLATE", M) or None, "values": v,
                    "deck_name": "{metric}_{prefix}-{no}_{vop}V.in",
                    "deck_out_dir": d, "sim_dirs": [d],
                    "result": {"type": "single", "pattern": g.s("MEASURE", f"{M}_FILE"),
                               "measure": g.s("MEASURE", M)},
                    "value_unit": "V", "snm_floor_mV": 0.0 if m == "read" else None}
    yt = ({"z": g.num("TARGET", "Z")} if g.s("TARGET", "Z")
          else {"array_mb": g.num("TARGET", "ARRAY_MB"), "yield": g.num("TARGET", "YIELD")})
    cdir = str(droot / "vtsat") if droot else str(wd / "00c_corners" / "decks")
    corners: Dict[str, Any] = {
        "template": g.s("TEMPLATE", "VTSAT") or None, "use_include": True,
        "names": ["TT", "FFG", "SSG", "FSG", "SFG"],
        "values": {k: x for (sec, k), x in flat.items() if sec == "VALUES.VTSAT" and x},
        "deck_out_dir": cdir, "sim_dirs": [cdir],
        "result": {"pattern": "{stem}.md0", "pu": "vtsat1_pu", "pg": "vtsat1_pg", "pd": "vtsat1_pd", "unit": "V"},
        "temperature_C": g.num("CORNER", "VTSAT_TEMP", 25)}
    if g.s("CORNER", "VTSAT_VDD"):
        corners["vdd"] = g.num("CORNER", "VTSAT_VDD")
    cfg: Dict[str, Any] = {
        "node": f"{t.node} {t.cell} {t.pdk}",
        "target": {"node": t.node, "cell": t.cell, "pdk": t.pdk,
                   "platform": g.s("PDK", "PLATFORM"), "version": g.s("PDK", "VERSION")},
        "work_dir": str(wd), "yield_target": yt, "deck": {"pattern": "*.in", "vth_unit": "V"},
        "doe": {"n_cond": g.num("DECK", "N_COND"), "vops": [float(x) for x in g.nums("CONDITION", "VOP")],
                "ranges": ranges, "wl_ratio": {"range": g.rng("VARIATION", "WL_RATIO")},
                "cpl": {"range": g.rng("VARIATION", "CPL")}},
        "deck_template": {"include": g.s("TEMPLATE", "INCLUDE") or None, "values": vals},
        "modes": modes, "corners": corners,
        "corner_mc": {"corners": ["FSG", "SFG"], "n_points": 10, "seed": 2031}}
    if droot:
        cfg["corner_mc"]["deck_out_dir"] = {m: str(droot / f"corner_mc_{m}") for m in use}
        cfg["corner_mc"]["sim_dirs"] = {m: [str(droot / f"corner_mc_{m}")] for m in use}
    for (sec, k), v in flat.items():
        if sec == "ADVANCED" and v:
            try:
                _set_path(cfg, k, json.loads(v))
            except ValueError:
                errs.append(f"[ADVANCED] {k} = {v} : JSON 값이 아닙니다 (글자는 큰따옴표로)")
    return cfg


def _lib_exists(v: str) -> bool:
    s = v.strip().strip("\"'")
    return "$" in s or Path(s).is_file() or (not s.startswith("/") and Path("/" + s).is_file())


def validate(cfg: Dict[str, Any], errs: List[str]) -> None:
    """덱을 만들기 전에 빠진 값과 없는 파일을 한꺼번에 찾는다."""
    vals = cfg["deck_template"]["values"]
    texts: Dict[str, str] = {}
    files = [("[TEMPLATE] INCLUDE", cfg["deck_template"]["include"], "inc")]
    files += [(f"[TEMPLATE] {m.upper()}", mm["template"], m) for m, mm in cfg["modes"].items()]
    if cfg["corners"]["template"]:
        files.append(("[TEMPLATE] VTSAT", cfg["corners"]["template"], "vtsat"))
    for lab, p, key in files:
        if not p or str(p).upper() == "TODO":
            errs.append(f"common.ini {lab} 가 비어 있습니다 (template 파일 경로)")
        elif not Path(p).is_file():
            errs.append(f"{lab} 파일이 없습니다: {p}")
        else:
            texts[key] = Path(p).read_text(encoding="utf-8", errors="replace")
    need: Dict[str, None] = {}
    auto = set(tpl_mod.AUTO_KEYS) | {"TEMP"}
    for key, tx in texts.items():
        mv = (cfg["modes"][key]["values"] if key in cfg["modes"]
              else cfg["corners"]["values"] if key == "vtsat" else {})
        for name in sorted(tpl_mod.tokens(tx)):
            v = mv.get(name, vals.get(name))
            if name not in auto and (v is None or str(v).strip().upper() == "TODO"):
                need[name] = None
    if "inc" not in texts:        # template 을 못 읽어도 기본 항목은 검사한다
        for name in ["SPICE_LIB"] + [x for d in DEVS for k in ("MODEL", "W", "L", "NFIN") for x in _short(d)[k][:1]]:
            if str(vals.get(name, "TODO")).strip().upper() == "TODO":
                need[name] = None
    seen = set()
    for name in need:
        w = _where(name)
        if w not in seen:
            seen.add(w)
            errs.append(f"{w} 를 채우세요")
    lib = str(vals.get("SPICE_LIB", ""))
    if lib and lib.upper() != "TODO" and not _lib_exists(lib):
        errs.append(f"[PDK] SPICE_LIB 파일이 없습니다: {lib}")


# ---------------------------------------------------------------------------
# 저장된 config.json 과 비교
# ---------------------------------------------------------------------------
def _same(a: Optional[str], b: Optional[str]) -> bool:
    if (a or "") == (b or ""):
        return True
    xa, xb = [x.strip() for x in (a or "").split(",")], [x.strip() for x in (b or "").split(",")]
    return len(xa) == len(xb) and all(x == y or (NUM_RE.match(x) and NUM_RE.match(y) and float(x) == float(y))
                                      for x, y in zip(xa, xb))


def diff(old: Dict[str, str], new: Dict[str, str]) -> List[str]:
    out = []
    for k in sorted(set(old) | set(new)):
        if not _same(old.get(k), new.get(k)):
            sec, _, key = k.partition("|")
            out.append(f"[{sec}] {key}: {old.get(k) or '(없음)'} → {new.get(k) or '(없음)'}")
    return out


def has_outputs(wd: Path, cfg: Dict[str, Any]) -> bool:
    """이 설정으로 만든 덱이나 결과가 이미 있는가."""
    dirs = [Path(m["deck_out_dir"]) for m in cfg.get("modes", {}).values() if m.get("deck_out_dir")]
    dirs.append(Path((cfg.get("corners") or {}).get("deck_out_dir") or wd / "00c_corners" / "decks"))
    if any(d.is_dir() and next(d.iterdir(), None) is not None for d in dirs):
        return True
    return any((wd / s).is_dir() for s in ("01_extract", "02_train", "00d_corner_mc"))


class Changed(NodeConfError):
    """이미 덱·결과가 있는데 INI 가 바뀜."""

    def __init__(self, t: Target, items: List[str]) -> None:
        self.items = items
        super().__init__(
            f"{t.spec}: 덱이나 결과를 만든 뒤에 INI 값이 바뀌었습니다.\n    " + "\n    ".join(items)
            + "\n  다른 설정의 결과가 섞이지 않도록 멈춥니다. 셋 중 하나를 고르세요.\n"
            "    - INI 를 원래 값으로 되돌린다\n"
            "    - 새 버전 이름의 PDK 파일을 만들어 따로 돌린다 (예전 결과는 그대로 남음)\n"
            "    - 바뀐 값을 그대로 쓴다: start.py 에서 이 대상을 고르고 '바뀐 값으로 계속' 선택")


def prepare(t: Target, cwd: Optional[Path] = None, accept: bool = False) -> Path:
    """INI 를 합쳐 work/<node>/<cell>/<PDK>/config.json 을 쓰고 그 경로를 돌려준다."""
    wd = work_dir(t, cwd)
    path = wd / CONFIG_NAME
    flat, srcs, errs = merge(t, cwd)
    cfg = build(t, flat, wd, errs, cwd)
    ini = {f"{s}|{k}": v for (s, k), v in sorted(flat.items()) if v}
    old = None
    if path.is_file():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            old = None
    if old is not None and not errs:
        ch = diff(old.get("ini") or {}, ini)
        if not ch:
            return path
        if not accept and has_outputs(wd, old):
            raise Changed(t, ch)
    validate(cfg, errs)
    if errs:
        raise NodeConfError(f"{t.spec}: 고칠 항목 {len(errs)}개\n    - " + "\n    - ".join(errs))
    out = {"_comment": "INI 에서 자동으로 만든 최종 적용값. 직접 고치지 말고 INI 를 고친다.",
           "generated": {"from": srcs, "at": time.strftime("%Y-%m-%d %H:%M:%S")}, "ini": ini}
    out.update(cfg)
    wd.mkdir(parents=True, exist_ok=True)
    if old is not None and has_outputs(wd, old):      # 예전 값도 남긴다
        path.replace(wd / f"config_{time.strftime('%Y%m%d_%H%M%S')}.json")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return path


def saved_config(spec: str, cwd: Optional[Path] = None) -> Optional[Path]:
    """검사 없이, 이미 저장된 config.json 만 찾는다 (GUI 처럼 결과를 보기만 할 때)."""
    t = parse_spec(spec)
    p = work_dir(t, cwd) / CONFIG_NAME if t else None
    return p if p and p.is_file() else None


# ---------------------------------------------------------------------------
# 파일 만들기 / 고치기 (주석은 그대로 둔다)
# ---------------------------------------------------------------------------
def set_value(text: str, section: str, key: str, value: Any) -> str:
    """[section] 의 key 값만 바꾼다. 없으면 그 section 끝에 넣는다 (section 이 없으면 맨 끝에)."""
    lines = text.splitlines()
    cur, last = None, None
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith("[") and "]" in s:
            cur = s[1:s.index("]")].strip()
            if cur == section:
                last = i
        elif cur == section and s and not s.startswith(("#", ";")):
            last = i
            if s.split("=", 1)[0].strip() == key:
                c = re.search(r"\s+#.*$", ln.split("=", 1)[1]) if "=" in ln else None
                lines[i] = f"{key} = {value}" + (c.group(0) if c else "")
                return "\n".join(lines) + "\n"
    if last is None:
        lines += ["", f"[{section}]", f"{key} = {value}"]
    else:
        lines.insert(last + 1, f"{key} = {value}")
    return "\n".join(lines) + "\n"


def make_text(base: str, values: Dict[Tuple[str, str], Any]) -> str:
    for (s, k), v in values.items():
        base = set_value(base, s, k, v)
    return base


# ---------------------------------------------------------------------------
# 기존 JSON 설정 → INI
# ---------------------------------------------------------------------------
def from_json(path: Path, cell: str, platform: str, version: str) -> Tuple[str, str, str, List[str]]:
    """→ (common.ini, cell ini, pdk ini 내용, 알릴 것들). JSON 과 같은 값이 나오도록 만든다."""
    from .config import load_config
    raw = load_config(path)

    def clean(o: Any) -> Any:
        if isinstance(o, dict):
            return {k: clean(v) for k, v in o.items() if not str(k).startswith("_")}
        return o
    cfg = clean(raw)
    odd = [m for m in cfg["modes"] if m not in ("read", "write")]
    if odd:
        raise NodeConfError(f"mode 이름이 read / write 가 아니라서 자동으로 바꿀 수 없습니다: {odd}")
    f = tpl_mod._fmt
    com: Dict[Tuple[str, str], Any] = {}
    cel: Dict[Tuple[str, str], Any] = {}
    pdk: Dict[Tuple[str, str], Any] = {("PDK", "PLATFORM"): platform, ("PDK", "VERSION"): version}
    notes: List[str] = []

    def absp(p: Any) -> str:
        return str(Path(p).expanduser().resolve()) if p else ""
    dt = cfg.get("deck_template") or {}
    com[("TEMPLATE", "INCLUDE")] = absp(dt.get("include"))
    for m, mm in cfg["modes"].items():
        M = m.upper()
        com[("TEMPLATE", M)] = absp(mm.get("template"))
        com[("MEASURE", f"{M}_METRIC")] = mm["metric"]
        if mm["result"]["type"] == "single":
            com[("MEASURE", M)] = mm["result"].get("measure") or ""
            com[("MEASURE", f"{M}_FILE")] = mm["result"]["pattern"]
        t = mm.get("temperature_C")
        if t is None:
            t = (mm.get("values") or {}).get("TEMP")
        if t is not None:
            cel[("CONDITION", f"{M}_TEMP")] = f(t)
        for k, v in (mm.get("values") or {}).items():
            if not (k == "TEMP" and f(v) == f(t)):
                com[(f"VALUES.{M}", k)] = f(v)
    if len(cfg["modes"]) < 2:
        cel[("CONDITION", "MODES")] = ", ".join(cfg["modes"])
        for M in ("READ", "WRITE"):
            if M.lower() not in cfg["modes"]:
                com[("TEMPLATE", M)] = ""
    yt = cfg["yield_target"]
    if yt.get("z") is not None:
        com[("TARGET", "Z")] = f(yt["z"])
    else:
        com[("TARGET", "ARRAY_MB")], com[("TARGET", "YIELD")] = f(yt["array_mb"]), f(yt["yield"])
    com[("DECK", "N_COND")] = f(cfg["doe"]["n_cond"])
    c = cfg.get("corners") or {}
    com[("TEMPLATE", "VTSAT")] = absp(c.get("template"))
    if c.get("vdd") is not None:
        com[("CORNER", "VTSAT_VDD")] = f(c["vdd"])
    com[("CORNER", "VTSAT_TEMP")] = f(c.get("temperature_C", 25))
    for k, v in (c.get("values") or {}).items():
        com[("VALUES.VTSAT", k)] = f(v)
    doe = cfg["doe"]
    cel[("CONDITION", "VOP")] = ", ".join(f(v) for v in doe["vops"])
    for k, ax in RANGE_KEYS.items():
        cel[("VARIATION", k)] = ", ".join(f(v) for v in doe["ranges"][ax])
    for k, ax in (("WL_RATIO", "wl_ratio"), ("CPL", "cpl")):
        r = (doe.get(ax) or {}).get("range")
        cel[("VARIATION", k)] = ", ".join(f(v) for v in r) if r else "OFF"
    vals = dict(dt.get("values") or {})
    for d in DEVS:
        a, b = vals.pop(f"SPICE_MODEL_{d}1", None), vals.pop(f"SPICE_MODEL_{d}2", None)
        if a is not None and (b is None or a == b):
            cel[(d, "MODEL")] = f(a)
        else:
            for n, v in (("MODEL1", a), ("MODEL2", b)):
                if v is not None:
                    cel[(d, n)] = f(v)
        for k in ("W", "L", "NFIN"):
            v = vals.pop(_short(d)[k][0], None)
            if v is not None:
                cel[(d, k)] = f(v)
    for d, k in (("PG", "PGR_NFIN"), ("PD", "PDR_NFIN")):
        if k in vals:
            cel[(d, k)] = f(vals.pop(k))
    for k in ("SPICE_LIB", "CORNER", "GLOBAL", "LOCAL_RDF", "LOCAL_GEO"):
        if k in vals:
            pdk[("PDK", k)] = f(vals.pop(k))
    for k, v in vals.items():
        com[("VALUES", k)] = f(v)

    # 위 항목으로 표현하지 못한 값은 [ADVANCED] 에 그대로 옮긴다
    def assemble() -> Dict[str, Any]:
        flat = _check_layer(parse_text(COMMON_TEXT, "기본값"), "기본값", [])
        for lay in (com, cel, pdk):
            flat.update({k: str(v) for k, v in lay.items()})
        from .doe import merge_doe
        out = build(Target("n", "c", "p"), flat, Path("w"), [])
        out["doe"] = merge_doe(out["doe"])
        return out
    new = assemble()
    skip = {"node", "work_dir", "z_target", "yield_target", "target"}
    skip_leaf = {"deck_out_dir", "sim_dirs", "template", "include", "values", "template_dir", "template_glob",
                 "left_measure", "right_measure"}

    def walk(a: Any, b: Any, pre: str) -> None:
        for k, v in a.items():
            p = f"{pre}.{k}" if pre else k
            if p in skip or (k in skip_leaf and v != b.get(k) and not (k.endswith("_measure") and v)):
                continue
            w = b.get(k) if isinstance(b, dict) else None
            if isinstance(v, dict) and isinstance(w, dict):
                walk(v, w, p)
            elif v != w and not (v is None and w is None):
                com[("ADVANCED", p)] = json.dumps(v, ensure_ascii=False)
    walk(cfg, new, "")
    if any(k[0] == "ADVANCED" for k in com):
        notes.append("INI 항목에 없는 고급 설정은 common.ini 의 [ADVANCED] 에 옮겼습니다: "
                     + ", ".join(k for s, k in com if s == "ADVANCED"))
    if any((mm.get("template_dir") and not mm.get("template")) for mm in cfg["modes"].values()):
        notes.append("예전 template_dir 방식은 INI 로 옮길 수 없습니다. common.ini [TEMPLATE] 을 채우세요.")
    cell_text = CELL_TEXT
    for d in DEVS:
        if (d, "MODEL1") in cel or (d, "MODEL2") in cel:      # MODEL 줄 대신 MODEL1 / MODEL2
            cell_text = re.sub(rf"(\[{d}\]\n)MODEL = TODO\n", r"\1", cell_text)
    return make_text(COMMON_TEXT, com), make_text(cell_text, cel), make_text(PDK_TEXT, pdk), notes

