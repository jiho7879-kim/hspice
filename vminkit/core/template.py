"""#이름# 자리표시자 template 채우기 (사내 include.param.tpl + snmr/bwrm template 방식).

덱 한 개 = include template(채움) + mode template(채움).
값의 출처 (뒤에 오는 것이 앞의 것을 덮는다):
  1. deck_template.values            노드 공통 고정값 (라이브러리, 코너, MC 횟수, 사이즈, OFFSET_* ...)
  2. modes.<mode>.values             mode 별 고정값 (TEMP 등)
  3. 덱마다 자동으로 채우는 값        VTMSKEW_/VTSLSKEW_/MOMSKEW_{PU,PG,PD}, VDDA(=Vop),
                                     VWL(= Vop x wl_ratio, 10번째 축)
   CPL (11번째 축, write assist): #VDDA# 는 VOP 정의에도 쓰여서 건드리지 않고, '.param VDDA' 줄의
   #OFFSET_VDDA# 만 (설정 OFFSET_VDDA − Vop x CPL/100) 으로 바꾼다 → 셀 전원 VDDA 만 Vop x (1 − CPL%).
값을 문자열 "=VOP" 로 적으면 그 덱의 Vop 가 들어간다 (예: VBL 을 Vop 에 맞출 때).

채운 뒤 '#이름' 이 하나라도 남으면 (값이 없거나 '#' 짝이 안 맞는 오타) 멈추고 목록을 보여준다.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Set, Tuple

TOKEN = re.compile(r"#([A-Za-z_][A-Za-z0-9_]*)#")
LEFTOVER = re.compile(r"#[A-Za-z_][A-Za-z0-9_]*#?")

# 덱마다 코드가 채우는 이름 (설정에 적으면 무시하지 않고 오류로 알린다)
AUTO_KEYS = tuple(f"{fam}_{dev}" for fam in ("VTMSKEW", "VTSLSKEW", "MOMSKEW")
                  for dev in ("PU", "PG", "PD")) + ("VDDA", "VWL")


def tokens(text: str) -> Set[str]:
    return set(TOKEN.findall(text))


def _fmt(v: Any) -> str:
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, float):
        return f"{v:.10g}"
    return str(v)


def todo_keys(values: Dict[str, Any]) -> List[str]:
    """설정에 아직 "TODO" 로 남은 값."""
    return sorted(k for k, v in values.items() if isinstance(v, str) and v.strip().upper() == "TODO")


def fill(text: str, values: Dict[str, Any], vop: float, src: str) -> str:
    def rep(m: "re.Match[str]") -> str:
        key = m.group(1)
        if key not in values:
            return m.group(0)
        v = values[key]
        if isinstance(v, str) and v.strip().upper() == "=VOP":
            return _fmt(float(vop))
        return _fmt(v)

    out = TOKEN.sub(rep, text)
    left = check_leftover(out)
    if left:
        raise RuntimeError(f"[{src}] 채우지 못한 자리표시자: {', '.join(left)}")
    return out


def check_leftover(text: str) -> List[str]:
    """채운 뒤 남은 '#이름' 목록. 줄 번호를 같이 준다 (주석 줄 '*' 는 건너뜀)."""
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("*"):
            continue
        for m in LEFTOVER.finditer(line):
            out.append(f"{m.group(0)} ({i}행)")
    return out


def split_keys(include: str, mode_tpl: str, values: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """(template 에 있는데 값이 없는 이름, 값은 있는데 template 에 없는 이름)."""
    need = tokens(include) | tokens(mode_tpl)
    have = set(values)
    return sorted(need - have), sorted(have - need)


VDDA_LINE = re.compile(r"^(\s*\.param\s+VDDA\s*=.*)$", re.IGNORECASE | re.MULTILINE)


def has_cpl_hook(text: str) -> bool:
    """'.param VDDA = ...' 줄에 #OFFSET_VDDA# 가 있는가 (CPL 을 넣을 자리)."""
    return any("#OFFSET_VDDA#" in m.group(1) for m in VDDA_LINE.finditer(text))


def apply_cpl(text: str, drop: float, offset: Any, src: str) -> str:
    """'.param VDDA' 줄의 #OFFSET_VDDA# 만 (offset − drop) 으로. 다른 줄(VOP, VWL, VBL ...)의 #OFFSET_VDDA# 는 그대로.
    drop = Vop x CPL/100 (V)."""
    if not drop:
        return text
    try:
        off = float(offset)
    except (TypeError, ValueError):
        raise RuntimeError(f"[{src}] CPL: OFFSET_VDDA 값이 숫자가 아님: {offset!r}")
    val = _fmt(round(off - float(drop), 9))
    n = 0

    def rep(m: "re.Match[str]") -> str:
        nonlocal n
        if "#OFFSET_VDDA#" not in m.group(1):
            return m.group(0)
        n += 1
        return m.group(1).replace("#OFFSET_VDDA#", val)
    out = VDDA_LINE.sub(rep, text)
    if not n:
        raise RuntimeError(f"[{src}] CPL: '.param VDDA = ... #OFFSET_VDDA# ...' 줄이 없습니다 (CPL 을 넣을 자리)")
    return out


def auto_values(params: Dict[str, str], vop: float, vwl: float) -> Dict[str, Any]:
    """core.doe.deck_params 결과(문자열) + Vop + VWL → 자동 채움 값."""
    out: Dict[str, Any] = dict(params)
    out["VDDA"] = f"{vop:g}"
    out["VWL"] = f"{vwl:.6g}"
    return out


def conflicting(user_keys: Iterable[str]) -> List[str]:
    return sorted(set(user_keys) & set(AUTO_KEYS))
