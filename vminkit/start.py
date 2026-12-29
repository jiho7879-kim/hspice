"""vminkit 통합 메뉴: 숫자만 골라서 모든 단계를 실행한다 (CLI 옵션을 외울 필요 없음).

    python vminkit/start.py
    python vminkit/start.py --config 8nm/HD/LPP_v1.1                  # nodes/ 의 INI (node/cell/PDK)
    python vminkit/start.py --config vminkit/configs/my_node.json    # 예전 JSON 설정

작업 폴더에서 실행한다: 결과는 현재 폴더의 work/<node>/<cell>/<PDK>/ 에 생긴다.
cell 을 여러 개 고르면 같은 단계를 cell 마다 차례로 실행한다.

화면에 번호가 나오면 숫자를 입력하고, 값을 물으면 Enter 로 [기본값]을 쓴다.
각 단계는 실제로 실행되는 명령(python vminkit/...)을 먼저 보여 준다. 같은 명령을 터미널에서 직접 쳐도 된다.
단계끼리 자동으로 이어 실행하지 않는다 (결과를 보고 다음을 고른다).
"""
from __future__ import annotations

import argparse
import glob
import json
import shlex
import subprocess
import sys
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


def pause() -> None:
    _input("\n(Enter 를 누르면 메뉴로)")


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
                                        ("TEMPLATE", "READ", "read(snmr) template 경로"),
                                        ("TEMPLATE", "WRITE", "write(bwrm) template 경로"),
                                        ("TEMPLATE", "VTSAT", "Vtsat(corner) template 경로, 없으면 Enter")])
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


def convert_json(current: Optional[str]) -> Optional[str]:
    from core import nodeconf as nc
    from core.config import ConfigError
    p = pick_json(current)
    if not p:
        return current
    node = _name("node 이름 (예: 8nm)")
    cell = _name("cell 이름 (예: HD)") if node else None
    plat = _name("PLATFORM (예: LPP)") if cell else None
    ver = _name("VERSION (예: v1.0)") if plat else None
    if not ver:
        return current
    root = _save_dir("INI 파일")
    if root is None:
        return current
    try:
        com, ce, pd, notes = nc.from_json(Path(p), cell, plat, ver)
    except (nc.NodeConfError, ConfigError, OSError, ValueError, KeyError) as e:
        print(f"  → 바꾸지 못했습니다: {e}")
        return current
    existing = next((r / "common.ini" for _, r in nc.node_roots() if (r / "common.ini").is_file()), None)
    if existing:
        # 공용값과 다른 것은 cell 파일에 덮어쓰기로 남겨서 JSON 과 같은 값이 나오게 한다
        merged = nc.parse_text(nc.COMMON_TEXT, "기본값")
        for _, r in reversed(nc.node_roots()):
            if (r / "common.ini").is_file():
                merged.update(nc.read_layer(r / "common.ini"))
        extra = {k: v for k, v in nc.parse_text(com, "json").items() if not nc._same(v, merged.get(k))}
        ce = nc.make_text(ce, extra)
        if extra:
            notes.append(f"기존 common.ini 와 다른 값 {len(extra)}개는 cell 파일에 적었습니다: "
                         + ", ".join(f"[{s}] {k}" for s, k in extra))
    files = [(root / node / "cells" / f"{cell}.ini", ce), (root / node / "pdk" / f"{plat}_{ver}.ini", pd)]
    if not existing:
        files.insert(0, (root / "common.ini", com))
    dup = [str(f) for f, _ in files if f.exists()]
    if dup:
        print("  → 이미 있어서 멈춥니다: " + ", ".join(dup))
        return current
    for f, tx in files:
        _write_new(f, tx)
    for n in notes:
        print(f"  [참고] {n}")
    print("  JSON 의 덱·결과 폴더는 옮기지 않습니다. 새 결과는 work/<node>/<cell>/<PDK>/ 에 생깁니다.")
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
        "node / PDK / cell 고르기", "PDK 업데이트 (기존 PDK 복사 → 버전과 SPICE_LIB 만 변경)",
        "새 node / cell 만들기", "예전 JSON 설정 그대로 쓰기", "JSON 설정을 INI 로 바꾸기"]
    i = choose(f"무엇을 실행할까요  (작업 폴더: {Path.cwd()})", opts,
               default=0 if recent or nc.list_nodes() else len(recent) + 2, back="취소")
    if i < 0:
        return current
    if i < len(recent):
        TARGETS[:] = [recent[i]]
        return _remember(recent[i])
    k = i - len(recent)
    if k == 3:
        p = pick_json(current)
        if p:
            TARGETS[:] = [p]
            return _remember(p)
        return current
    return [pick_target, new_pdk, new_cell, None, convert_json][k](current)  # type: ignore[misc]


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
# 메뉴 항목
# ---------------------------------------------------------------------------
def m_gen(c: str, cfg) -> None:
    mode = pick_mode(cfg)
    if mode is None:
        return
    i = choose("덱 생성 (00_gen_decks)", ["미리보기 (첫 덱의 바뀌는 줄만, 파일 안 씀)",
                                         "스모크 (Vop 당 N개만)", "전체 생성 (Vop 당 doe.n_cond 개)"], default=0)
    if i < 0:
        return
    a = ["--config", c, "--mode", mode]
    if i == 0:
        a.append("--preview")
    elif i == 1:
        a += ["--limit", str(ask("Vop 당 개수", 3, int))]
    if i > 0 and yes("기존 덱이 있으면 덮어쓸까요 (--force)?", False):
        a.append("--force")
    run("00_gen_decks.py", a)


def m_sim(c: str, cfg) -> None:
    i = choose("PrimeSim 시뮬레이션 (primesim_sub 배치 제출)",
               ["학습 덱 (00_gen_decks 폴더)", "Corner Vtsat 덱 (00c_corners)", "Corner MC 덱 (00d_corner_mc)",
                "폴더 직접 입력"], default=0)
    if i < 0:
        return
    a = ["--config", c]
    if i in (0, 2):
        mode = pick_mode(cfg)
        if mode is None:
            return
        a += ["--target", "decks" if i == 0 else "corner_mc", "--mode", mode]
    elif i == 1:
        a += ["--target", "corners"]
    else:
        d = ask("덱 폴더 경로")
        if not d:
            return
        a += ["--dir", d]
    v = ask("PrimeSim 버전 (Enter = .lib 에서 자동)", "")
    if v:
        a += ["--version", v]
    run("00s_simulate.py", a + ["--dry-run"])
    i = choose("어떻게 할까요? (제출한 뒤 모든 job 이 끝날 때까지 RUN/PEND 를 집계하면서 끝난 덱의 부산물을 계속 지웁니다)",
               ["결과가 없는 덱만 제출 (결과 있음은 건너뛰고, 실행 중인 job 은 이어서 관리)", "결과가 있는 덱까지 전부 다시 제출",
                "결과가 없는 덱 + 상태 모르는 덱 제출 (도는 job 이 없는 것을 확인했을 때)",
                "제출하지 않고 끝난 job 의 부산물만 삭제"], default=0, back="취소")
    if i < 0:
        return
    if i == 3:
        run("00s_simulate.py", a + ["--clean", "--dry-run"])
        if yes("위 부산물을 지울까요?", True):
            run("00s_simulate.py", a + ["--clean"])
        return
    a += [[], ["--redo"], ["--resubmit"]][i]
    if len(TARGETS) < 2 or TARGETS[0] != c or "--dir" in a:
        run_one("00s_simulate.py", a)
        return
    # 여러 cell: 전부 제출한 뒤 한꺼번에 기다린다 (앞 cell 이 끝날 때까지 다음 cell 제출이 밀리지 않게)
    sim = _sim()
    items = []
    for t, g in load_all(c):
        print(f"\n##### {t}")
        b = [t if x == c else x for x in a]
        if run_one("00s_simulate.py", b + ["--no-wait"] + _clean_also(items)) == 130:
            return
        k = b.index("--target") + 1
        modes = list(g["modes"]) if "--mode" not in b or b[b.index("--mode") + 1] == "all" else [b[b.index("--mode") + 1]]
        items.append((t, g, sim.target_dirs(g, b[k], modes)))
    try:
        wait_many(items)
    except KeyboardInterrupt:
        print("\n기다리기를 멈췄습니다. job 은 계속 돕니다. 같은 메뉴를 다시 실행하면 이어서 관리합니다.")


def m_extract(c: str, cfg) -> None:
    mode = pick_mode(cfg)
    if mode is None:
        return
    a = ["--config", c, "--mode", mode, "--workers", str(ask("병렬 프로세스 수", 8, int))]
    if yes("기존 결과 덮어쓰기 (--force)?", True):
        a.append("--force")
    if yes("덱별 원시 MC 표본도 저장 (--save-samples, 용량 큼)?", False):
        a.append("--save-samples")
    run("01_extract.py", a)


def m_train(c: str, cfg) -> None:
    mode = pick_mode(cfg)
    if mode is None:
        return
    a = ["--config", c, "--mode", mode]
    i = choose("학습 방식", ["검증용: 조건 15 % hold-out (평가 단계에서 오차 확인)", "최종: 전체 데이터로 학습 (hold-out 0)"],
               default=0)
    if i < 0:
        return
    if i == 1:
        a += ["--holdout", "0", "--tag", ask("결과 폴더 꼬리표 (예: all)", "all")]
    a += ["--threads", str(ask("CPU 스레드 수", 4, int)), "--fit-rows", str(ask("하이퍼파라미터 학습 행 수", 3000, int))]
    if yes("기존 결과 덮어쓰기 (--force)?", True):
        a.append("--force")
    run("02_train.py", a)


def m_eval(c: str, cfg) -> None:
    mode = pick_mode(cfg)
    if mode is None:
        return
    a = ["--config", c, "--mode", mode, "--threads", str(ask("CPU 스레드 수", 4, int))]
    t = ask("학습 꼬리표 (없으면 Enter)", "")
    if t:
        a += ["--tag", t]
    a.append("--force")
    run("03_evaluate.py", a)


def m_corners(c: str, cfg) -> None:
    i = choose("Global corner 위치 (00c_corners, Vtsat)", ["Vtsat 덱 만들기 (gen)", "결과 → corners.json (extract)"],
               default=0)
    if i < 0:
        return
    t = pick_temp()
    if t is None:
        return
    a = ["gen" if i == 0 else "extract", "--config", c] + t
    if i == 0 and yes("기존 덱 덮어쓰기 (--force)?", False):
        a.append("--force")
    run("00c_corners.py", a)


def m_corner_mc(c: str, cfg) -> None:
    i = choose("Signoff corner 보정 (00d_corner_mc, FSG/SFG 실제 corner MC)",
               ["덱 미리보기", "덱 만들기 (gen, mode 당 corner 2 x Vop 5 x n_points, 기본 100개)", "결과 추출 (extract)", "보정 파일 만들기 (fit, 02_train 뒤. model.pkl 은 그대로)"],
               default=0)
    if i < 0:
        return
    mode = pick_mode(cfg)
    if mode is None:
        return
    act = ["gen", "gen", "extract", "fit"][i]
    a = [act, "--config", c, "--mode", mode]
    if i == 0:
        a.append("--preview")
    if i == 1 and yes("기존 덱 덮어쓰기 (--force)?", False):
        a.append("--force")
    if i == 2:
        a += ["--workers", str(ask("병렬 프로세스 수", 4, int))]
    run("00d_corner_mc.py", a)


def m_tools(c: str, cfg) -> None:
    i = choose("분석 도구", ["Vop 당 덱 수 평가 (budget_curve: 몇 개면 충분한가)",
                          "sigma 진단 (diagnose_sigma: 축 읽기·sigma 이상 확인)"], default=0)
    if i < 0:
        return
    if i == 0:
        mode = pick_mode(cfg)
        if mode is None:
            return
        a = ["--config", c, "--mode", mode, "--sizes", ask("덱 수 목록", "250,500,750,1000,1250,1500,2000"),
             "--threads", str(ask("CPU 스레드 수", 4, int))]
        run("tools/budget_curve.py", a)
    else:
        mode = pick_mode(cfg, allow_all=False)
        if mode is None:
            return
        ds = Path(cfg["work_dir"]) / "01_extract" / f"dataset_{mode}.csv"
        a = [str(ask("dataset csv", str(ds)))]
        if not Path(a[0]).is_file():
            print(f"  → 파일이 없습니다: {a[0]} (먼저 결과 추출을 실행하세요)")
            return
        cond = ask("conditions_<mode>.csv (없으면 Enter)", "")
        if cond:
            a.append(cond)
        run("tools/diagnose_sigma.py", a)


def m_studio(c: str, cfg) -> None:
    a = ["--config", c]
    s = ask("화면 배율 (예: 1.25, 그대로면 Enter)", "")
    if s:
        a += ["--scale", s]
    run_one("04_studio.py", a)


def m_status(c: str, cfg) -> None:
    """지금까지 만들어진 결과 한눈에."""
    for t, g in load_all(c):
        _status_one(t, g)


def _status_one(c: str, cfg) -> None:
    wd = Path(cfg["work_dir"])
    print(f"\n설정 {c}\nwork_dir {wd.resolve()}")
    checks = [("덱 생성 요약", "00_gen_decks/gen_*.md"), ("Corner 위치", "00c_corners/**/corners.json"),
              ("Corner MC 데이터", "00d_corner_mc/*/dataset_*.csv"), ("Corner 보정", "00d_corner_mc/*/correction.pkl"),
              ("추출 데이터", "01_extract/dataset_*.csv"), ("QC 리포트", "01_extract/qc_*.md"),
              ("학습 모델", "02_train/*/model.pkl"), ("덱 수 평가", "02b_budget/*/budget.md"),
              ("평가 리포트", "03_evaluate/**/*.md"), ("시뮬레이션 로그", "00s_simulate/run_*.log")]
    for lab, pat in checks:
        hits = sorted(glob.glob(str(wd / pat), recursive=True))
        print(f"  {'✓' if hits else '·'} {lab:<14} " + (", ".join(str(Path(h).relative_to(wd)) for h in hits[:4])
                                                         + (" …" if len(hits) > 4 else "") if hits else "-"))
    for m, mm in cfg["modes"].items():
        d = Path(mm.get("deck_out_dir") or wd / "00_gen_decks" / m)
        if d.is_dir():
            import importlib
            sim = importlib.import_module("00s_simulate")
            print(f"  · {m} 덱 폴더 {d}\n      {sim.status_line(sim.make_tracker(cfg, [d]).classify())}")


def _sim():
    import importlib
    return importlib.import_module("00s_simulate")


def _clean_also(items) -> List[str]:
    """먼저 제출한 cell 들: 다음 cell 을 제출하는 동안에도 부산물을 정리하게 한다."""
    return [x for t, _, _ in items for x in ("--clean-also", t)]


def wait_sims(cfg, dirs: List[Path], cfg_path: Optional[str] = None) -> bool:
    return wait_many([(cfg_path or cfg["_path"], cfg, dirs)])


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


def m_all(c: str, cfg) -> None:
    """진행 순서대로 안 끝난 단계만 한번에. 대상이 여럿이면 덱 생성과 제출을 모두 끝낸 뒤 결과를 기다린다."""
    from core.pipeline import build_plan, corners_enabled
    pairs = [(c, cfg)] if len(TARGETS) < 2 or TARGETS[0] != c else load_all(c)
    many = len(pairs) > 1
    todo, finished = [], []
    print("\n진행 순서와 상태 (✓ 끝남, ○ 할 일)")
    for t, g in pairs:
        if many:
            print(f" {t}")
        grp = None
        for s in build_plan(g, t):
            ok = s.done()
            if s.group != grp:
                grp = s.group
                print(f"  [{grp}]")
            print(f"    {'✓' if ok else '○'} {s.label}")
            if not ok:
                todo.append((t, g, s))
            elif s.sim_dirs:
                finished.append((t, g, s.sim_dirs))
        if not corners_enabled(g):
            print("  (설정에 corners.template 파일이 없어 corner 단계는 뺐습니다)")
    if finished:              # 지난번에 기다리다 멈춘 뒤 끝난 job 의 부산물
        from core.jobs import Group
        old = Group([_sim().make_tracker(g, dirs) for _, g, dirs in finished])
        _sim().check(old)
        _sim().print_clean(old)
    if not todo:
        print("\n모든 단계가 끝나 있습니다. 다시 하려면 단계별 메뉴에서 실행하세요.")
        return
    # 덱 생성(전부) → 제출(전부) → 기다리기(전부) → 나머지 (대상 순서대로)
    order = [x for x in todo if x[2].group == "덱 생성"], [x for x in todo if x[2].sim_dirs], \
            [x for x in todo if x[2].group != "덱 생성" and not x[2].sim_dirs]
    print(f"\n할 일 {len(todo)}개를 위 순서대로 실행합니다. 실패하면 거기서 멈춥니다.")
    if not yes("진행할까요?", True):
        return

    def step(t, s) -> bool:
        if s.done():          # 앞 단계가 같이 끝냈을 수 있음
            return True
        lab = f"{t} · {s.label}" if many else s.label
        print(f"\n=== {s.group}: {lab} ===")
        if run_one(s.script, s.args) == 0:
            return True
        print(f"\n'{lab}' 에서 멈췄습니다. 위 메시지를 확인하고 고친 뒤 다시 '남은 단계 한번에 진행'을 누르세요.")
        return False
    for t, g, s in order[0]:
        if not step(t, s):
            return
    # 제출이 일부 실패해도 이미 낸 job 은 끝까지 관리한다. 못 낸 덱은 wait_many 가 끝에서 다시 낼지 묻는다
    items = []
    for t, g, s in order[1]:
        print(f"\n=== {s.group}: {t + ' · ' if many else ''}{s.label} ===")
        if run_one(s.script, s.args + _clean_also(items)) == 130:
            print("\n멈췄습니다. 이미 제출한 job 은 계속 돕니다. 다시 '남은 단계 한번에 진행'을 누르면 이어서 관리합니다.")
            return
        items.append((t, g, s.sim_dirs))
    try:
        if items and not wait_many(items):
            print("\n멈췄습니다. 다시 '남은 단계 한번에 진행'을 누르면 이어서 합니다.")
            return
    except KeyboardInterrupt:
        print("\n기다리기를 멈췄습니다. job 은 계속 돕니다. 다시 '남은 단계 한번에 진행'을 누르면 이어서 관리합니다.")
        return
    for t, g, s in order[2]:
        if not step(t, s):
            return
    print("\n모두 끝났습니다. 결과 확인:")
    m_status(c, cfg)
    print("  리포트: 01_extract/qc_<mode>.md, 03_evaluate/<mode>/eval.md, 00d_corner_mc/<mode>/fit_<mode>.md\n"
          "  GUI: 메인 메뉴의 'GUI 실행'")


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


MENU = [
    ("현황 보기 (어디까지 했는지)", m_status),
    ("남은 단계 한번에 진행 (덱 생성 → 시뮬레이션 → 추출 → 학습 → 평가 → corner 보정)", m_all),
    ("덱 생성 (00_gen_decks)", m_gen),
    ("PrimeSim 시뮬레이션 실행 (primesim_sub 배치)", m_sim),
    ("결과 추출 + QC (01_extract)", m_extract),
    ("학습 (02_train)", m_train),
    ("검증 / 평가 (03_evaluate)", m_eval),
    ("Global corner 위치 (00c_corners, Vtsat)", m_corners),
    ("Signoff corner 보정 (00d_corner_mc)", m_corner_mc),
    ("분석 도구 (덱 수 평가, sigma 진단)", m_tools),
    ("GUI 실행 (Vmin Studio)", m_studio),
    ("학습 결과를 공용 폴더에 올리기 (GUI 추천 모델)", m_publish),
]


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="vminkit 통합 메뉴")
    ap.add_argument("--config", nargs="*", default=None,
                    help="node/cell/PDK (예: 8nm/HD/LPP_v1.1, 여러 개 가능) 또는 설정 json 경로")
    a = ap.parse_args(argv)
    print("=" * 70 + "\n vminkit · SRAM Vmin 예측 도구 (숫자로 고르고, Enter 는 [기본값])\n" + "=" * 70)
    if a.config:
        TARGETS[:] = [str(Path(x).resolve()) if Path(x).is_file() else x for x in a.config]
        c: Optional[str] = TARGETS[0]
    else:
        c = pick_config(None)
    cfgs = load_all(c) if c else []
    while True:
        head = "메인 메뉴 · 대상: " + (", ".join(TARGETS if len(TARGETS) > 1 else [c]) if c else "(없음)")
        if c and not cfgs:
            head += "  [설정 오류]"
        i = choose(head, [t for t, _ in MENU] + ["대상 바꾸기 · PDK 업데이트 · 새 cell 만들기"], back="종료")
        if i < 0:
            print("종료합니다.")
            return
        if i == len(MENU):
            c = pick_config(c)
            cfgs = load_all(c) if c else []
            continue
        cfgs = load_all(c) if c else []        # INI 를 고쳤을 수 있으니 실행 직전에 다시 읽는다
        if not cfgs:
            print("  → 위 항목을 INI 에서 고친 뒤 다시 고르거나, 다른 대상을 고르세요" if c else "  → 먼저 실행할 대상을 고르세요")
            if not c:
                c = pick_config(c)
            continue
        try:
            MENU[i][1](c, cfgs[0][1])
        except KeyboardInterrupt:
            print("\n(취소)")
            continue
        pause()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n종료합니다.")
