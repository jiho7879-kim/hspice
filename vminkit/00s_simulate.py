"""PrimeSim 배치 실행: 폴더 안의 .in 덱을 하나씩 primesim_sub 로 제출한다.

    python vminkit/00s_simulate.py --config vminkit/configs/my_node.json --target decks
    python vminkit/00s_simulate.py --config ... --target corner_mc --mode read
    python vminkit/00s_simulate.py --config ... --dir /path/to/decks --dry-run      # 명령만 보기

덱마다 (덱 폴더에서):
    primesim_sub -spice -v {version} -short -i {덱.in} -o {덱 이름}
→ 결과는 덱 옆에 {덱 이름}.mt0 / .md0 ... 로 생긴다 (01_extract 가 찾는 이름).

version: 설정의 deck_template.values.SPICE_LIB 가 가리키는 .lib 파일에서
         "PrimeSim HSPICE: <버전>" 줄의 ':' 뒤를 쓴다. 못 찾으면 2024.09-SP1-3.
         --version 이나 설정 "simulate": {"version": "..."} 로 직접 줄 수도 있다.

target (덱 폴더):
    decks      00_gen_decks 의 학습 덱 (modes.<mode>.deck_out_dir)
    corners    00c_corners 의 Vtsat 덱 (corners.deck_out_dir)
    corner_mc  00d_corner_mc 의 corner MC 덱 (corner_mc.deck_out_dir)
    --dir      직접 폴더 지정 (여러 번 가능)

다시 실행하면 완전한 결과가 있는 덱은 건너뛰고, LSF 에서 도는 덱은 그대로 두고, 나머지(kill 된 것, 결과가 없거나
잘린 것, 제출 뒤 덱 내용이 바뀐 것, 아직 안 낸 것)만 제출한다. 상태 판정 순서는 core/jobs.py 맨 위 설명.
제출 기록은 덱 폴더의 .vminkit_jobs.jsonl, 로그는 work_dir/00s_simulate/run_<시각>.log

제출한 뒤에는 모든 job 이 끝날 때까지 RUN/PEND 를 집계하면서, 끝난 덱의 부산물을 그때그때 지운다. 중간에 멈췄으면
같은 명령을 다시 실행한다: 도는 job 은 그대로 이어서 관리한다. (터미널을 닫아도 계속하려면 tmux 나 nohup 안에서 실행)

    --status     제출하지 않고 상태만 보기          --no-wait   제출만 하고 바로 끝내기
    --clean      제출하지 않고 부산물만 정리        --dry-run   제출할 명령 / 지울 파일만 보기
    --redo       결과가 있는 덱도 전부 다시 제출 (도는 job 은 제외)
    --resubmit   상태를 알 수 없는 덱도 다시 제출

부산물 정리: 결과가 완전하고 job 이 끝난 덱의 .out .log .pvadir 같은 파일을 지운다. 입력(.in 등), 측정 결과
(.md0/.mt0 등), conditions csv, 설정의 결과 pattern 에 맞는 파일은 남긴다. 실패한 덱은 원인을 볼 수 있게 전부 남긴다.

설정 (선택):
  "simulate": {
    "queue": "pss_short",
    "status_command": "bjobs -a -u {user} -q {queue} -noheader -o 'jobid stat'",   (안 되면 bjobs -a -q {queue})
    "jobid_regex": "Job <(\\d+)>",
    "command": "primesim_sub -spice -v {version} -short -i {deck} -o {out}",
    "version": null,
    "jobs": 8,                        동시에 실행할 primesim_sub 개수
    "poll_sec": 60,                   job 상태 확인과 부산물 정리 간격 (초)
    "cleanup": {"enabled": true, "keep": ["*.lis"]}      정리 끄기 / 추가로 남길 파일
  }
"""
from __future__ import annotations

import argparse
import re
import shlex
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import jobs as J  # noqa: E402
from core.config import ConfigError, load_config  # noqa: E402

STEP_DIR = "00s_simulate"
DEFAULT_VERSION = "2024.09-SP1-3"
DEFAULT_COMMAND = "primesim_sub -spice -v {version} -short -i {deck} -o {out}"
VERSION_RE = re.compile(r"PrimeSim\s+HSPICE\s*:\s*(\S+)", re.IGNORECASE)
POLL_SEC = 60                        # job 상태 확인과 부산물 정리 간격 (초). simulate.poll_sec
MAX_SUBMIT_FAIL = 5                  # 제출이 이만큼 잇달아 실패하면 멈춤


def lib_candidates(cfg: Dict[str, Any]) -> List[Path]:
    v = ((cfg.get("deck_template") or {}).get("values") or {}).get("SPICE_LIB")
    if not v or str(v).strip().upper() == "TODO":
        return []
    s = str(v).strip().strip('"').strip("'")
    out = [Path(s)]
    if not s.startswith("/"):
        out.append(Path("/" + s))        # template 이 '.lib "/#SPICE_LIB#"' 처럼 앞에 / 를 붙이는 경우
    return out


def parse_version(cfg: Dict[str, Any], log=print) -> Tuple[str, str]:
    """→ (version, 출처 설명)."""
    for p in lib_candidates(cfg):
        if not p.is_file():
            continue
        try:
            with open(p, "r", errors="replace") as f:
                for line in f:
                    m = VERSION_RE.search(line)
                    if m:
                        return m.group(1).strip().strip("'\""), f"{p}"
        except OSError as e:
            log(f"  [주의] {p} 를 못 읽음: {e}")
        return DEFAULT_VERSION, f"{p} 에 'PrimeSim HSPICE:' 줄이 없어 기본값"
    c = lib_candidates(cfg)
    why = f"lib 파일 없음 ({', '.join(map(str, c))})" if c else "설정에 SPICE_LIB 없음"
    return DEFAULT_VERSION, f"{why} → 기본값"


def target_dirs(cfg: Dict[str, Any], target: str, modes: List[str]) -> List[Path]:
    wd = Path(cfg["work_dir"])
    out: List[Path] = []
    if target == "decks":
        for m in modes:
            out.append(Path(cfg["modes"][m].get("deck_out_dir") or wd / "00_gen_decks" / m))
    elif target == "corners":
        c = cfg.get("corners") or {}
        out.append(Path(c.get("deck_out_dir") or wd / "00c_corners" / "decks"))
    elif target == "corner_mc":
        import importlib
        mc = importlib.import_module("00d_corner_mc")
        for m in modes:
            out.append(mc._mcfg(cfg, m)["deck_out_dir"])
    else:
        raise SystemExit(f"target 은 decks / corners / corner_mc: {target}")
    return out


def result_specs(cfg: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """{덱 폴더: 설정의 result 항목}. 폴더마다 어떤 결과 파일이 있어야 끝인지, 어떤 파일을 남길지 정한다."""
    out: Dict[str, Dict[str, Any]] = {}

    def add(target: str, modes: List[str], spec: Dict[str, Any]) -> None:
        for d in target_dirs(cfg, target, modes):
            out[str(d.resolve())] = spec

    for m, mm in cfg["modes"].items():
        add("decks", [m], mm.get("result") or {})
        if cfg.get("corner_mc") or cfg.get("corners"):
            add("corner_mc", [m], mm.get("result") or {})
    if cfg.get("corners"):
        add("corners", [], dict({"pattern": "{stem}.md0"}, **(cfg["corners"].get("result") or {})))
    return out


def make_tracker(cfg: Dict[str, Any], dirs: List[Path], pattern: Optional[str] = None,
                 clean: Optional[bool] = None) -> J.Tracker:
    tr = J.Tracker(dirs, pattern or cfg["deck"]["pattern"], cfg.get("simulate") or {}, result_specs(cfg))
    if clean is not None:
        tr.clean_on = clean
    return tr


def all_dirs_tracker(cfg: Dict[str, Any]) -> J.Tracker:
    """이 설정의 덱 폴더 전부 (학습 · Vtsat · corner MC)."""
    return make_tracker(cfg, [Path(d) for d in result_specs(cfg) if Path(d).is_dir()])


def check(tr: Any) -> Dict[str, Any]:
    """상태 확인 + (켜져 있으면) 끝난 덱의 부산물 정리."""
    cl = tr.classify()
    if tr.clean_on:
        tr.clean()
    return cl


def status_line(cl: Dict[str, Any]) -> str:
    n = {k: len(cl[k]) for k in J.STATES}
    st = dict({"RUN": 0, "PEND": 0}, **cl["stat"])
    s = (f"전체 {sum(n.values())}개: 결과 있음 {n['done']} · " + " · ".join(f"{k} {v}" for k, v in st.items())
         + f" · 실패 {n['failed']} · 미제출 {n['new']}")
    if n["changed"]:
        s += f" · 덱이 바뀜 {n['changed']}"
    if n["unknown"]:
        s += f" · 상태 모름 {n['unknown']}"
    return s + ("" if cl["bjobs"] else "  (bjobs 가 답하지 않음)")


def print_status(cl: Dict[str, Any]) -> None:
    print("  " + status_line(cl))
    if cl["queue"]:
        print("  LSF 큐의 내 job 전체: " + " · ".join(f"{k} {v}" for k, v in cl["queue"].items())
              + (f"  (다른 폴더나 다른 도구에서 낸 대기/실행 {cl['others']}개 포함)" if cl["others"] else ""))
    if not cl["bjobs"]:
        for t in cl["notes"]:
            print(f"    조회 실패: {t}")
    for k, lab in (("failed", "실패"), ("unknown", "상태 모름")):
        for p in cl[k][:10]:
            print(f"    {lab}: {p}")
        if len(cl[k]) > 10:
            print(f"    … 외 {len(cl[k]) - 10}개")
    if cl["old_result"]:
        print(f"  [참고] {len(cl['old_result'])}개는 결과보다 덱이 나중에 저장됐습니다 (예전 버전으로 돌려 내용이 바뀌었는지 "
              "알 수 없음). 덱을 바꾼 것이면 --redo 로 다시 돌리세요.")


def print_clean(tr: J.Tracker, before: Tuple[int, int] = (0, 0)) -> None:
    n, b = tr.freed[0] - before[0], tr.freed[1] - before[1]
    if n:
        print(f"  부산물 {n}개 삭제, {J.human(b)} 확보")
    if tr.errors:
        k = sorted(tr.errors)[0]
        print(f"  [주의] 지우지 못한 파일 {len(tr.errors)}개. 예: {k} ({tr.errors[k]})")
    if tr.odd_dirs:
        ex = ", ".join(sorted(tr.odd_dirs)[:3])
        print(f"  [참고] 종류를 모르는 폴더 {len(tr.odd_dirs)}개는 지우지 않았습니다: {ex}")


def build_cmd(template: str, version: str, deck: Path) -> List[str]:
    return [a.format(version=version, deck=deck.name, out=deck.stem) for a in shlex.split(template)]


def run(tr: J.Tracker, version: str, template: str, redo: bool, dry: bool, jobs: int,
        log_path: Optional[Path], resubmit: bool = False,
        also: Optional[List[J.Tracker]] = None) -> Dict[str, int]:
    """also: 먼저 제출해 둔 다른 cell. 이 cell 을 제출하는 동안에도 끝난 것부터 정리한다."""
    for d in tr.missing:
        print(f"  [주의] 폴더가 없습니다: {d}")
    print("  덱 상태 확인 중 (처음 한 번은 결과 파일을 모두 읽어서 오래 걸릴 수 있음)")
    cl = tr.classify() if dry else check(tr)
    print_status(cl)
    pick = ["failed", "changed", "new"] + (["unknown"] if resubmit or redo else []) + (["done"] if redo else [])
    todo = sorted(p for k in pick for p in cl[k])
    stats = {"submitted": 0, "failed": 0, "skipped": 0 if redo else len(cl["done"]),
             "waiting": len(cl["active"]), "total": len(todo)}
    if cl["active"]:
        print(f"  LSF 에서 대기/실행 중인 {len(cl['active'])}개는 다시 내지 않습니다.")
    if cl["unknown"] and not (resubmit or redo):
        print(f"  상태를 알 수 없는 {len(cl['unknown'])}개는 두 번 돌지 않도록 내지 않습니다. 도는 job 이 없는 것을 확인했으면 "
              "--resubmit 로 내세요.")
    if not todo:
        print("  제출할 덱이 없습니다.")
        return stats
    print(f"  제출할 덱 {len(todo)}개. 명령 예: (cd {todo[0].parent} && {' '.join(build_cmd(template, version, todo[0]))})")
    if dry:
        print("  --dry-run: 실행하지 않음")
        return stats
    logf = open(log_path, "a", encoding="utf-8") if log_path else None
    stop = Event()

    def one(p: Path) -> Tuple[Path, Optional[int], str, List[str]]:
        if stop.is_set():
            return p, None, "", []
        cmd = build_cmd(template, version, p)
        moved: List[Tuple[Path, Path]] = []
        try:
            moved = tr.set_aside(p)
            # 기록을 못 남기면 나중에 추적할 수 없으므로, 내기 전에 쓸 수 있는지 먼저 확인한다
            if not tr.folder_of(p).save(p.name):
                raise OSError(f"제출 기록을 쓸 수 없음: {p.parent / J.RECORD}")
            r = subprocess.run(cmd, cwd=str(p.parent), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True)
            rc, out = r.returncode, (r.stdout or "").strip()
        except FileNotFoundError:
            rc, out = 127, f"명령을 찾을 수 없음: {cmd[0]}"
        except OSError as e:
            rc, out = 1, str(e)
        ids = J.parse_job_ids(out, (tr.sc or {}).get("jobid_regex")) if rc == 0 else []
        if rc == 0:
            tr.record_submit(p, ids)            # 작업 thread 에서 바로 적는다 (중간에 끊겨도 남도록)
        else:
            for a, b in moved:                  # 제출이 안 됐으면 옛 결과를 되돌린다
                if not a.exists():
                    b.replace(a)
            if rc == 127:
                stop.set()
        return p, rc, out, ids

    t0 = last = time.time()
    no_jid = 0
    row = 0
    seen = set()
    step = max(1, len(todo) // 20)
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as ex:
        try:
            for i, (p, rc, out, ids) in enumerate(ex.map(one, todo)):
                seen.add(p)
                if rc is None:
                    continue
                stats["submitted" if rc == 0 else "failed"] += 1
                row = 0 if rc == 0 else row + 1
                if logf:
                    logf.write(f"{time.strftime('%H:%M:%S')} rc={rc} job={','.join(ids) or '-'} {p}\n"
                               + (out + "\n" if out else ""))
                if rc == 0 and not ids:
                    no_jid += 1
                    if no_jid == 1:
                        print(f"  [주의] 제출 출력에서 JOBID 를 못 찾음. 실제 출력:\n    {out[-300:] or '(없음)'}")
                if rc != 0:
                    print(f"  [제출 실패 rc={rc}] {p.name}: {out[-300:]}")
                    if rc == 127:
                        print("  → primesim_sub 가 PATH 에 없습니다. 모듈 로드(module load ...) 후 다시 실행하세요.")
                    elif row == MAX_SUBMIT_FAIL and not stop.is_set():
                        print(f"  → {row}개가 잇달아 실패해서 제출을 멈춥니다.")
                        stop.set()
                if (i + 1) % step == 0:
                    print(f"  제출 {i + 1}/{len(todo)} ({time.time() - t0:.0f}s)", flush=True)
                if tr.clean_on and time.time() - last > poll_sec(tr.sc):     # 제출이 오래 걸리면 그동안 끝난 것부터 정리
                    t2 = tr.reopen()
                    print("  " + status_line(t2.classify()), flush=True)
                    for q in todo:
                        if q not in seen:
                            t2.state[q] = "active"      # 지금 막 제출되는 중일 수 있으니 건드리지 않는다
                    t2.clean()
                    for o in also or []:
                        o = o.reopen()
                        o.classify()
                        o.clean()
                        t2.freed = [t2.freed[0] + o.freed[0], t2.freed[1] + o.freed[1]]
                    tr.freed = [tr.freed[0] + t2.freed[0], tr.freed[1] + t2.freed[1]]
                    last = time.time()
        except BaseException:
            stop.set()                          # Ctrl+C: 남은 덱은 내지 않는다
            raise
        finally:
            if logf:
                logf.close()
    if no_jid:
        print(f"  [주의] {no_jid}개는 JOBID 를 몰라서 결과 파일로만 완료를 판단합니다 (simulate.jobid_regex 확인)")
    return stats


def poll_sec(sc: Dict[str, Any]) -> float:
    return float((sc or {}).get("poll_sec", POLL_SEC))


def wait(tr: Any, poll: float, stall_min: float = 60) -> Dict[str, Any]:
    """도는 job 이 없어질 때까지 기다리면서 끝난 덱의 부산물을 지운다. 일부가 kill 되어도 나머지는 끝까지 기다린다."""
    print(f"결과를 기다리면서 끝난 덱의 부산물을 정리합니다 ({poll:g}초마다 확인). Ctrl+C 로 멈춰도 job 은 계속 돕니다."
          if tr.clean_on else f"결과를 기다립니다 ({poll:g}초마다 확인). Ctrl+C 로 멈춰도 job 은 계속 돕니다.")
    prev, t_change, again, settle, warned = "", time.time(), False, 0.0, False
    while True:
        cl = check(tr)
        line = status_line(cl)
        if line != prev:
            print(f"  {time.strftime('%H:%M:%S')}  {line}"
                  + (f" · 정리 {J.human(tr.freed[1])}" if tr.freed[0] else ""), flush=True)
            prev, t_change = line, time.time()
        if tr.errors and not warned:
            warned = True
            print_clean(tr, tuple(tr.freed))
        if not cl["active"]:
            if tr.clean_on and tr.unsettled and not cl["unknown"]:
                if not settle:                  # LSF 로 종료를 확인 못 한 덱: 파일이 더 안 바뀌는 것을 보고 정리
                    settle = time.time()
                    print(f"  결과는 있지만 job 종료를 확인하지 못한 덱 {tr.unsettled}개: 파일이 {J.QUIET_SEC // 60}분 동안 "
                          "그대로면 정리합니다.", flush=True)
                if time.time() - settle < J.QUIET_SEC + 2 * poll:
                    time.sleep(poll)
                    continue
            if not cl["unknown"] and not cl["failed"]:
                return cl
            if not cl["unknown"] or time.time() - t_change > stall_min * 60:
                if again:
                    return cl
                again = True                    # job 이 막 끝나 결과 파일이 늦게 보이는 경우를 한 번 더 본다
        else:
            again = False
        time.sleep(min(poll, 60) if again else poll)


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="PrimeSim 배치 실행 (primesim_sub)")
    ap.add_argument("--config", required=True)
    ap.add_argument("--target", choices=["decks", "corners", "corner_mc"], default=None)
    ap.add_argument("--dir", action="append", default=[], help="덱 폴더 직접 지정 (여러 번 가능)")
    ap.add_argument("--mode", default="all", help="read / write / all (decks, corner_mc)")
    ap.add_argument("--version", default=None, help="PrimeSim 버전 (기본: SPICE_LIB 의 .lib 에서 읽음)")
    ap.add_argument("--pattern", default=None, help="덱 파일 패턴 (기본 설정 deck.pattern, *.in)")
    ap.add_argument("--jobs", type=int, default=None, help="동시에 제출할 개수")
    ap.add_argument("--redo", action="store_true", help="결과가 있어도 다시 제출 (도는 job 은 제외)")
    ap.add_argument("--resubmit", action="store_true", help="상태를 알 수 없는 덱도 다시 제출")
    ap.add_argument("--resubmit-failed", action="store_true", help=argparse.SUPPRESS)   # 이제 기본 동작
    ap.add_argument("--no-wait", action="store_true", help="제출만 하고 끝내기 (기본: 끝날 때까지 집계하며 부산물 정리)")
    ap.add_argument("--wait", action="store_true", help=argparse.SUPPRESS)              # 이제 기본 동작
    ap.add_argument("--clean-also", action="append", default=[], metavar="CONFIG",
                    help="제출하는 동안 이 설정의 덱 폴더도 같이 정리 (여러 cell 을 차례로 제출할 때)")
    ap.add_argument("--clean", action="store_true", help="제출하지 않고 끝난 덱의 부산물만 정리 (--dry-run 이면 목록만)")
    ap.add_argument("--no-clean", action="store_true", help="부산물을 지우지 않음")
    ap.add_argument("--status", action="store_true", help="제출하지 않고 덱 상태(결과/대기·실행/실패)만 보기")
    ap.add_argument("--dry-run", action="store_true", help="명령만 보여주고 실행하지 않음")
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.config)
    except ConfigError as e:
        raise SystemExit(f"설정 오류: {e}")
    sc = cfg.get("simulate") or {}
    modes = list(cfg["modes"]) if a.mode == "all" else [a.mode]
    for m in modes:
        if m not in cfg["modes"]:
            raise SystemExit(f"설정에 mode '{m}' 가 없습니다")
    dirs = [Path(d) for d in a.dir]
    if a.target:
        dirs += target_dirs(cfg, a.target, modes)
    if not dirs:
        raise SystemExit("--target 이나 --dir 로 덱 폴더를 주세요")
    tr = make_tracker(cfg, dirs, a.pattern, False if a.no_clean else None)
    if a.status:
        print_status(tr.classify())
        return
    if a.clean:
        print_status(tr.classify())
        n, size, ex = tr.clean(dry=a.dry_run)
        if a.dry_run:
            print(f"  지울 부산물 {n}개, {J.human(size)}" + (f"  예: {', '.join(ex)}" if ex else ""))
            if tr.unsettled:
                print(f"  결과는 있지만 job 종료를 확인하지 못한 덱 {tr.unsettled}개는 파일이 {J.QUIET_SEC // 60}분 동안 그대로면 지움")
            rows = tr.report()
            print("\n  폴더의 파일을 처리 방법별로 묶은 것 ({덱} = 덱 이름, # = 숫자)")
            for k, shape, cnt, b in rows[:60]:
                print(f"    {k:<28} {cnt:>7}개 {J.human(b):>10}  {shape}")
            if len(rows) > 60:
                print(f"    … 외 {len(rows) - 60}종류")
        elif not n:
            print("  지울 부산물이 없습니다.")
        print_clean(tr)
        return
    if a.version:
        ver, src = a.version, "--version"
    elif sc.get("version"):
        ver, src = str(sc["version"]), "설정 simulate.version"
    else:
        ver, src = parse_version(cfg)
    print(f"PrimeSim 버전 {ver}  ({src})")
    log_dir = Path(cfg["work_dir"]) / STEP_DIR
    log_path = None
    if not a.dry_run:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"run_{time.strftime('%Y%m%d_%H%M%S')}.log"
    st = run(tr, ver, sc.get("command") or DEFAULT_COMMAND, a.redo, a.dry_run,
             a.jobs or int(sc.get("jobs", 8)), log_path, a.resubmit,
             [all_dirs_tracker(load_config(x)) for x in a.clean_also])
    if a.dry_run:
        return
    print(f"제출 {st['submitted']}, 제출 실패 {st['failed']}, 건너뜀(결과 있음) {st['skipped']}, "
          f"이미 대기/실행 중 {st['waiting']}  로그 {log_path}")
    bad = st["failed"]
    if not a.no_wait:
        try:
            cl = wait(tr, poll_sec(sc))
        except KeyboardInterrupt:
            print("\n기다리기를 멈췄습니다. job 은 계속 돕니다. 같은 명령을 다시 실행하면 이어서 봅니다.")
            sys.exit(130)
        left = len(cl["failed"]) + len(cl["unknown"]) + len(cl["changed"])
        if left:
            print_status(cl)
            print("  나머지 덱은 모두 끝났습니다. 같은 명령을 다시 실행하면 결과가 없는 덱만 다시 제출합니다.")
        bad += left
    print_clean(tr)
    if bad:
        sys.exit(1)


if __name__ == "__main__":
    main()
