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
.dc vg 0 VOP 0.001
.measure dc vtsat_n find v(g) when i(mn)=1u
.measure dc vtsat_p find v(g) when i(mp)=-1u
.end
"""
# corner 별 (NFET, PFET) Vtsat (V). TT 0.30 / -0.32
VT = {"tt": (0.300, -0.320), "ffg": (0.264, -0.276), "ssg": (0.336, -0.365),
      "fsg": (0.271, -0.358), "sfg": (0.332, -0.283)}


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
        cfg["corners"] = {"template": str(tmp / "vtsat.tpl"), "values": {"ARE_YOU_MONTE": 0},
                          "deck_out_dir": str(tmp / "vt")}
        cp = tmp / "node.json"
        cp.write_text(json.dumps(cfg))

        corners.main(["gen", "--config", str(cp)])
        decks = sorted((tmp / "vt").glob("*.in"))
        assert len(decks) == 10, [d.name for d in decks]     # read/write x 5 corner
        txt = (tmp / "vt" / "VTSAT_write_FSG.in").read_text()
        assert '"/lib.l" fsg' in txt and ".temp '(-40) + (0)'" in txt, txt[:600]
        assert ".param VTMSKEW_PU1='(0) + (0)'" in txt and ".param VTSLSKEW_PG1='(1) + (0)'" in txt
        assert "are_you_monte=0" in txt
        for d in decks:
            n, p = VT[d.stem.split("_")[-1].lower()]
            d.with_suffix(".md0").write_text(f"$DATA1\n.TITLE 'x'\nindex vtsat_n vtsat_p temper alter#\n"
                                             f"1 {n} {p} 25 1\n")
        corners.main(["extract", "--config", str(cp)])
        res = json.loads((tmp / "work" / "00c_corners" / "read" / "corners.json").read_text(encoding="utf-8"))
        c = res["corners"]
        assert set(c) == {"FFG", "SSG", "FSG", "SFG"}
        assert abs(c["FSG"]["cn"] - (-29.0)) < 1e-6 and abs(c["FSG"]["pu"] - 38.0) < 1e-6, c["FSG"]
        assert abs(c["SFG"]["cn"] - 32.0) < 1e-6 and abs(c["SFG"]["pu"] - (-37.0)) < 1e-6, c["SFG"]
        assert res["reference"] == "TT" and res["temperature_C"] == 125 and not res["warnings"]
        assert res["vtsat_mV"]["TT"] == {"nfet": 300.0, "pfet": -320.0}
        print((tmp / "work" / "00c_corners" / "read" / "corners.md").read_text(encoding="utf-8"))

        # nfet / pfet 측정 이름이 바뀌면 부호 경고
        cfg["corners"]["result"] = {"nfet": "vtsat_p", "pfet": "vtsat_n"}
        cp.write_text(json.dumps(cfg))
        corners.main(["extract", "--config", str(cp), "--mode", "read"])
        res = json.loads((tmp / "work" / "00c_corners" / "read" / "corners.json").read_text(encoding="utf-8"))
        assert res["warnings"], res
    print("OK test_corners")


if __name__ == "__main__":
    main()
