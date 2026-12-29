"""04_studio 시험: 해석식 가짜 read / write 모델 → 모델 찾기, Vmin, sweep, 2D map, 민감도, 일괄 예측.
화면(DISPLAY)이 있으면 창을 띄워 탭을 한 번씩 그려 보고 닫는다.

    python vminkit/tests/test_studio.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

from core.axes import MODEL_AXES  # noqa: E402
from core.config import z_target  # noqa: E402
from core.gp import Surrogate  # noqa: E402
from core.studio_engine import (Engine, chip_vmin, crossings, discover_models,  # noqa: E402
                                age_condition, age_conditions, effective_vmin, load_model, z_from_yield)

spec = importlib.util.spec_from_file_location("studio", ROOT / "04_studio.py")
studio = importlib.util.module_from_spec(spec)
spec.loader.exec_module(studio)  # type: ignore[union-attr]

VOPS = [0.4, 0.5, 0.6, 0.7, 0.8]
Z = 6.0


def truth(mode, c, vop):
    """mu, sigma (V). read 는 cn 이 클수록, write 는 pu 가 클수록 나빠진다."""
    if mode == "read":
        mu = 0.25 * vop - 0.0006 * c["cn"] + 0.0004 * c["pu"] - 0.08 * (1 - c["wl_ratio"]) - 0.02
        sg = 0.012 * (0.7 + 0.5 * c["l_com"]) * (1.1 - 0.2 * vop)
    else:
        mu = 0.30 * vop + 0.0005 * c["cn"] - 0.0007 * c["pu"] - 0.04 + 0.0015 * c["cpl"]   # CPL 은 write 를 돕는다
        sg = 0.014 * (0.7 + 0.5 * c["lpu"]) * (1.15 - 0.25 * vop)
    return mu, sg


def make_model(mode, out_dir: Path, rng) -> None:
    X, Y = [], []
    for i in range(70):
        c = dict(cn=rng.uniform(-60, 60), sk=rng.uniform(-20, 20), pu=rng.uniform(-60, 60),
                 lpu=rng.uniform(0.7, 1.3), l_com=rng.uniform(0.7, 1.3), l_sk=rng.uniform(-0.075, 0.075),
                 mpu=rng.uniform(0.7, 1.3), m_com=rng.uniform(0.7, 1.3), m_sk=rng.uniform(-0.075, 0.075),
                 wl_ratio=1.0 if i % 5 == 0 else rng.uniform(0.8, 1.0),  # 00_gen_decks 처럼 일부는 1.0
                 cpl=0.0 if (mode == "read" or i % 5 == 1) else rng.uniform(0.0, 20.0))  # CPL 은 write 덱만
        for v in VOPS:
            X.append([c[a] for a in MODEL_AXES] + [v])
            Y.append(truth(mode, c, v))
    X, Y = np.array(X), np.array(Y)
    noise = np.column_stack([Y[:, 1] / np.sqrt(5000), Y[:, 1] / np.sqrt(10000)])
    s = Surrogate()
    s.fit(X, Y, noise, fit_rows=400, log=lambda m: None)
    cols = MODEL_AXES + ["vop"]
    meta = {"node": "fake", "mode": mode, "metric": "SNMR" if mode == "read" else "Vtrip",
            "temperature_C": 125 if mode == "read" else -40, "axes": cols, "vop_col": len(cols) - 1,
            "ranges": {c: [float(X[:, j].min()), float(X[:, j].max())] for j, c in enumerate(cols)},
            "vops": VOPS, "z_target": Z, "yield_target": {"z": Z}, "n_train": len(X)}
    out_dir.mkdir(parents=True)
    s.save(out_dir / "model.pkl", meta)


def main() -> None:
    rng = np.random.default_rng(1)
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        work = tmp / "work"
        for mode in ("read", "write"):
            make_model(mode, work / "02_train" / f"{mode}_all", rng)
        cfg = tmp / "node.json"
        cfg.write_text(json.dumps({"node": "fake", "work_dir": str(work)}))

        # 모델 찾기: 설정 json / work 폴더 / model.pkl 어느 것을 줘도
        found = discover_models(cfg)
        assert [p.parent.name for p in found] == ["read_all", "write_all"], found
        assert discover_models(work) == found
        assert discover_models(found[0]) == [found[0]]

        eng = Engine()
        for p in found:
            eng.add(load_model(p))
        # GP 행렬 캐시: 두 번째는 캐시에서 열고, 결과는 Surrogate.load 와 똑같아야 한다
        assert (found[0].parent / "studio_cache" / "key.json").exists()
        msgs = []
        again = load_model(found[0], log=msgs.append)
        assert all("캐시" in m for m in msgs) and len(msgs) == 2, msgs
        ref, _ = Surrogate.load(found[0])
        Xq = ref.x_train[:7] + 0.01
        for x, y in zip(again.surr.predict(Xq), ref.predict(Xq)):
            assert np.allclose(x, y, rtol=0, atol=1e-9)   # GPU(torch) Cholesky 는 반올림만 다름 (1e-6 mV)
        msgs = []
        load_model(found[0], cache=False, log=msgs.append)
        assert all("계산" in m for m in msgs), msgs
        assert eng.axes() == MODEL_AXES + ["nbl"]
        # CPL: read 모델은 학습값 0 하나뿐 → read 에는 영향 없음, write 만
        rs, ws_ = eng.slots["read_all"], eng.slots["write_all"]
        assert rs.fixed == {"cpl": 0.0} and "cpl" not in ws_.fixed
        assert not eng.applies(rs, "cpl") and eng.applies(ws_, "cpl")
        c0 = {a: eng.default_value(a) for a in eng.axes()}
        c1 = dict(c0, cpl=15.0)
        sw = eng.sweep(c0, "cpl", np.array([0.0, 15.0]), Z)
        rv = sw["read_all"]
        assert np.allclose(rv.vmin[:1], rv.vmin[1:], atol=1e-9, equal_nan=True) and rv.censored[0] == rv.censored[1]   # read 무관
        wv = sw["write_all"].vmin
        assert wv[1] < wv[0] - 0.02, wv                                       # write 는 좋아짐
        assert eng.out_of_range(rs, c1) == []
        assert eng.vop_bounds() == (0.4, 0.8)
        cond = {a: eng.default_value(a) for a in eng.axes()}
        assert cond["cn"] == 0 and cond["lpu"] == 1 and cond["wl_ratio"] == 1 and cond["nbl"] == 0, cond

        eol_engine_ok(eng, cond)

        # z: 설정과 같은 식
        assert abs(z_from_yield(128, 0.99) - z_target({"array_mb": 128, "yield": 0.99})) < 1e-12

        # Vmin: 해석식 진리값과 비교 (가짜 데이터라 수 mV 안)
        for name, s in eng.slots.items():
            mode = s.mode
            r = eng.curves(s, cond, Z)
            vs = np.linspace(0.4, 0.8, 4001)
            zt = np.array([truth(mode, cond, v)[0] / truth(mode, cond, v)[1] for v in vs])
            v_true = vs[np.argmax(zt >= Z)]
            assert abs(r["vmin"] - v_true) < 0.01, (name, r["vmin"], v_true)
            assert r["vmin_lo"] <= r["vmin"] <= r["vmin_hi"] + 1e-9
            print(f"  {name}: Vmin {r['vmin']:.4f} V (진리 {v_true:.4f}), ±1σ {r['vmin_lo']:.4f}~{r['vmin_hi']:.4f}")
            assert eng.out_of_range(s, cond) == []
            assert eng.out_of_range(s, dict(cond, cn=200.0)) == ["cn"]

        # sweep: read 는 cn 에 따라 올라가고 write 는 내려간다
        xs = np.linspace(-60, 60, 25)
        sw = eng.sweep(cond, "cn", xs, Z)
        rd = effective_vmin(sw["read_all"], eng.vop_bounds())
        wr = effective_vmin(sw["write_all"], eng.vop_bounds())
        assert np.nanmean(np.diff(rd)) > 0 and np.nanmean(np.diff(wr)) < 0
        chip, idx = chip_vmin(sw, eng.vop_bounds())
        assert np.allclose(chip, np.fmax(rd, wr), equal_nan=False)
        assert crossings(np.array([0.0, 1.0]), np.array([0.0, 2.0]), 1.0) == [0.5]

        # 필요 변화량: 그만큼 옮긴 조건의 Vmin(max) 이 목표와 같아야 한다 (TT / worst corner, 미달 / 통과)
        from core.studio_engine import extended_vmin
        cs = {"*": {"corners": {"FSG": {"cn": -15.0, "pu": 15.0}, "SFG": {"cn": 15.0, "pu": -15.0}}}}

        def chip_at(c, bm):
            r = eng.sweep(c, "cn", np.array([c["cn"]]), Z, by_mode=bm)
            return max(float(extended_vmin(rr, eng.vop_bounds())[0]) for rr in r.values())
        for bm in (None, cs):
            v0 = chip_at(cond, bm)
            for tgt in (v0 - 0.01, v0 + 0.03):
                rc = eng.required_change(cond, Z, tgt, bm)
                assert abs(rc["vmin"] - v0) < 1e-9 and rc["ok"] == (tgt > v0)
                hit = 0
                for r in rc["rows"]:
                    if rc["ok"]:
                        assert r["need"] is None and any(a <= 0 <= b for a, b in r["zones"])
                    else:
                        assert r["dn"] is None and r["up"] is None and (r["need"] is None) == (r["best"] > tgt), r
                    for d in (r["need"], r["dn"], r["up"]):
                        if d is None:
                            continue
                        c = dict(cond)
                        for a, k in r["move"].items():
                            c[a] += k * d
                            lo, hi = eng.axis_range(a)
                            assert lo - 1e-6 <= c[a] <= hi + 1e-6, (r["name"], a)     # 학습 범위 안
                        assert abs(chip_at(c, bm) - tgt) < 1e-3, (r["name"], d)
                        hit += 1
                assert hit > 0, (tgt, bm)
        # PG 만 움직이면 PD 는 그대로
        pg = next(r for r in eng.solo_axes(dict(cond, cn=4.0, sk=6.0)) if r["name"] == "PG Vt shift")
        assert pg["now"] == 10.0 and pg["move"]["cn"] - pg["move"]["sk"] == 0
        assert eng.required_change(cond, Z, 0.3)["rows"][0]["need"] is None      # 어떤 항목도 못 닿는 목표
        print("  필요 변화량: 옮긴 조건의 Vmin = 목표 (TT / worst corner, 미달 / 통과) OK")

        # Contour 용 연장 Vmin: Vop 범위 안은 vmin 과 같고, 범위 밖도 (기울기가 양이면) 값이 있고 끊김 없이 이어진다
        ax0 = list(cond)
        Cx = np.array([[cond[a] for a in ax0]] * 81)
        Cx[:, ax0.index("cn")] = np.linspace(-250, 250, 81)
        rr = eng.vmin_batch(eng.slots["read_all"], Cx, ax0, Z)
        inside = np.isfinite(rr.vmin) & ~rr.censored
        assert np.allclose(rr.ext[inside], rr.vmin[inside])
        assert (~inside).any() and np.isfinite(rr.ext).all(), rr.ext
        assert np.all(rr.ext[rr.censored] <= 0.4 + 1e-9)
        assert np.max(np.abs(np.diff(rr.ext))) < 0.05          # 범위 경계에서 튀지 않음

        # 2D map
        pl = eng.plane(cond, "cn", np.linspace(-60, 60, 7), "pu", np.linspace(-60, 60, 5), Z)
        assert pl["read_all"].vmin.shape == (35,)

        # 일괄 예측: 없는 축은 현재 값, 다른 열 유지, 범위 밖 표시
        df = pd.DataFrame({"name": ["a", "b", "c"], "cn": [0, 40, 200], "pu": [0, -20, 0]})
        out, missing = studio.batch_predict(eng, df, cond, Z)
        assert "sk" in missing and "cn" not in missing
        assert list(out["name"]) == ["a", "b", "c"]
        assert out.loc[2, "extrapolated_axes"] == "cn"
        r0 = eng.curves(eng.slots["read_all"], cond, Z)["vmin"]
        assert abs(out.loc[0, "vmin_read_all_V"] - r0) < 0.005
        assert set(out["binding"]) <= {"read_all", "write_all", ""}

        # NBL / CPL 은 하나만: 민감도에서 못 쓰는 쪽은 빠지고, 일괄 예측은 동시 입력 행을 계산하지 않는다
        for on, off in (("nbl", "cpl"), ("cpl", "nbl")):
            cu = dict(cond, **{on: 5.0})
            got = {r["axis"] for r in eng.solo_axes(cu)}
            assert off not in got and on in got
        assert {"nbl", "cpl"} <= {r["axis"] for r in eng.solo_axes(cond)}
        b2, _ = studio.batch_predict(eng, pd.DataFrame({"nbl": [5.0, 5.0, 0.0], "cpl": [0.0, 5.0, 5.0]}), cond, Z)
        assert list(b2["status"] == studio.BOTH_ASSIST) == [False, True, False] and np.isnan(b2.loc[1, "vmin_V"])
        b3, _ = studio.batch_predict(eng, pd.DataFrame({"nbl": [5.0, 0.0]}), dict(cond, cpl=5.0), Z)
        assert abs(b3.loc[0, "vmin_write_all_V"] - b2.loc[0, "vmin_write_all_V"]) < 1e-9   # 왼쪽 CPL 은 0 으로
        assert abs(b3.loc[1, "vmin_write_all_V"] - b2.loc[2, "vmin_write_all_V"]) < 1e-9

        # NBL (write assist): write 의 z = (mu + Vop·NBL)/sigma → write Vmin 만 내려간다
        assert "nbl" in eng.axes() and eng.default_value("nbl") == 0
        c_nbl = dict(cond, nbl=10.0)
        for name, s in eng.slots.items():
            r0, r1 = eng.curves(s, cond, Z), eng.curves(s, c_nbl, Z)
            if s.mode == "write":
                assert np.allclose(r1["mu"] - r0["mu"], 0.10 * r0["vop"] * 1e3) and r1["vmin"] < r0["vmin"] - 0.01
            else:
                assert np.allclose(r1["mu"], r0["mu"]) and r1["vmin"] == r0["vmin"]

        # Global corner: 하나의 25°C 파일 (mode 키 없음) 을 read / write 둘 다 쓴다
        cdir = work / "00c_corners"
        cdir.mkdir()
        cj = {"node": "fake", "temperature_C": 25, "reference": "TT", "source": "Vtsat", "unit": "mV",
              "corners": {"FFG": {"cn": -30, "sk": 2, "pu": -30}, "SSG": {"cn": 30, "sk": -2, "pu": 30},
                          "FSG": {"cn": -30, "sk": 1, "pu": 30}, "SFG": {"cn": 30, "sk": -1, "pu": -30}},
              "vtsat_mV": {"TT": {"pg": 300, "pd": 310, "pu": 320}}, "warnings": ["test"]}
        (cdir / "corners.json").write_text(json.dumps(cj))
        from core.studio_engine import corners_for, find_corners, load_corners
        cf = find_corners(found)
        assert cf == [cdir / "corners.json"], cf
        d = load_corners(cf[0])
        assert d["mode"] == "*" and d["warnings"] == ["test"]
        assert d["tt_abs"] == {"cn": 305.0, "pu": 320.0}, d["tt_abs"]     # NFET = (PG+PD)/2, PFET = |PU|
        by_mode = {d["mode"]: d}
        assert corners_for(by_mode, "read") is d["corners"] is corners_for(by_mode, "write")
        # sk 오프셋도 (1 - 개선%) 를 곱해 같이 더한다 (00c: cn = (dPG+dPD)/2, sk = (dPG-dPD)/2)
        pts = dict(eng.corner_points(cond, d["corners"], 50.0))
        assert pts["FFG"]["sk"] == cond["sk"] + 1.0 and pts["FFG"]["cn"] == cond["cn"] - 15.0
        cv = eng.corner_vmin(cond, by_mode, 0.0, Z)
        assert cv["names"] == ["TT", "FFG", "SSG", "FSG", "SFG"]
        # read 는 cn 이 클수록(SSG/SFG), write 는 pu 가 클수록(SSG/FSG) 나쁜 가짜 모델
        assert cv["names"][int(np.nanargmax(cv["vmin"]["read_all"]))] in ("SSG", "SFG")
        assert cv["names"][int(np.nanargmax(cv["vmin"]["write_all"]))] in ("SSG", "FSG")
        assert np.allclose(cv["chip"], np.fmax(cv["vmin"]["read_all"], cv["vmin"]["write_all"]))
        # 개선 100 % → corner 가 TT 로 줄어 모두 TT 와 같다
        cv100 = eng.corner_vmin(cond, by_mode, 100.0, Z)
        for v in cv100["vmin"].values():
            assert np.allclose(v, v[0])
        # worst corner 는 모드별로 고정: read = FSG, write = SFG. sweep / plane 값 = 그 corner 점 직접 계산
        ax = list(cond)
        assert cv["worst_of"] == {"read_all": "FSG", "write_all": "SFG"}
        sw_w = eng.sweep(cond, "sk", np.array([0.0]), Z, by_mode=by_mode, improve_pct=0.0)
        for n, wc in (("read_all", "FSG"), ("write_all", "SFG")):
            p = dict(eng.corner_points(cond, d["corners"], 0.0))[wc]
            direct = eng.vmin_batch(eng.slots[n], np.array([[p[a] for a in ax]]), ax, Z)
            assert abs(sw_w[n].vmin[0] - effective_vmin(direct, eng.vop_bounds())[0]) < 1e-9
            assert abs(cv["vmin"][n][cv["names"].index(wc)] - effective_vmin(direct, eng.vop_bounds())[0]) < 1e-9
        res, which = eng.worst_batch(eng.slots["read_all"], np.array([[cond[a] for a in ax]]), ax, Z, by_mode, 0.0)
        assert list(which) == ["FSG"]
        pl_w = eng.plane(cond, "cn", np.linspace(-30, 30, 3), "pu", np.linspace(-30, 30, 3), Z,
                         by_mode=by_mode, improve_pct=50.0)
        assert pl_w["write_all"].vmin.shape == (9,)

        # signoff corner 보정: correction.pkl 없으면 None, 있으면 _predict 에서 mu/sigma 에 더하고 끌 수 있다
        assert all(sl.corr is None for sl in eng.slots.values())

        class _StubCorr:
            corners = [type("C", (), {"name": "FSG"})()]

            def __init__(self, d):
                self.d = d

            def apply(self, X, mu, sg):
                return mu + self.d, sg

        sw = eng.slots["write_all"]
        base_c = eng.curves(sw, cond, Z)
        sw.corr = _StubCorr(0.010)            # 좋아지는 보정
        assert "corner 보정 적용됨 (FSG)" in sw.summary()
        assert eng.corr_mode == "worst"
        assert np.allclose(eng.curves(sw, cond, Z)["mu"], base_c["mu"])          # worst: 보정 전이 나쁨 → 그대로
        eng.corr_mode = "on"
        assert np.allclose(eng.curves(sw, cond, Z)["mu"] - base_c["mu"], 10.0)
        eng.corr_mode = "off"
        assert np.allclose(eng.curves(sw, cond, Z)["mu"], base_c["mu"])
        eng.corr_mode = "worst"
        sw.corr = _StubCorr(-0.010)           # 나빠지는 보정 → worst 는 보정 후
        r_w = eng.curves(sw, cond, Z)
        assert np.allclose(r_w["mu"] - base_c["mu"], -10.0) and r_w["vmin"] >= base_c["vmin"]
        # 보정 전 평면은 GUI 선택(corr_mode)을 바꾸지 않고 따로 계산
        xs3 = np.linspace(-20, 20, 3)
        p_on = eng.plane(cond, "cn", xs3, "pu", xs3, Z)["write_all"]
        p_off = eng.plane_uncorrected(cond, "cn", xs3, "pu", xs3, Z)["write_all"]
        assert eng.corr_mode == "worst" and eng.has_correction()
        assert np.all(p_on.vmin >= p_off.vmin - 1e-12) and np.any(p_on.vmin > p_off.vmin + 1e-4)
        sw.corr = None
        assert all("보정 파일 없음" in sl.corr_note for sl in eng.slots.values())

        # 빠른 평균(스레드, 행렬곱 거리) = Surrogate.predict, Vop 9점 + spline Vmin ≈ 촘촘한 직접 계산
        s0 = eng.slots["read_all"]
        Xq = s0.surr.x_train[:300] + 0.003
        from core.studio_engine import _FastMean
        mu_f, sg_f = _FastMean(s0.surr)(Xq)
        mu_r, _, sg_r, _ = s0.surr.predict(Xq, with_std=False)
        assert np.allclose(mu_f, mu_r, atol=1e-12) and np.allclose(sg_f, sg_r, rtol=1e-12)
        C = np.array([[cond[a] for a in ax]] * 40)
        C[:, ax.index("cn")] = np.linspace(-60, 60, 40)
        fine = eng.vop_grid()
        for s1 in eng.slots.values():
            mu, _, sg, _ = eng._predict(s1, C, ax, fine, False)
            from core.vmin import vmin_from_z
            v_ref, _ = vmin_from_z(mu / sg, Z, fine)
            v_new = eng.vmin_batch(s1, C, ax, Z).vmin
            ok = np.isfinite(v_ref)
            assert np.array_equal(ok, np.isfinite(v_new)) and np.nanmax(np.abs(v_ref - v_new)[ok]) < 5e-4

        # 온도별 corner 파일: 모델 온도(read 125°C, write -40°C)와 같은 파일을 쓴다
        for t, sub, dcn in ((125, "T125", -40.0), (-40, "Tm40", 40.0)):
            cj2 = dict(cj, temperature_C=t)
            cj2["corners"] = {k: dict(v, cn=v["cn"] + (dcn if k == "FSG" else 0.0)) for k, v in cj["corners"].items()}
            (cdir / sub).mkdir()
            (cdir / sub / "corners.json").write_text(json.dumps(cj2))
        # 기본: 예전 T125/, Tm40/ 가 있어도 25°C corners.json 하나만 (설정 corners.per_temperature 가 true 일 때만 온도별)
        assert find_corners(found) == [cdir / "corners.json"]
        from core.studio_engine import corners_per_temperature
        assert corners_per_temperature(None) is False
        sets = {f"{x['mode']}@{x['temperature_C']}": x
                for x in map(load_corners, find_corners(found, per_temperature=True))}
        assert len(sets) == 3
        from core.studio_engine import pick_corner_set
        assert pick_corner_set(sets, "read", 125.0)["temperature_C"] == 125
        assert pick_corner_set(sets, "write", -40.0)["temperature_C"] == -40
        assert pick_corner_set(sets, "read", 85.0)["temperature_C"] == 125       # 같은 온도 없으면 가까운 온도
        assert pick_corner_set(sets, "read", 30.0)["temperature_C"] == 25
        cvt = eng.corner_vmin(cond, sets, 0.0, Z)
        assert cvt["worst_of"] == {"read_all": "FSG", "write_all": "SFG"}
        for sub in ("T125", "Tm40"):
            (cdir / sub / "corners.json").unlink()
            (cdir / sub).rmdir()

        # 화면 (PySide6 와 DISPLAY 가 있을 때만. 화면 없는 서버: QT_QPA_PLATFORM=offscreen)
        if (os.environ.get("DISPLAY") or os.environ.get("QT_QPA_PLATFORM")) and \
                importlib.util.find_spec("PySide6") is not None:
            gui_smoke(found)
        else:
            print("  (DISPLAY 또는 PySide6 없음: 화면 시험은 건너뜀)")
    print("OK test_studio")


AGING = {"vt_PU": 25.0, "vt_PG": 8.0, "vt_PD": 12.0, "loc_PU": 6.0, "loc_PG": 4.0, "loc_PD": 10.0}


def eol_engine_ok(eng, cond) -> None:
    """EOL 열화: PU / PG / PD 별로 넣은 값이 모델 축에 맞게 들어가고 sweep / plane 이 점별 계산과 같다."""
    c = dict(cond, cn=5.0, sk=15.0, pu=-3.0, lpu=0.9, l_com=1.1, l_sk=0.05)      # PG 20 / PD -10, Local PG 1.15 / PD 1.05
    e = age_condition(c, AGING)
    assert abs(e["pu"] - 22) < 1e-9 and abs(e["cn"] + e["sk"] - 28) < 1e-9 and abs(e["cn"] - e["sk"] - 2) < 1e-9, e
    assert abs(e["lpu"] - 0.954) < 1e-9 and abs(e["l_com"] + e["l_sk"] - 1.15 * 1.04) < 1e-9 \
        and abs(e["l_com"] - e["l_sk"] - 1.05 * 1.1) < 1e-9, e
    assert {a for a in c if e[a] != c[a]} == {"pu", "cn", "sk", "lpu", "l_com", "l_sk"}
    assert age_condition(c, None) == c
    assert np.allclose(age_conditions(np.array([[1.0, 1.0]]), ["cn", "mpu"], AGING), [[11.0, 1.0]])   # skew 축 없는 모델
    xs, ys = np.array([-10.0, 0.0, 10.0]), np.array([0.95, 1.05])
    sw = eng.sweep(c, "l_com", ys, Z, aging=AGING)
    pl = eng.plane(c, "cn", xs, "l_com", ys, Z, aging=AGING)
    for n, s in eng.slots.items():
        for j, y in enumerate(ys):
            one = eng.vmin_batch(s, [list(age_condition(dict(c, l_com=y), AGING).values())], list(c), Z)
            assert np.allclose(sw[n].ext[j], one.ext[0], atol=1e-9)
            one = eng.vmin_batch(s, [list(age_condition(dict(c, l_com=y, cn=x), AGING).values()) for x in xs], list(c), Z)
            assert np.allclose(pl[n].ext.reshape(2, 3)[j], one.ext, atol=1e-9)
    assert not eng.out_mask(np.array([list(cond.values())]), list(cond))[0]
    assert eng.out_mask(np.array([list(age_condition(dict(cond, pu=50.0), AGING).values())]), list(cond))[0]
    print("  EOL 열화 → 모델 축, sweep / plane OK")


def eol_ok(win, wait) -> None:
    """[T0 | EOL]: 현재 조건 / 단일축 / Contour 에서 T0 과 EOL 을 함께 보고, T0 로 되돌리면 원래 화면."""
    import tempfile
    app_vmin = win.kpi["write_all"]["val"].text()
    assert all(w.isHidden() for w in win.eol_cells)
    win.set_eol(True)
    assert win.pending and win.folds["EOL 열화"]                    # 아직 값이 없으면 입력칸을 펼친다
    for k, v in dict(AGING, gb=50).items():
        win.eol_edits[k].setText(str(v))
        win.eol_edits[k].editingFinished.emit()
    win.eol_edits["gb"].setText("-5")                               # 잘못된 값은 되돌린다
    win.eol_edits["gb"].editingFinished.emit()
    assert win.eol["gb"] == 50 and win.eol_edits["gb"].text() == "50"
    win.pr_target.setText("0.5")
    win.apply_conditions()
    aged = age_condition(win.cond(), AGING)
    s = win.engine.slots["write_all"]
    want = win.engine.curves(s, aged, win.z_target())["vmin"]
    assert win.kpi["write_all"]["val"].text() == f"{want:.3f} V" and win.kpi["write_all"]["t0"].text() == app_vmin
    assert not any(w.isHidden() for w in win.eol_cells) and win.pr_target_eol.text() == "0.550"
    v0, v1 = (v for v, _ in win.last["eol_kpi"])
    for w, m in zip(win.pr_margin, (0.5 - v0, 0.55 - v1)):
        assert w.text() == f"{m * 1e3:+.0f}  " + ("PASS" if m >= 0 else "FAIL"), (w.text(), m)
    win.pr_target.setText("0.45")
    win.pr_target.textEdited.emit("0.45")                           # 목표만 바꾸면 바로
    assert "FAIL" in win.pr_margin[0].text() and win.pr_target_eol.text() == "0.500"
    # 단일축: 가로축 = T0 값
    save, td = win._save_csv, tempfile.mkdtemp()
    win._save_csv = lambda title, name: os.path.join(td, name)
    win.save_point()
    tp = read_tables(os.path.join(td, "vmin_point.csv"))
    assert list(tp["Vmin"]["시점"]) == ["T0"] * 3 + ["EOL"] * 3 and "Global corner Vmin (V) EOL" in tp, tp
    win.sw_axis.setCurrentText("cn")
    win.sw_target.setText("0.5")
    win.last.pop("sweep", None)
    win.run_sweep()
    assert wait(lambda: not win.busy and "sweep" in win.last)
    eol, res0 = win.last["sweep_eol"]
    assert eol["gb"] == 0.05 and res0 is not None and "모두 만족" in win.sw_result.text()
    win.save_sweep()
    tw = read_tables(os.path.join(td, "vmin_sweep.csv"))
    assert "T0 Vmin (Read / Write max) (V)" in tw["Vmin"] and "EOL PU Vt shift (mV)" in set(tw["조건"]["항목"])
    assert "축 외삽" in str(tw["Vmin"]["비고"].iloc[-1])              # 열화를 더하면 학습 범위 밖
    # Contour: 색 = EOL Vmin, corner box 숫자도 EOL
    win.mp_x.setCurrentText("cn")
    win.mp_y.setCurrentText("pu")
    win.mp_target.setText("0.5")
    win.last.pop("map", None)
    win.run_map()
    assert wait(lambda: not win.busy and "map" in win.last)
    map_labels_match(win)
    ax = win.cv_map.fig.axes[0]
    leg = [t.get_text() for a in win.cv_map.fig.axes if a.get_legend() for t in a.get_legend().get_texts()]
    assert ax.get_title(loc="left").startswith("EOL") and {"EOL target 0.550 V", "T0 target 0.500 V"} <= set(leg), leg
    win.save_map()
    win._save_csv = save
    tm = read_tables(os.path.join(td, "vmin_contour.csv"))
    g = next(v for k, v in tm.items() if k.startswith("격자"))
    for c, t in (("", 0.55), ("T0 ", 0.5)):                          # pass = 그 시점의 목표로 판정
        v = pd.to_numeric(g[f"{c}Vmin (Read / Write max) (V)"], errors="coerce").to_numpy()
        far = np.abs(v - t) > 1e-3
        assert ((v <= t) == g[f"{c}pass"].astype(str).eq("True").to_numpy())[far].all() and (v <= t).any(), c
    win.mp_kind["pf"].click()
    assert "≤ 0.550 V" in win.cv_map.fig.axes[0].get_title(loc="left")
    win.mp_kind["vmin"].click()
    win.set_eol(False)
    win.apply_conditions()
    assert win.kpi["write_all"]["val"].text() == app_vmin and all(w.isHidden() for w in win.eol_cells)
    win.last.pop("map")
    win.last.pop("sweep")
    print("  EOL 분석 (현재 조건 / 단일축 / Contour, CSV) OK")


def one_assist_ok(win) -> None:
    """NBL / CPL 은 하나만: 한쪽을 쓰면 다른 쪽 입력과 축 선택이 꺼지고, 0 으로 되돌리면 다시 켜진다."""
    win.reset_values()
    nbl, cpl = win.rows["nbl"], win.rows["cpl"]
    can = lambda cb, a: cb.model().item(cb.findData(a)).isEnabled()
    assert nbl.isEnabled() and cpl.isEnabled()
    win.sw_axis.setCurrentText("nbl")
    cpl.set_value(5)
    assert not nbl.isEnabled() and cpl.isEnabled()
    for cb in (win.sw_axis, win.mp_x, win.mp_y, win.as_x):
        assert not can(cb, "nbl") and can(cb, "cpl")
    assert win.sw_axis.currentText() == "cpl" and win.as_x.currentText() == "cpl"   # 고른 축이 꺼지면 쓰는 쪽으로
    cpl.reset()
    assert nbl.isEnabled() and can(win.as_x, "nbl")
    nbl.set_value(5)
    assert not cpl.isEnabled() and not can(win.mp_x, "cpl") and win.as_x.currentText() == "nbl"
    win.reset_values()
    assert nbl.isEnabled() and cpl.isEnabled()
    x, y = win.mp_x.currentText(), win.mp_y.currentText()
    win.mp_x.setCurrentText("nbl")
    win.mp_y.setCurrentText("cpl")
    win.run_map()
    assert not win.busy and "함께 쓸 수 없습니다" in win.status.text()
    win.mp_x.setCurrentText(x)
    win.mp_y.setCurrentText(y)
    win.sw_axis.setCurrentIndex(0)
    win.apply_conditions()
    print("  NBL / CPL 하나만 사용 OK")


def map_passfail_ok(win) -> None:
    """Pass/Fail map: 격자점의 색 = Vmin ≤ 목표 (추정 못 한 점은 fail), 목표가 Vop 범위 밖이어도 맞는다."""
    import numpy as np
    from matplotlib.colors import to_rgb
    keep = win.last["map"]
    xa, xs, ya, ys, res, cond, z_t = keep
    nm = "read_all"
    r0 = res[nm]
    ext = r0.ext.copy()
    ext[:3] = np.nan                                            # 추정 못 한 점
    win.last["map"] = (xa, xs, ya, ys, dict(res, **{nm: type(r0)(r0.vmin, r0.censored, ext=ext)}), cond, z_t)
    tgt0 = win.mp_target.text()
    win.mp_kind["pf"].click()
    for tgt in ("0.55", "0.6", "0.95", "0.3"):
        win.mp_target.setText(tgt)
        win._redraw_map()
        V = win.last["map_V"][1]
        assert np.isnan(V[0, :3]).all()
        fig = win.cv_map.fig
        ax = fig.axes[0]
        assert f"≤ {float(tgt):.3f} V" in ax.get_title(loc="left") and not fig.axes[1].axison
        P = np.nan_to_num(V, nan=9.0) <= float(tgt)
        t = float(tgt)
        # 칠한 영역 (색, path). matplotlib 3.8 부터는 contourf 가 collection 하나, 3.7 (Python 3.8) 은 단계마다 하나
        areas = [(c.get_facecolor()[min(k, len(c.get_facecolor()) - 1)][:3], p)
                 for c in ax.collections if len(c.get_facecolor()) for k, p in enumerate(c.get_paths())]
        fails = [p for col, p in areas if np.allclose(col, to_rgb(win.MAP_FAIL))]
        assert fails and (len(fails) < len(areas) or not P.any()), (tgt, len(fails), len(areas), int(P.sum()))
        assert all(np.allclose(col, 1.0) or np.allclose(col, to_rgb(win.MAP_FAIL)) for col, _p in areas)
        ox = ax.get_xlim()[0] - xs[0]
        oy = ax.get_ylim()[0] - ys[0]
        n = 0
        for i in range(1, len(ys) - 1):
            for j in range(1, len(xs) - 1):
                # 경계 바로 옆과 추정 못 한 점의 이웃은 그림 보간 / smoothing 이 섞인다
                if abs(np.nan_to_num(V[i, j], nan=9.0) - t) < 0.02 or (i <= 2 and j <= 4):
                    continue
                assert any(p.contains_point((xs[j] + ox, ys[i] + oy)) for p in fails) == (not P[i, j]), (tgt, i, j, V[i, j])
                n += 1
        assert n > 100, n
    win.mp_target.setText("")
    win._redraw_map()
    assert "목표 Vmin" in win.status.text()
    win.mp_target.setText(tgt0)
    win.last["map"] = keep
    win.mp_kind["vmin"].click()
    assert win.cv_map.fig.axes[1].axison
    print("  Contour Pass/Fail map OK")


def map_basis_ok(win, wait) -> None:
    """Contour: Vtsat 이 아닌 축이 있으면 기준 (TT / Worst corner) 의 Vmin. Vtsat 평면은 기준과 상관없이 점별 Vmin."""
    import tempfile
    import numpy as np
    from core.studio_engine import extended_vmin
    basis0, vb = win.basis, win.engine.vop_bounds()
    assert all(w.isHidden() for w in win.mp_basis) and not win.mp_box.isHidden()
    win.mp_n.setCurrentText("15")
    for xa, ya in (("cn", "wl_ratio"), ("nbl", "wl_ratio")):       # 한 축만 Vtsat / 둘 다 아님
        win.mp_x.setCurrentText(xa)
        win.mp_y.setCurrentText(ya)
        assert not any(w.isHidden() for w in win.mp_basis) and win.mp_box.isHidden()
        chip = {}
        for b in ("tt", "worst"):
            win.set_basis(b)
            win.last.pop("map")
            win.run_map()
            assert wait(lambda: not win.busy and "map" in win.last)
            x, xs, y, ys, res, cond, z_t = win.last["map"]
            assert (x, y) == (xa, ya) and (win.last["map_corner"][0] == "TT") == (b == "tt")
            bm = win._by_mode()
            assert (bm is None) == (b == "tt")
            # 가로 한 줄 = 같은 기준의 단일축 결과
            j = 7
            sw = win.engine.sweep(dict(cond, **{ya: float(ys[j])}), xa, xs, z_t, by_mode=bm, improve_pct=win.improve)
            for n, r in res.items():
                assert np.allclose(extended_vmin(r, vb).reshape(15, 15)[j], extended_vmin(sw[n], vb), equal_nan=True,
                                   atol=1e-6), (xa, b, n)
            chip[b] = win.last["map_V"][1]
            ax = win.cv_map.fig.axes[0]
            assert ("worst corner" in ax.get_title(loc="left")) == (b == "worst")
            assert not [t for t in ax.texts if "FSG" in t.get_text()]        # box 없음
        ok = np.isfinite(chip["tt"]) & np.isfinite(chip["worst"])
        assert np.abs(chip["worst"] - chip["tt"])[ok].max() > 0.005, xa
    save, td = win._save_csv, tempfile.mkdtemp()
    win._save_csv = lambda title, name: os.path.join(td, name)
    win.save_map()
    win._save_csv = save
    assert "worst corner" in open(os.path.join(td, "vmin_contour.csv"), encoding="utf-8-sig").read()
    win.mp_x.setCurrentText("cn")
    win.mp_y.setCurrentText("pu")
    win.last.pop("map")
    win.run_map()                                                  # 기준이 Worst 여도 Vtsat 평면은 점별 Vmin
    assert wait(lambda: not win.busy and "map" in win.last)
    assert win.last["map_corner"][0] == "TT" and win.basis == "worst"
    map_labels_match(win)
    win.mp_n.setCurrentText("25")
    win.set_basis(basis0)
    print("  Contour 기준 (Vtsat 아닌 축: TT / Worst corner) OK")


def assist_ok(win, wait) -> None:
    """Assist 평가: WLUD (위 = 1.00) × NBL (왼쪽 = 0 %) 1 % 격자, pass = Vmin ≤ 목표."""
    import numpy as np
    from core.studio_engine import extended_vmin
    assert win.tabs.tabText(3) == "Assist 평가"
    assert win.as_wl_lo.text() == "0.80" and win.as_nbl_hi.text() == "20"
    win.run_assist()
    assert wait(lambda: not win.busy and "assist" in win.last)
    ws, ns, res, cond, z_t, basis = win.last["assist"]
    assert len(ws) == 21 and len(ns) == 21 and ws[0] == 1.0 and abs(ws[-1] - 0.8) < 1e-9 and ns[0] == 0
    key, tgt, P = win.last["assist_pass"]
    assert key == "__chip__" and P.shape == (21, 21)
    vb = win.engine.vop_bounds()
    E = np.vstack([extended_vmin(r, vb) for r in res.values()])
    V = np.where(np.isnan(E).any(axis=0), np.nan, E.max(axis=0)).reshape(P.shape)   # Contour 와 같은 값
    assert np.array_equal(P, np.isfinite(V) & (V <= tgt))
    assert np.allclose(win._assist_vmin("__chip__"), V, equal_nan=True)
    # read 가 정한 칸 (옅은 색): 그 칸의 Vmin = read Vmin, read 는 NBL 방향으로 같다
    Rl = win.last["assist_read_limited"]
    Er = extended_vmin(res["read_all"], vb).reshape(P.shape)
    Ew = extended_vmin(res["write_all"], vb).reshape(P.shape)
    assert np.array_equal(Rl, np.where(np.isnan(Er), np.inf, Er) >= np.where(np.isnan(Ew), np.inf, Ew))
    assert np.allclose(V[Rl], Er[Rl], equal_nan=True)
    # 같은 조건이면 Contour 격자값과 같다: TT 기준이면 Contour 와 그대로, Worst 기준이면 worst corner 점 (Contour 는 항상 TT)
    rc = win.engine.plane(cond, "nbl", ns, "wl_ratio", ws, z_t,
                          by_mode=None if basis == "TT" else win._by_mode(), improve_pct=win.improve)
    for n in res:
        assert np.allclose(extended_vmin(rc[n], vb), extended_vmin(res[n], vb), equal_nan=True)
    # NBL 은 write 만: read Vmin 은 NBL 방향으로 같다
    r = res["read_all"].vmin.reshape(P.shape)
    assert np.allclose(np.nan_to_num(r - r[:, :1]), 0)
    ax = win.cv_as.fig.axes[0]
    assert ax.get_ylim()[1] > ax.get_ylim()[0] and ax.get_ylim()[1] > 1.0   # 위 = 1.00
    win.as_target.setText("0.5")
    win._redraw_assist()
    assert win.last["assist_pass"][1] == 0.5
    win.as_vals.setChecked(True)
    assert len(win.cv_as.fig.axes[0].texts) == 21 * 21
    win.as_vals.setChecked(False)
    # 가로축 CPL: write 학습 축 (read 는 영향 없음), 상한 기본 = 학습 상한
    assert [win.as_x.itemData(i) for i in range(win.as_x.count())] == ["nbl", "cpl"]
    assert win.as_x.itemText(1) == "CPL"
    win.as_x.setCurrentText("cpl")
    assert win.as_nbl_hi.text() == str(int(round(win.engine.axis_range("cpl")[1]))), win.as_nbl_hi.text()
    win.as_nbl_hi.setText("10")
    win.run_assist()
    assert wait(lambda: not win.busy and win.last.get("assist_x") == "cpl")
    ws, ns, res, cond, z_t, basis = win.last["assist"]
    assert len(ns) == 11 and ns[-1] == 10
    r = res["read_all"].vmin.reshape(len(ws), len(ns))
    assert np.allclose(np.nan_to_num(r - r[:, :1]), 0)                     # read 는 CPL 방향으로 같다
    w = np.nan_to_num(res["write_all"].vmin.reshape(len(ws), len(ns)), nan=9.0)
    assert (w[:, -1] <= w[:, 0] + 1e-9).all()                               # write 는 CPL 로 좋아짐
    assert win.cv_as.fig.axes[0].get_xlabel() == "CPL (%)"
    win.as_x.setCurrentText("nbl")
    # TT 기준: Assist = Contour 격자값, ★(현재 조건) 칸 = 현재 조건 Vmin 탭 (Vop 범위 안이면 0.5 mV 안)
    prev = win.basis
    win.basis = "tt"                                       # (set_basis 는 다른 탭에 '다시 계산' 표시를 띄움)
    win.as_nbl_hi.setText("20")
    win.run_assist()
    assert wait(lambda: not win.busy and win.last["assist"][5] == "TT")
    ws, ns, res, cond, z_t, _b = win.last["assist"]
    rc = win.engine.plane(cond, "nbl", ns, "wl_ratio", ws, z_t)
    vb = win.engine.vop_bounds()
    for n in res:
        assert np.allclose(extended_vmin(rc[n], vb), extended_vmin(res[n], vb), equal_nan=True)
    i, j = int(np.argmin(np.abs(ws - cond["wl_ratio"]))), int(np.argmin(np.abs(ns - cond["nbl"])))
    for n, sl in win.engine.slots.items():
        r = win.engine.curves(sl, cond, z_t)                # 현재 조건 Vmin 탭과 같은 계산
        if np.isfinite(r["vmin"]) and not r["censored"]:
            a_ = extended_vmin(res[n], vb).reshape(len(ws), len(ns))[i, j]
            assert abs(a_ - r["vmin"]) < 5e-4, (n, a_, r["vmin"])
    win.basis = prev


def panel_ok(win) -> None:
    """왼쪽 공정 변수 표: 칸 선택 → 아래 편집기, 직접 입력, 슬라이더, 되돌리기, 접기."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    left = Qt.MouseButton.LeftButton
    pg, pd = win.pair_rows["cn"]
    pu, ed = win.rows["pu"], win.cell_editor
    QTest.mouseClick(pu, left, pos=QPoint(5, 40))
    assert ed.cell is pu and ed.title.text() == "PU Vt shift" and pu.property("sel") == "true"
    pu.edit.setText("-20")
    pu.edit.editingFinished.emit()
    assert win.values["pu"] == -20 and ed.edit.text() == "-20" and pu.is_changed and win.pending
    ed.edit.setText("abc")                     # 잘못된 입력은 원래 값으로
    ed.edit.editingFinished.emit()
    assert ed.edit.text() == "-20" and win.values["pu"] == -20
    QTest.keyClick(ed.edit, Qt.Key.Key_Up)     # 1 mV step
    assert win.values["pu"] == -19
    QTest.mouseClick(ed.track, left, pos=QPoint(ed.track.width() - 1, 14))
    assert abs(win.values["pu"] - pu.hi) < 0.1
    pu.set_value(pu.hi + 10)
    assert win.values["pu"] > win.engine.axis_range("pu")[1]   # 범위 밖 값도 그대로 입력된다
    QTest.mouseClick(ed.btn, left)
    assert win.values["pu"] == 0 and not pu.is_changed
    win.rows["wl_ratio"].set_value(0.95)
    win.apply_conditions()
    assert win.pending_label.text() == "변경 1개", win.pending_label.text()
    win.reset_values()
    f = win.yield_fold
    assert f.body.isHidden()
    f.toggle()
    assert not f.body.isHidden() and "z " in f.summary.text()
    f.toggle()
    print("  공정 변수 표 (선택 / 입력 / step / 슬라이더 / 되돌리기) OK")


def gui_smoke(found) -> None:
    os.environ.setdefault("QT_API", "pyside6")
    from PySide6 import QtWidgets
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    win = studio.StudioWindow()
    win.show()
    win.load_models(found)

    def wait(cond, n=1500):
        for _ in range(n):
            app.processEvents()
            win._poll()
            if cond():
                return True
            QtCore_sleep(10)
        return False
    assert wait(lambda: not win.busy and win.rows)
    assert win.kpi["read_all"]["val"].text().endswith("V")
    assert list(win.corner_sets) == ["*@25"], win.corner_sets   # 00c_corners/corners.json 자동으로
    assert win.corner_table.rowCount() == 3 and win.corner_table.columnCount() == 7
    # MC corner 보정 선택은 보정 파일이 없어도 보이고 (비활성), 이유가 툴팁에 있다
    assert win.cb_corr is not None and not win.cb_corr.isEnabled()
    assert "보정 파일 없음" in win.cb_corr.toolTip()
    before = win.kpi["read_all"]["val"].text()
    # NFET 계열은 PG / PD 따로만 입력 (공통 + skew 입력 없음)
    assert "cn" in win.pair_rows and "cn" not in win.rows and "sk" not in win.rows
    pg, pd = win.pair_rows["cn"]
    pg.set_value(50)                          # 슬라이더만 움직이면 계산하지 않는다
    pd.set_value(50)
    for _ in range(30):
        app.processEvents()
        QtCore_sleep(10)
    assert win.pending and win.kpi["read_all"]["val"].text() == before
    assert not win.kpi["read_all"]["val"].isEnabled()      # 이전 조건 값은 흐리게
    win.apply_conditions()                     # [계산]
    assert not win.pending and win.kpi["read_all"]["val"].text() != before
    assert win.kpi["read_all"]["val"].isEnabled()
    # Vmin 값과 corner 표는 좌우로, 좁은 창에서는 위아래로
    D = QtWidgets.QBoxLayout.Direction
    win.resize(1440, 900)
    app.processEvents()
    assert win.pred_top.direction() == D.LeftToRight
    assert win.cv_pred.height() > 0.45 * win.height(), win.cv_pred.height()
    win.resize(1120, 720)
    app.processEvents()
    assert win.pred_top.direction() == D.TopToBottom
    win.resize(1440, 900)
    win.refresh()
    # PG / PD 입력: cn = (PG+PD)/2, sk = (PG-PD)/2
    pg.set_value(20)
    pd.set_value(-10)
    assert abs(win.values["cn"] - 5) < 1e-9 and abs(win.values["sk"] - 15) < 1e-9, win.values
    pd.set_value(-30)                          # skew 학습 범위 밖: 값만 들어가고 화면에 외삽·±1σ 표시는 없다
    win.apply_conditions()
    texts = [w.text() for w in win.findChildren(QtWidgets.QLabel)]
    assert not [t for t in texts if "외삽" in t or "1σ" in t], texts
    win.reset_values()
    assert win.values["cn"] == 0 and win.values["sk"] == 0 and pg.value == 0
    panel_ok(win)
    one_assist_ok(win)
    win.apply_conditions()
    eol_ok(win, wait)
    win.set_basis("worst")
    assert win.pending                        # 기준만 바꾸면 계산하지 않는다
    win.apply_conditions()
    assert win.basis == "worst" and "<b>FSG</b>" in win.kpi["read_all"]["sub"].text()
    assert "SFG" in win.kpi["write_all"]["sub"].text()
    assert all(bw.isChecked() for _, bw in win.basis_btns)
    for i in range(6):
        win.tabs.setCurrentIndex(i)
        app.processEvents()
    win.tabs.setCurrentIndex(2)
    assert wait(lambda: not win.busy)
    win.mp_x.setCurrentText("cn")
    win.mp_y.setCurrentText("pu")
    assert win.mp_rng["x"][1].text() == "-100" and win.mp_rng["y"][2].text() == "100"   # 외삽이어도 ±100 mV
    win.run_map()
    assert wait(lambda: not win.busy and "map" in win.last)
    assert win.last["map"][1][0] == -100 and win.mp_abs.isEnabled()
    xl = win.cv_map.fig.axes[0].get_xlim()
    assert abs(xl[0] - (305 - 100)) < 1e-6 and abs(xl[1] - 405) < 1e-6, xl   # 절대 Vt 축
    # 온도별 corner 파일이 있어도 절대 Vt 축 중심은 25°C TT (T125 의 TT 가 아니라)
    t125 = dict(win.corner_sets["*@25"], temperature_C=125, tt_abs={"cn": 281.0, "pu": 300.0}, path="T125")
    win.corner_sets = {"*@125": t125, **win.corner_sets}
    assert win._tt_abs()["cn"] == 305.0
    win._redraw_map()
    assert abs(win.cv_map.fig.axes[0].get_xlim()[0] - 205) < 1e-6
    win.corner_sets.pop("*@125")
    assert win.last["map_corner"][0] == "TT"   # Contour 는 기준(TT/Worst) 선택과 상관없음
    assert win.mp_x.currentText() == "cn" and win.mp_x.itemText(win.mp_x.currentIndex()) == "NFET Vt shift"
    display_field_ok()
    map_labels_match(win)                     # box 숫자 = 그 점의 색
    n_box = len(win.cv_map.fig.axes[0].lines)
    win.mp_box.setChecked(False)              # corner box 끄기
    assert len(win.cv_map.fig.axes[0].lines) < n_box
    win.mp_box.setChecked(True)
    map_passfail_ok(win)
    vt_map = dict(win.last)
    map_basis_ok(win, wait)
    win._store_map(*vt_map["map"], *vt_map["map_corner"], vt_map["map_raw"])
    assist_ok(win, wait)
    # CSV: Contour = 격자 전체 + Global corner 점
    import tempfile
    import pandas as pd
    td = tempfile.mkdtemp()
    win._save_csv = lambda title, name: os.path.join(td, name)
    win.save_map()
    tb = read_tables(os.path.join(td, "vmin_contour.csv"))
    g = next(v for k, v in tb.items() if k.startswith("격자 Vmin"))
    n = len(win.last["map"][1]) * len(win.last["map"][3])
    assert len(g) == n and "Vmin (Read / Write max) (V)" in g, (len(g), n, list(g.columns))
    assert any(c.startswith("NFET Vt shift [cn]") for c in g.columns), list(g.columns)
    cor = next(v for k, v in tb.items() if k.startswith("Global corner"))
    assert set(cor["Corner"]) >= {"TT", "FSG", "SFG"}, cor
    # Vmin 열: 계산값은 그대로, 비어 있는(fail) 칸만 외삽 추정값으로
    from core.studio_engine import extended_vmin
    import numpy as np
    vb_ = win.engine.vop_bounds()
    r0 = win.last["map"][4]["read_all"]
    col = pd.to_numeric(g["Read · SNMR Vmin (V)"], errors="coerce").to_numpy()
    ok = np.isfinite(r0.vmin) & ~r0.censored
    assert np.allclose(col[ok], np.round(r0.vmin[ok], 4), atol=1e-9)
    assert np.allclose(col[r0.censored], vb_[0])
    emp = np.isnan(r0.vmin) & ~r0.censored
    ex = extended_vmin(r0, vb_)[emp]
    assert np.allclose(col[emp][np.isfinite(ex)], np.round(ex[np.isfinite(ex)], 4), atol=1e-9)
    # corner 표 값 = 화면 corner 표 값
    cr = win.last["map_corner"][1]
    i = cr["names"].index("FSG")
    v = cor.set_index("Corner").loc["FSG", "Read · SNMR Vmin (V)"]
    assert abs(float(v) - cr["vmin"]["read_all"][i]) < 1e-4, (v, cr["vmin"]["read_all"][i])
    assert "조건" in tb
    E = np.vstack([extended_vmin(r, vb_) for r in win.last["map"][4].values()])
    assert np.array_equal(g["pass"].to_numpy(bool), (E <= float(win.mp_target.text())).all(axis=0))
    assert win.mp_result.isHidden()           # Contour 그림 위 설명 없음
    # 현재 조건 Vmin CSV
    win.save_point()
    tp = read_tables(os.path.join(td, "vmin_point.csv"))
    assert {"조건", "Vmin", "Global corner Vmin (V)"} <= set(tp), list(tp)
    assert len(tp["Global corner Vmin (V)"]) == 3 and "Worst" in tp["Global corner Vmin (V)"]
    win.tabs.setCurrentIndex(1)               # 탭을 바꿔도 계산하지 않는다
    for _ in range(60):
        app.processEvents()
        QtCore_sleep(10)
    assert not win.busy and "sweep" not in win.last
    win.run_sweep()
    assert wait(lambda: not win.busy and win.last.get("sweep_basis", "TT") != "TT")
    win.set_basis("tt")
    assert win.basis == "tt"
    win.save_sweep()
    tw = read_tables(os.path.join(td, "vmin_sweep.csv"))
    assert len(tw["Vmin"]) == len(win.last["sweep"][1]) and "Vmin (Read / Write max) (V)" in tw["Vmin"]
    win.run_sens()
    assert wait(lambda: not win.busy and "sens" in win.last)
    win.save_sens()
    ds = read_tables(os.path.join(td, "sensitivity.csv"))
    assert {"PG Vt shift (mV)", "PD Vt shift (mV)", "WLUD"} <= set(ds["민감도"]["항목"]), ds["민감도"]
    t = win.sens_table
    assert t.rowCount() == len(ds["민감도"])
    v0 = win.last["sens"]["vmin"]
    for tgt, head in ((v0 - 0.01, "필요 변화량"), (v0 + 0.02, "허용 상한")):
        win.sens_target.setText(f"{tgt:.4f}")
        win.last.pop("sens")
        win.run_sens()
        assert wait(lambda: not win.busy and "sens" in win.last)
        assert t.horizontalHeaderItem(3).text() == head
    win.set_basis("worst")
    assert win.sens_note.text() == "조건 변경됨"
    win.run_sens()
    assert wait(lambda: not win.busy and win.last["sens"]["basis"] != "TT")
    win.set_basis("tt")
    print("  CSV 내보내기 (단일축 / Contour 격자+corner / 민감도), 슬라이더 이름 OK")
    # 모델 파일이 바뀌면 (재학습) 자동으로 다시 불러온다: 바뀐 뒤 두 번 연속 같으면
    mp = win.engine.slots["read_all"].path
    old = win.engine.slots["read_all"]
    st = os.stat(mp)
    os.utime(mp, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    win._check_files()
    assert win.engine.slots["read_all"] is old          # 첫 확인은 쓰는 중일 수 있어 기다림
    win._check_files()
    assert wait(lambda: not win.busy and "read_all" in win.engine.slots)
    assert win.engine.slots["read_all"] is not old and "다시 불러오기" in win.status.text(), win.status.text()
    win._check_files()
    win._check_files()
    assert "read_all" in win.engine.slots                # 그대로면 다시 안 부름
    print("  모델 파일 바뀜 → 자동 다시 불러오기 OK")
    win.close()
    print("  화면: 6개 탭 그리기 OK")


def display_field_ok() -> None:
    """Contour 그림용 값: NaN 은 이웃으로 메우고, 범위 밖은 눌러서, 격자점 값(범위 안)은 그대로."""
    import numpy as np
    xs = ys = np.linspace(-100, 100, 9)
    XX, YY = np.meshgrid(xs, ys)
    V = 0.6 + XX / 400.0 + YY / 800.0          # 0.225 ~ 0.975 V
    V[0, -1] = np.nan
    V[1, -1] = 2.5                               # 큰 외삽값
    fx, fy, D = studio._display_field(xs, ys, V, (0.4, 0.8))
    assert np.isfinite(D).all() and D.max() <= 0.85 + 1e-12 and D.min() >= 0.35 - 1e-12
    inside = np.isfinite(V) & (V > 0.4) & (V < 0.8)
    Dn = D[::4, ::4]
    assert np.allclose(Dn[inside], V[inside], atol=1e-9)
    # 외삽 칸만 smoothing: 평면은 그대로, 범위 안 격자값 그대로, 외삽 칸 잔물결은 줄어듦
    P = 0.6 + XX / 400.0 - YY / 600.0
    assert np.abs(studio._smooth_linear(P, 1.0) - P).max() < 1e-12
    xs2 = ys2 = np.linspace(-100, 100, 25)
    X2, Y2 = np.meshgrid(xs2, ys2)
    P2 = 0.6 + X2 / 400.0 - Y2 / 600.0
    ex = (np.abs(X2) > 60) | (np.abs(Y2) > 60)
    W2 = P2 + np.where(ex, 0.01 * np.sin(X2 / 7.0) * np.cos(Y2 / 9.0), 0.0)
    D2 = studio._display_field(xs2, ys2, W2, (0.4, 0.8), extrap=ex)[2][::4, ::4]
    ins = ~ex & (W2 > 0.4) & (W2 < 0.8)
    assert np.allclose(D2[ins], W2[ins], atol=1e-12)
    o = ex & (W2 > 0.45) & (W2 < 0.75)
    assert np.abs(D2 - P2)[o].mean() < 0.7 * np.abs(W2 - P2)[o].mean()
    print("  Contour 그림용 값 (NaN 메움, 범위 밖 누름, 격자값 유지, 외삽 칸만 smoothing) OK")


def read_tables(path: str):
    """_write_tables 로 쓴 CSV → {표 제목: DataFrame}."""
    import io
    import pandas as pd
    out = {}
    for blk in open(path, encoding="utf-8-sig").read().strip().split("\n\n"):
        title, body = blk.split("\n", 1)
        out[title.strip().strip('"')] = pd.read_csv(io.StringIO(body))
    return out


def map_labels_match(win, tol: float = 0.005) -> None:
    """Contour box 꼭짓점의 숫자(그 corner Vtsat 으로 구한 점에서 예측한 Vmin, corner 표와 같은 값)가 그 점의
    map 색(그린 격자 값을 선형 보간)과 tol 안에서 같은지. 모델 하나씩 보기마다 그 모델의 box 로 확인."""
    import numpy as np
    from scipy.interpolate import RegularGridInterpolator
    from core.studio_engine import corners_for
    xa, xs, ya, ys, _res, cond, _z = win.last["map"]
    basis, cr, sets, imp = win.last["map_corner"]
    k = max(0.0, 1.0 - imp / 100.0)
    n_chk = 0
    for view in range(win.mp_view.count()):
        win.mp_view.setCurrentIndex(view)
        win._redraw_map()
        key, V = win.last["map_V"]
        if key == "__chip__":
            continue
        f = RegularGridInterpolator((ys, xs), V, bounds_error=False, fill_value=np.nan)
        s = win.engine.slots[key]
        for c, off in corners_for(sets, s.mode, s.temperature).items():
            x, y = cond[xa] + k * off.get(xa, 0.0), cond[ya] + k * off.get(ya, 0.0)
            v = cr["vmin"][key][cr["names"].index(c)]
            g = float(f([[y, x]])[0])
            if not (np.isfinite(v) and np.isfinite(g)) or v <= win.engine.vop_bounds()[0] + 1e-9:
                continue
            assert abs(v - g) < tol, (basis, key, c, x, y, v, g)
            n_chk += 1
    assert n_chk >= 4, n_chk
    win.mp_view.setCurrentIndex(0)
    win._redraw_map()
    print(f"  Contour corner 숫자 = 그 점의 색: {n_chk} 점 OK ({basis})")


def QtCore_sleep(ms: int) -> None:
    from PySide6 import QtCore
    QtCore.QThread.msleep(ms)


if __name__ == "__main__":
    main()
