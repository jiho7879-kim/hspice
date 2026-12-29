"""04_studio 모델 고르기 화면 시험: 추천 모델(공용) / 내 모델 목록, 최신 표시, cell 을 바꾸면 모델이 섞이지 않고 교체.

    python vminkit/tests/test_studio_library.py [그림을 저장할 폴더]
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np  # noqa: E402
from test_studio import make_model, studio  # noqa: E402

from core import library  # noqa: E402
from core.studio_engine import discover_models  # noqa: E402


def put(root: Path, node, cell, pdk, created, rng, tags=("read_all", "write_all")) -> None:
    d = root / node / cell / pdk
    for t in tags:
        make_model(t.split("_")[0], d / "02_train" / t, rng)
        (d / "02_train" / t / "meta.json").write_text(json.dumps({"created": created}))
    (d / "config.json").write_text(json.dumps({"node": f"{node} {cell} {pdk}", "generated": {"from": []}, "work_dir": "/gone", "target": {
        "node": node, "cell": cell, "pdk": pdk, "platform": pdk.rpartition("_")[0]}}))


def main() -> None:
    shots = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    old = os.getcwd()
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t).resolve()
        os.environ["VMINKIT_SHARED"] = str(tmp / "shared")
        studio.RECENT_FILE = tmp / "recent.json"
        rng = np.random.default_rng(1)
        put(tmp / "shared/models", "8nm", "HD", "LPP_v1.9", "2027-01-05 10:00:00", rng, ("read_all",))
        put(tmp / "shared/models", "8nm", "HD", "LPP_v1.10", "2027-01-20 10:00:00", rng)
        put(tmp / "me/work", "8nm", "HC", "LPP_v1.10", "2027-01-21 10:00:00", rng, ("read", "read_all", "write"))
        (tmp / "other").mkdir()
        os.chdir(tmp / "me")
        assert [p.parent.name for p in discover_models("8nm/HC/LPP_v1.10")] == ["read", "read_all", "write"]

        from PySide6 import QtWidgets
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        win = studio.StudioWindow()
        win.show()

        def wait(cond):
            end = time.time() + 60
            while time.time() < end:
                app.processEvents()
                win._poll()
                if cond():
                    return
                time.sleep(0.01)
            raise AssertionError("시간 초과")

        def shot(name, w=None):
            for _ in range(20):
                app.processEvents()
            if shots:
                (w or win).grab().save(str(shots / name))

        def leaves():
            out, stack = [], [win.lib["tree"].topLevelItem(i) for i in range(2)]
            while stack:
                it = stack.pop(0)
                if it.data(0, 0x100) is not None:
                    out.append(it)
                stack = [it.child(i) for i in range(it.childCount())] + stack
            return out
        ls = leaves()
        assert [(x.text(0), x.text(1), x.text(3)) for x in ls] == [
            ("LPP_v1.10", "read_all, write_all", "최신"), ("LPP_v1.9", "read_all", ""),
            ("LPP_v1.10", "read_all, write", "최신")], [(x.text(0), x.text(1), x.text(3)) for x in ls]
        assert win.lib["tree"].currentItem() is ls[0]        # 추천 모델의 최신이 먼저 골라져 있음
        shot("1_first.png")
        win.lib["go"]()
        wait(lambda: not win.busy and win.rows)
        assert set(win.engine.slots) == {"read_all", "write_all"}
        assert "추천 모델" in win.hdr_sub.text() and "8nm / HD / LPP_v1.10" in win.hdr_sub.text() and "섞여" not in win.hdr_sub.text(), win.hdr_sub.text()
        assert all(library.is_shared(s.path) for s in win.engine.slots.values())
        shot("2_loaded.png")

        win.open_library()                                   # 다른 cell 로: 섞이지 않고 교체
        dlg = [w for w in app.topLevelWidgets() if isinstance(w, QtWidgets.QDialog) and w.isVisible()][0]
        shot("3_dialog.png", dlg)
        win.lib["tree"].setCurrentItem(leaves()[2])
        win.lib["go"]()
        wait(lambda: not win.busy and "write" in win.engine.slots)
        assert set(win.engine.slots) == {"read_all", "write"}, list(win.engine.slots)
        assert not any(library.is_shared(s.path) for s in win.engine.slots.values())
        assert "내 모델" in win.hdr_sub.text() and "섞여" not in win.hdr_sub.text()

        win.open_library()
        win.lib["set_work"](str(tmp / "other"))              # 모델이 없는 폴더: 공용 것이 '내 모델' 로 보이지 않는다
        assert len(leaves()) == 2
        rec = json.loads(studio.RECENT_FILE.read_text())["works"]
        assert rec[0] == str(tmp / "other") and str(tmp / "me") in rec
        win.close()
        os.chdir(old)
    print("OK test_studio_library")


if __name__ == "__main__":
    main()
