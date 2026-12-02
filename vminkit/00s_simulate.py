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

이미 결과(.mt0/.md0 등)가 있는 덱은 건너뛴다 (--redo 면 다시). 제출한 덱은 폴더의 .vminkit_submitted 에
적어 두고, 결과가 아직 없어도 다시 내지 않는다 (큐에서 도는 중일 수 있으므로. 실패해서 다시 내려면 --resubmit). 로그: work_dir/00s_simulate/run_<시각>.log

완료 판단: 결과 파일(.mt0/.md0)이 있으면 끝. 제출할 때 primesim_sub 출력에서 JOBID 를 읽어(기본 "Job <123>")
.vminkit_submitted 에 덱과 같이 적고, bjobs (기본 "bjobs -a -q pss_short") 의 STAT 로
  PEND/RUN → 기다리는 중,  EXIT 또는 끝났는데(DONE·목록에서 사라짐) 결과 없음 → 실패 (--resubmit-failed 로 다시 제출).
JOBID 를 못 읽었거나 bjobs 를 못 쓰면 예전처럼 결과 파일로만 판단한다. --status 로 상태만 볼 수 있다.

설정 (선택):
  "simulate": {
    "queue": "pss_short",
    "status_command": "bjobs -a -q {queue}",
    "jobid_regex": "Job <(\\d+)>",
    "command": "primesim_sub -spice -v {version} -short -i {deck} -o {out}",
    "version": null,
    "jobs": 1                         동시에 제출할 개수 (primesim_sub 가 바로 돌아오면 1 로 충분)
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
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.config import ConfigError, load_config  # noqa: E402

STEP_DIR = "00s_simulate"
DEFAULT_VERSION = "2024.09-SP1-3"
DEFAULT_COMMAND = "primesim_sub -spice -v {version} -short -i {deck} -o {out}"
VERSION_RE = re.compile(r"PrimeSim\s+HSPICE\s*:\s*(\S+)", re.IGNORECASE)
SUBMITTED = ".vminkit_submitted"     # 덱 폴더에 제출한 덱 이름을 적어 둔다 (큐에 있는 덱을 두 번 내지 않게)
DEFAULT_QUEUE = "pss_short"
DEFAULT_STATUS = "bjobs -a -q {queue}"
DEFAULT_JOBID_RE = r"Job <(\d+)>"
RESULT_GLOBS = ("{stem}.m[td]*", "{stem}*.mt[0-9]*", "{stem}*.md[0-9]*")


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


def has_result(deck: Path) -> bool:
    for g in RESULT_GLOBS:
        if any(deck.parent.glob(g.format(stem=glob_escape(deck.stem)))):
            return True
    return False


def submitted(d: Path) -> Dict[str, str]:
    """덱 폴더의 제출 기록 → {덱 파일 이름: JOBID (모르면 "")}. 같은 덱을 다시 내면 마지막 JOBID."""
    out: Dict[str, str] = {}
    try:
        for line in (d / SUBMITTED).read_text(encoding="utf-8").splitlines():
            t = line.split()
            if t:
                out[t[0]] = t[1] if len(t) > 1 else ""
    except OSError:
        pass
    return out


def mark_submitted(p: Path, jobid: str = "") -> None:
    try:
        with open(p.parent / SUBMITTED, "a", encoding="utf-8") as f:
            f.write(p.name + (f" {jobid}" if jobid else "") + "\n")
    except OSError:
        pass


def parse_jobid(out: str, regex: str) -> str:
    m = re.search(regex, out or "")
    return m.group(1) if m else ""


ACTIVE = {"PEND", "RUN", "PSUSP", "USUSP", "SSUSP", "WAIT", "PROV"}


def query_jobs(sc: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """bjobs 로 {JOBID: STAT}. 명령이 없거나 출력이 이상하면 None (→ 결과 파일만으로 판단).
    LSF 의 bjobs 는 끝난 job 도 잠시 보여 준다(-a). 거기서도 사라진 job 은 '끝남'으로 본다."""
    cmd = (sc.get("status_command") or DEFAULT_STATUS).format(queue=sc.get("queue") or DEFAULT_QUEUE)
    try:
        r = subprocess.run(shlex.split(cmd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    text = r.stdout or ""
    jobs: Dict[str, str] = {}
    head: Optional[List[str]] = None
    for line in text.splitlines():
        t = line.split()
        if not t:
            continue
        if t[0].upper() == "JOBID":
            head = [x.upper() for x in t]
            continue
        if t[0].isdigit():
            i = head.index("STAT") if head and "STAT" in head else 2
            if len(t) > i:
                jobs[t[0]] = t[i].upper()
    if not jobs and r.returncode != 0 and "no " not in text.lower():
        return None              # bjobs 자체가 안 됨 ("No unfinished job found" 는 정상: 빈 목록)
    return jobs


def classify(dirs: List[Path], pattern: str, sc: Dict[str, Any]) -> Dict[str, Any]:
    """덱마다 상태: done(결과 있음) / active(큐에서 PEND·RUN) / failed(EXIT, 또는 job 이 끝났는데 결과 없음) /
    unknown(JOBID 를 모르거나 bjobs 를 못 씀: 결과 파일만으로는 기다리는 중인지 실패인지 모름) / new(제출 안 함)."""
    jobs = query_jobs(sc)
    out: Dict[str, Any] = {k: [] for k in ("done", "active", "failed", "unknown", "new")}
    out["bjobs"] = jobs is not None
    for d in dirs:
        if not d.is_dir():
            continue
        sub = submitted(d)
        for p in sorted(d.glob(pattern)):
            if has_result(p):
                out["done"].append(p)
            elif p.name not in sub:
                out["new"].append(p)
            else:
                jid = sub[p.name]
                if not jid or jobs is None:
                    out["unknown"].append(p)
                elif jobs.get(jid) in ACTIVE:
                    out["active"].append(p)
                else:                       # EXIT, DONE 인데 결과 없음, 또는 큐에서 사라짐
                    out["failed"].append(p)
    return out


def glob_escape(s: str) -> str:
    return re.sub(r"([\[\]*?])", r"[\1]", s)


def build_cmd(template: str, version: str, deck: Path) -> List[str]:
    return [a.format(version=version, deck=deck.name, out=deck.stem) for a in shlex.split(template)]


def run(dirs: List[Path], version: str, template: str, redo: bool, dry: bool, jobs: int, pattern: str,
        log_path: Optional[Path], resubmit: bool = False, sc: Optional[Dict[str, Any]] = None,
        resubmit_failed: bool = False) -> Dict[str, int]:
    sc = sc or {}
    todo: List[Path] = []
    skipped = waiting = 0
    failed_set: set = set()
    if resubmit_failed:
        cl = classify(dirs, pattern, sc)
        failed_set = set(cl["failed"])
        if not cl["bjobs"]:
            print("  [주의] bjobs 를 쓸 수 없어 실패한 덱을 구분하지 못합니다 (--resubmit 로 결과 없는 덱 전부 다시 내기)")
        print(f"  실패로 보이는 덱 {len(failed_set)}개 (EXIT 이거나 job 이 끝났는데 결과 없음) → 다시 제출")
    for d in dirs:
        if not d.is_dir():
            print(f"  [주의] 폴더가 없습니다: {d}")
            continue
        decks = sorted(d.glob(pattern))
        done = {p for p in decks if not redo and has_result(p)}
        sub = set() if (redo or resubmit) else set(submitted(d))
        pend = {p for p in decks if p not in done and p.name in sub and p not in failed_set}
        skipped += len(done)
        waiting += len(pend)
        new = [p for p in decks if p not in done and p not in pend]
        todo += new
        print(f"  {d}: 덱 {len(decks)}개, 결과 있음 {len(done)}개"
              + (f", 제출했지만 결과 아직 없음 {len(pend)}개" if pend else "") + f" → 제출 {len(new)}개")
    if waiting:
        print(f"  (결과를 기다리는 덱 {waiting}개는 다시 내지 않음. 실패한 것만 다시 내려면 --resubmit-failed, "
              "결과 없는 덱 전부는 --resubmit)")
    stats = {"submitted": 0, "failed": 0, "skipped": skipped, "waiting": waiting, "total": len(todo)}
    if not todo:
        print("  제출할 덱이 없습니다.")
        return stats
    print(f"  명령 예: (cd {todo[0].parent} && {' '.join(build_cmd(template, version, todo[0]))})")
    if dry:
        print(f"  --dry-run: {len(todo)}개 명령만 보여주고 실행하지 않음")
        return stats
    logf = open(log_path, "a", encoding="utf-8") if log_path else None

    def one(p: Path) -> Tuple[Path, int, str]:
        cmd = build_cmd(template, version, p)
        try:
            r = subprocess.run(cmd, cwd=str(p.parent), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True)
            return p, r.returncode, (r.stdout or "").strip()
        except FileNotFoundError:
            return p, 127, f"명령을 찾을 수 없음: {cmd[0]}"

    t0 = time.time()
    no_jid = 0
    step = max(1, len(todo) // 20)
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as ex:
        for i, (p, rc, out) in enumerate(ex.map(one, todo)):
            ok = rc == 0
            stats["submitted" if ok else "failed"] += 1
            if ok:
                jid = parse_jobid(out, sc.get("jobid_regex") or DEFAULT_JOBID_RE)
                mark_submitted(p, jid)
                if not jid:
                    no_jid += 1
            if logf:
                logf.write(f"{time.strftime('%H:%M:%S')} rc={rc} {p}\n" + (out + "\n" if out else ""))
            if not ok:
                print(f"  [실패 rc={rc}] {p.name}: {out[-300:]}")
                if rc == 127:
                    print("  → primesim_sub 가 PATH 에 없습니다. 모듈 로드(module load ...) 후 다시 실행하세요.")
                    break
            if (i + 1) % step == 0:
                print(f"  {i + 1}/{len(todo)} ({time.time() - t0:.0f}s)")
    if logf:
        logf.close()
    if no_jid:
        print(f"  [참고] {no_jid}개 제출 출력에서 JOBID 를 못 찾음 (simulate.jobid_regex 확인). 그 덱은 결과 파일로만 완료를 판단")
    return stats


def print_status(cl: Dict[str, Any]) -> None:
    print(f"  결과 있음 {len(cl['done'])} · 큐에서 대기/실행 {len(cl['active'])} · 실패 {len(cl['failed'])} · "
          f"상태 모름 {len(cl['unknown'])} · 미제출 {len(cl['new'])}"
          + ("" if cl["bjobs"] else "  (bjobs 를 못 써서 결과 파일로만 판단)"))
    for p in cl["failed"][:10]:
        print(f"    실패: {p}")
    if len(cl["failed"]) > 10:
        print(f"    … 외 {len(cl['failed']) - 10}개 (--resubmit-failed 로 다시 제출)")


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="PrimeSim 배치 실행 (primesim_sub)")
    ap.add_argument("--config", required=True)
    ap.add_argument("--target", choices=["decks", "corners", "corner_mc"], default=None)
    ap.add_argument("--dir", action="append", default=[], help="덱 폴더 직접 지정 (여러 번 가능)")
    ap.add_argument("--mode", default="all", help="read / write / all (decks, corner_mc)")
    ap.add_argument("--version", default=None, help="PrimeSim 버전 (기본: SPICE_LIB 의 .lib 에서 읽음)")
    ap.add_argument("--pattern", default=None, help="덱 파일 패턴 (기본 설정 deck.pattern, *.in)")
    ap.add_argument("--jobs", type=int, default=None, help="동시에 제출할 개수")
    ap.add_argument("--redo", action="store_true", help="결과가 있어도 다시 제출")
    ap.add_argument("--resubmit", action="store_true", help="제출했지만 결과가 아직 없는 덱도 전부 다시 제출")
    ap.add_argument("--resubmit-failed", action="store_true",
                    help="bjobs 로 실패(EXIT, 끝났는데 결과 없음)로 보이는 덱만 다시 제출")
    ap.add_argument("--status", action="store_true", help="제출하지 않고 덱 상태(결과/대기·실행/실패)만 보기")
    ap.add_argument("--dry-run", action="store_true", help="명령만 보여주고 실행하지 않음")
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.config)
    except ConfigError as e:
        raise SystemExit(f"설정 오류: {e}")
    sc = cfg.get("simulate") or {}
    if a.version:
        ver, src = a.version, "--version"
    elif sc.get("version"):
        ver, src = str(sc["version"]), "설정 simulate.version"
    else:
        ver, src = parse_version(cfg)
    print(f"PrimeSim 버전 {ver}  ({src})")
    modes = list(cfg["modes"]) if a.mode == "all" else [a.mode]
    for m in modes:
        if m not in cfg["modes"]:
            raise SystemExit(f"설정에 mode '{m}' 가 없습니다")
    dirs = [Path(d) for d in a.dir]
    if a.target:
        dirs += target_dirs(cfg, a.target, modes)
    if not dirs:
        raise SystemExit("--target 이나 --dir 로 덱 폴더를 주세요")
    if a.status:
        print_status(classify(dirs, a.pattern or cfg["deck"]["pattern"], sc))
        return
    log_dir = Path(cfg["work_dir"]) / STEP_DIR
    log_path = None
    if not a.dry_run:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"run_{time.strftime('%Y%m%d_%H%M%S')}.log"
    st = run(dirs, ver, sc.get("command") or DEFAULT_COMMAND, a.redo, a.dry_run,
             a.jobs or int(sc.get("jobs", 1)), a.pattern or cfg["deck"]["pattern"], log_path, a.resubmit, sc,
             a.resubmit_failed)
    print(f"완료: 제출 {st['submitted']}, 실패 {st['failed']}, 건너뜀(결과 있음) {st['skipped']}"
          + (f"  로그 {log_path}" if log_path else ""))
    if st["failed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
