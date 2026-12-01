"""00c_corners 시험: include + Vtsat 템플릿 → corner 덱 → 가짜 결과 → corners.json.

    python vminkit/tests/test_corners.py
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

spec = importlib.util.spec_from_file_location("corners", ROOT / "00c_corners.py")
corners = importlib.util.module_from_spec(spec)
spec.loader.exec_module(corners)  # type: ignore[union-attr]

from test_gen_decks import INCLUDE  # noqa: E402

VTSAT = """.param are_you_monte=#ARE_YOU_MONTE#
.lib "/#SPICE_LIB#" #CORNER#
.param PU_deltal='#TR_DELTAL_PU_NM#*1n'
.param PG_deltal='#TR_DELTAL_PG_NM#*1n'
.param PD_deltal='#TR_DELTAL_PD_NM#*1n'
.dc vg 0 VOP 0.001
.measure dc vtsat1_pu find v(g) when i(mp)=-1u
.measure dc vtsat1_pg find v(g) when i(mg)=1u
.measure dc vtsat1_pd find v(g) when i(md)=1u
.end
"""
# corner 별 (PG, PD, PU) Vtsat (V). TT 0.30 / 0.29 / -0.32
VT = {"tt": (0.300, 0.290, -0.320), "ffg": (0.266, 0.252, -0.276), "ssg": (0.336, 0.326, -0.365),
      "fsg": (0.273, 0.259, -0.358), "sfg": (0.334, 0.320, -0.283)}


def main():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        (tmp / "inc.tpl").write_text(INCLUDE)
        (tmp / "vtsat.tpl").write_text(VTSAT)
        cfg = json.load(open(ROOT / "configs" / "example_node.json", encoding="utf-8"))
        cfg["work_dir"] = str(tmp / "work")
        cfg["deck_template"]["include"] = str(tmp / "inc.tpl")
        vals = cfg["deck_template"]["values"]
        for k, v in list(vals.items()):
            if v == "TODO":
                vals[k] = "lib.l" if k == "SPICE_LIB" else 1
        vals.pop("CORNER", None)
        cfg["corners"] = {"template": str(tmp / "vtsat.tpl"),
                          "values": {"ARE_YOU_MONTE": 0, "TR_DELTAL_PU_NM": 0, "TR_DELTAL_PG_NM": 0,
                                     "TR_DELTAL_PD_NM": 0},
                          "deck_out_dir": str(tmp / "vt")}
        cp = tmp / "node.json"
        cp.write_text(json.dumps(cfg))

        corners.main(["gen", "--config", str(cp)])
        decks = sorted((tmp / "vt").glob("*.in"))
        assert len(decks) == 5, [d.name for d in decks]      # 25 °C corner 5개, read·write 공통
        txt = (tmp / "vt" / "VTSAT_FSG.in").read_text()
        assert '"/lib.l" fsg' in txt and ".temp '(25) + (0)'" in txt, txt[:600]
        assert ".param VTMSKEW_PU1='(0) + (0)'" in txt and ".param VTSLSKEW_PG1='(1) + (0)'" in txt
        assert "are_you_monte=0" in txt
        for d in decks:
            g, dd, p = VT[d.stem.split("_")[-1].lower()]
            d.with_suffix(".md0").write_text(f"$DATA1\n.TITLE 'x'\nindex vtsat1_pu vtsat1_pg vtsat1_pd temper alter#\n"
                                             f"1 {p} {g} {dd} 25 1\n")
        corners.main(["extract", "--config", str(cp)])
        res = json.loads((tmp / "work" / "00c_corners" / "corners.json").read_text(encoding="utf-8"))
        c = res["corners"]
        assert set(c) == {"FFG", "SSG", "FSG", "SFG"}
        # FSG: dPG -27, dPD -31 → cn -29, sk +2 ; dPU +38
        assert abs(c["FSG"]["cn"] - (-29.0)) < 1e-6 and abs(c["FSG"]["sk"] - 2.0) < 1e-6, c["FSG"]
        assert abs(c["FSG"]["pu"] - 38.0) < 1e-6, c["FSG"]
        assert abs(c["SFG"]["cn"] - 32.0) < 1e-6 and abs(c["SFG"]["pu"] - (-37.0)) < 1e-6, c["SFG"]
        assert res["reference"] == "TT" and res["temperature_C"] == 25 and not res["warnings"]
        assert res["vtsat_mV"]["TT"] == {"pg": 300.0, "pd": 290.0, "pu": -320.0}, res["vtsat_mV"]["TT"]
        print((tmp / "work" / "00c_corners" / "corners.md").read_text(encoding="utf-8"))

        # PU 와 PG 측정 이름이 바뀌면 부호 경고
        cfg["corners"]["result"] = {"pu": "vtsat1_pg", "pg": "vtsat1_pu", "pd": "vtsat1_pd"}
        cp.write_text(json.dumps(cfg))
        corners.main(["extract", "--config", str(cp)])
        res = json.loads((tmp / "work" / "00c_corners" / "corners.json").read_text(encoding="utf-8"))
        assert res["warnings"], res

        # 온도별: --temp 125 / -40 → VTSAT_T125_*, 00c_corners/T125/corners.json
        cfg["corners"].pop("result")
        cp.write_text(json.dumps(cfg))
        for t, tag in ((125, "T125"), (-40, "Tm40")):
            corners.main(["gen", "--config", str(cp), "--temp", str(t)])
            txt = (tmp / "vt" / f"VTSAT_{tag}_FSG.in").read_text()
            assert f".temp '({t}) + (0)'" in txt, txt[:300]
            for d in sorted((tmp / "vt").glob(f"VTSAT_{tag}_*.in")):
                g, dd, p = VT[d.stem.split("_")[-1].lower()]
                d.with_suffix(".md0").write_text(f"$DATA1\n.TITLE 'x'\nindex vtsat1_pu vtsat1_pg vtsat1_pd "
                                                 f"temper alter#\n1 {p} {g} {dd} {t} 1\n")
            corners.main(["extract", "--config", str(cp), "--temp", str(t)])
            r2 = json.loads((tmp / "work" / "00c_corners" / tag / "corners.json").read_text(encoding="utf-8"))
            assert r2["temperature_C"] == t and abs(r2["corners"]["FSG"]["cn"] + 29.0) < 1e-6, r2
        # 25 °C 공통 파일은 그대로
        assert json.loads((tmp / "work" / "00c_corners" / "corners.json").read_text(encoding="utf-8"))[
            "temperature_C"] == 25
    print("OK test_corners")


if __name__ == "__main__":
    main()
