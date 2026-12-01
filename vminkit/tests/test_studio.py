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
                                effective_vmin, load_model, z_from_yield)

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
        mu = 0.30 * vop + 0.0005 * c["cn"] - 0.0007 * c["pu"] - 0.04
        sg = 0.014 * (0.7 + 0.5 * c["lpu"]) * (1.15 - 0.25 * vop)
    return mu, sg


def make_model(mode, out_dir: Path, rng) -> None:
    X, Y = [], []
    for i in range(70):
        c = dict(cn=rng.uniform(-60, 60), sk=rng.uniform(-20, 20), pu=rng.uniform(-60, 60),
                 lpu=rng.uniform(0.7, 1.3), l_com=rng.uniform(0.7, 1.3), l_sk=rng.uniform(-0.075, 0.075),
                 mpu=rng.uniform(0.7, 1.3), m_com=rng.uniform(0.7, 1.3), m_sk=rng.uniform(-0.075, 0.075),
                 wl_ratio=1.0 if i % 5 == 0 else rng.uniform(0.8, 1.0))  # 00_gen_decks 처럼 일부는 1.0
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
            assert np.allclose(x, y, rtol=0, atol=1e-12)
        msgs = []
        load_model(found[0], cache=False, log=msgs.append)
        assert all("계산" in m for m in msgs), msgs
        assert eng.axes() == MODEL_AXES
        assert eng.vop_bounds() == (0.4, 0.8)
        cond = {a: eng.default_value(a) for a in eng.axes()}
        assert cond["cn"] == 0 and cond["lpu"] == 1 and cond["wl_ratio"] == 1, cond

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

        # 2D map
        pl = eng.plane(cond, "cn", np.linspace(-60, 60, 7), "pu", np.linspace(-60, 60, 5), Z)
        assert pl["read_all"].vmin.shape == (35,)

        # 민감도: read 는 cn, write 는 pu 가 가장 큰 축이어야 한다
        sens = eng.sensitivity(cond, Z)
        for name, top in (("read_all", "cn"), ("write_all", "pu")):
            d = sens[name]
            mag = {a: max(abs(np.nan_to_num(v[1] - v[0])), abs(np.nan_to_num(v[2] - v[0]))) for a, v in d.items()}
            assert max(mag, key=mag.get) == top, (name, mag)

        # 일괄 예측: 없는 축은 현재 값, 다른 열 유지, 범위 밖 표시
        df = pd.DataFrame({"name": ["a", "b", "c"], "cn": [0, 40, 200], "pu": [0, -20, 0]})
        out, missing = studio.batch_predict(eng, df, cond, Z)
        assert "sk" in missing and "cn" not in missing
        assert list(out["name"]) == ["a", "b", "c"]
        assert out.loc[2, "extrapolated_axes"] == "cn"
        r0 = eng.curves(eng.slots["read_all"], cond, Z)["vmin"]
        assert abs(out.loc[0, "vmin_read_all_V"] - r0) < 0.005
        assert set(out["binding"]) <= {"read_all", "write_all", ""}

        # 화면 (PySide6 와 DISPLAY 가 있을 때만. 화면 없는 서버: QT_QPA_PLATFORM=offscreen)
        if (os.environ.get("DISPLAY") or os.environ.get("QT_QPA_PLATFORM")) and \
                importlib.util.find_spec("PySide6") is not None:
            gui_smoke(found)
        else:
            print("  (DISPLAY 또는 PySide6 없음: 화면 시험은 건너뜀)")
    print("OK test_studio")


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
    win.rows["cn"].set_value(30)
    win.refresh()
    for i in range(5):
        win.tabs.setCurrentIndex(i)
        app.processEvents()
    win.tabs.setCurrentIndex(2)
    assert wait(lambda: not win.busy)
    win.run_map()
    assert wait(lambda: not win.busy and "map" in win.last)
    win.close()
    print("  화면: 5개 탭 그리기 OK")


def QtCore_sleep(ms: int) -> None:
    from PySide6 import QtCore
    QtCore.QThread.msleep(ms)


if __name__ == "__main__":
    main()
