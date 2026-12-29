"""start.py '남은 단계 한번에 진행' 시험: 가짜 primesim_sub 로 덱 생성부터 corner 보정까지 한번에.

    python vminkit/tests/test_pipeline.py
"""
from __future__ import annotations

import builtins
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

import start  # noqa: E402
from test_corners import VTSAT  # noqa: E402
from test_gen_decks import INCLUDE, SNMR  # noqa: E402

# 덱 내용을 읽어 그럴듯한 MC 결과를 쓰는 가짜 primesim_sub (바로 끝남)
FAKE = r'''#!{py}
import re, sys, random
a = sys.argv[1:]
deck = a[a.index("-i") + 1]; out = a[a.index("-o") + 1]
t = open(deck).read()
def p(name, d=0.0):
    m = re.search(r"\.param " + name + r"\s*=\s*'\(\s*([-+0-9.eE]+)", t)
    return float(m.group(1)) if m else d
corner = re.search(r'\.lib "[^"]*" (\w+)', t).group(1)
vop = p("VOP"); cn = (p("VTMSKEW_PG1") + p("VTMSKEW_PD1")) / 2; pu = p("VTMSKEW_PU1")
lcom = (p("VTSLSKEW_PG1", 1) + p("VTSLSKEW_PD1", 1)) / 2; wl = p("VWL", vop) / max(vop, 1e-9)
sh = {{"tt": (0, 0), "ffg": (-0.036, -0.044), "ssg": (0.036, 0.045), "fsg": (-0.029, 0.038), "sfg": (0.032, -0.037)}}[corner]
if "vtsat1_pu" in t:
    g, dd, pp = 0.30 + sh[0], 0.29 + sh[0], -(0.32 + sh[1])
    open(out + ".md0", "w").write("$DATA1\n.TITLE 'x'\nindex vtsat1_pu vtsat1_pg vtsat1_pd temper alter#\n"
                                  "1 %g %g %g 25 1\n" % (pp, g, dd))
    sys.exit(0)
cn += sh[0]; pu += sh[1]
mu = 0.25 * vop - 0.6 * cn + 0.4 * pu - 0.08 * (1 - wl) - 0.02 + (-0.004 if corner != "tt" else 0)
sg = 0.012 * (0.7 + 0.5 * lcom) * (1.1 - 0.2 * vop)
rnd = random.Random(hash(deck) & 0xffff)
body = "\n".join("%d %.6e 125 1" % (i + 1, rnd.gauss(mu, sg)) for i in range(400))
open(out + ".mt0", "w").write("$DATA1\n.TITLE 'x'\nindex snmr_diagonal temper alter#\n" + body + "\n")
'''


def states(start, build_plan, conf, cp, w):
    """실패 / 다시 필요 / 일부만 있는 덱 판정과, 남은 것만 다시 실행하는지."""
    def bad():
        return {s.key: s.state() for s in build_plan(conf, cp) if s.state()[0] != "done"}

    def ran(fn):
        """실제로 실행한 스크립트 이름."""
        seen, real = [], start.run_one
        start.run_one = lambda s, a: (seen.append(s), real(s, a))[1]
        try:
            fn()
        finally:
            start.run_one = real
        return seen
    pairs = [(cp, conf)]
    assert not bad(), bad()

    # 추출만 다시 → 그 재료를 쓰는 학습·보정·검증이 '다시 필요', Enter 는 그것만 실행
    builtins.input = feed("1")
    assert ran(lambda: start.stage_screen("결과 추출", pairs)) == ["01_extract.py"]
    assert set(bad()) == {"학습/read 검증용", "학습/read 최종", "학습/read corner 보정", "검증/read"}, bad()
    assert {v[0] for v in bad().values()} == {"stale"}
    builtins.input = feed("y")
    assert ran(lambda: start.m_all(pairs)) == ["02_train.py", "02_train.py", "00d_corner_mc.py", "03_evaluate.py"]
    assert not bad(), bad()

    # 실패는 기록되고, 성공하면 지워진다. 실패한 뒤 단계는 실행하지 않는다
    ds = w / "00d_corner_mc" / "read" / "dataset_read.csv"
    keep = ds.read_bytes()
    ds.write_text("x\n1\n")
    builtins.input = feed("y")
    assert ran(lambda: start.m_all(pairs)) == ["00d_corner_mc.py"]
    assert bad() == {"학습/read corner 보정": ("fail", "실패")}, bad()
    ds.write_bytes(keep)
    builtins.input = feed("")                       # 단계 화면의 Enter = 안 끝난 것만
    assert ran(lambda: start.stage_screen("학습", pairs)) == ["00d_corner_mc.py"]
    assert not bad(), bad()

    # 덱을 일부만 만든 상태: 있는 덱만으로 진행하면 아무것도 다시 하지 않는다
    f = next(s for s in build_plan(conf, cp) if s.rows).out[0]
    full = f.read_bytes()
    f.write_bytes(b"\n".join(full.splitlines()[:16]) + b"\n")
    assert bad() == {"덱 생성/read": ("todo", "15/200개만 있음")}, bad()
    builtins.input = feed("2")
    assert ran(lambda: start.m_all(pairs)) == []
    f.write_bytes(full)
    assert not bad(), bad()

    # 덱 내용이 바뀌면 시뮬레이션이 '덱 바뀜'
    d = sorted(f.parent.glob("*.in"))[0]
    text = d.read_text()
    d.write_text(text + "* changed\n")
    s = next(s for s in build_plan(conf, cp) if s.stage == "시뮬레이션")
    s.recount()
    assert bad()["시뮬레이션/read"] == ("stale", "결과 199/200 · 덱 바뀜 1"), bad()
    builtins.input = feed("y")
    r = ran(lambda: start.m_all(pairs))
    assert r[:2] == ["00s_simulate.py", "01_extract.py"] and r[-1] == "03_evaluate.py", r
    assert not bad(), bad()


def feed(*xs):
    it = iter(xs)
    return lambda prompt="": (print(prompt, end=""), next(it))[1]


def main():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        (tmp / "bin").mkdir()
        fake = tmp / "bin" / "primesim_sub"
        fake.write_text(FAKE.format(py=sys.executable))
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        (tmp / "inc.tpl").write_text(INCLUDE)
        (tmp / "snmr.tpl").write_text(SNMR)
        (tmp / "vtsat.tpl").write_text(VTSAT)
        (tmp / "lib.l").write_text("* PrimeSim HSPICE: 2023.12-SP2\n")
        cfg = json.load(open(ROOT / "configs" / "example_node.json", encoding="utf-8"))
        cfg["work_dir"] = str(tmp / "work")
        cfg.pop("corner_mc", None)
        cfg["deck_template"]["include"] = str(tmp / "inc.tpl")
        vals = cfg["deck_template"]["values"]
        for k, v in list(vals.items()):
            if v == "TODO":
                vals[k] = str(tmp / "lib.l")[1:] if k == "SPICE_LIB" else ("tt" if k == "CORNER" else 1)
        cfg["doe"]["n_cond"] = 40
        cfg["modes"] = {"read": cfg["modes"]["read"]}
        cfg["modes"]["read"].update(template=str(tmp / "snmr.tpl"), deck_out_dir=str(tmp / "sim"),
                                    sim_dirs=[str(tmp / "sim")])
        cfg["modes"]["read"]["result"].update(pattern="{stem}.mt0")
        cfg["corners"] = {"template": str(tmp / "vtsat.tpl"), "deck_out_dir": str(tmp / "vt"),
                          "values": {"ARE_YOU_MONTE": 0, "TR_DELTAL_PU_NM": 0, "TR_DELTAL_PG_NM": 0,
                                     "TR_DELTAL_PD_NM": 0}}
        cfg["corner_mc"] = {"n_points": 6}
        cp = tmp / "node.json"
        cp.write_text(json.dumps(cfg))
        os.environ["PATH"] = str(tmp / "bin") + os.pathsep + os.environ["PATH"]

        answers = iter(["y"])                     # 진행?
        builtins.input = lambda prompt="": (print(prompt, end=""), next(answers, ""))[1]
        conf = start.load_cfg(str(cp))
        from core.pipeline import build_plan
        plan = build_plan(conf, str(cp))
        labels = [s.label for s in plan]
        print(labels)
        assert labels[-2:] == ["read corner 보정", "read"] and plan[-1].stage == "검증"
        assert not any("Vtsat" in x and "125" in x for x in labels)      # 기본은 25 °C 하나
        start.TARGETS[:] = [str(cp)]
        start.m_all([(str(cp), conf)])
        w = tmp / "work"
        for f in ["01_extract/dataset_read.csv", "02_train/read/model.pkl", "02_train/read_all/model.pkl", "03_evaluate/read/eval.md",
                  "00c_corners/corners.json",
                  "00d_corner_mc/read/dataset_read.csv", "00d_corner_mc/read/correction.pkl"]:
            assert (w / f).exists(), f
        assert all(s.state()[0] == "done" for s in build_plan(conf, str(cp))), [(s.key, s.state()) for s in build_plan(conf, str(cp))]
        # 다시 누르면 할 일 없음, 제출 기록 덕분에 다시 내지 않음
        def n_sub():
            return sum('"sub": true' in ln for ln in (tmp / "sim" / ".vminkit_jobs.jsonl").read_text().splitlines())
        assert n_sub() == 40 * 5, n_sub()
        start.m_all([(str(cp), conf)])
        assert n_sub() == 40 * 5, n_sub()
        states(start, build_plan, conf, str(cp), w)
        assert not (w / "00c_corners" / "T125").exists()
        # per_temperature 면 125 °C 도
        conf["corners"]["per_temperature"] = True
        assert any("Vtsat" in s.label and "125" in s.label for s in build_plan(conf, str(cp)))
    print("OK test_pipeline")


if __name__ == "__main__":
    main()
