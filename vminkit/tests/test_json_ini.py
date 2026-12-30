"""JSON → INI 변환 전수 대조: 여러 모양의 JSON 을 바꿔서, 코드가 쓰는 모든 키의 최종값이 같은지 본다.
키 하나씩 기본값과 다르게 바꿔서도 확인하므로, INI 가 조용히 버리는 항목이 있으면 실패한다.

    python vminkit/tests/test_json_ini.py
"""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import nodeconf as nc  # noqa: E402

EXAMPLE = json.load(open(ROOT / "configs" / "example_node.json", encoding="utf-8"))


def convert(js, tmp: Path):
    """→ (비교한 개수, 다른 것들, common, cell, pdk)."""
    p = tmp / "node.json"
    p.write_text(json.dumps(js), encoding="utf-8")
    com, ce, pd, _ = nc.from_json(p, "HD", "LPP", "v1")
    n = tmp / "nodes"
    for f, tx in (("common.ini", com), ("8nm/cells/HD.ini", ce), ("8nm/pdk/LPP_v1.ini", pd)):
        (n / f).parent.mkdir(parents=True, exist_ok=True)
        (n / f).write_text(tx, encoding="utf-8")
    k, bad = nc.compare_json(p, nc.Target("8nm", "HD", "LPP_v1"), tmp)
    return k, bad, com, ce, pd


def leaves(o, pre=()):
    for k, v in o.items():
        if str(k).startswith("_"):
            continue
        if isinstance(v, dict) and v:
            yield from leaves(v, pre + (k,))
        else:
            yield pre + (k,), v


def other(path, v):
    """그 키에 넣을, 원래와 다른 정상 값."""
    k = path[-1]
    if isinstance(v, bool):
        return not v
    if k == "names":
        return ["TT", "FSG", "SFG"]
    if k == "corners":
        return ["FFG", "SSG"]
    if k == "modes":
        return ["read", "write"]
    if k in ("vth_unit", "value_unit", "unit"):
        return "mV"
    if k == "type":
        return None
    if isinstance(v, (int, float)):
        return round(v * 0.5, 6) if 0 < v < 1 else v + 1
    if isinstance(v, list):
        if all(isinstance(x, (int, float)) for x in v):
            return [round(x + 0.01, 6) for x in v]
        return [str(x) + "_x" for x in v]
    if v is None:
        return -5
    return str(v) + "_x"


def many_cells(tmp: Path) -> None:
    """같은 node / PDK 에 cell 을 여러 개 변환해도 모두 남고, 서로의 값을 바꾸지 않는다."""
    import start
    sh, me = tmp / "shared", tmp / "me"
    me.mkdir()
    os.environ["VMINKIT_SHARED"] = str(sh)
    os.chdir(me)
    start._remember = lambda c: c

    def run(cell, js, *ans, name=None):
        p = me / f"{name or cell}.json"
        p.write_text(json.dumps(js), encoding="utf-8")
        it = iter(ans)
        start._input = lambda q="": next(it)
        got = start.convert_json(None, str(p))
        assert not list(it), "남은 답"
        return got

    def same(cell, name=None):
        n, bad = nc.compare_json(me / f"{name or cell}.json", nc.Target("8nm", cell, "LPP_v1"))
        assert n > 200 and not bad, (cell, bad)

    def cell_js(i):
        js = copy.deepcopy(EXAMPLE)
        js["deck_template"]["values"]["SPICE_MODEL_PU1"] = js["deck_template"]["values"]["SPICE_MODEL_PU2"] = f"pch_{i}"
        js["modes"]["read"]["deck_out_dir"] = f"/data/{i}/read"
        return js
    EXAMPLE["deck_template"]["values"]["SPICE_LIB"] = "/pdk/hd.lib"
    hc, hd, ull = cell_js("hc"), cell_js("hd"), cell_js("ull")
    ull["deck_template"]["values"]["SPICE_LIB"] = "/pdk/ull.lib"          # cell 마다 다른 PDK 값, template, corner section
    ull["corners"]["template"] = "/tpl/ull_tr.tpl"
    ull["corners"]["corner_values"] = {"FSG": "fsg_ull"}
    hd["yield_target"]["array_mb"] = 64
    assert run("HC", hc, "8nm", "HC", "LPP", "v1", "2", "1") == "8nm/HC/LPP_v1"
    run("HD", hd, "", "HD", "", "", "2", "2")                               # node / PDK 는 방금 것이 기본값
    run("ULL", ull, "", "ULL", "", "", "2", "a")
    assert list(nc.list_files("8nm", "cells")) == ["HC", "HD", "ULL"] and list(nc.list_files("8nm", "pdk")) == ["LPP_v1"]
    for c in ("HC", "HD", "ULL"):
        same(c)
    pdk = sh / "nodes/8nm/pdk/LPP_v1.ini"
    tx = pdk.read_text(encoding="utf-8")
    assert "[ULL]\nSPICE_LIB = /pdk/ull.lib" in tx and "[HD]\n" not in tx, tx

    # 이미 있는 cell: 거절하면 그대로, 바꾸면 이전 파일을 남긴다
    keep = (sh / "nodes/8nm/cells/HC.ini").read_bytes()
    hc["modes"]["read"].update(temperature_C=77, deck_out_dir="/data/hc2/read")
    run("HC", hc, "", "HC", "", "", "2", "n", name="HC2")
    assert (sh / "nodes/8nm/cells/HC.ini").read_bytes() == keep
    run("HC", hc, "", "HC", "", "", "2", "y", "1", name="HC2")
    assert [b.read_bytes() for b in (sh / "nodes/8nm/cells").glob("HC.ini.bak_*")] == [keep]
    same("HC", "HC2")
    same("HD")
    same("ULL")

    # 내 폴더에 저장: 공용 PDK 내용을 이어받아 다른 cell 이 그대로 돌아간다
    run("SP", cell_js("sp"), "", "SP", "", "", "1", "1")
    assert not (sh / "nodes/8nm/cells/SP.ini").exists() and pdk.read_text(encoding="utf-8").count("[SP") == 0
    for c, n in (("SP", None), ("HC", "HC2"), ("HD", None), ("ULL", None)):
        same(c, n)
    del os.environ["VMINKIT_SHARED"]
    print("  같은 PDK 에 cell 4개 변환: 모두 남고 값도 JSON 과 같음")


def main() -> None:
    old = os.getcwd()
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t).resolve()
        os.environ["VMINKIT_SHARED"] = str(tmp / "none")
        os.chdir(tmp)

        n, bad, com, ce, pd = convert(EXAMPLE, tmp)
        assert not bad and n > 150, (n, bad)
        f = nc.parse_text(com, "c")
        for k, v in (("INCLUDE", "/path/to/include.param.tpl"), ("SNMR", "/path/to/snmr.tpl"),
                     ("BWRM", "/path/to/bwrm.tpl"), ("TR", "/path/to/tr.in.tpl")):
            assert f[("TEMPLATE", k)] == v
        assert nc.parse_text(pd, "p")[("HD.DECK", "TR_RESULT_DIR")] == "/path/to/vtsat_decks"
        assert "ADVANCED" not in com and f[("CORNER", "VTSAT_VDD")] == "0.75"
        print(f"  예시 JSON: {n}개 값 모두 같음")

        # 예시에 없는 선택 항목까지 다 적은 JSON
        full = copy.deepcopy(EXAMPLE)
        full["yield_target"]["bits_per_mb"] = 1048576
        full["doe"].update(method="sobol", deck_prefix="AA", start=3, n_design=1500, seeds={"read": 1, "write": 2},
                           quadrant_weights={"read": {"+,+": 0.5, "-,-": 0.5}, "write": {"-,+": 1.0}})
        full["corners"].update(corner_values={"TT": "tt_mc", "FSG": "fs"}, per_temperature=True)
        full["corner_mc"].update(corners={"read": ["FSG"], "write": ["SFG"]}, width=0.7)
        full["simulate"] = {"version": "V1", "command": "sub -v {version} -i {deck}", "queue": "q", "user": "u", "jobs": 3,
                            "status_command": "bjobs -a -q {queue}", "jobid_regex": "Job <(\\d+)>", "poll_sec": 30,
                            "cleanup": {"enabled": False, "keep": ["*.lis", "*.log"]}}
        n, bad, com, *_ = convert(full, tmp)
        assert not bad and "[ADVANCED]" not in com, bad
        print(f"  선택 항목까지 적은 JSON: {n}개 값 모두 같음")

        # 키 하나씩 바꾸기 / 빼기
        n_ch = 0
        for path, v in list(leaves(full)):
            w = other(path, v)
            if path in (("node",), ("work_dir",)) or w is None:
                continue
            js = copy.deepcopy(full)
            d = js
            for k in path[:-1]:
                d = d[k]
            d[path[-1]] = w
            _, bad, *_ = convert(js, tmp)
            assert not bad, (path, w, bad)
            # 빼면 JSON 자체가 돌지 않는 것(TEMP, sim_dirs 등)은 INI 가 채워 주므로 비교하지 않는다
            if path[0] != "yield_target" and "quadrant_weights" not in path and \
                    path[-1] not in ("metric", "pattern", "TEMP", "sim_dirs"):
                del d[path[-1]]
                _, bad, *_ = convert(js, tmp)
                assert not bad, ("삭제", path, bad)
            n_ch += 1
        print(f"  키 {n_ch}개를 하나씩 바꾸거나 빼도 모두 같음")

        # 특별한 모양: 두 파일 결과, mode 하나, 폴더 하나로 공용, z 직접, cleanup false, 모르는 키, 예전 template_dir, 빈 글자
        js = copy.deepcopy(EXAMPLE)
        js["modes"]["write"]["result"] = {"type": "min_left_right", "left_pattern": "{stem}*a0*.mt0",
                                          "right_pattern": "{stem}*a1*.mt0", "left_measure": "b1", "right_measure": "b2"}
        js["yield_target"] = {"z": 6.1}
        js["simulate"] = {"cleanup": False}
        js["modes"]["read"].update(sim_dirs=["/a/1", "/a/2"])
        js["my_extra"] = {"a.b": 1, "c": [1, 2]}
        js["corner_mc"]["corner_values"] = {"FSG": "fsg_mc"}
        js["deck_template"]["values"]["SOME_VAR"] = ""
        js["deck_template"]["values"]["SPICE_MODEL_PU2"] = "other"
        del js["corners"]["values"]["ARE_YOU_MONTE"]
        _, bad, com, *_ = convert(js, tmp)
        assert not bad, bad
        assert '[ADVANCED]' in com and "my_extra" in com
        js = copy.deepcopy(EXAMPLE)
        js["modes"].pop("write")
        js.pop("corners")
        js.pop("corner_mc")
        js["modes"]["read"].pop("template")
        js["modes"]["read"]["template_dir"] = "/old/tpl"
        js["modes"]["read"].pop("deck_out_dir")
        (tmp / "jw/00_gen_decks/read").mkdir(parents=True)
        (tmp / "jw/00_gen_decks/read/x.in").write_text("")
        js["work_dir"] = "jw"
        _, bad, com, ce, pd = convert(js, tmp)
        bad = [b for b in bad if "deck_out_dir" not in b]
        assert not bad, bad
        assert "SNMR_DIR = jw/00_gen_decks/read" in pd      # 이미 만든 덱을 계속 쓴다
        assert "template_dir" in com and "MODES = read" in ce

        # 덱·결과 폴더는 실행 폴더 기준 상대경로로 적는다. 밖에 있는 절대경로와 template 은 그대로
        js = copy.deepcopy(EXAMPLE)
        js["modes"]["read"].update(deck_out_dir=f"{tmp}/runs/read", sim_dirs=[f"{tmp}/runs/read", "runs/b", "/data/c"])
        js["modes"]["write"]["deck_out_dir"] = "../w"
        (tmp / "link").symlink_to(tmp, target_is_directory=True)
        js["corners"]["deck_out_dir"] = f"{tmp}/link/runs/tr"
        _, bad, com, _, pd = convert(js, tmp)
        for x in ("SNMR_DIR = runs/read", "SNMR_RESULT_DIR = runs/read, runs/b, /data/c", "BWRM_DIR = ../w"):
            assert f"\n{x}\n" in pd, (x, pd)
        assert "SNMR = /path/to/" in com and not [b for b in bad if "corners.deck" not in b], bad

        # 예전에 절대경로로 만든 INI 를 상대경로로 고쳐도 '설정이 바뀜' 으로 멈추지 않는다
        f = nc.has_outputs, nc.validate
        nc.has_outputs, nc.validate = (lambda *a: True), (lambda *a: None)
        t = nc.Target("8nm", "HD", "LPP_v1")
        pf = tmp / "nodes/8nm/pdk/LPP_v1.ini"
        rel = pf.read_text(encoding="utf-8")
        pf.write_text(rel.replace("= runs/read", f"= {tmp}/runs/read"), encoding="utf-8")
        nc.prepare(t, tmp)
        pf.write_text(rel, encoding="utf-8")
        nc.prepare(t, tmp)
        pf.write_text(rel.replace("= runs/read", "= runs/other"), encoding="utf-8")
        try:
            nc.prepare(t, tmp)
            raise AssertionError("다른 폴더인데 안 멈춤")
        except nc.Changed:
            pass
        nc.has_outputs, nc.validate = f

        # 대조 도구가 정말 차이를 잡는지
        p = tmp / "nodes/common.ini"
        convert(EXAMPLE, tmp)
        p.write_text(p.read_text(encoding="utf-8").replace("TR = /path/to/tr.in.tpl", "TR = /path/to/zz.tpl"), encoding="utf-8")
        _, bad = nc.compare_json(tmp / "node.json", nc.Target("8nm", "HD", "LPP_v1"), tmp)
        assert len(bad) == 1 and "corners.template" in bad[0], bad

        # 처음 버전의 이름(READ / WRITE / VTSAT)으로 적은 INI 도 읽는다
        lay = nc._check_layer(nc.parse_text("[TEMPLATE]\nREAD=/a\nVTSAT=/b\n[MEASURE]\nWRITE_FILE=x\n[VALUES.VTSAT]\nK=1\n", "f"), "f", [])
        assert lay == {("TEMPLATE", "SNMR"): "/a", ("TEMPLATE", "TR"): "/b", ("MEASURE", "BWRM_FILE"): "x", ("VALUES.TR", "K"): "1"}
        (tmp / "many").mkdir()
        many_cells(tmp / "many")
        os.chdir(old)
    print("OK test_json_ini")


if __name__ == "__main__":
    main()
