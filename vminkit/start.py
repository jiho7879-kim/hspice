"""vminkit 통합 메뉴: 숫자만 골라서 모든 단계를 실행한다 (CLI 옵션을 외울 필요 없음).

    python vminkit/start.py
    python vminkit/start.py --config 8nm/HD/LPP_v1.1                  # nodes/ 의 INI (node/cell/PDK)
    python vminkit/start.py --config vminkit/configs/my_node.json    # 예전 JSON 설정

작업 폴더에서 실행한다: 결과는 현재 폴더의 work/<node>/<cell>/<PDK>/ 에 생긴다.
cell 을 여러 개 고르면 같은 단계를 cell 마다 차례로 실행한다.

화면에 번호가 나오면 숫자를 입력하고, 값을 물으면 Enter 로 [기본값]을 쓴다.
각 단계는 실제로 실행되는 명령(python vminkit/...)을 먼저 보여 준다. 같은 명령을 터미널에서 직접 쳐도 된다.
메인 메뉴: 번호 = 그 단계만, Enter = 안 끝난 단계부터 끝까지 한번에. ✓ 끝남  ○ 할 일  △ 다시 필요  ✗ 실패
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

HERE = Path(__file__).resolve().parent
STATE = Path.home() / ".vminkit_start.json"
PY = sys.executable
sys.path.insert(0, str(HERE))
TARGETS: List[str] = []          # 고른 대상들 (cell 여러 개). 메뉴는 첫 대상으로 묻고 run() 이 나머지에도 같은 명령을 실행


# ---------------------------------------------------------------------------
# 입력 도우미
# ---------------------------------------------------------------------------
def _input(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        print()
        raise SystemExit(0)


def choose(title: str, options: Sequence[str], default: Optional[int] = None, back: str = "뒤로") -> int:
    """→ 고른 번호(0부터), 뒤로/종료는 -1."""
    while True:
        print(f"\n{title}")
        for i, o in enumerate(options, 1):
            print(f"  {i}. {o}")
        print(f"  0. {back}")
        d = f" [{default + 1}]" if default is not None else ""
        s = _input(f"번호{d}: ").strip()
        if not s and default is not None:
            return default
        if s == "0":
            return -1
        if s.isdigit() and 1 <= int(s) <= len(options):
            return int(s) - 1
        print("  → 목록의 번호를 입력하세요")


def ask(prompt: str, default: Any = None, cast=str) -> Any:
    while True:
        d = f" [{default}]" if default not in (None, "") else ""
        s = _input(f"{prompt}{d}: ").strip()
        if not s:
            return default
        try:
            return cast(s)
        except ValueError:
            print("  → 형식이 맞지 않습니다")


def yes(prompt: str, default: bool = False) -> bool:
    s = _input(f"{prompt} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return default if not s else s in ("y", "yes", "ㅛ", "예", "네")


BACK, ENTER = -1, -2


def menu(title: str, options: Sequence[str], enter: str = "", back: str = "뒤로") -> int:
    """단계 메뉴. Enter 에 할 일(enter)이 있으면 → ENTER, 없으면 번호를 다시 묻는다."""
    while True:
        print(f"\n{title}")
        for i, o in enumerate(options, 1):
            print(f"  {i}. {o}")
        print(f"  0. {back}")
        s = _input(f"번호 [Enter = {enter}]: " if enter else "번호: ").strip()
        if not s and enter:
            return ENTER
        if s == "0":
            return BACK
        if s.isdigit() and 1 <= int(s) <= len(options):
            return int(s) - 1
        print("  → 목록의 번호를 입력하세요")


def run_one(script: str, args: List[str]) -> int:
    cmd = [PY, str(HERE / script)] + args
    show = " ".join(shlex.quote(c) for c in ["python", f"vminkit/{script}"] + args)
    print(f"\n실행: {show}\n" + "-" * 70)
    try:
        rc = subprocess.call(cmd)
    except KeyboardInterrupt:
        rc = 130
        print("\n(중단됨)")
    print("-" * 70 + f"\n종료 코드 {rc}" + ("" if rc == 0 else "  ← 위 메시지를 확인하세요"))
    return rc


def run(script: str, args: List[str]) -> int:
    """대상이 여럿이면 --config 만 바꿔 차례로 실행. 하나가 실패해도 나머지는 하고, 끝에 실패한 대상을 알린다."""
    i = args.index("--config") + 1 if "--config" in args else -1
    if len(TARGETS) < 2 or i < 0 or args[i] != TARGETS[0]:
        return run_one(script, args)
    bad, rc = [], 0
    for t in TARGETS:
        print(f"\n##### {t}")
        r = run_one(script, args[:i] + [t] + args[i + 1:])
        if r == 130:
            return r
        if r:
            bad.append(t)
            rc = r
    if bad:
        print(f"\n실패한 대상: {', '.join(bad)}")
    return rc


# ---------------------------------------------------------------------------
# 설정
# ---------------------------------------------------------------------------
def _state() -> Dict[str, Any]:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(d: Dict[str, Any]) -> None:
    try:
        STATE.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def _remember(c: str) -> str:
    st = _state()
    st["recent"] = [c] + [r for r in st.get("recent", []) if r != c][:7]
    _save_state(st)
    return c


def ask_multi(title: str, options: Sequence[str]) -> List[int]:
    """번호 여러 개: 1,3 또는 전부 a. 취소는 []."""
    while True:
        print(f"\n{title}")
        for i, o in enumerate(options, 1):
            print(f"  {i}. {o}")
        print("  0. 취소")
        s = _input("번호 (여러 개는 1,3 / 전부는 a) [1]: ").strip().lower() or "1"
        if s == "0":
            return []
        if s in ("a", "all", "전부"):
            return list(range(len(options)))
        xs = [x for x in s.replace(",", " ").split()]
        if xs and all(x.isdigit() and 1 <= int(x) <= len(options) for x in xs):
            return sorted({int(x) - 1 for x in xs})
        print("  → 목록의 번호를 입력하세요")


def pick_node() -> Optional[str]:
    from core import nodeconf as nc
    nodes = nc.list_nodes()
    if not nodes:
        print("  → 아직 node 가 없습니다. '새 node / cell 만들기' 로 먼저 만드세요.\n    찾은 곳: "
              + ", ".join(str(r) for _, r in nc.node_roots()))
        return None
    i = choose("node", nodes, default=0, back="취소")
    return None if i < 0 else nodes[i]


def pick_target(current: Optional[str], node: Optional[str] = None, pdk: Optional[str] = None) -> Optional[str]:
    from core import nodeconf as nc
    node = node or pick_node()
    if not node:
        return current
    pdks = nc.list_files(node, "pdk")
    cells = nc.list_files(node, "cells")
    if not pdks or not cells:
        print(f"  → {node} 에 {'PDK' if not pdks else 'cell'} 파일이 없습니다. 새로 만들어 주세요.")
        return current
    if pdk is None:
        names = sorted(pdks, key=nc.natural, reverse=True)
        i = choose("PDK", [f"{n}   ({pdks[n][0]})" for n in names], default=0, back="취소")
        if i < 0:
            return current
        pdk = names[i]
    names = list(cells)
    ix = ask_multi("cell (여러 개를 고르면 같은 단계를 차례로 실행)", [f"{n}   ({cells[n][0]})" for n in names])
    if not ix:
        return current
    TARGETS[:] = [f"{node}/{names[i]}/{pdk}" for i in ix]
    return _remember(TARGETS[0])


def _save_dir(what: str) -> Optional[Path]:
    """새 INI 를 둘 nodes 폴더."""
    from core import nodeconf as nc
    roots = nc.node_roots()
    if len(roots) == 1:
        return roots[0][1]
    i = choose(f"{what} 저장 위치", [f"내 작업 폴더  {roots[0][1]}", f"공용 폴더 (모두에게 보임)  {roots[1][1]}"], default=0,
               back="취소")
    return None if i < 0 else roots[i][1]


def _write_new(p: Path, text: str) -> bool:
    if p.exists():
        print(f"  → 이미 있습니다: {p} (편집기로 고치거나 다른 이름을 쓰세요)")
        return False
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    except OSError as e:
        print(f"  → 저장하지 못했습니다: {e}")
        return False
    print(f"  만들었습니다: {p}")
    return True


def _name(prompt: str, default: Any = None) -> Optional[str]:
    from core import nodeconf as nc
    while True:
        s = ask(prompt, default)
        if not s:
            return None
        if nc.NAME_RE.match(s) and s not in (".", ".."):
            return s
        print("  → 공백과 / \\ : * ? [ ] 는 쓸 수 없습니다")


def _ask_values(text: str, items: Sequence[tuple]) -> str:
    """(section, key, 설명) 마다 지금 값을 기본값으로 묻고 바뀐 것만 고친다."""
    from core import nodeconf as nc
    now = nc.parse_text(text, "새 파일")
    for sec, key, lab in items:
        old = now.get((sec, key), "")
        v = ask(f"  {lab}", old or None)
        if v is not None and v != old:
            text = nc.set_value(text, sec, key, v)
    return text


def _ensure_common(root: Path) -> None:
    from core import nodeconf as nc
    if any((r / "common.ini").is_file() for _, r in nc.node_roots()):
        return
    print("\n공용 기본값 파일(common.ini)이 아직 없습니다. template 경로만 적으면 됩니다 (Enter = 나중에 편집).")
    text = _ask_values(nc.COMMON_TEXT, [("TEMPLATE", "INCLUDE", "include template 경로"),
                                        ("TEMPLATE", "SNMR", "SNMR template (read) 경로"),
                                        ("TEMPLATE", "BWRM", "BWRM template (write) 경로"),
                                        ("TEMPLATE", "TR", "TR template (Vtsat, corner 위치) 경로")])
    _write_new(root / "common.ini", text)


PDK_ITEMS = [("PDK", "SPICE_LIB", "SPICE_LIB (모델 파일 경로)"), ("PDK", "CORNER", "CORNER (.lib 의 TT section 이름)"),
             ("PDK", "GLOBAL", "GLOBAL"), ("PDK", "LOCAL_RDF", "LOCAL_RDF"), ("PDK", "LOCAL_GEO", "LOCAL_GEO")]


def new_pdk(current: Optional[str], node: Optional[str] = None, root: Optional[Path] = None) -> Optional[str]:
    """PDK 업데이트: 기존 PDK 파일을 복사해 버전과 SPICE_LIB 만 바꾼다. 없으면 빈 양식."""
    from core import nodeconf as nc
    first = node is not None
    node = node or pick_node()
    if not node:
        return current
    pdks = nc.list_files(node, "pdk")
    text, plat, items = nc.PDK_TEXT, None, PDK_ITEMS
    if pdks:
        names = sorted(pdks, key=nc.natural, reverse=True)
        i = choose("어느 PDK 를 복사할까요", names, default=0, back="취소")
        if i < 0:
            return current
        text = nc.read_text(pdks[names[i]][1])
        old = nc.parse_text(text, names[i])
        plat = old.get(("PDK", "PLATFORM"))
        print(f"  복사할 PDK: {names[i]}   SPICE_LIB = {old.get(('PDK', 'SPICE_LIB'), '')}")
    plat = _name("PLATFORM", plat)
    ver = _name("VERSION (예: v1.1)") if plat else None
    if not plat or not ver:
        return current
    name = f"{plat}_{ver}"
    if name in pdks:
        print(f"  → {name} 은 이미 있습니다: {pdks[name][1]}")
        return current
    text = nc.make_text(text, {("PDK", "PLATFORM"): plat, ("PDK", "VERSION"): ver})
    if pdks:
        items = PDK_ITEMS[:1]
    text = _ask_values(text, items)
    root = root or _save_dir("PDK 파일")
    if root is None or not _write_new(root / node / "pdk" / f"{name}.ini", text):
        return current
    cells = [s for s in {k[0].split(".")[0] for k in nc.parse_text(text, name)} if s.upper() not in nc.SECTIONS]
    if cells and pdks:
        print(f"  [확인] 특정 cell 만 다른 값도 그대로 복사했습니다: {', '.join(sorted(cells))}. 새 PDK 에 맞는지 파일에서 확인하세요.")
    print("  특정 cell 만 다르면 이 파일에 [HD] 또는 [HD.PU] 를 추가합니다.")
    return current if first else pick_target(current, node, name)


def new_cell(current: Optional[str]) -> Optional[str]:
    """새 node / cell: 다른 cell 을 복사하거나 빈 양식에서 질문으로 채운다."""
    from core import nodeconf as nc
    nodes = nc.list_nodes()
    i = choose("어느 node 에 만들까요", nodes + ["새 node"], default=0, back="취소")
    if i < 0:
        return current
    node = nodes[i] if i < len(nodes) else _name("node 이름 (예: 8nm)")
    cell = _name("cell 이름 (예: HD)") if node else None
    if not node or not cell:
        return current
    if cell.split(".")[0].upper() in nc.SECTIONS or "." in cell:
        print("  → 이 이름은 INI 항목 이름과 겹치거나 점(.)이 있어 쓸 수 없습니다")
        return current
    if cell in nc.list_files(node, "cells"):
        print(f"  → {node} 에 {cell} 이 이미 있습니다")
        return current
    root = _save_dir("cell 파일")
    if root is None:
        return current
    _ensure_common(root)
    srcs = [(f"{n} / {c}", p) for n in nodes for c, (_, p) in nc.list_files(n, "cells").items()]
    srcs.sort(key=lambda x: not x[0].startswith(f"{node} / "))
    text = nc.CELL_TEXT
    if srcs:
        j = choose("시작할 내용", [f"{lab} 복사" for lab, _ in srcs] + ["빈 양식"], default=0, back="취소")
        if j < 0:
            return current
        if j < len(srcs):
            text = nc.read_text(srcs[j][1])
    print("\n값을 입력하세요 (Enter = [현재 값]). 나중에 편집기로 고쳐도 됩니다.")
    items = [("CONDITION", "READ_TEMP", "read 온도 °C"), ("CONDITION", "WRITE_TEMP", "write 온도 °C"),
             ("CONDITION", "VOP", "Vop 목록 V")]
    have = nc.parse_text(text, "cell")
    for d in nc.DEVS:
        ks = [k for (s, k) in have if s == d]
        items += [(d, k, f"{d} {k}") for k in ks]
    text = _ask_values(text, items)
    if not _write_new(root / node / "cells" / f"{cell}.ini", text):
        return current
    print("  공정 변동 범위는 [VARIATION] 에 있습니다. 필요하면 편집기로 고치세요.")
    if not nc.list_files(node, "pdk"):
        print(f"\n{node} 에 PDK 파일이 없어 이어서 만듭니다.")
        new_pdk(current, node, root)
    return pick_target(current, node) if nc.list_files(node, "pdk") else current


CONVERTED: Dict[str, str] = {}      # 방금 변환한 node / PDK. 다음 cell 을 변환할 때 기본값


def _write_keep(p: Path, text: str) -> bool:
    """_write_new 와 같지만 이미 있는 파일은 .bak_<시각> 으로 남기고 바꾼다."""
    if not p.exists():
        return _write_new(p, text)
    try:
        if p.read_bytes() == text.encode("utf-8"):
            print(f"  그대로 씁니다: {p}")
            return True
        stem = f"{p.name}.bak_{time.strftime('%Y%m%d_%H%M%S')}"
        bak = next(b for b in (p.with_name(stem + (f"_{i}" if i else "")) for i in range(10000)) if not b.exists())
        shutil.copy2(p, bak)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, p)
    except OSError as e:
        print(f"  → 저장하지 못했습니다: {e}")
        return False
    print(f"  고쳤습니다: {p}   (이전 내용: {bak.name})")
    return True


def convert_json(current: Optional[str], p: Optional[str] = None) -> Optional[str]:
    from core import nodeconf as nc
    from core.config import ConfigError
    p = p or pick_json(current)
    if not p:
        return current
    was = dict(CONVERTED)
    node = _name("node 이름 (예: 8nm)", was.get("node"))
    cell = _name("cell 이름 (예: HD)") if node else None
    plat = _name("PLATFORM (예: LPP)", was.get("plat")) if cell else None
    ver = _name("VERSION (예: v1.0)", was.get("ver")) if plat else None
    if not ver:
        return current
    if cell.split(".")[0].upper() in nc.SECTIONS or "." in cell:
        print("  → 이 이름은 INI 항목 이름과 겹치거나 점(.)이 있어 쓸 수 없습니다")
        return current
    root = _save_dir("INI 파일")
    if root is None:
        return current
    fc, fp = root / node / "cells" / f"{cell}.ini", root / node / "pdk" / f"{plat}_{ver}.ini"
    if fc.exists() and not yes(f"{cell} 이 이미 있습니다: {fc}\n  이 JSON 의 값으로 바꿀까요? (지금 파일은 .bak 으로 남김)", False):
        return current
    # 공용 폴더에 저장하면 공용 폴더 파일만 기준으로 삼는다 (내 폴더 값은 다른 사람에게 안 보인다)
    roots = [r for _, r in nc.node_roots()]
    roots = roots[roots.index(root):]
    try:
        com, ce, pd, notes = nc.from_json(Path(p), cell, plat, ver)
        jc = nc.parse_text(com, "json")
        common = jc
        if any((r / "common.ini").is_file() for r in roots):
            # 공용값과 다른 것은 cell 파일에 덮어쓰기로 남겨서 JSON 과 같은 값이 나오게 한다
            merged = nc.parse_text(nc.COMMON_TEXT, "기본값")
            for r in reversed(roots):
                if (r / "common.ini").is_file():
                    merged.update(nc.read_layer(r / "common.ini"))
            extra = {k: v for k, v in jc.items() if not nc._same(v, merged.get(k))}
            extra.update({k: "" for k, v in merged.items() if v and k not in jc})   # JSON 에 없던 값
            ce, common, com = nc.make_text(ce, extra), merged, None
            if extra:
                notes.append(f"기존 common.ini 와 다른 값 {len(extra)}개는 cell 파일에 적었습니다: "
                             + ", ".join(f"[{s}] {k}" for s, k in extra))
        # 같은 PDK 를 다른 cell 이 이미 쓰고 있으면 그 파일에 이 cell 만 다른 값을 더한다
        src = next((r / node / "pdk" / fp.name for r in roots if (r / node / "pdk" / fp.name).is_file()), None)
        if src:
            pd, added = nc.add_to_pdk(nc.read_text(src), src, cell, common, ce, pd)
            if added:
                notes.append(f"PDK 파일의 값과 다른 {len(added)}개는 이 cell 에만 적용되게 PDK 파일에 더했습니다: " + ", ".join(added))
    except (nc.NodeConfError, ConfigError, OSError, ValueError, KeyError) as e:
        print(f"  → 바꾸지 못했습니다: {e}")
        return current
    for f, tx in ([(root / "common.ini", com)] if com else []) + [(fc, ce), (fp, pd)]:
        if not _write_keep(f, tx):
            return current
    CONVERTED.update(node=node, plat=plat, ver=ver)
    for n in notes:
        print(f"  [참고] {n}")
    n, bad = nc.compare_json(Path(p), nc.Target(node, cell, f"{plat}_{ver}"))
    if bad:
        print(f"\n  [주의] JSON 과 다른 값이 있습니다 ({len(bad)}개 / 비교 {n}개). INI 를 확인하세요:")
        for x in bad:
            print(f"    - {x}")
    else:
        print(f"\n  JSON 과 대조: 최종 적용값 {n}개가 모두 같습니다.")
    print("  이미 만든 덱과 시뮬레이션 결과의 폴더는 PDK 파일 [cell.DECK] 에 적혀 있고, 그대로 이어서 씁니다.\n"
          "  추출·학습 결과는 새 폴더 work/<node>/<cell>/<PDK>/ 에 다시 만듭니다.")
    return pick_target(current, node, f"{plat}_{ver}")


def pick_json(current: Optional[str]) -> Optional[str]:
    st = _state()
    cands: List[str] = []
    for p in ([current] if current else []) + st.get("recent", []) + sorted(glob.glob(str(HERE / "configs" / "*.json"))):
        if p and Path(p).is_file() and str(Path(p).resolve()) not in cands and not p.endswith("example_node.json"):
            cands.append(str(Path(p).resolve()))
    i = choose("JSON 설정 파일", cands + ["경로 직접 입력"], default=0 if cands else None, back="취소")
    if i < 0:
        return None
    if i < len(cands):
        return cands[i]
    p = ask("설정 json 경로")
    if not p or not Path(p).expanduser().is_file():
        print("  → 파일이 없습니다")
        return None
    return str(Path(p).expanduser().resolve())


def pick_config(current: Optional[str]) -> Optional[str]:
    """실행 대상 고르기와 INI 만들기."""
    from core import nodeconf as nc
    recent = [r for r in _state().get("recent", []) if nc.parse_spec(r) and not Path(r).is_file()
              and nc.parse_spec(r).node in nc.list_nodes()][:3]
    opts = [f"최근: {r}" for r in recent] + [
        "node / PDK / cell 고르기", "PDK 업데이트 (기존 PDK INI 복사 → 버전과 SPICE_LIB 만 변경)",
        "새 node / cell INI 만들기", "JSON 설정을 INI 로 바꾸기"]
    i = choose("대상", opts,
               default=0 if recent or nc.list_nodes() else len(recent) + 2, back="취소")
    if i < 0:
        return current
    if i < len(recent):
        TARGETS[:] = [recent[i]]
        return _remember(recent[i])
    return [pick_target, new_pdk, new_cell, convert_json][i - len(recent)](current)


def load_cfg(path: str) -> Optional[Dict[str, Any]]:
    from core import nodeconf as nc
    from core.config import ConfigError, load_config
    t = None if Path(path).is_file() else nc.parse_spec(path)
    if t is not None:
        try:
            nc.prepare(t)
        except nc.Changed as e:
            print(f"\n[설정이 바뀜] {t.spec}: 덱이나 결과를 만든 뒤에 INI 값이 바뀌었습니다.")
            for x in e.items:
                print(f"    {x}")
            i = choose("어떻게 할까요", ["멈추기 (INI 를 되돌리거나, 새 버전의 PDK 파일을 만들어 따로 돌리기)",
                                    "바뀐 값으로 계속 (이미 만든 덱·결과는 예전 값 그대로 남음)"], default=0, back="멈추기")
            if i != 1:
                return None
            try:
                nc.prepare(t, accept=True)
            except nc.NodeConfError as e2:
                print(f"  [설정 오류] {e2}")
                return None
        except nc.NodeConfError as e:
            print(f"\n[설정 오류] {e}")
            return None
    try:
        return load_config(path)
    except (ConfigError, OSError, ValueError) as e:
        print(f"  [설정 오류] {e}")
        return None


def load_all(c: str) -> List[tuple]:
    """고른 대상 전부의 (이름, cfg). 하나라도 설정 오류면 []."""
    out = []
    for t in (TARGETS if TARGETS and TARGETS[0] == c else [c]):
        cfg = load_cfg(t)
        if not cfg:
            return []
        out.append((t, cfg))
    return out


def pick_mode(cfg: Dict[str, Any], allow_all: bool = True) -> Optional[str]:
    modes = list(cfg["modes"])
    opts = [f"{m}  ({cfg['modes'][m].get('metric', '')})" for m in modes]
    if allow_all and len(modes) > 1:
        opts.append("전부")
    i = choose("mode", opts, default=len(opts) - 1)
    if i < 0:
        return None
    return "all" if i == len(modes) else modes[i]


def pick_temp(default_label: str = "25 °C (기본)") -> Optional[List[str]]:
    i = choose("Vtsat 온도", [default_label, "125 °C (read worst)", "-40 °C (write worst)", "직접 입력"], default=0)
    if i < 0:
        return None
    if i == 0:
        return []
    if i == 1:
        return ["--temp", "125"]
    if i == 2:
        return ["--temp", "-40"]
    t = ask("온도 °C", cast=float)
    return [] if t is None else ["--temp", f"{t:g}"]


# ---------------------------------------------------------------------------
# 옵션 (매번 묻지 않고 기본값을 쓴다. 바꾸면 ~/.vminkit_start.json 에 남는다)
# ---------------------------------------------------------------------------
OPT_ITEMS = {"workers": ("병렬 프로세스", int, 8), "save_samples": ("원시 표본 저장", bool, False),
             "threads": ("CPU 스레드", int, 4), "fit_rows": ("하이퍼파라미터 학습 행", int, 3000),
             "version": ("PrimeSim 버전", str, ""), "scale": ("GUI 화면 배율", str, "")}


def opts() -> Dict[str, Any]:
    saved = _state().get("opts") or {}
    return {k: saved.get(k, d) for k, (_, _, d) in OPT_ITEMS.items()}


def _opt_text(k: str, v: Any) -> str:
    lab, typ, _ = OPT_ITEMS[k]
    return f"{lab} {('함' if v else '안 함') if typ is bool else v or '자동'}"


def set_opts(keys: Sequence[str]) -> None:
    now = opts()
    for k in keys:
        lab, typ, _ = OPT_ITEMS[k]
        if typ is bool:
            now[k] = yes(f"{lab}?", now[k])
        elif typ is int:
            v = ask(lab, now[k], int)
            now[k] = v if v > 0 else now[k]
        else:
            v = ask(f"{lab} (자동은 -)", now[k] or "자동")
            now[k] = "" if v in ("-", "자동") else v
    st = _state()
    st["opts"] = now
    _save_state(st)


# ---------------------------------------------------------------------------
# 단계 상태
# ---------------------------------------------------------------------------
Item = List[tuple]              # 같은 항목을 대상(cell)마다 모은 것: [(대상, cfg, Step)]


def plans(pairs: List[tuple]) -> List[tuple]:
    """[(대상, cfg, Step)] 를 대상마다 진행 순서대로."""
    from core.pipeline import build_plan
    o = opts()
    return [(t, g, s) for t, g in pairs for s in build_plan(g, t, o)]


def items_of(plan: List[tuple], stage: str) -> List[Item]:
    out: Dict[str, Item] = {}
    for x in plan:
        if x[2].stage == stage:
            out.setdefault(x[2].label, []).append(x)
    return list(out.values())


def _short(t: str) -> str:
    """여러 대상 중 어느 것인지: cell 이름만으로 구별되면 cell 이름."""
    cells = [x.split("/")[1] if x.count("/") == 2 and not Path(x).is_file() else x for x in TARGETS]
    return cells[TARGETS.index(t)] if t in TARGETS and len(set(cells)) == len(cells) else t


def item_state(it: Item) -> tuple:
    """항목 하나의 (상태, 설명). 대상이 여럿이면 가장 나쁜 상태와 해당 cell."""
    sts = [(t, *s.state()) for t, _, s in it]
    if len(sts) == 1:
        return sts[0][1:]
    worst = next(k for k in ("fail", "stale", "todo", "done") if any(x[1] == k for x in sts))
    if worst == "done":
        return "done", ""
    if worst == "todo" and all(x[1] == "todo" and not x[2] for x in sts):
        return "todo", ""
    return worst, ", ".join(f"{_short(t)} {n or '안 함'}" for t, k, n in sts if k != "done")


def stage_line(plan: List[tuple], stage: str) -> tuple:
    """메인 메뉴 한 줄: (상태, 글)."""
    from core.pipeline import MARK, SIM, sim_text
    its = items_of(plan, stage)
    st = [(it[0][2].label, *item_state(it)) for it in its]
    if all(x[1] == "done" for x in st):
        return "done", f"{MARK['done']} {stage}"
    if all(x[1] == "todo" and not x[2] for x in st):
        return "todo", f"{MARK['todo']} {stage}"
    worst = next(k for k in ("fail", "stale", "todo") if any(x[1] == k for x in st))
    if stage == SIM:                        # 폴더별 수는 단계 화면에. 여기는 합계만
        return worst, f"{MARK[worst]} {stage} ({sim_text([s.counts() for it in its for _, _, s in it])})"
    if len({t for it in its for t, _, _ in it}) > 1:      # cell 이 여럿이면 cell 마다 한 마디로. 항목은 단계 화면에
        by: Dict[str, set] = {}
        for it in its:
            for t, _, s in it:
                by.setdefault(_short(t), set()).add(s.state()[0])
        word = [(t, "실패" if "fail" in v else "다시 필요" if "stale" in v else "안 함" if v == {"todo"} else "일부 남음")
                for t, v in by.items() if v != {"done"}]
        return worst, f"{MARK[worst]} {stage} (" + ", ".join(f"{t} {w}" for t, w in word) + ")"
    groups: Dict[str, List[str]] = {}
    for lab, k, note in st:
        if k != "done":
            groups.setdefault(note or "안 함", []).append(lab)
    return worst, f"{MARK[worst]} {stage} (" + " / ".join(
        k if len(v) == len(st) else f"{', '.join(v) if len(v) < 4 else f'{len(v)}개'} {k}" for k, v in groups.items()) + ")"


def run_step(s, extra: Sequence[str] = ()) -> int:
    """한 항목을 실행하고 결과를 기록한다."""
    rc = run_one(s.script, s.args + list(extra))
    s.finish(rc)
    return rc


def run_items(its: List[Item], pending: bool) -> None:
    """시뮬레이션이 아닌 항목들을 실행. 대상 하나가 실패해도 나머지는 한다. pending 이면 안 끝난 것만."""
    bad = []
    for it in its:
        for t, _, s in it:
            if pending and s.state()[0] == "done":
                continue
            lab = f"{_short(t)} · {s.label}" if len(TARGETS) > 1 else s.label
            print(f"\n=== {s.stage}: {lab} ===")
            rc = run_step(s)
            if rc == 130:
                return
            if rc:
                bad.append(lab)
    print(f"\n실패: {', '.join(bad)}" if bad else "\n끝났습니다.")


def submit(xs: List[tuple], extra: Sequence[str] = ()) -> bool:
    """시뮬레이션 항목들을 모두 제출한 뒤 끝까지 함께 관리한다. → 다음 단계로 가도 되면 True."""
    by: Dict[str, tuple] = {}
    for t, g, s in xs:                       # 대상마다 폴더를 모아 한 번에 제출
        by.setdefault(t, (g, []))[1].append(s)
    ver = opts()["version"]
    done = []
    for t, (g, ss) in by.items():
        print(f"\n=== 시뮬레이션: {_short(t) + ' · ' if len(by) > 1 else ''}{', '.join(s.label for s in ss)} ===")
        args = ["--config", t, "--no-wait"] + [a for s in ss for a in ("--dir", str(s.sim_dir))]
        rc = run_one("00s_simulate.py", args + (["--version", ver] if ver else []) + list(extra) + _clean_also(done))
        for s in ss:
            s.forget()
        if rc == 130:
            print("\n멈췄습니다. 이미 제출한 job 은 계속 돕니다. 시뮬레이션 단계를 다시 실행하면 이어서 관리합니다.")
            return False
        done.append((t, g, [s.sim_dir for s in ss]))
    try:
        ok = wait_many(done)
    except KeyboardInterrupt:
        print("\n기다리기를 멈췄습니다. job 은 계속 돕니다. 시뮬레이션 단계를 다시 실행하면 이어서 관리합니다.")
        ok = False
    for _, _, s in xs:
        s.forget()
    return ok


# ---------------------------------------------------------------------------
# 단계 화면
# ---------------------------------------------------------------------------
def stage_screen(stage: str, pairs: List[tuple]) -> None:
    from core.pipeline import DECK, EVAL, EXTRACT, MARK, SIM, TRAIN
    c, cfg = pairs[0]
    okeys = {SIM: ["version"], EXTRACT: ["workers", "save_samples"], TRAIN: ["threads", "fit_rows"],
             EVAL: ["threads"]}.get(stage, [])
    while True:
        plan = plans(pairs)
        its = items_of(plan, stage)
        if stage == SIM:
            for it in its:
                for _, _, s in it:
                    s.recount()
        st = [item_state(it) for it in its]
        acts = [(f"{MARK[k]} {it[0][2].label}" + (f" ({n})" if n else ""), None) for it, (k, n) in zip(its, st)]
        left = [it for it, (k, _) in zip(its, st) if k != "done"]
        if stage == SIM:
            acts += [("전부 다시 제출 (결과가 있는 덱도)", "redo"), ("상태 모르는 덱까지 제출 (도는 job 이 없을 때)", "resubmit"),
                     ("부산물만 삭제", "clean"), ("제출할 명령만 보기", "dry"), ("다른 폴더 제출", "dir")]
        else:
            acts.append(("전부 다시", "all"))
        acts += {DECK: [("덱 미리보기", "preview"), ("소량 테스트 덱 만들기", "smoke")],
                 TRAIN: [("다른 이름(꼬리표)으로 학습", "tag")], EVAL: [("다른 이름(꼬리표) 모델 검증", "tag")]}.get(stage, [])
        if okeys:
            o = opts()
            acts.append(("옵션 (" + ", ".join(_opt_text(k, o[k]) for k in okeys) + ")", "opt"))
        enter = "" if not left else "전부" if len(left) == len(its) else "안 끝난 것만: " + ", ".join(it[0][2].label for it in left)
        i = menu(stage, [a for a, _ in acts], enter)
        if i == BACK:
            return
        if i == ENTER:
            if stage == SIM:
                submit([x for it in left for x in it if x[2].state()[0] != "done"])
            else:
                run_items(left, True)
            return
        act = acts[i][1]
        every = [x for it in its for x in it]
        if act is None:
            if stage == SIM:
                submit(its[i])
            else:
                run_items([its[i]], False)
            return
        if act == "opt":
            set_opts(okeys)
        elif act == "all":
            run_items(its, False)
            return
        elif act == "redo":
            if yes("결과가 있는 덱까지 전부 다시 제출할까요?", False):
                submit(every, ["--redo"])
                return
        elif act == "resubmit":
            submit(every, ["--resubmit"])
            return
        elif act in ("dry", "clean"):
            for t, _ in pairs:
                a = ["--config", t] + [x for u, _, s in every if u == t for x in ("--dir", str(s.sim_dir))]
                if act == "dry":
                    run_one("00s_simulate.py", a + ["--dry-run"])
                else:
                    run_one("00s_simulate.py", a + ["--clean", "--dry-run"])
                    if yes("위 부산물을 지울까요?", True):
                        run_one("00s_simulate.py", a + ["--clean"])
        elif act == "dir":
            d = ask("덱 폴더 경로")
            if d:
                run_one("00s_simulate.py", ["--config", c, "--dir", d]
                        + (["--version", opts()["version"]] if opts()["version"] else []))
        elif act == "preview":
            xs = [it for it in its if it[0][2].preview]
            j = choose("덱 미리보기", [it[0][2].label for it in xs], default=0)
            if j >= 0:
                for t, _, s in xs[j]:
                    run_one(s.script, s.args + ["--preview"])
        elif act == "smoke":
            n = ask("Vop 당 개수", 3, int)
            mode = pick_mode(cfg)
            xs = [x for it in its for x in it if x[2].rows and mode in ("all", x[2].label)]
            if mode and n > 0 and (not any(x[2].out[0].is_file() for x in xs)
                                   or yes(f"이미 만든 덱의 조건 목록이 Vop 당 {n}개로 줄어듭니다. 계속할까요?", False)):
                for t, _, s in xs:
                    run_step(s, ["--limit", str(n)])
        elif act == "tag":
            _tagged(stage, c, cfg)


def _tagged(stage: str, c: str, cfg) -> None:
    from core.pipeline import TRAIN
    mode = pick_mode(cfg)
    if mode is None:
        return
    a = ["--config", c, "--mode", mode, "--threads", str(opts()["threads"]), "--force"]
    if stage == TRAIN:
        i = choose("학습 데이터", ["조건 15 % 를 빼고 (검증용)", "전체"], default=0)
        tag = _name("꼬리표") if i >= 0 else None
        if tag:
            run("02_train.py", a + (["--holdout", "0"] if i else []) + ["--tag", tag, "--fit-rows", str(opts()["fit_rows"])])
    else:
        tag = _name("꼬리표")
        if tag:
            run("03_evaluate.py", a + ["--tag", tag])


# ---------------------------------------------------------------------------
# 기타
# ---------------------------------------------------------------------------
def m_corners(c: str, cfg) -> None:
    i = choose("Vtsat 를 다른 온도로", ["덱 만들기", "결과 추출"], default=0)
    if i < 0:
        return
    t = pick_temp()
    if t is None:
        return
    run("00c_corners.py", ["gen" if i == 0 else "extract", "--config", c] + t + (["--force"] if i == 0 else []))


def m_budget(c: str, cfg) -> None:
    mode = pick_mode(cfg)
    if mode is not None:
        run("tools/budget_curve.py", ["--config", c, "--mode", mode, "--sizes",
                                      ask("덱 수 목록", "250,500,750,1000,1250,1500,2000"),
                                      "--threads", str(opts()["threads"])])


def m_sigma(c: str, cfg) -> None:
    mode = pick_mode(cfg, allow_all=False)
    if mode is None:
        return
    ds = Path(cfg["work_dir"]) / "01_extract" / f"dataset_{mode}.csv"
    a = [str(ask("dataset csv", str(ds)))]
    if not Path(a[0]).is_file():
        print(f"  → 파일이 없습니다: {a[0]} (먼저 결과 추출을 실행하세요)")
        return
    cond = ask("conditions_<mode>.csv (없으면 Enter)", "")
    run("tools/diagnose_sigma.py", a + ([cond] if cond else []))


def m_studio(c: str, cfg) -> None:
    s = opts()["scale"]
    run_one("04_studio.py", ["--config", c] + (["--scale", s] if s else []))


def m_files(c: str, cfg) -> None:
    """만들어진 결과 파일."""
    for t, g in load_all(c):
        wd = Path(g["work_dir"])
        print(f"\n{t}  {wd.resolve()}")
        for lab, pat in [("덱 생성 요약", "00_gen_decks/gen_*.md"), ("Corner 위치", "00c_corners/**/corners.json"),
                         ("추출 데이터", "01_extract/dataset_*.csv"), ("QC 리포트", "01_extract/qc_*.md"),
                         ("Corner MC", "00d_corner_mc/*/dataset_*.csv"), ("학습 모델", "02_train/*/model.pkl"),
                         ("Corner 보정", "00d_corner_mc/*/correction.pkl"), ("보정 리포트", "00d_corner_mc/*/fit_*.md"),
                         ("평가 리포트", "03_evaluate/**/*.md"), ("덱 수 평가", "02b_budget/*/budget.md"),
                         ("시뮬레이션 로그", "00s_simulate/run_*.log")]:
            hits = sorted(glob.glob(str(wd / pat), recursive=True))
            if hits:
                print(f"  {lab}: " + ", ".join(str(Path(h).relative_to(wd)) for h in hits[-4:]))


def m_etc(c: Optional[str]) -> Optional[str]:
    fns = [m_files, m_budget, m_sigma, m_corners]
    i = choose("기타", ["결과 파일 목록", "덱 수 평가 (Vop 당 몇 개면 충분한가)", "sigma 진단", "Vtsat 를 다른 온도로 뽑기",
                      f"{_opt_text('scale', opts()['scale'])}", "예전 JSON 설정 그대로 쓰기"])
    if i < 0:
        return c
    if i == 4:
        set_opts(["scale"])
    elif i == 5:
        p = pick_json(c)
        if p:
            TARGETS[:] = [p]
            return _remember(p)
    else:
        cfgs = load_all(c) if c else []
        if cfgs:
            fns[i](c, cfgs[0][1])
        elif not c:
            print("  → 먼저 대상을 고르세요")
    return c


def _sim():
    import importlib
    return importlib.import_module("00s_simulate")


def _clean_also(items) -> List[str]:
    """먼저 제출한 cell 들: 다음 cell 을 제출하는 동안에도 부산물을 정리하게 한다."""
    return [x for t, _, _ in items for x in ("--clean-also", t)]


def wait_many(items) -> bool:
    """items = [(설정, cfg, 덱 폴더들)]. 모든 job 이 끝날 때까지 전부 한꺼번에 집계하면서 끝난 덱의 부산물을 지운다.
    → True 면 다음 단계로. 일부가 kill 되어도 나머지는 끝까지 기다리고, 그 뒤에 결과가 없는 덱을 어떻게 할지 묻는다."""
    from core.jobs import Group
    sim = _sim()
    every = min(sim.poll_sec(g.get("simulate")) for _, g, _ in items)
    while True:
        tr = Group([sim.make_tracker(g, dirs) for _, g, dirs in items])     # 새 제출 기록을 읽는다
        cl = sim.wait(tr, every)
        sim.print_clean(tr)
        lack = {p.parent.resolve() for k in ("failed", "changed", "unknown", "new") for p in cl[k]}
        if not lack:
            return bool(cl["done"])
        sim.print_status(cl)
        left = sum(len(cl[k]) for k in ("failed", "changed", "unknown", "new"))
        i = choose(f"도는 job 이 없는데 결과가 없는 덱이 {left}개 있습니다",
                   ["결과가 없는 덱만 다시 제출하고 계속 관리하기", "있는 결과로 다음 단계 진행 (빠진 덱은 추출에서 제외)",
                    "여기서 멈추기"], default=0)
        if i != 0:
            return i == 1
        sent = []
        for t, g, dirs in items:
            again = [d for d in dirs if Path(d).resolve() in lack]
            if not again:
                continue
            args = ["--config", t, "--no-wait"] + (["--resubmit"] if cl["unknown"] else []) + _clean_also(sent)
            for d in again:
                args += ["--dir", str(d)]
            if run_one("00s_simulate.py", args) == 130:     # 폴더를 직접 주므로 대상마다 반복하지 않는다
                return False
            sent.append((t, g, dirs))


def m_all(pairs: List[tuple]) -> None:
    """안 끝난 단계를 끝까지. 대상이 여럿이면 덱 생성과 제출을 모두 끝낸 뒤 결과를 함께 기다린다."""
    from core.pipeline import DECK, MARK, SIM, STAGES
    plan = plans(pairs)
    many = len(pairs) > 1
    skip = set()
    part = [(t, s) for t, _, s in plan if s.rows and s.out[0].is_file() and s.state()[0] == "todo"]
    if part:
        i = choose("학습 덱이 일부만 있습니다: " + ", ".join(f"{_short(t) + ' ' if many else ''}{s.label} {s.state()[1]}"
                                                  for t, s in part),
                   ["나머지 덱도 만들어 진행", "있는 덱만으로 진행"], default=0, back="취소")
        if i < 0:
            return
        if i == 1:
            skip = {id(s) for _, s in part}

    def pending(s) -> bool:
        return id(s) not in skip and s.state()[0] != "done"
    todo = [x for x in plan if pending(x[2])]
    if not todo:
        print("\n모든 단계가 끝나 있습니다.")
        return
    print("\n할 일")
    for stage in STAGES:
        its = items_of(todo, stage)
        if its:
            cells = {t: _short(t) for it in its for t, _, _ in it}
            kinds = [item_state(it)[0] for it in its]
            mark = MARK[next(k for k in ("fail", "stale", "todo") if k in kinds)]
            print(f"  {mark} {stage}: " + ", ".join(it[0][2].label for it in its)
                  + (f"  [{', '.join(cells.values())}]" if many else ""))
    if any(x[2].stage in (DECK, SIM) for x in todo):
        print("  새 결과가 나오면 결과 추출부터 다시 합니다.")
    if not yes("진행할까요?", True):
        return

    def go(stage: str, target: Optional[str] = None) -> bool:
        for t, _, s in plan:
            if s.stage != stage or target not in (None, t) or not pending(s):
                continue
            lab = f"{_short(t)} · {s.label}" if many else s.label
            print(f"\n=== {stage}: {lab} ===")
            if run_step(s):
                print(f"\n'{stage}: {lab}' 에서 멈췄습니다. 고친 뒤 메인 메뉴에서 Enter 를 누르면 여기부터 이어서 합니다.")
                return False
        return True
    if not go(DECK):
        return
    for _, _, s in plan:
        if s.stage == SIM:
            s.recount()
    sims = [x for x in plan if x[2].stage == SIM and pending(x[2])]
    if sims and not submit(sims):
        return
    for t, _ in pairs:                      # 뒤 단계는 대상마다 끝까지
        for stage in STAGES[2:]:
            if not go(stage, t):
                return
    print("\n모두 끝났습니다.")
    m_files(pairs[0][0], pairs[0][1])


def m_publish(c: str, cfg) -> None:
    """학습 결과를 공용 models/ 로 복사 → 모두의 GUI 에 추천 모델로 나온다."""
    from core import library
    for t, g in load_all(c):
        wd = Path(g["work_dir"])
        tg = g.get("target")
        if tg:
            ids = [tg["node"], tg["cell"], tg["pdk"]]
        else:
            print(f"\n{t}: 공용 목록에 보일 이름을 정합니다")
            node = _name("node 이름 (예: 8nm)")
            cell = _name("cell 이름 (예: HD)") if node else None
            pdk = _name("PDK (PLATFORM_VERSION, 예: LPP_v1.0)") if cell else None
            if not pdk:
                return
            ids = [node, cell, pdk]
        names = sorted(p.parent.name for p in (wd / "02_train").glob("*/model.pkl"))
        dst = library.shared_models().joinpath(*ids)
        print(f"\n{wd}  →  {dst}\n  모델: {', '.join(names) or '없음'}   (덱과 시뮬레이션 결과는 복사하지 않음)")
        lack = [m for m in g["modes"] if f"{m}_all" not in names]
        if names and lack:
            print(f"  [주의] 전체 데이터로 학습한 최종 모델(_all)이 없습니다: {', '.join(lack)}. 검증용 모델이 올라갑니다.")
        if not names:
            print("  → 먼저 학습하세요")
            continue
        if dst.exists():
            print("  → 공용 폴더에 같은 버전이 이미 있어 건너뜁니다. 바꾸려면 그 폴더의 이름을 바꾸거나 지운 뒤 다시 하세요.")
            continue
        if not yes("공용 폴더에 올릴까요? (모두에게 추천 모델로 보임)", True):
            continue
        try:
            library.publish(wd, *ids)
        except (OSError, ValueError) as e:
            print(f"  → 올리지 못했습니다: {e}")
            continue
        if yes("GUI 가 바로 열리게 미리 계산해 둘까요? (모델당 약 1.2 GB)", True):
            from core.studio_engine import load_model
            for p in library.preferred(sorted((dst / "02_train").glob("*/model.pkl"))):
                load_model(p, log=lambda m: print(f"    {m}"))


def main(argv: Optional[List[str]] = None) -> None:
    from core import nodeconf as nc
    from core.pipeline import STAGES
    ap = argparse.ArgumentParser(description="vminkit 통합 메뉴")
    ap.add_argument("--config", nargs="*", default=None,
                    help="node/cell/PDK (예: 8nm/HD/LPP_v1.1, 여러 개 가능) 또는 설정 json 경로")
    a = ap.parse_args(argv)
    print(f"vminkit · SRAM Vmin 예측 도구\n작업 폴더 {Path.cwd()}")

    def usable(x: str) -> bool:
        t = nc.parse_spec(x)
        return Path(x).is_file() or bool(t and t.cell in nc.list_files(t.node, "cells")
                                         and t.pdk in nc.list_files(t.node, "pdk"))
    if a.config:
        TARGETS[:] = [str(Path(x).resolve()) if Path(x).is_file() else x for x in a.config]
    else:                                   # 마지막에 쓰던 대상
        TARGETS[:] = [x for x in _state().get("targets") or _state().get("recent", [])[:1] if usable(x)]
    c: Optional[str] = TARGETS[0] if TARGETS else pick_config(None)
    while True:
        if c and _state().get("targets") != TARGETS:
            _remember(c)
            st = _state()
            st["targets"] = list(TARGETS)
            _save_state(st)
        pairs = load_all(c) if c else []     # INI 를 고쳤을 수 있으니 매번 다시 읽는다
        lines, first = list(STAGES), 0
        if pairs:
            plan = plans(pairs)
            st5 = [stage_line(plan, s) for s in STAGES]
            lines = [x[1] for x in st5]
            first = next((i for i, x in enumerate(st5, 1) if x[0] != "done"), 0)
        head = (", ".join(TARGETS) if c else "(대상 없음)") + ("  [설정 오류]" if c and not pairs else "")
        is_json = bool(c) and Path(c).is_file()
        i = menu(head, lines + ["GUI 실행", "공용 폴더에 올리기", "대상 바꾸기 · INI 설정 (PDK 업데이트, 새 cell)",
                                "기타 (분석 도구, JSON 설정)"] + (["이 JSON 을 INI 로 바꾸기"] if is_json else []),
                 (f"{first}번부터 끝까지 한번에" if first < len(STAGES) else f"{first}번 실행") if first else "", back="종료")
        if i == BACK:
            print("종료합니다.")
            return
        try:
            if i == 7:
                c = pick_config(c)
            elif i == 8:
                c = m_etc(c)
            elif i == 9:
                c = convert_json(c, c)
            elif not pairs:
                print("  → 위 항목을 INI 에서 고치거나 다른 대상을 고르세요" if c else "  → 먼저 대상을 고르세요")
                if not c:
                    c = pick_config(c)
            elif i == ENTER:
                m_all(pairs)
            elif i < len(STAGES):
                stage_screen(STAGES[i], pairs)
            elif i == 5:
                m_studio(c, pairs[0][1])
            else:
                m_publish(c, pairs[0][1])
        except KeyboardInterrupt:
            print("\n(취소)")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n종료합니다.")
