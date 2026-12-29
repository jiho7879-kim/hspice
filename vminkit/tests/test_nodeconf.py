"""INI 설정 시험: 새 cell / PDK 만들기 → 두 cell 한번에 실행 → PDK 업데이트 → 설정 변경 감지 → 공용 폴더로 올리기.
JSON → INI 변환이 같은 덱을 만드는지도 본다.

    python vminkit/tests/test_nodeconf.py
"""
from __future__ import annotations

import builtins
import importlib
import json
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

import start  # noqa: E402
from core import library, nodeconf as nc  # noqa: E402
from core.config import ConfigError, load_config  # noqa: E402
from test_corners import VTSAT  # noqa: E402
from test_gen_decks import INCLUDE, SNMR  # noqa: E402
from test_pipeline import FAKE  # noqa: E402

FAKE = FAKE.replace("index snmr_diagonal temper", "index %s temper").replace(
    'alter#\\n" + body', 'alter#\\n" % ("bwrm_min" if "bwrm_min" in t else "snmr_diagonal") + body')

BWRM = SNMR.replace("snmr_diagonal", "bwrm_min")


def answer(*xs):
    """input() 에 차례로 답한다. 남거나 모자라면 바로 알 수 있게 엄격히."""
    it = iter(xs)

    def f(prompt=""):
        v = next(it)
        print(f"{prompt}{v}")
        return v
    builtins.input = f
    return lambda: list(it)


def fails(fn, *words):
    try:
        fn()
    except (nc.NodeConfError, ConfigError) as e:
        for w in words:
            assert w in str(e), (w, str(e))
        return str(e)
    raise AssertionError(f"오류가 나야 함: {words}")


def main():
    old_cwd = os.getcwd()
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t).resolve()
        shared, me = tmp / "shared", tmp / "me"
        for d in (shared / "tpl", shared / "nodes", me, tmp / "bin"):
            d.mkdir(parents=True)
        os.environ["VMINKIT_SHARED"] = str(shared)
        start.STATE = tmp / "state.json"
        (shared / "tpl" / "inc.tpl").write_text(INCLUDE)
        (shared / "tpl" / "snmr.tpl").write_text(SNMR)
        (shared / "tpl" / "bwrm.tpl").write_text(BWRM)
        (shared / "tpl" / "vtsat.tpl").write_text(VTSAT)
        for v in ("v1.9", "v1.10"):
            (tmp / f"lib_{v}.l").write_text("* PrimeSim HSPICE: 2023.12-SP2\n")
        fake = tmp / "bin" / "primesim_sub"
        fake.write_text(FAKE.format(py=sys.executable))
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        os.environ["PATH"] = str(tmp / "bin") + os.pathsep + os.environ["PATH"]
        os.chdir(me)

        # 저장소의 예시 INI 는 프로그램 양식과 같고, 그대로 nodes/ 에 복사하면 TODO 만 알려 준다
        ex = ROOT / "configs" / "nodes_example"
        assert nc.read_ini(ex / "common.ini") == nc.parse_text(nc.COMMON_TEXT, "c")
        assert nc.read_ini(ex / "8nm/cells/HD.ini") == nc.parse_text(nc.CELL_TEXT, "c")
        shutil.copytree(ex, me / "nodes")
        msg = fails(lambda: load_config("8nm/HD/LPP_v1.0"), "[TEMPLATE] INCLUDE", "[PU] MODEL", "SPICE_LIB")
        assert "모르는" not in msg and "파일 이름" not in msg, msg
        shutil.rmtree(me / "nodes")

        # 공용 기본값: template 은 common.ini 폴더 기준 상대경로
        com = nc.make_text(nc.COMMON_TEXT, {
            ("TEMPLATE", "INCLUDE"): "../tpl/inc.tpl", ("TEMPLATE", "SNMR"): "../tpl/snmr.tpl",
            ("TEMPLATE", "BWRM"): "../tpl/bwrm.tpl", ("TEMPLATE", "TR"): "../tpl/vtsat.tpl",
            ("MEASURE", "SNMR_FILE"): "{stem}.mt0", ("DECK", "N_COND"): 40})
        (shared / "nodes" / "common.ini").write_text(com, encoding="utf-8")

        # 1) 메뉴로 새 node·cell·PDK (공용에 저장)
        left = answer("1", "8nm", "HD", "2",                       # 새 node, 이름, cell, 공용 폴더
                      "", "", "0.5, 0.6, 0.7",                     # 온도 2개, Vop
                      "pch_hd", "10", "16", "1", "nch_hd", "10", "16", "1", "1", "nch_hd", "10", "16", "2", "2",
                      "LPP", "v1.9", str(tmp / "lib_v1.9.l"), "tt", "1", "1", "1",
                      "", "")                                      # PDK, cell 고르기
        c = start.new_cell(None)
        assert c == "8nm/HD/LPP_v1.9" and not left(), c
        # HD 를 복사해 HC (fin 수만 다름)
        left = answer("1", "HC", "2", "1", "", "", "", "", "", "", "2", "", "", "", "", "", "", "", "", "3", "", "", "a")
        c = start.new_cell(c)
        assert start.TARGETS == ["8nm/HC/LPP_v1.9", "8nm/HD/LPP_v1.9"] and not left(), start.TARGETS

        # 2) 값 확인: 값의 출처와 덮어쓰기
        cfgs = dict(start.load_all(c))
        hc, hd = cfgs["8nm/HC/LPP_v1.9"], cfgs["8nm/HD/LPP_v1.9"]
        assert hc["deck_template"]["values"]["NFIN_PU"] == 2 and hd["deck_template"]["values"]["NFIN_PU"] == 1
        assert hd["deck_template"]["values"]["SPICE_MODEL_PU2"] == "pch_hd"
        assert hd["deck_template"]["values"]["MONTE_EVENT"] == 5000
        assert hd["deck_template"]["values"]["VBL"] == "=VOP"
        assert hd["doe"]["vops"] == [0.5, 0.6, 0.7] and hd["modes"]["write"]["values"]["TEMP"] == -40
        assert Path(hd["work_dir"]) == me / "work" / "8nm" / "HD" / "LPP_v1.9"

        # 3) 두 cell 한번에 (덱 → 제출 → 결과 → 학습 → 보정)
        left = answer("y", "1", "60", "1", "60")
        start.m_all(start.load_all(c))
        for cell in ("HD", "HC"):
            w = me / "work" / "8nm" / cell / "LPP_v1.9"
            for f in ("02_train/read/model.pkl", "02_train/write/model.pkl", "00c_corners/corners.json",
                      "00d_corner_mc/read/correction.pkl"):
                assert (w / f).exists(), (cell, f)
        deck = next((me / "work/8nm/HC/LPP_v1.9/00_gen_decks/read").glob("*.in")).read_text()
        assert ".param NFIN_PU='2'" in deck and "pch_hd" in deck

        # 4) PDK 업데이트: 버전과 SPICE_LIB 만. 내 폴더에 저장해도 공용 cell 과 합쳐진다. v1.10 > v1.9
        left = answer("1", "1", "", "v1.10", str(tmp / "lib_v1.10.l"), "1", "1")
        c2 = start.new_pdk(c)
        assert c2 == "8nm/HC/LPP_v1.10" and not left()
        p10 = me / "nodes/8nm/pdk/LPP_v1.10.ini"
        assert nc.read_ini(p10)[("PDK", "CORNER")] == "tt"
        # 특정 cell 만 덮어쓰기
        p10.write_text(p10.read_text(encoding="utf-8") + "\n[HD]\nLOCAL_RDF = 7\n[HD.PU]\nMODEL = pch_new  # 설명\n"
                       "[HD.CONDITION]\n  READ_TEMP = 105\n", encoding="utf-8")
        a, b = load_config("8nm/HD/LPP_v1.10"), load_config("8nm/HC/LPP_v1.10")
        va, vb = a["deck_template"]["values"], b["deck_template"]["values"]
        assert (va["LOCAL_RDF"], vb["LOCAL_RDF"]) == (7, 1)
        assert (va["SPICE_MODEL_PU1"], va["SPICE_MODEL_PU2"], vb["SPICE_MODEL_PU1"]) == ("pch_new", "pch_new", "pch_hd")
        assert a["modes"]["read"]["values"]["TEMP"] == 105 and b["modes"]["read"]["temperature_C"] == 125

        # 5) 결과가 있는데 INI 가 바뀌면 멈춘다. 결과가 없으면 그냥 새로 쓴다. 숫자 표기만 다르면 같은 값
        hdp = shared / "nodes/8nm/cells/HD.ini"
        orig = hdp.read_text(encoding="utf-8")
        hdp.write_text(nc.set_value(orig, "PU", "W", "10.0"), encoding="utf-8")
        load_config("8nm/HD/LPP_v1.9")
        hdp.write_text(nc.set_value(orig, "PU", "W", "12"), encoding="utf-8")
        fails(lambda: load_config("8nm/HD/LPP_v1.9"), "[PU] W: 10 → 12")
        assert load_config("8nm/HD/LPP_v1.10")["deck_template"]["values"]["PU_W"] == 12
        answer("1")
        assert start.load_cfg("8nm/HD/LPP_v1.9") is None
        answer("2")
        assert start.load_cfg("8nm/HD/LPP_v1.9")["deck_template"]["values"]["PU_W"] == 12
        assert len(list((me / "work/8nm/HD/LPP_v1.9").glob("config_*.json"))) == 1
        hdp.write_text(orig, encoding="utf-8")
        answer("2")
        start.load_cfg("8nm/HD/LPP_v1.9")

        # 6) 오류를 한꺼번에
        bad = nc.make_text(orig, {("PG", "L"): "TODO", ("CONDITION", "READ_TEMP"): "hot", ("VARIATION", "NFET_VT"): "60",
                                  ("CONDITION", "VPO"): "1"})
        (me / "nodes/8nm/cells").mkdir(parents=True)
        (me / "nodes/8nm/cells/BAD.ini").write_text(bad, encoding="utf-8")
        fails(lambda: load_config("8nm/BAD/LPP_v1.9"), "[PG] L", "READ_TEMP = hot", "NFET_VT = 60", "VPO")
        shutil.copy(p10, p10.with_name("LPP_v2.ini"))
        fails(lambda: load_config("8nm/HD/LPP_v2"), "파일 이름", "LPP_v1.10")
        fails(lambda: load_config("8nm/NO/LPP_v1.9"), "cell 파일이 없습니다")
        fails(lambda: load_config("nope.json"), "설정 파일이 없습니다")
        fails(lambda: nc.parse_text("[A]\nx = 1\nx = 2\n", "f"), "두 번")

        # 7) 공용 폴더로 올리기 → 목록 (추천 / 최신), 옮겨도 보정은 같은 모델로 인식
        for cell, pdk in (("HD", "LPP_v1.9"), ("HD", "LPP_v1.10")):
            library.publish(me / "work/8nm/HD/LPP_v1.9", "8nm", cell, pdk)
        es = library.scan(library.shared_models())
        # config.json 의 target 이 폴더 이름보다 우선이라, 이름만 바꿔 복사한 것은 여전히 v1.9 로 보인다
        assert {e.pdk for e in es} == {"LPP_v1.9"}
        shutil.rmtree(shared / "models/8nm/HD/LPP_v1.10")
        e = library.scan(library.shared_models())[0]
        assert (e.node, e.cell, e.pdk, e.latest, e.modes()) == ("8nm", "HD", "LPP_v1.9", True, ["read_all", "write_all"])
        assert not list(e.dir.rglob("*.in"))
        from core.corner_correction import find_correction, fitted_on, load_correction
        m = next(p for p in e.models if p.parent.name == "read_all")
        info = load_correction(find_correction(m, "read")).info
        assert fitted_on(info, m) and not any(fitted_on(info, p) for p in e.models if p != m)
        assert fitted_on({"model": "/gone/02_train/read_all/model.pkl"}, m)
        assert not fitted_on({"model": "/gone/02_train/read/model.pkl"}, m)
        mine = library.scan(me)
        assert [(x.cell, x.pdk) for x in mine] == [("HC", "LPP_v1.9"), ("HD", "LPP_v1.9")]
        assert nc.natural("LPP_v1.10") > nc.natural("LPP_v1.9")

        # 8) JSON → INI: 같은 덱이 나와야 한다
        js = json.load(open(ROOT / "configs" / "example_node.json", encoding="utf-8"))
        js["work_dir"] = str(tmp / "jw")
        js["deck_template"]["include"] = str(shared / "tpl/inc.tpl")
        for k, v in list(js["deck_template"]["values"].items()):
            if v == "TODO":
                js["deck_template"]["values"][k] = str(tmp / "lib_v1.9.l")[1:] if k == "SPICE_LIB" else (
                    "tt" if k == "CORNER" else "m2" if k == "SPICE_MODEL_PG2" else 1.5)
        js["doe"].update(n_cond=30, quadrant_weights={"read": {"-,+": 1.0}, "write": {"+,-": 1.0}})
        js["simulate"] = {"queue": "q1"}
        for m_, f in (("read", "snmr"), ("write", "bwrm")):
            js["modes"][m_].update(template=str(shared / f"tpl/{f}.tpl"), deck_out_dir=str(tmp / f"j_{m_}"))
        js["corners"]["template"] = str(shared / "tpl/vtsat.tpl")
        jp = tmp / "old.json"
        jp.write_text(json.dumps(js), encoding="utf-8")
        left = answer("1", str(jp), "14nm", "HD", "LPE", "v1", "1", "1")
        c3 = start.convert_json(None)
        assert c3 == "14nm/HD/LPE_v1" and not left()
        # 변환하면 이미 만든 덱 폴더를 그대로 이어서 쓴다. 덱 내용을 비교하려고 여기서는 그 줄을 빼고 새 폴더에 만든다
        pp = me / "nodes/14nm/pdk/LPE_v1.ini"
        tx = pp.read_text(encoding="utf-8")
        assert f"SNMR_DIR = {tmp}/j_read" in tx
        pp.write_text("\n".join(x for x in tx.splitlines() if "_DIR = " not in x), encoding="utf-8")
        new, oldc = load_config(c3), load_config(jp)
        assert new["doe"] == oldc["doe"], (new["doe"], oldc["doe"])
        assert new["simulate"]["queue"] == "q1" and new["corners"]["vdd"] == 0.75
        gen = importlib.import_module("00_gen_decks")
        cor = importlib.import_module("00c_corners")
        for conf in (c3, str(jp)):
            gen.main(["--config", conf, "--limit", "4"])
        for m_ in ("read", "write"):
            xs = sorted((tmp / f"j_{m_}").glob("*.in"))
            assert len(xs) == 20
            for x in xs:
                y = Path(new["modes"][m_]["deck_out_dir"]) / x.name
                assert y.read_text() == x.read_text(), x.name
        js["corners"]["deck_out_dir"] = str(tmp / "j_vt")
        jp.write_text(json.dumps(js), encoding="utf-8")
        for conf in (c3, str(jp)):
            cor.main(["gen", "--config", conf])
        for x in (tmp / "j_vt").glob("*.in"):
            assert (Path(new["corners"]["deck_out_dir"]) / x.name).read_text() == x.read_text()
        os.chdir(old_cwd)
    print("OK test_nodeconf")


if __name__ == "__main__":
    main()
