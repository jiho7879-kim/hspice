"""00s_simulate 시험: 버전 파싱, JOBID 기록, bjobs STAT 로 대기/실패 구분, 실패만 다시 제출.

    python vminkit/tests/test_simulate.py
"""
from __future__ import annotations

import importlib
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sim = importlib.import_module("00s_simulate")

# 가짜 primesim_sub: JOBID 를 출력. 덱 이름에 FAIL 이 있으면 결과를 안 쓰고, RUN 이면 아직 안 씀
SUB = r'''#!/bin/sh
n=$(cat "$STATE/next" 2>/dev/null || echo 100); echo $((n+1)) > "$STATE/next"
while [ $# -gt 0 ]; do case "$1" in -i) deck=$2;; -o) out=$2;; esac; shift; done
echo "$n $deck" >> "$STATE/jobs"
case "$deck" in *FAIL*|*RUN*) ;; *) touch "$out.mt0";; esac
echo "Job <$n> is submitted to queue <pss_short>."
'''
# 가짜 bjobs: RUN 덱은 RUN, FAIL 덱은 EXIT, 나머지 DONE
BJOBS = r'''#!/bin/sh
echo "JOBID USER STAT QUEUE FROM_HOST EXEC_HOST JOB_NAME SUBMIT_TIME APPLICATION"
while read id deck; do
  case "$deck" in *FAIL*) s=EXIT;; *RUN*) s=RUN;; *) s=DONE;; esac
  echo "$id user $s pss_short host1 host2 job Dec 2 10:00 primesim"
done < "$STATE/jobs"
'''


def main():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        b = tmp / "bin"
        b.mkdir()
        for name, body in (("primesim_sub", SUB), ("bjobs", BJOBS)):
            f = b / name
            f.write_text(body)
            f.chmod(f.stat().st_mode | stat.S_IEXEC)
        os.environ["PATH"] = str(b) + os.pathsep + os.environ["PATH"]
        os.environ["STATE"] = str(tmp)
        (tmp / "lib.l").write_text("* header\n* PrimeSim HSPICE: 2023.12-SP2\n")
        d = tmp / "decks"
        d.mkdir()
        for n in ("A", "B_FAIL", "C_RUN", "D"):
            (d / f"{n}.in").write_text("* deck\n")
        cfg = json.load(open(ROOT / "configs" / "example_node.json", encoding="utf-8"))
        cfg["work_dir"] = str(tmp / "work")
        cfg["deck_template"]["values"]["SPICE_LIB"] = str(tmp / "lib.l")[1:]   # 앞 / 없이 (template 이 붙임)
        cp = tmp / "node.json"
        cp.write_text(json.dumps(cfg))

        from core.config import load_config
        assert sim.parse_version(load_config(str(cp)))[0] == "2023.12-SP2"
        sim.main(["--config", str(cp), "--dir", str(d)])
        sub = sim.submitted(d)
        assert sub == {"A.in": "100", "B_FAIL.in": "101", "C_RUN.in": "102", "D.in": "103"}, sub
        cl = sim.classify([d], "*.in", {})
        names = {k: sorted(p.name for p in v) for k, v in cl.items() if k != "bjobs"}
        assert cl["bjobs"] and names["done"] == ["A.in", "D.in"] and names["active"] == ["C_RUN.in"] \
            and names["failed"] == ["B_FAIL.in"], names
        # 다시 실행해도 아무것도 안 냄 (대기 중·실패 모두 기다림)
        sim.main(["--config", str(cp), "--dir", str(d)])
        assert len((tmp / "jobs").read_text().splitlines()) == 4
        # 실패만 다시
        sim.main(["--config", str(cp), "--dir", str(d), "--resubmit-failed"])
        jobs = (tmp / "jobs").read_text().splitlines()
        assert len(jobs) == 5 and jobs[-1].endswith("B_FAIL.in"), jobs
        assert sim.submitted(d)["B_FAIL.in"] == "104"
        sim.main(["--config", str(cp), "--dir", str(d), "--status"])
        # bjobs 가 없으면 결과 파일로만 (상태 모름)
        (b / "bjobs").unlink()
        cl = sim.classify([d], "*.in", {})
        assert not cl["bjobs"] and len(cl["unknown"]) == 2 and len(cl["done"]) == 2
        # JOBID 를 못 읽는 출력이면 덱만 기록
        assert sim.parse_jobid("submitted ok", sim.DEFAULT_JOBID_RE) == ""
    print("OK test_simulate")


if __name__ == "__main__":
    main()
