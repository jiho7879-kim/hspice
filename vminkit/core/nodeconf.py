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
from typing import Any, Dict, List, NamedTuple, Optional, Set, Tuple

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
# '#' 뒤는 설명. 비워 둔 항목은 '없음' 또는 설명에 적힌 기본 동작.

# ---------------------------------------------------------------- 꼭 채울 것
[TEMPLATE]
# 용도별 덱 template 파일 (상대경로면 이 파일이 있는 폴더 기준).
# 특정 node / cell / PDK 만 다르면 그 INI 에 [TEMPLATE] 을 적고 다른 것만 덮어쓴다.
INCLUDE = TODO    # include.param.tpl : 아래 모든 덱 앞에 붙는 공통 파라미터
SNMR = TODO       # read 덱 (학습 덱 + read signoff corner MC 덱)
BWRM = TODO       # write 덱 (학습 덱 + write signoff corner MC 덱)
TR = TODO         # Vtsat 덱 (Global corner 위치). 안 쓰면 값을 비운다 → corner 단계를 뺀다

# ---------------------------------------------------------------- 보통 그대로 두는 것
[MEASURE]
# 결과에서 읽을 측정 이름, 결과 파일 이름 ({stem} = 덱 이름), 단위, 이 값(mV) 이하는 하한에 걸린 표본으로 셈
SNMR = snmr_diagonal
SNMR_FILE = {stem}.md0
SNMR_METRIC = SNMR
SNMR_UNIT = V
SNMR_FLOOR_MV = 0
BWRM = bwrm_min
BWRM_FILE = {stem}.mt0
BWRM_METRIC = Vtrip
BWRM_UNIT = V
BWRM_FLOOR_MV =
# 결과가 a0 / a1 두 파일로 나뉘고 작은 쪽을 쓸 때만: 파일 이름과 측정 이름 (위 BWRM, BWRM_FILE 대신)
BWRM_LEFT_FILE =
BWRM_LEFT =
BWRM_RIGHT_FILE =
BWRM_RIGHT =
# TR (Vtsat) 덱의 측정 이름
TR_FILE = {stem}.md0
TR_PU = vtsat1_pu
TR_PG = vtsat1_pg
TR_PD = vtsat1_pd
TR_UNIT = V

[TARGET]
# 수율 목표. Z 를 적으면 ARRAY_MB / YIELD 대신 그 값
ARRAY_MB = 128
YIELD = 0.99
BITS_PER_MB = 1000000
Z =

[DECK]
# Vop 당 덱 수 (줄이면 앞에서부터 N개)
N_COND = 2000
# 덱과 결과를 다른 디스크에 둘 때 그 위치 (비우면 work/<node>/<cell>/<PDK>/ 아래)
DECK_DIR =
# 덱 폴더 / 결과 폴더를 하나씩 직접 정할 때. cell·PDK 마다 달라야 하므로 여기 말고 PDK 파일의 [cell.DECK] 에 적는다.
# 상대경로는 프로그램을 실행하는 폴더 기준. 결과 폴더(_RESULT_DIR, 여러 개는 쉼표)를 비우면 덱 폴더와 같다. _MC 는 signoff corner MC
SNMR_DIR =
SNMR_RESULT_DIR =
BWRM_DIR =
BWRM_RESULT_DIR =
TR_DIR =
TR_RESULT_DIR =
SNMR_MC_DIR =
SNMR_MC_RESULT_DIR =
BWRM_MC_DIR =
BWRM_MC_RESULT_DIR =
# 덱 파일 이름과 덱 안의 Vt shift 단위 (V 또는 mV)
SNMR_NAME = {metric}_{prefix}-{no}_{vop}V.in
BWRM_NAME = {metric}_{prefix}-{no}_{vop}V.in
PATTERN = *.in
VTH_UNIT = V

[CORNER]
# Global corner 위치 (TR 덱)
NAMES = TT, FFG, SSG, FSG, SFG
VTSAT_VDD =                # Vtsat 을 뽑는 전압 V (비우면 가장 높은 Vop)
VTSAT_TEMP = 25            # °C
USE_INCLUDE = YES          # TR 덱 앞에 INCLUDE 를 붙일지
PER_TEMPERATURE = NO       # YES 면 read / write 온도에서도 따로 뽑음
# Signoff corner MC (SNMR / BWRM 덱)
SNMR_MC_CORNERS = FSG, SFG
BWRM_MC_CORNERS = FSG, SFG
MC_POINTS = 10
MC_SEED = 2031
MC_WIDTH = 0.5

[CORNER_NAME]
# 각 corner 에서 #CORNER# 에 넣을 .lib section 이름 (PDK 마다 다르면 PDK 파일에 적는다)
TT = tt
FFG = ffg
SSG = ssg
FSG = fsg
SFG = sfg

[DOE]
# 학습 조건 생성. 바꾸면 덱을 새로 돌려야 한다
METHOD = rng
DECK_PREFIX = TT
START = 1
N_DESIGN = 2000
SNMR_SEED = 2027
BWRM_SEED = 2028
# NFET, PFET Vt 부호(+ 느림, - 빠름)별 조건 비율
SNMR_QUADRANT = -+ 0.45, -- 0.2, ++ 0.15, +- 0.2
BWRM_QUADRANT = -+ 0.1, -- 0.15, ++ 0.3, +- 0.45
# assist 없는 기준 조건의 비율, 소수 자릿수, CPL 을 쓰는 덱
WL_RATIO_ONE = 0.2
WL_RATIO_DECIMALS = 3
CPL_ZERO = 0.2
CPL_DECIMALS = 2
CPL_MODES = write

[SIMULATE]
# PrimeSim 제출. 비우면 프로그램 기본값 (VERSION 은 SPICE_LIB 파일에서 읽음)
VERSION =
COMMAND =
QUEUE =
USER =
JOBS =
STATUS_COMMAND =
JOBID_REGEX =
POLL_SEC =
CLEANUP = YES              # 끝난 덱의 부산물 삭제
CLEANUP_KEEP =             # 지우지 않을 파일 (예: *.lis, *.log)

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

[VALUES.TR]
# TR (Vtsat) 덱에서만 다른 값. SNMR / BWRM 덱만 다르면 [VALUES.SNMR], [VALUES.BWRM]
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

# PDK 의 corner section 이름이 tt, ffg, ssg, fsg, sfg 가 아닐 때:
# [CORNER_NAME]
# FSG = fsg_mc

# 이 PDK 만 template 이 다를 때 (INCLUDE, SNMR, BWRM, TR):
# [TEMPLATE]
# TR = /path/to/tr.in.tpl

# 특정 cell 만 다를 때: [cell] 또는 [cell.트랜지스터] 로 그 값만 적는다. 예:
# [ULL]
# SPICE_LIB = /pdk/ull.lib
# [ULL.PU]
# MODEL = pch_ull
"""

# INI 항목 ↔ 설정(JSON) 경로. 합치기, JSON 변환, 대조 시험이 모두 이 표 하나를 쓴다.
# 종류: s 글자, n 숫자, b YES/NO, l 글자 목록, nl 숫자 목록, r '최소, 최대' (OFF = 없음), q 부호별 비율,
#       p 입력 파일 경로, d 폴더, dl 폴더 목록
RANGE_KEYS = {"NFET_VT": "cn", "PFET_VT": "pu", "PGPD_VT_SKEW": "sk", "LOCAL": "loc", "MOBILITY": "mom",
              "PGPD_LOCAL_SKEW": "l_sk", "PGPD_MOBILITY_SKEW": "m_sk"}
_M = (("SNMR", "read"), ("BWRM", "write"))
TABLE: List[Tuple[str, str, str, str]] = [
    ("TEMPLATE", "INCLUDE", "deck_template.include", "p"), ("TEMPLATE", "TR", "corners.template", "p"),
    ("MEASURE", "TR_FILE", "corners.result.pattern", "s"), ("MEASURE", "TR_PU", "corners.result.pu", "s"),
    ("MEASURE", "TR_PG", "corners.result.pg", "s"), ("MEASURE", "TR_PD", "corners.result.pd", "s"),
    ("MEASURE", "TR_UNIT", "corners.result.unit", "s"),
    ("TARGET", "ARRAY_MB", "yield_target.array_mb", "n"), ("TARGET", "YIELD", "yield_target.yield", "n"),
    ("TARGET", "BITS_PER_MB", "yield_target.bits_per_mb", "n"), ("TARGET", "Z", "yield_target.z", "n"),
    ("DECK", "N_COND", "doe.n_cond", "n"), ("DECK", "PATTERN", "deck.pattern", "s"),
    ("DECK", "VTH_UNIT", "deck.vth_unit", "s"),
    ("DECK", "TR_DIR", "corners.deck_out_dir", "d"), ("DECK", "TR_RESULT_DIR", "corners.sim_dirs", "dl"),
    ("CONDITION", "VOP", "doe.vops", "nl"),
    ("CORNER", "NAMES", "corners.names", "l"), ("CORNER", "VTSAT_VDD", "corners.vdd", "n"),
    ("CORNER", "VTSAT_TEMP", "corners.temperature_C", "n"), ("CORNER", "USE_INCLUDE", "corners.use_include", "b"),
    ("CORNER", "PER_TEMPERATURE", "corners.per_temperature", "b"),
    ("CORNER", "MC_POINTS", "corner_mc.n_points", "n"), ("CORNER", "MC_SEED", "corner_mc.seed", "n"),
    ("CORNER", "MC_WIDTH", "corner_mc.width", "n"),
    ("DOE", "METHOD", "doe.method", "s"), ("DOE", "DECK_PREFIX", "doe.deck_prefix", "s"),
    ("DOE", "START", "doe.start", "n"), ("DOE", "N_DESIGN", "doe.n_design", "n"),
    ("DOE", "WL_RATIO_ONE", "doe.wl_ratio.one_fraction", "n"),
    ("DOE", "WL_RATIO_DECIMALS", "doe.wl_ratio.decimals", "n"),
    ("DOE", "CPL_ZERO", "doe.cpl.zero_fraction", "n"), ("DOE", "CPL_DECIMALS", "doe.cpl.decimals", "n"),
    ("DOE", "CPL_MODES", "doe.cpl.modes", "l"),
    ("VARIATION", "WL_RATIO", "doe.wl_ratio.range", "r"), ("VARIATION", "CPL", "doe.cpl.range", "r"),
    ("SIMULATE", "VERSION", "simulate.version", "s"), ("SIMULATE", "COMMAND", "simulate.command", "s"),
    ("SIMULATE", "QUEUE", "simulate.queue", "s"), ("SIMULATE", "USER", "simulate.user", "s"),
    ("SIMULATE", "JOBS", "simulate.jobs", "n"), ("SIMULATE", "STATUS_COMMAND", "simulate.status_command", "s"),
    ("SIMULATE", "JOBID_REGEX", "simulate.jobid_regex", "s"), ("SIMULATE", "POLL_SEC", "simulate.poll_sec", "n"),
    ("SIMULATE", "CLEANUP", "simulate.cleanup.enabled", "b"),
    ("SIMULATE", "CLEANUP_KEEP", "simulate.cleanup.keep", "l"),
] + [("VARIATION", k, f"doe.ranges.{ax}", "r") for k, ax in RANGE_KEYS.items()] + [
    row for T, m in _M for row in (
        ("TEMPLATE", T, f"modes.{m}.template", "p"),
        ("MEASURE", T, f"modes.{m}.result.measure", "s"), ("MEASURE", f"{T}_FILE", f"modes.{m}.result.pattern", "s"),
        ("MEASURE", f"{T}_LEFT_FILE", f"modes.{m}.result.left_pattern", "s"),
        ("MEASURE", f"{T}_LEFT", f"modes.{m}.result.left_measure", "s"),
        ("MEASURE", f"{T}_RIGHT_FILE", f"modes.{m}.result.right_pattern", "s"),
        ("MEASURE", f"{T}_RIGHT", f"modes.{m}.result.right_measure", "s"),
        ("MEASURE", f"{T}_METRIC", f"modes.{m}.metric", "s"), ("MEASURE", f"{T}_UNIT", f"modes.{m}.value_unit", "s"),
        ("MEASURE", f"{T}_FLOOR_MV", f"modes.{m}.snm_floor_mV", "n"),
        ("CONDITION", f"{m.upper()}_TEMP", f"modes.{m}.temperature_C", "n"),
        ("DECK", f"{T}_NAME", f"modes.{m}.deck_name", "s"),
        ("DECK", f"{T}_DIR", f"modes.{m}.deck_out_dir", "d"), ("DECK", f"{T}_RESULT_DIR", f"modes.{m}.sim_dirs", "dl"),
        ("DECK", f"{T}_MC_DIR", f"corner_mc.deck_out_dir.{m}", "d"),
        ("DECK", f"{T}_MC_RESULT_DIR", f"corner_mc.sim_dirs.{m}", "dl"),
        ("CORNER", f"{T}_MC_CORNERS", f"corner_mc.corners.{m}", "l"),
        ("DOE", f"{T}_SEED", f"doe.seeds.{m}", "n"), ("DOE", f"{T}_QUADRANT", f"doe.quadrant_weights.{m}", "q"))]
KNOWN: Dict[str, Set[str]] = {"CONDITION": {"MODES"}, "DECK": {"DECK_DIR"}}
for _s, _k, _p, _t in TABLE:
    KNOWN.setdefault(_s, set()).add(_k)
# 아무 이름이나 받는 section (template 의 #이름#). ADVANCED 는 설정의 점 경로 = JSON 값
FREE = {"PDK", "PU", "PG", "PD", "VALUES", "VALUES.SNMR", "VALUES.BWRM", "VALUES.TR", "CORNER_NAME", "ADVANCED"}
SECTIONS = set(KNOWN) | FREE


def _alias(sec: str, key: str) -> Tuple[str, str]:
    """처음 버전의 이름(READ / WRITE / VTSAT)으로 적힌 INI 도 읽는다."""
    if sec.startswith("VALUES."):
        return {"VALUES.READ": "VALUES.SNMR", "VALUES.WRITE": "VALUES.BWRM", "VALUES.VTSAT": "VALUES.TR"}.get(sec, sec), key
    if sec in ("TEMPLATE", "MEASURE"):
        for o, n in (("READ", "SNMR"), ("WRITE", "BWRM"), ("VTSAT", "TR")):
            if key == o or key.startswith(o + "_"):
                return sec, n + key[len(o):]
    return sec, key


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
        S = _alias(sec.upper(), "")[0]
        if S not in SECTIONS:
            errs.append(f"{src}: 모르는 [{sec}] (쓸 수 있는 이름: {', '.join(sorted(SECTIONS))})")
            continue
        if S in KNOWN:
            k = _alias(S, k.upper())[1]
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
        if _alias(sec.upper(), "")[0] in SECTIONS:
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


def _unq(v: str) -> str:
    """"" 는 빈 글자 (그냥 비우면 '없음')."""
    return "" if v == '""' else v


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
    return {k: int(v) if re.match(r"^-?(0|[1-9]\d*)$", v) else _unq(v) for k, v in out.items()}


def _set_path(cfg: Dict[str, Any], dotted: str, val: Any) -> None:
    ks = dotted.split(".")
    d = cfg
    for k in ks[:-1]:
        if not isinstance(d.get(k), dict):
            d[k] = {}
        d = d[k]
    d[ks[-1]] = val


def _parse(kind: str, sec: str, k: str, v: str, g: _Get, cwd: Path) -> Any:
    if kind == "n":
        return g.num(sec, k)
    if kind == "nl":
        return [float(x) for x in g.nums(sec, k)]
    if kind == "r":
        return g.rng(sec, k)
    if kind == "b":
        if v.upper() not in ("YES", "NO"):
            g.errs.append(f"[{sec}] {k} = {v} : YES 또는 NO 로 적습니다")
        return v.upper() == "YES"
    if kind == "l":
        return [x.strip() for x in v.split(",") if x.strip()]
    if kind in ("d", "dl"):
        def one(x: str) -> str:
            p = Path(os.path.expandvars(x.strip())).expanduser()
            return str(p if p.is_absolute() else cwd / p)
        return one(v) if kind == "d" else [one(x) for x in v.split(",") if x.strip()]
    if kind == "q":
        out = {}
        for x in v.split(","):
            m = re.match(r"^\s*([-+])\s*([-+])\s+(\S+)\s*$", x)
            if not m or not NUM_RE.match(m.group(3)):
                g.errs.append(f"[{sec}] {k} = {v} : '-+ 0.45, -- 0.2, ...' 형식이어야 합니다")
                return None
            out[f"{m.group(1)},{m.group(2)}"] = float(m.group(3))
        return out
    return v


def build(t: Target, flat: Flat, wd: Path, errs: List[str], cwd: Optional[Path] = None) -> Dict[str, Any]:
    g = _Get(flat, errs)
    here = Path(cwd) if cwd else Path.cwd()
    vals = _values(flat, errs)
    bad = tpl_mod.conflicting(vals)
    if bad:
        errs.append(f"{', '.join(bad)} 는 덱마다 자동으로 채우는 값이라 INI 에서 빼야 합니다")
    use = [x.strip().lower() for x in (g.s("CONDITION", "MODES") or "read, write").split(",") if x.strip()]
    if not use or any(m not in ("read", "write") for m in use):
        errs.append("[CONDITION] MODES 는 read, write 중에서 적습니다")
        use = [m for m in use if m in ("read", "write")]
    cfg: Dict[str, Any] = {
        "node": f"{t.node} {t.cell} {t.pdk}",
        "target": {"node": t.node, "cell": t.cell, "pdk": t.pdk,
                   "platform": g.s("PDK", "PLATFORM"), "version": g.s("PDK", "VERSION")},
        "work_dir": str(wd), "yield_target": {}, "deck": {}, "doe": {"ranges": {}},
        "deck_template": {"include": None, "values": vals},
        "modes": {m: {"template": None, "result": {}} for m in use},
        "corners": {"template": None, "result": {}}, "corner_mc": {}}
    for sec, k, path, kind in TABLE:
        ks = path.split(".")
        if (ks[0] == "modes" and ks[1] not in use) or (ks[-1] in ("read", "write") and ks[-1] not in use):
            continue
        v = g.s(sec, k)
        if path.startswith("doe.ranges.") and v.upper() in ("", "OFF", "NONE"):
            errs.append(f"[VARIATION] {k} 에 '최소, 최대' 를 적으세요 (변동을 안 줄 때는 같은 값 두 개)")
        elif kind == "r" or v:
            _set_path(cfg, path, _parse(kind, sec, k, v, g, here))
    for sec, k in (("DECK", "N_COND"), ("CONDITION", "VOP")):
        if not g.s(sec, k):
            errs.append(f"[{sec}] {k} 가 비어 있습니다")
    yt = cfg["yield_target"]
    if yt.get("z") is None and (yt.get("array_mb") is None or yt.get("yield") is None):
        errs.append("[TARGET] ARRAY_MB 와 YIELD (또는 Z) 를 적으세요")

    # 폴더: 직접 적은 것 > DECK_DIR 아래 > 결과 폴더 아래
    dd = g.s("DECK", "DECK_DIR")
    droot = Path(_parse("d", "DECK", "DECK_DIR", dd, g, here)) / t.node / t.cell / t.pdk if dd else None

    def folders(d: Dict[str, Any], sub: str, default: Path) -> None:
        d["deck_out_dir"] = d.get("deck_out_dir") or str(droot / sub if droot else default)
        d["sim_dirs"] = d.get("sim_dirs") or [d["deck_out_dir"]]
    for T, m in _M:
        if m not in use:
            continue
        mm, res = cfg["modes"][m], cfg["modes"][m]["result"]
        if res.get("left_pattern") or res.get("right_pattern"):
            res["type"] = "min_left_right"
            res.pop("pattern", None)
            res.pop("measure", None)
            for x in ("LEFT_FILE", "RIGHT_FILE"):
                if not g.s("MEASURE", f"{T}_{x}"):
                    errs.append(f"[MEASURE] {T}_{x} 도 적어야 합니다")
        else:
            res["type"] = "single"
            if not res.get("pattern"):
                errs.append(f"[MEASURE] {T}_FILE 이 비어 있습니다")
        if not mm.get("metric"):
            errs.append(f"[MEASURE] {T}_METRIC 이 비어 있습니다")
        v = {k: _unq(x) for (sec, k), x in flat.items() if sec == f"VALUES.{T}" and x}
        if "TEMP" not in v:
            if mm.get("temperature_C") is None:
                errs.append(f"[CONDITION] {m.upper()}_TEMP 가 비어 있습니다")
            v["TEMP"] = mm.get("temperature_C")
        mm["values"] = v
        folders(mm, m, wd / "00_gen_decks" / m)
        mc = {k: (cfg["corner_mc"].get(k) or {}).get(m) for k in ("deck_out_dir", "sim_dirs")}
        folders(mc, f"corner_mc_{m}", wd / "00d_corner_mc" / m / "decks")
        for k, x in mc.items():
            cfg["corner_mc"].setdefault(k, {})[m] = x
    cor = cfg["corners"]
    folders(cor, "vtsat", wd / "00c_corners" / "decks")
    cor["values"] = {k: _unq(x) for (sec, k), x in flat.items() if sec == "VALUES.TR" and x}
    cor["corner_values"] = {k: x for (sec, k), x in flat.items() if sec == "CORNER_NAME" and x}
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
    ini = {m: T for T, m in _M}
    new = [m for m, mm in cfg["modes"].items() if mm.get("template") or not mm.get("template_dir")]
    files = [("[TEMPLATE] INCLUDE", cfg["deck_template"]["include"], "inc")] if new else []
    files += [(f"[TEMPLATE] {ini[m]}", cfg["modes"][m]["template"], m) for m in new]
    for m, mm in cfg["modes"].items():
        if m not in new and not Path(mm["template_dir"]).is_dir():
            errs.append(f"[ADVANCED] modes.{m}.template_dir 폴더가 없습니다: {mm['template_dir']}")
    if cfg["corners"]["template"]:
        files.append(("[TEMPLATE] TR", cfg["corners"]["template"], "vtsat"))
    for lab, p, key in files:
        if not p or str(p).upper() == "TODO":
            errs.append(f"common.ini {lab} 를 채우세요 (template 파일 경로"
                        + (". corner 단계를 안 쓰면 값을 비우세요)" if key == "vtsat" else ")"))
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
    if new and "inc" not in texts:        # template 을 못 읽어도 기본 항목은 검사한다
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
        oi = {}
        for k, v in (old.get("ini") or {}).items():
            sec, _, key = k.partition("|")
            oi["|".join(_alias(sec, key))] = v
        # 프로그램이 나중에 추가한 항목은 예전에도 그 기본값으로 돌았으므로 바뀐 것이 아니다
        dflt = _check_layer(parse_text(COMMON_TEXT, "기본값"), "기본값", [])
        for (sec, key), v in dflt.items():
            if (sec, key) not in {("TEMPLATE", "TR")} and v and v != "TODO":
                oi.setdefault(f"{sec}|{key}", v)
        # 폴더는 적는 방법(절대 / 상대)이 달라도 같은 곳이면 바뀐 것이 아니다
        here = Path(cwd) if cwd else Path.cwd()

        def same_dirs(d: Dict[str, str]) -> Dict[str, str]:
            return {k: ", ".join(os.path.realpath(here / Path(os.path.expandvars(x.strip())).expanduser()) for x in v.split(","))
                    if k.startswith("DECK|") and k.endswith("_DIR") and v else v for k, v in d.items()}
        ch = [] if old.get("ini") == ini else diff(same_dirs(oi), same_dirs(ini))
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
def _rel(v: Any) -> str:
    """덱·결과 폴더 → 실행 폴더(cwd) 기준 상대경로. 실행 폴더 밖의 절대경로만 그대로 둔다."""
    p = Path(os.path.normpath(Path(v).expanduser()))
    if not p.is_absolute():
        return str(p)
    for a, b in ((p, Path.cwd()), (p.resolve(), Path.cwd().resolve())):      # 뒤는 링크로 된 경로
        try:
            return str(a.relative_to(b))
        except ValueError:
            pass
    return str(p)


def _show(kind: str, v: Any) -> str:
    """설정 값 → INI 에 적는 글자. 없음은 빈칸 (범위는 OFF)."""
    f = tpl_mod._fmt
    if v is None:
        return "OFF" if kind == "r" else ""
    if kind == "b":
        return "YES" if v else "NO"
    if kind == "q":
        return ", ".join(f"{k.replace(',', '').replace(' ', '')} {f(x)}" for k, x in v.items())
    if kind == "d":
        return _rel(v)
    if kind == "dl":
        return ", ".join(_rel(x) for x in ([v] if isinstance(v, str) else v))
    if kind == "p":
        return str(Path(v).expanduser().absolute()) if v else ""
    return ", ".join(f(x) for x in v) if isinstance(v, (list, tuple)) else f(v)


def _strip(o: Any) -> Any:
    if isinstance(o, dict):
        return {k: _strip(v) for k, v in o.items() if not str(k).startswith("_")}
    return o


def _get_path(d: Any, path: str) -> Any:
    for k in path.split("."):
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def effective(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """코드가 채우는 기본값까지 넣은 설정을 {점 경로: 값} 으로. JSON 과 INI 의 결과를 모든 키에서 비교할 때 쓴다."""
    import importlib
    ccfg, mcfg = importlib.import_module("00c_corners")._ccfg, importlib.import_module("00d_corner_mc")._mcfg
    d = _strip({k: v for k, v in cfg.items() if k not in ("generated", "ini", "target", "node", "work_dir", "corners", "corner_mc")})
    base = d.pop("deck_template", None) or {}
    d["include"] = base.get("include")
    sim = dict(d.get("simulate") or {})
    cl = sim.get("cleanup")
    sim["cleanup"] = {"enabled": bool(cl.get("enabled", True)) if isinstance(cl, dict) else cl is not False,
                      "keep": list(cl.get("keep") or []) if isinstance(cl, dict) else []}
    d["simulate"] = sim
    d["yield_target"] = dict({"bits_per_mb": 1e6}, **(d.get("yield_target") or {}))
    for m, mm in d["modes"].items():
        mm["deck_out_dir"] = mm.get("deck_out_dir") or str(Path(cfg["work_dir"]) / "00_gen_decks" / m)
        mm["deck_name"] = mm.get("deck_name") or "{metric}_{prefix}-{no}_{vop}V.in"
        mm["values"] = {**(base.get("values") or {}), **(mm.get("values") or {})}
        d.setdefault("corner_mc", {})[m] = mcfg(cfg, m)
        names = {c: d["corner_mc"][m]["corner_values"].get(c, c.lower()) for c in d["corner_mc"][m]["corners"]}
        d["corner_mc"][m]["corner_values"] = names
        d["corner_mc"][m].pop("base")
    if (cfg.get("corners") or {}).get("template"):
        c = _strip(ccfg(cfg))
        c["values"] = {**(base.get("values") or {}), **c["values"]}
        c["corner_values"] = {n: c["corner_values"].get(n, n.lower()) for n in c["names"]}
        c["per_temperature"] = bool(c.get("per_temperature", False))
        d["corners"] = c
    out: Dict[str, Any] = {}

    def walk(o: Any, pre: str) -> None:
        if isinstance(o, dict):
            for k, v in o.items():
                walk(v, f"{pre}.{k}" if pre else str(k))
            if pre.startswith("doe.quadrant_weights."):       # 순서도 조건 생성에 영향을 준다
                out[pre + " 순서"] = list(o)
        else:
            out[pre] = o
    walk(d, "")
    return out


def compare(old: Dict[str, Any], new: Dict[str, Any]) -> Tuple[int, List[str]]:
    """원래 JSON 설정과 INI 로 만든 설정을 모든 키에서 비교 → (비교한 값 개수, 다른 것들)."""
    a, b = effective(old), effective(new)
    wa, wb = str(Path(old["work_dir"]).absolute()), str(Path(new["work_dir"]).absolute())

    def norm(v: Any, wd: str) -> Any:
        if isinstance(v, (list, tuple)):
            return [norm(x, wd) for x in v]
        if v is None or isinstance(v, bool):
            return v
        s = str(v)
        if NUM_RE.match(s):
            return float(s)
        if isinstance(v, Path) or "/" in s:
            p = str(Path(s).expanduser().absolute()) if isinstance(v, Path) or Path(s).expanduser().exists() or \
                s.startswith(wd) or not s.startswith("/") and " " not in s else s
            return "<work_dir>" + p[len(wd):] if p == wd or p.startswith(wd + "/") else p
        return s
    bad = []
    keys = sorted(set(a) | set(b))
    for k in keys:
        x, y = norm(a.get(k), wa), norm(b.get(k), wb)
        if x != y and not (x in (None, []) and y in (None, [])):
            bad.append(f"{k}: JSON {a.get(k)!r} → INI {b.get(k)!r}")
    return len(keys), bad


def compare_json(path: Path, t: Target, cwd: Optional[Path] = None) -> Tuple[int, List[str]]:
    """만든 INI 를 실제로 합친 결과가 JSON 과 모든 키에서 같은지."""
    from .config import finish, load_config
    flat, _, errs = merge(t, cwd)
    new = build(t, flat, work_dir(t, cwd), errs, cwd)
    old = load_config(path)
    n, bad = compare(old, finish(new))
    return n, errs + bad


def from_json(path: Path, cell: str, platform: str, version: str) -> Tuple[str, str, str, List[str]]:
    """→ (common.ini, cell ini, pdk ini 내용, 알릴 것들). JSON 과 같은 값이 나오도록 만든다."""
    from .config import load_config
    cfg = _strip(load_config(path))
    given = _strip(json.loads(Path(path).read_text(encoding="utf-8")))
    odd = [m for m in cfg["modes"] if m not in ("read", "write")]
    if odd:
        raise NodeConfError(f"mode 이름이 read / write 가 아니라서 자동으로 바꿀 수 없습니다: {odd}")
    f = tpl_mod._fmt
    modes = list(cfg["modes"])
    notes: List[str] = []
    com: Dict[Tuple[str, str], Any] = {}
    cel: Dict[Tuple[str, str], Any] = {}
    pdk: Dict[Tuple[str, str], Any] = {("PDK", "PLATFORM"): platform, ("PDK", "VERSION"): version}

    # 한 값으로 적은 corner_mc 항목은 mode 별로 펼친다
    mc = cfg.setdefault("corner_mc", {})
    for k in ("corners", "deck_out_dir", "sim_dirs"):
        if mc.get(k) is not None and not isinstance(mc[k], dict):
            mc[k] = {m: mc[k] for m in modes}
    # 폴더를 안 적은 JSON 은 work_dir 아래를 쓴다. 거기 이미 덱이 있으면 계속 쓰도록 그 위치를 적는다
    wd = Path(cfg["work_dir"])
    for m in modes:
        if not cfg["modes"][m].get("deck_out_dir"):
            d = wd / "00_gen_decks" / m
            cfg["modes"][m]["deck_out_dir"] = str(d) if d.is_dir() and any(d.glob("*.in")) else None
        d = wd / "00d_corner_mc" / m / "decks"
        if not (mc.get("deck_out_dir") or {}).get(m) and d.is_dir() and any(d.glob("*.in")):
            mc.setdefault("deck_out_dir", {})[m] = str(d)
    cor = cfg.setdefault("corners", {})
    d = wd / "00c_corners" / "decks"
    if not cor.get("deck_out_dir") and d.is_dir() and any(d.glob("*.in")):
        cor["deck_out_dir"] = str(d)

    dflt = parse_text(COMMON_TEXT, "기본값")
    for sec, k, p, kind in TABLE:
        v = _get_path(cfg, p)
        m = next((x for x in p.split(".") if x in ("read", "write")), None)
        if m and m not in modes:
            if sec == "TEMPLATE":
                com[(sec, k)] = ""
            continue
        if v is None and p.startswith(("corners.names", "corners.temperature", "corners.use_", "corners.per_", "corners.result.",
                                       "corner_mc.corners", "corner_mc.n_", "corner_mc.seed", "corner_mc.width",
                                       "simulate.", "yield_target.bits")):
            continue           # JSON 에 없으면 프로그램 기본값으로 돈다 = INI 기본값과 같으니 보이는 대로 둔다
        if v is None and p.endswith(".deck_name"):
            continue
        tx = _show(kind, v)
        if sec == "DECK" and kind in ("d", "dl"):
            if tx:
                pdk[(f"{cell}.DECK", k)] = tx      # 덱 폴더는 이 cell·이 PDK 에만 맞는 값
        elif sec in ("CONDITION", "VARIATION"):
            cel[(sec, k)] = tx
        elif tx or dflt.get((sec, k)):
            com[(sec, k)] = tx
    if len(modes) < 2:
        cel[("CONDITION", "MODES")] = ", ".join(modes)

    def free(sec: str, vals: Dict[str, Any], names: List[str]) -> None:
        """template 값: JSON 에 있는 것만. INI 기본값에만 있는 이름은 비워서 없앤다."""
        for k in names:
            com.setdefault((sec, k), "")
        for k, v in vals.items():
            com[(sec, k)] = f(v) if f(v) != "" else '""'
    vals = dict((cfg.get("deck_template") or {}).get("values") or {})
    for d_ in DEVS:
        a, b = vals.pop(f"SPICE_MODEL_{d_}1", None), vals.pop(f"SPICE_MODEL_{d_}2", None)
        if a is not None and a == b:
            cel[(d_, "MODEL")] = f(a)
        else:
            for n, v in (("MODEL1", a), ("MODEL2", b)):
                if v is not None:
                    cel[(d_, n)] = f(v)
        for k in ("W", "L", "NFIN"):
            name = _short(d_)[k][0]
            if name in vals and not re.match(r"^[-+.\d]", f(vals[name])):
                cel[(d_, k)] = ""              # 숫자가 아닌 식은 [VALUES] 에 그대로 둔다
                continue
            v = vals.pop(name, None)
            cel[(d_, k)] = "" if v is None else f(v)
    for d_, k in (("PG", "PGR_NFIN"), ("PD", "PDR_NFIN")):
        v = vals.pop(k, None)
        cel[(d_, k)] = "" if v is None else f(v)
    for k in ("SPICE_LIB", "CORNER", "GLOBAL", "LOCAL_RDF", "LOCAL_GEO"):
        v = vals.pop(k, None)
        pdk[("PDK", k)] = "" if v is None else f(v)
    free("VALUES", vals, [k for s, k in dflt if s == "VALUES"])
    free("VALUES.TR", cor.get("values") or {}, [k for s, k in dflt if s == "VALUES.TR"])
    for T, m in _M:
        if m in modes:
            mv = dict(cfg["modes"][m].get("values") or {})
            t = cfg["modes"][m].get("temperature_C")
            if t is not None and "TEMP" in mv and f(mv["TEMP"]) == f(t):
                mv.pop("TEMP")
            free(f"VALUES.{T}", mv, [])
    for n, v in (cor.get("corner_values") or {}).items():
        com[("CORNER_NAME", n)] = f(v)

    # 표에 없는 항목은 [ADVANCED] 에 그대로 옮긴다 (모르는 키를 조용히 버리지 않는다)
    known = {p for _, _, p, _ in TABLE}
    done = {"node", "work_dir", "z_target", "deck_template.values", "corners.values", "corners.corner_values"}
    done |= {f"modes.{m}.{k}" for m in modes for k in ("values", "result.type")}
    done |= {f"corner_mc.{k}" for k in ("corners", "deck_out_dir", "sim_dirs") if not isinstance((given.get("corner_mc") or {}).get(k), dict)}

    def rest(o: Any, pre: str) -> None:
        for k, v in o.items():
            p = f"{pre}.{k}" if pre else k
            if p in known or p in done:
                continue
            if isinstance(v, dict) and v and "." not in k and not any("." in str(x) for x in v):
                rest(v, p)
            elif not (p.startswith("modes.") and k in ("template_dir", "template_glob") and v == _DEFAULT_TPL.get(k)):
                com[("ADVANCED", p)] = json.dumps(v, ensure_ascii=False)
    rest(given, "")
    if any(k[0] == "ADVANCED" for k in com):
        notes.append("INI 에 이름이 없는 JSON 항목은 [ADVANCED] 에 그대로 옮겼습니다: "
                     + ", ".join(k for s, k in com if s == "ADVANCED"))
    cell_text = CELL_TEXT
    for d_ in DEVS:
        if (d_, "MODEL") not in cel:                          # MODEL 줄 대신 MODEL1 / MODEL2 (또는 없음)
            cell_text = re.sub(rf"(\[{d_}\]\n)MODEL = TODO\n", r"\1", cell_text)
    return make_text(COMMON_TEXT, com), make_text(cell_text, cel), make_text(PDK_TEXT, pdk), notes


def add_to_pdk(text: str, src: Path, cell: str, common: Flat, cell_text: str, pdk_text: str) -> Tuple[str, List[str]]:
    """이미 있는 PDK 파일(text)에 cell 을 더한다 → (새 내용, 이 cell 에만 따로 적은 항목).

    다른 cell 이 쓰는 값은 건드리지 않고, 이 cell 의 최종값이 JSON 과 달라지는 것만 [cell] / [cell.SECTION] 에 적는다.
    common = 이 cell 에 적용되는 공용값, cell_text / pdk_text = from_json 이 만든 내용."""
    def split(t: str) -> Tuple[Flat, Flat]:
        base: Flat = {}
        over: Flat = {}
        for (sec, k), v in parse_text(t, str(src)).items():
            if _alias(sec.upper(), "")[0] in SECTIONS:
                base[(sec, k)] = v
            elif sec.partition(".")[0] == cell:
                over[(sec.partition(".")[2] or "PDK", k)] = v
        return _check_layer(base, str(src), []), _check_layer(over, str(src), [])
    want = {**common, **_check_layer(parse_text(cell_text, "cell"), str(src), [])}
    b, o = split(pdk_text)
    want.update({**b, **o})
    base, over = split(text)
    now = {**base, **over}
    added: List[str] = []
    for key in list(dict.fromkeys(list(now) + list(b) + list(o))):
        sec, k = key
        v = want.get(key, "")
        if key in (("PDK", "PLATFORM"), ("PDK", "VERSION")) or (_same(v, now.get(key)) if key in now else not v):
            continue
        name = cell if sec == "PDK" else f"{cell}.{sec}"
        text = set_value(text, name, k, v)
        if sec != "DECK":
            added.append(f"[{name}] {k}")
    return text, added


_DEFAULT_TPL = {"template_dir": None, "template_glob": "*{prefix}-{start}_{vop}V*.in"}
