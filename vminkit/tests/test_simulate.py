"""00s_simulate / core.jobs 시험: 가짜 LSF(primesim_sub, bjobs)로 제출, 상태 판정, 다시 제출, 부산물 정리.

    python vminkit/tests/test_simulate.py
"""
from __future__ import annotations

import importlib
import json
import os
import stat
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sim = importlib.import_module("00s_simulate")
from core import jobs as J  # noqa: E402

# 가짜 primesim_sub: JOBID 만 주고 바로 돌아온다. job 의 끝은 시험이 finish() 로 정한다
SUB = r'''#!/bin/sh
while [ $# -gt 0 ]; do case "$1" in -i) deck=$2;; esac; shift; done
if [ -f "$STATE/refuse" ]; then echo "queue closed"; exit 1; fi
if [ -f "$STATE/noid" ]; then echo "submitted ok"; echo "- $deck" >> "$STATE/subs"; exit 0; fi
n=$(mktemp -u "$STATE/jXXXXXX"); id=$(printf '%s' "$deck $n" | cksum | cut -d' ' -f1)
echo "$id $deck" >> "$STATE/subs"; echo RUN > "$STATE/job.$id"
echo "Job <$id> is submitted to queue <pss_short>."
'''
# 가짜 bjobs: job.<id> 파일의 상태. down 이면 LSF 오류, old 면 -o 옵션을 모르는 옛 LSF, 다른 큐(OTHER)는 -q 로 안 보임
BJOBS = r'''#!/bin/sh
if [ -f "$STATE/down" ]; then echo "Failed in an LSF library call: LIM is down; try later"; exit 255; fi
q=; o=; ids=
while [ $# -gt 0 ]; do case "$1" in
  -q) q=$2; shift;; -u) shift;; -o) o=1; shift;; -a|-noheader) ;; *) ids="$ids $1";; esac; shift; done
if [ -n "$o" ] && [ -f "$STATE/old" ]; then echo "bjobs: illegal option -- o"; echo "Usage: bjobs ..."; exit 255; fi
[ -z "$o" ] && echo "JOBID USER STAT QUEUE FROM_HOST EXEC_HOST JOB_NAME SUBMIT_TIME"
show() { if [ -n "$o" ]; then echo "$1 $2"; else echo "$1 kim $2 pss_short h1 h2 job Dec 29 10:00"; fi; }
if [ -n "$ids" ]; then
  for i in $ids; do if [ -f "$STATE/job.$i" ]; then show $i $(sed 's/OTHER/RUN/' "$STATE/job.$i"); else echo "Job <$i> is not found"; fi; done
else
  any=; for f in "$STATE"/job.*; do [ -f "$f" ] || continue; s=$(cat "$f"); [ "$s" = OTHER ] && continue; any=1; show ${f##*job.} $s; done
  [ -z "$any" ] && echo "No job found in queue <$q>"
fi
exit 0
'''
N = 50
HEAD = "$DATA1 SOURCE='PrimeSim'\n.TITLE 'x'\nindex snmr_diagonal\n temper alter#\n"
JUNK = (".out", ".log", ".lis", ".st0", ".elog")


def table(n, summary=False):
    s = HEAD + "".join(f"{i + 1} 0.1\n 125 1\n" for i in range(n))
    return s + ("avg 0.1 125 1\nstd 0.01 0 0\n" if summary else "")


class Lab:
    def __init__(self, tmp: Path):
        self.tmp, self.d = tmp, tmp / "decks"
        (tmp / "bin").mkdir()
        self.d.mkdir()
        for name, body in (("primesim_sub", SUB), ("bjobs", BJOBS)):
            f = tmp / "bin" / name
            f.write_text(body)
            f.chmod(f.stat().st_mode | stat.S_IEXEC)
        os.environ["PATH"] = str(tmp / "bin") + os.pathsep + os.environ["PATH"]
        os.environ["STATE"] = str(tmp)
        (tmp / "lib.l").write_text("* header\n* PrimeSim HSPICE: 2023.12-SP2\n")
        cfg = json.load(open(ROOT / "configs" / "example_node.json", encoding="utf-8"))
        cfg["work_dir"] = str(tmp / "work")
        cfg["deck_template"]["values"]["SPICE_LIB"] = str(tmp / "lib.l")[1:]   # 앞 / 없이 (template 이 붙임)
        cfg["modes"]["read"]["deck_out_dir"] = str(self.d)
        cfg["simulate"] = {"poll_sec": 0.05}
        self.cp = tmp / "node.json"
        self.cp.write_text(json.dumps(cfg))
        self.cfg = sim.load_config(str(self.cp))

    def deck(self, *names):
        for n in names:
            (self.d / f"{n}.in").write_text(f"* {n}\n.param are_you_monte=1\n.dc v 0 1 0.1 sweep monte={N}\n")

    def go(self, *args):
        try:
            sim.main(["--config", str(self.cp), "--dir", str(self.d)] + list(args))
            return 0
        except SystemExit as e:
            return e.code

    def subs(self):
        f = self.tmp / "subs"
        return [ln.split()[1][:-3] for ln in f.read_text().splitlines()] if f.exists() else []

    def new_subs(self, *args):
        n = len(self.subs())
        self.go(*args)
        return sorted(self.subs()[n:])

    def jid(self, name):
        return [ln.split()[0] for ln in (self.tmp / "subs").read_text().splitlines() if ln.split()[1] == name + ".in"][-1]

    def finish(self, name, st="DONE", rows=N, summary=False):
        (self.tmp / f"job.{self.jid(name)}").write_text(st)
        if rows is not None:
            (self.d / f"{name}.md0").write_text(table(rows, summary))
        self.junk(name)

    def junk(self, name):
        for e in JUNK:
            (self.d / (name + e)).write_text("x" * 1000)
        (self.d / f"{name}.pvadir").mkdir(exist_ok=True)
        (self.d / f"{name}.pvadir" / "a.so").write_text("x" * 1000)

    def states(self):
        cl = sim.make_tracker(self.cfg, [self.d]).classify()
        return {p.stem: k for k in J.STATES for p in cl[k]}

    def left(self, name):
        return sorted(n[len(name):] for n in os.listdir(self.d) if n.startswith(name + "."))


def lab(fn):
    path = os.environ["PATH"]
    with tempfile.TemporaryDirectory() as t:
        fn(Lab(Path(t)))
    os.environ["PATH"] = path
    print("  ok", fn.__name__)


def rerun_only_missing(L):
    assert sim.parse_version(L.cfg)[0] == "2023.12-SP2"
    L.deck("A", "B", "C", "D", "E")
    assert L.new_subs() == ["A", "B", "C", "D", "E"]
    L.finish("A")
    L.finish("B", "EXIT", rows=None)            # kill, 결과 없음
    L.finish("C", "EXIT", rows=20)              # kill, 잘린 결과
    (L.d / "D.md0").write_text(table(20))       # 도는 중: 파일은 이미 보임
    L.finish("E", rows=N - 1, summary=True)     # 표본 하나가 빠졌지만 요약 행이 있음
    assert L.states() == {"A": "done", "B": "failed", "C": "failed", "D": "active", "E": "done"}
    assert L.new_subs() == ["B", "C"]           # 옵션 없이도 죽은 것만
    assert (L.d / "C.md0.stale").exists() and not (L.d / "C.md0").exists()
    assert L.states()["C"] == "active"
    # --redo 도 도는 job 은 두 번 내지 않는다
    assert L.new_subs("--redo") == ["A", "E"]
    for n in "ABCDE":
        L.finish(n)
    assert set(L.states().values()) == {"done"} and L.new_subs() == []


def run_pend_tally(L):
    """RUN/PEND 를 LSF 상태대로 센다. 결과 파일이 이미 있어도, 다른 큐·job 배열·UNKWN 이어도."""
    L.deck(*"ABCDEFG")
    L.go()
    for n, st in zip("ABCDEFG", ("RUN", "RUN", "PEND", "PEND", "SSUSP", "OTHER", "UNKWN")):
        (L.tmp / f"job.{L.jid(n)}").write_text(st)
    (L.d / "A.md0").write_text(table(N))        # 막 쓰는 중이라도 LSF 가 RUN 이면 RUN
    (L.d / "C.md0").write_text(table(N))        # 옛 결과가 남은 PEND
    (L.tmp / "job.555").write_text("RUN")       # 다른 도구에서 낸 job
    vis, J.VISIBLE_SEC = J.VISIBLE_SEC, 0
    try:
        for old in (False, True):
            if old:
                (L.tmp / "old").write_text("")
            cl = sim.make_tracker(L.cfg, [L.d]).classify()
            assert cl["stat"] == {"RUN": 3, "PEND": 2, "SSUSP": 1, "UNKWN": 1}, cl["stat"]
            assert cl["queue"]["RUN"] == 3 and cl["others"] == 1 and len(cl["active"]) == 7
            assert "RUN 3 · PEND 2" in sim.status_line(cl)
        (L.tmp / "down").write_text("")
        cl = sim.make_tracker(L.cfg, [L.d]).classify()
        assert not cl["bjobs"] and "LIM is down" in cl["notes"][0] and cl["stat"] == {}
    finally:
        J.VISIBLE_SEC = vis
    assert J.parse_bjobs("JOBID USER STAT QUEUE\n12[1] kim RUN q\n12[2] kim PEND q\n13 kim PEND q\n") == {
        "12": {"RUN", "PEND"}, "13": {"PEND"}}
    assert J.tally([{"RUN", "PEND"}, {"PEND"}, {"DONE"}]) == {"RUN": 1, "PEND": 1, "DONE": 1}


def deck_changed(L):
    L.deck("A", "B")
    L.go()
    for n in "AB":
        L.finish(n)
    (L.d / "A.in").write_text(f"* new pdk\n.dc v 0 1 sweep monte={N}\n")
    os.utime(L.d / "B.in", (time.time() + 9, time.time() + 9))        # 시각만 바뀜 (같은 내용으로 다시 생성)
    assert L.states() == {"A": "changed", "B": "done"}
    assert L.new_subs() == ["A"]


def cleanup(L):
    L.deck("A", "A_x", "B", "C")
    L.go()
    (L.d / "conditions_read.csv").write_text("c")
    (L.d / ".pvadir").mkdir()
    (L.d / "fp.log").write_text("shared")
    L.finish("A")
    L.junk("A_x")                               # 도는 중
    L.finish("B", "EXIT", rows=10)
    (L.d / f"{L.jid('A')}.out").write_text("lsf")
    (L.d / "A.weird").mkdir()                   # 모르는 폴더
    all_x = L.left("A_x")
    L.go("--clean", "--dry-run")
    assert ".log" in L.left("A")
    L.go("--clean")
    assert L.left("A") == [".in", ".md0", ".weird"], L.left("A")
    assert not (L.d / f"{L.jid('A')}.out").exists()
    assert L.left("A_x") == all_x               # 도는 덱, 실패한 덱은 그대로
    assert ".log" in L.left("B") and (L.d / "fp.log").exists()
    L.go("--resubmit")
    L.finish("B")
    L.finish("A_x")
    L.finish("C")
    L.go("--no-clean")
    assert ".log" in L.left("B") and ".md0.stale" in L.left("B")
    L.go()                                      # 다시 실행하면 정리도 함께
    assert L.left("B") == [".in", ".md0"] and L.left("A_x") == [".in", ".md0"]
    assert not (L.d / "fp.log").exists() and (L.d / "conditions_read.csv").exists()
    # 정리한 뒤에도 끝난 것으로 보이고, 추출이 읽을 수 있다
    assert set(L.states().values()) == {"done"} and L.new_subs() == []


def lsf_trouble(L):
    L.deck("A", "B", "C")
    L.go()
    L.finish("A")
    (L.tmp / "down").write_text("")             # LSF 가 답을 못 함 → 결과 없는 것은 모름, 내지 않음
    assert L.states() == {"A": "done", "B": "unknown", "C": "unknown"}
    assert L.new_subs() == []
    (L.tmp / "down").unlink()
    (L.tmp / f"job.{L.jid('B')}").write_text("OTHER")                 # 다른 큐에서 도는 중
    (L.tmp / f"job.{L.jid('C')}").unlink()                           # LSF 기록이 지워짐
    assert L.states()["C"] == "active"          # 제출 직후라 아직 안 보이는 것일 수 있음
    vis, J.VISIBLE_SEC = J.VISIBLE_SEC, 0
    try:
        assert L.states() == {"A": "done", "B": "active", "C": "failed"}
        (L.tmp / "old").write_text("")          # -o 옵션이 없는 옛 LSF
        assert L.states() == {"A": "done", "B": "active", "C": "failed"}
        assert L.new_subs() == ["C"]
    finally:
        J.VISIBLE_SEC = vis


def submit_trouble(L):
    L.deck(*"ABCDEFGHIJ")
    (L.tmp / "refuse").write_text("")
    (L.d / "A.md0").write_text(table(10))
    assert L.go("--jobs", "1") == 1 and L.subs() == []
    assert (L.d / "A.md0").exists() and set(L.states().values()) == {"new"}
    (L.tmp / "refuse").unlink()
    (L.tmp / "noid").write_text("")
    assert len(L.new_subs()) == 10
    assert set(L.states().values()) == {"unknown"} and L.new_subs() == []
    (L.d / "B.md0").write_text(table(N))
    assert L.states()["B"] == "done"
    assert len(L.new_subs("--resubmit")) == 9


def waiting(L):
    """--wait: 하나가 kill 되어도 나머지를 끝까지 기다리고, 기다리는 동안 부산물을 지운다."""
    L.deck("A", "B", "C")
    plan = [lambda: L.finish("A", "EXIT", rows=None), lambda: L.finish("B"), lambda: L.finish("C")]
    seen = []

    def tick(_):
        if plan:
            plan.pop(0)()
            seen.append(".log" in L.left("B"))
    # 전역 time.sleep 을 바꾸면 subprocess 내부의 sleep 까지 tick 이 되므로 00s_simulate 의 time 만 바꾼다
    sim.time = SimpleNamespace(time=time.time, strftime=time.strftime, sleep=tick)
    try:
        assert L.go("--wait") == 1
    finally:
        sim.time = time
    assert not plan and L.states() == {"A": "failed", "B": "done", "C": "done"}
    assert seen == [False, True, False]         # B 는 C 가 끝나기 전에 정리됨
    assert L.left("C") == [".in", ".md0"] and ".log" in L.left("A")


def old_folder(L):
    """예전 버전으로 돌린 폴더: 결과가 있으면 다시 내지 않는다. 실제 표본 수가 monte 값과 달라도."""
    names = [f"T{i}" for i in range(6)]
    L.deck(*names, "X", "Y")
    old = time.time() - 3600
    for n in names + ["Y"]:
        (L.d / f"{n}.md0").write_text(table(30))
        L.junk(n)
    (L.d / "Y.md0").write_text(table(12)[:-3])  # 잘림
    for f in L.d.iterdir():
        os.utime(f, (old, old))
    (L.d / ".vminkit_submitted").write_text("".join(f"{n}.in 7{i}\n" for i, n in enumerate(names)) + "X.in\nY.in 99\n")
    st = L.states()
    assert all(st[n] == "done" for n in names) and st["X"] == "unknown" and st["Y"] == "failed", st
    assert L.new_subs() == ["Y"] and L.left("T0") == [".in", ".md0"]
    (L.d / "T1.in").write_text("* changed later\n")
    assert L.states()["T1"] == "changed"        # 끝난 덱은 기록을 만들어 두므로 이후 변경을 안다


def main():
    for fn in (rerun_only_missing, run_pend_tally, deck_changed, cleanup, lsf_trouble, submit_trouble, waiting, old_folder):
        lab(fn)
    assert J.parse_job_ids("Job <12[1-4]> is submitted\njob id: 34") == ["12", "34"]
    print("OK test_simulate")


if __name__ == "__main__":
    main()
