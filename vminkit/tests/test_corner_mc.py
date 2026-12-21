"""00d_corner_mc 시험: corner MC 덱 생성 → 가짜 결과 → 잔차 보정 → 적용.

    python vminkit/tests/test_corner_mc.py
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

spec = importlib.util.spec_from_file_location("corner_mc", ROOT / "00d_corner_mc.py")
cmc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cmc)  # type: ignore[union-attr]

from core.axes import MODEL_AXES  # noqa: E402
from core.corner_correction import find_correction, load_correction  # noqa: E402
from core.gp import Surrogate  # noqa: E402
from test_gen_decks import INCLUDE, SNMR  # noqa: E402

VOPS = [0.4, 0.5, 0.6, 0.7, 0.8]
OFF = {"FSG": {"cn": -29.0, "sk": 2.0, "pu": 38.0}, "SFG": {"cn": 32.0, "sk": -1.0, "pu": -37.0}}


def truth(c, vop):
    mu = 0.25 * vop - 0.0006 * c["cn"] + 0.0004 * c["pu"] - 0.08 * (1 - c["wl_ratio"]) - 0.02
    sg = 0.012 * (0.7 + 0.5 * c["l_com"]) * (1.1 - 0.2 * vop)
    return mu, sg


def corner_bias(corner, c, vop):
    """실제 corner 모델이 VTMSKEW 흉내와 다른 만큼 (mu V, sigma 배율)."""
    if corner == "FSG":        # local 과 무관, Vop 가 클수록 커짐 (논문에서 본 모양)
        return -0.006 - 0.03 * (vop - 0.4), 1.06
    return 0.004 + 0.03 * (c["l_com"] - 1.0), 1.0 + 0.2 * (c["lpu"] - 1.0)   # local 에 따라 다름


def make_model(path: Path, rng) -> None:
    X, Y = [], []
    for i in range(90):
        c = dict(cn=rng.uniform(-60, 60), sk=rng.uniform(-20, 20), pu=rng.uniform(-60, 60),
                 lpu=rng.uniform(0.7, 1.3), l_com=rng.uniform(0.7, 1.3), l_sk=rng.uniform(-0.075, 0.075),
                 mpu=rng.uniform(0.7, 1.3), m_com=rng.uniform(0.7, 1.3), m_sk=rng.uniform(-0.075, 0.075),
                 wl_ratio=1.0 if i % 5 == 0 else rng.uniform(0.8, 1.0), cpl=0.0)
        for v in VOPS:
            X.append([c[a] for a in MODEL_AXES] + [v])
            Y.append(truth(c, v))
    X, Y = np.array(X), np.array(Y)
    s = Surrogate()
    s.fit(X, Y, np.column_stack([Y[:, 1] / np.sqrt(5000), Y[:, 1] / np.sqrt(10000)]), fit_rows=500,
          log=lambda m: None)
    cols = MODEL_AXES + ["vop"]
    path.parent.mkdir(parents=True)
    s.save(path, {"node": "fake", "mode": "read", "metric": "SNMR", "temperature_C": 125, "axes": cols,
                  "vop_col": len(cols) - 1, "vops": VOPS, "z_target": 6.0, "sigma_col": "sigma_mV",
                  "ranges": {c: [float(X[:, j].min()), float(X[:, j].max())] for j, c in enumerate(cols)}})


def main():
    rng = np.random.default_rng(1)
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        (tmp / "inc.tpl").write_text(INCLUDE)
        (tmp / "snmr.tpl").write_text(SNMR)
        cfg = json.load(open(ROOT / "configs" / "example_node.json", encoding="utf-8"))
        work = tmp / "work"
        cfg["work_dir"] = str(work)
        cfg["corner_mc"] = {"n_points": 20}     # 기본은 10. 축 의존 판정을 보려고 20
        cfg["deck_template"]["include"] = str(tmp / "inc.tpl")
        vals = cfg["deck_template"]["values"]
        for k, v in list(vals.items()):
            if v == "TODO":
                vals[k] = "lib.l" if k == "SPICE_LIB" else ("tt" if k == "CORNER" else 1)
        cfg["modes"] = {"read": cfg["modes"]["read"]}
        cfg["modes"]["read"].update(template=str(tmp / "snmr.tpl"), deck_out_dir=str(tmp / "sim"),
                                    sim_dirs=[str(tmp / "sim")])
        cfg["modes"]["read"]["result"].update(pattern="{stem}.mt0")
        cp = tmp / "node.json"
        cp.write_text(json.dumps(cfg))

        # 1) 덱
        cmc.main(["gen", "--config", str(cp), "--preview"])
        cmc.main(["gen", "--config", str(cp)])
        ddir = work / "00d_corner_mc" / "read" / "decks"
        decks = sorted(ddir.glob("*.in"))
        assert len(decks) == 2 * 5 * 20, len(decks)
        txt = (ddir / "SNMR_FSG-1_0.6V.in").read_text()
        assert '"/lib.l" fsg' in txt and ".param VTMSKEW_PU1='(0.000000) + (0)'" in txt, txt[:900]
        assert ".param VTSLSKEW_PG1='(1.000000) + (0)'" in txt and ".param VWL='(0.6) + (0)'" in txt
        assert '"/lib.l" sfg' in (ddir / "SNMR_SFG-3_0.4V.in").read_text()
        cond = pd.read_csv(ddir / "corner_conditions_read.csv")
        assert cond.groupby("deck_no")[["lpu", "l_com", "wl_ratio"]].nunique().max().max() == 1  # 같은 local 조건
        assert cond["l_com"].min() >= 0.7 and cond["l_com"].max() <= 1.3 and cond["l_com"].nunique() > 10
        try:   # 학습 폴더와 같으면 멈춰야 함
            c2 = json.loads(cp.read_text())
            c2["corner_mc"] = {"deck_out_dir": str(tmp / "sim")}
            (tmp / "bad.json").write_text(json.dumps(c2))
            cmc.main(["gen", "--config", str(tmp / "bad.json")])
            raise AssertionError("학습 sim_dirs 와 같은 폴더를 막지 않음")
        except SystemExit as e:
            assert "sim_dirs" in str(e)

        # 2) 가짜 시뮬레이션 (실제 corner = TT 모델의 corner 위치 + bias)
        for _, r in cond.iterrows():
            corner = r["corner"]
            c = dict(OFF[corner], **{a: r[a] for a in cmc.LOCAL_AXES})
            mu, sg = truth(c, r["vop"])
            bm, bs = corner_bias(corner, c, r["vop"])
            x = rng.normal(mu + bm, sg * bs, 3000)
            body = "\n".join(f"{i + 1} {v:.6e} 125 1" for i, v in enumerate(x))
            (ddir / r["deck_file"]).with_suffix(".mt0").write_text(
                "$DATA1\n.TITLE 'x'\nindex snmr_diagonal temper alter#\n" + body + "\n")
        cmc.main(["extract", "--config", str(cp), "--workers", "1"])
        ds = pd.read_csv(work / "00d_corner_mc" / "read" / "dataset_read.csv")
        assert len(ds) == 200 and ds["n_mc"].min() == 3000

        # 3) 보정
        make_model(work / "02_train" / "read" / "model.pkl", rng)
        (work / "00c_corners").mkdir(parents=True)
        (work / "00c_corners" / "corners.json").write_text(json.dumps(
            {"temperature_C": 25, "reference": "TT", "corners": OFF}))
        cmc.main(["fit", "--config", str(cp)])
        md = (work / "00d_corner_mc" / "read" / "fit_read.md").read_text(encoding="utf-8")
        assert "local 조건 수를 줄인다면" in md and "| SFG | 10 | 50 |" in md
        lp = cmc.local_points(cmc.load_config(str(cp)), 20, 2031)
        assert cmc.local_points(cmc.load_config(str(cp)), 10, 2031) == lp[:10]   # n_points 를 줄여도 앞 조건 그대로
        print(md)
        p = find_correction(work / "02_train" / "read" / "model.pkl", "read")
        assert p is not None
        corr = load_correction(p)
        meth = {c.name: c.method for c in corr.corners}
        assert meth == {"FSG": "vop", "SFG": "gp"}, meth

        surr, meta = Surrogate.load(work / "02_train" / "read" / "model.pkl")

        def at(cn, sk, pu, loc, vop):
            c = dict(cn=cn, sk=sk, pu=pu, lpu=loc["lpu"], l_com=loc["l_com"], l_sk=0.0, mpu=1.0, m_com=1.0,
                     m_sk=0.0, wl_ratio=1.0, cpl=0.0)
            return np.array([[c[a] for a in MODEL_AXES] + [vop]]), c

        # 실측 조건이 아닌 local 조건에서도 corner 에서 실제 값에 가까워야 한다
        for corner in ("FSG", "SFG"):
            o = OFF[corner]
            for loc in ({"lpu": 1.2, "l_com": 0.8}, {"lpu": 0.85, "l_com": 1.15}):
                for vop in (0.45, 0.75):
                    X, c = at(o["cn"], o["sk"], o["pu"], loc, vop)
                    mu0, _, sg0, _ = surr.predict(X, with_std=False)
                    mu1, sg1 = corr.apply(X, mu0, sg0)
                    tm, ts = truth(c, vop)
                    bm, bs = corner_bias(corner, c, vop)
                    e0, e1 = abs(mu0[0] - (tm + bm)), abs(mu1[0] - (tm + bm))
                    s0, s1 = abs(np.log(sg0[0] / (ts * bs))), abs(np.log(sg1[0] / (ts * bs)))
                    assert e1 < 1.5e-3 and e1 < e0, (corner, loc, vop, e0, e1)
                    assert s1 < 0.03 and s1 < s0 + 1e-3, (corner, loc, vop, s0, s1)
        # TT 에서는 그대로, corner 의 반에서는 보정도 ramp(0.5) 만큼 (매끈한 가중치), 옆(FFG 쪽)으로 멀면 거의 0
        X, _ = at(0, 0, 0, {"lpu": 1, "l_com": 1}, 0.6)
        mu0, _, sg0, _ = surr.predict(X, with_std=False)
        mu1, sg1 = corr.apply(X, mu0, sg0)
        assert mu1[0] == mu0[0] and sg1[0] == sg0[0]
        o = OFF["FSG"]
        Xc, _ = at(o["cn"], o["sk"], o["pu"], {"lpu": 1, "l_com": 1}, 0.6)
        Xh, _ = at(0.5 * o["cn"], 0.5 * o["sk"], 0.5 * o["pu"], {"lpu": 1, "l_com": 1}, 0.6)
        mc_, _ = corr.apply(Xc, np.zeros(1), np.ones(1))
        mh_, _ = corr.apply(Xh, np.zeros(1), np.ones(1))
        from core.corner_correction import _ramp
        assert abs(mh_[0] - float(_ramp(np.array([0.5]))[0]) * mc_[0]) < 2e-4, (mh_, mc_)
        # 가중치는 평면에서 매끈 (TT 를 지나는 선, corner 를 지나는 선에서 꺾이지 않음): 2차 차분이 작다
        tt = np.linspace(-1.5, 2.5, 401)
        Xl = np.vstack([at(t * o["cn"], 0, t * o["pu"], {"lpu": 1, "l_com": 1}, 0.6)[0] for t in tt])
        wl = corr.weights(Xl)[:, 0]
        d2 = np.abs(np.diff(wl, 2)) / (tt[1] - tt[0]) ** 2
        assert d2.max() < 12.0, d2.max()
        w = corr.weights(at(-36, 0, -44, {"lpu": 1, "l_com": 1}, 0.6)[0])
        assert w.max() < 0.2, w
    print("OK test_corner_mc")


if __name__ == "__main__":
    main()
