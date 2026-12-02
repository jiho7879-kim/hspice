"""vminkit 통합 메뉴: 숫자만 골라서 모든 단계를 실행한다 (CLI 옵션을 외울 필요 없음).

    python vminkit/start.py
    python vminkit/start.py --config vminkit/configs/my_node.json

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


def run(script: str, args: List[str]) -> int:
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


def pick_config(current: Optional[str]) -> Optional[str]:
    st = _state()
    cands: List[str] = []
    for p in ([current] if current else []) + st.get("recent", []) + sorted(glob.glob(str(HERE / "configs" / "*.json"))):
        if p and Path(p).is_file() and str(Path(p).resolve()) not in cands and not p.endswith("example_node.json"):
            cands.append(str(Path(p).resolve()))
    opts = cands + ["경로 직접 입력"]
    i = choose("노드 설정 파일 (configs/*.json) 고르기", opts, default=0 if cands else None, back="취소")
    if i < 0:
        return current
    if i == len(cands):
        p = ask("설정 json 경로")
        if not p or not Path(p).expanduser().is_file():
            print("  → 파일이 없습니다")
            return current
        path = str(Path(p).expanduser().resolve())
    else:
        path = cands[i]
    st["recent"] = [path] + [r for r in st.get("recent", []) if r != path][:7]
    _save_state(st)
    return path


def load_cfg(path: str) -> Optional[Dict[str, Any]]:
    sys.path.insert(0, str(HERE))
    from core.config import ConfigError, load_config
    try:
        return load_config(path)
    except (ConfigError, OSError, ValueError) as e:
        print(f"  [설정 오류] {e}")
        return None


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
    run("00s_simulate.py", a + ["--status"])
    run("00s_simulate.py", a + ["--dry-run"])
    if not yes("\n위 명령으로 제출할까요?", True):
        return
    if yes("결과가 이미 있는 덱도 다시 돌릴까요 (--redo)?", False):
        a.append("--redo")
    elif yes("bjobs 로 실패(EXIT, 끝났는데 결과 없음)한 덱만 다시 낼까요 (--resubmit-failed)?", False):
        a.append("--resubmit-failed")
    elif yes("제출했지만 결과가 아직 없는 덱을 전부 다시 낼까요 (--resubmit)?", False):
        a.append("--resubmit")
    run("00s_simulate.py", a)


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
    run("04_studio.py", a)


def m_status(c: str, cfg) -> None:
    """지금까지 만들어진 결과 한눈에."""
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
            n = len(list(d.glob(cfg["deck"]["pattern"])))
            r = len(list(d.glob("*.m[td]0")))
            print(f"  · {m} 덱 폴더 {d}: 덱 {n}개, 결과 파일 {r}개")


def wait_sims(cfg, dirs: List[Path], cfg_path: Optional[str] = None) -> bool:
    """모든 덱에 결과가 생길 때까지 기다린다. → True 면 다음 단계로.
    bjobs 로 job 상태(PEND/RUN/EXIT)를 같이 보고, 큐에 남은 job 이 없는데 결과가 없는 덱(실패)이 있으면 묻는다.
    bjobs 를 못 쓰면 결과 파일 수만 보고, 오래 늘지 않으면 묻는다."""
    import importlib
    import time
    sim = importlib.import_module("00s_simulate")
    sc = cfg.get("simulate") or {}
    pat = cfg["deck"]["pattern"]
    every = ask("결과 확인 간격 (초)", 300, int)
    stall_min = ask("(bjobs 를 못 쓸 때) 결과가 이 시간(분) 동안 안 늘면 물어보기", 60, int)
    print("기다리는 중... (Ctrl+C 로 멈춤. 나중에 '남은 단계 한번에 진행'을 다시 누르면 이어서 함)")
    last, last_t, rechecked = -1, time.time(), False
    while True:
        cl = sim.classify(dirs, pat, sc)
        n = {k: len(cl[k]) for k in ("done", "active", "failed", "unknown", "new")}
        total = sum(n.values())
        print(f"  {time.strftime('%H:%M:%S')}  결과 {n['done']}/{total} · 대기/실행 {n['active']} · 실패 {n['failed']}"
              + (f" · 상태 모름 {n['unknown']}" if n["unknown"] else "") + (f" · 미제출 {n['new']}" if n["new"] else "")
              + ("" if cl["bjobs"] else "  (bjobs 없음: 결과 파일로만 판단)"))
        if total and n["done"] >= total:
            return True
        if cl["bjobs"] and n["active"] == 0 and n["unknown"] == 0 and (n["failed"] or n["new"]):
            if not rechecked:          # job 이 막 끝나 결과 파일이 늦게 보이는 경우를 한 번 더 본다
                rechecked = True
                time.sleep(min(every, 60))
                continue
            sim.print_status(cl)
            i = choose(f"큐에 남은 job 이 없는데 결과가 없는 덱이 {n['failed'] + n['new']}개 있습니다",
                       ["실패한 덱 다시 제출하고 계속 기다리기", "있는 결과로 다음 단계 진행 (빠진 덱은 추출에서 제외)",
                        "여기서 멈추기"], default=0)
            if i == 0:
                args = ["--config", cfg_path or cfg["_path"], "--resubmit-failed"]
                for d in dirs:
                    args += ["--dir", str(d)]
                run("00s_simulate.py", args)
                rechecked = False
            elif i == 1:
                return True
            else:
                return False
        else:
            rechecked = False
        if n["done"] > last:
            last, last_t = n["done"], time.time()
        elif n["active"] == 0 and time.time() - last_t > stall_min * 60:
            i = choose(f"{stall_min}분 동안 새 결과가 없습니다 (시뮬레이션 실패나 큐 대기일 수 있음)",
                       ["계속 기다리기", "있는 결과로 다음 단계 진행 (빠진 덱은 추출에서 제외)", "여기서 멈추기"], default=0)
            if i == 0:
                last_t = time.time()
            elif i == 1:
                return True
            else:
                return False
        time.sleep(every)


def m_all(c: str, cfg) -> None:
    """진행 순서대로 안 끝난 단계만 한번에."""
    from core.pipeline import build_plan, corners_enabled
    steps = build_plan(cfg, c)
    todo = []
    print("\n진행 순서와 상태 (✓ 끝남, ○ 할 일)")
    grp = None
    for s in steps:
        ok = s.done()
        if s.group != grp:
            grp = s.group
            print(f"  [{grp}]")
        print(f"    {'✓' if ok else '○'} {s.label}")
        if not ok:
            todo.append(s)
    if not corners_enabled(cfg):
        print("  (설정에 corners.template 파일이 없어 corner 단계는 뺐습니다)")
    if not todo:
        print("\n모든 단계가 끝나 있습니다. 다시 하려면 단계별 메뉴에서 실행하세요.")
        return
    print(f"\n할 일 {len(todo)}개를 위 순서대로 실행합니다. 실패하면 거기서 멈춥니다.")
    if not yes("진행할까요?", True):
        return
    for s in todo:
        if s.done():          # 앞 단계가 같이 끝냈을 수 있음
            continue
        print(f"\n=== {s.group}: {s.label} ===")
        rc = run(s.script, s.args)
        if rc != 0:
            print(f"\n'{s.label}' 에서 멈췄습니다. 위 메시지를 확인하고 고친 뒤 다시 '남은 단계 한번에 진행'을 누르세요.")
            return
        if s.sim_dirs and not s.done():
            try:
                if not wait_sims(cfg, s.sim_dirs, c):
                    print("\n멈췄습니다. 시뮬레이션이 끝나면 다시 '남은 단계 한번에 진행'을 누르세요.")
                    return
            except KeyboardInterrupt:
                print("\n기다리기를 멈췄습니다. 시뮬레이션이 끝나면 다시 '남은 단계 한번에 진행'을 누르세요.")
                return
    print("\n모두 끝났습니다. 결과 확인:")
    m_status(c, cfg)
    print("  리포트: 01_extract/qc_<mode>.md, 03_evaluate/<mode>/eval.md, 00d_corner_mc/<mode>/fit_<mode>.md\n"
          "  GUI: 메인 메뉴의 'GUI 실행'")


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
]


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="vminkit 통합 메뉴")
    ap.add_argument("--config", default=None)
    a = ap.parse_args(argv)
    print("=" * 70 + "\n vminkit · SRAM Vmin 예측 도구 (숫자로 고르고, Enter 는 [기본값])\n" + "=" * 70)
    c = str(Path(a.config).resolve()) if a.config else pick_config(None)
    while True:
        cfg = load_cfg(c) if c else None
        head = f"메인 메뉴 · 설정: {Path(c).name if c else '(없음)'}" + (f" · node {cfg['node']}" if cfg else "")
        i = choose(head, [t for t, _ in MENU] + ["설정 파일 바꾸기"], back="종료")
        if i < 0:
            print("종료합니다.")
            return
        if i == len(MENU):
            c = pick_config(c)
            continue
        if not cfg:
            print("  → 먼저 설정 파일을 고르세요")
            c = pick_config(c)
            continue
        try:
            MENU[i][1](c, cfg)
        except KeyboardInterrupt:
            print("\n(취소)")
            continue
        pause()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n종료합니다.")
