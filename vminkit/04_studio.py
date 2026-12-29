"""4단계(활용): Vmin Studio — 학습된 read / write 모델로 Vmin 을 보는 GUI (PySide6).

    python vminkit/04_studio.py                                        # 추천 모델(공용) / 내 모델(현재 폴더) 목록에서 고르기
    python vminkit/04_studio.py --work /path/to/my_work                # 다른 작업 폴더의 모델을 목록에
    python vminkit/04_studio.py --config 8nm/HD/LPP_v1.1               # 현재 폴더 work/ 의 그 모델 바로 열기
    python vminkit/04_studio.py --config vminkit/configs/my_node.json  # 예전 JSON 설정의 02_train 모델
    python vminkit/04_studio.py --model work/my_node/02_train/read_all/model.pkl work/.../write_all/model.pkl

화면
  - 왼쪽: 수율 목표(array Mb, yield → z)와 공정 조건. 축·범위·기준값은 모델 meta 에서 자동으로 온다.
  - 현재 조건 Vmin: 왼쪽 패널의 조건 한 점에서 모드별 Vmin, Vmin (= read · write 중 큰 값), mu / sigma / z 곡선.
  - 단일축: 한 축만 움직였을 때 Vmin, 목표 Vmin 을 만족하는 구간 (1축 inverse).
  - Contour: 두 축 평면의 Vmin contour 와 목표 Vmin 경계 (process window), Global corner box.
  - 민감도: 목표 Vmin 을 만족하려면 항목(PU / PG / PD, assist)마다 단독으로 얼마나 바꿔야 하는지. 이미 통과면 허용 범위.
  - 일괄 예측: 조건 CSV → Vmin CSV.

모델을 처음 열 때 GP 행렬(8500행이면 모델당 약 10~30 s)을 계산해서 model.pkl 옆 studio_cache/ 에 저장한다.
다음부터는 그 캐시를 바로 연다 (모델당 1 s 안팎, 디스크는 출력당 약 0.6 GB). --no-cache 로 끌 수 있다.

PySide6 + matplotlib. Python 3.8 에서는 `pip install "PySide6<6.7"` (6.6.x 가 3.8 을 지원하는 마지막 버전).
리눅스 서버에서는 X11 화면(MobaXterm, ssh -X, VNC 등)이 있어야 한다.
모델 파일(model.pkl)은 pickle 이라 직접 학습한 파일만 연다.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import queue
import sys
import threading
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

RECENT_FILE = Path.home() / ".vminkit_studio.json"

# ---------------------------------------------------------------------------
# 디자인 토큰
# ---------------------------------------------------------------------------
C = {
    "bg": "#F3F5F9", "surface": "#FFFFFF", "border": "#E1E5EC", "border_strong": "#C9CFDA",
    "text": "#141A26", "muted": "#5F6B7E", "subtle": "#98A2B3",
    "accent": "#3451D1", "accent_hover": "#2A43B3", "accent_soft": "#EEF1FD",
    "ok": "#1E8E4E", "ok_soft": "#E8F6EE", "warn": "#C2570C", "warn_soft": "#FFF3E6",
    "bad": "#D0312D", "bad_soft": "#FDECEC", "header": "#141A26", "header_btn": "#26304A",
}
MODEL_COLORS = ["#3451D1", "#E0661A", "#1E8E4E", "#9C36B5", "#0C8599", "#C2255C"]
FONT_CANDIDATES = ["Pretendard", "Noto Sans KR", "Noto Sans CJK KR", "NanumGothic", "NanumBarunGothic",
                   "Malgun Gothic", "맑은 고딕", "Apple SD Gothic Neo", "WenQuanYi Zen Hei",
                   "Segoe UI", "DejaVu Sans"]


def qss(font: str) -> str:
    c = C
    return f"""
* {{ font-family: "{font}"; font-size: 10pt; color: {c['text']}; }}
QMainWindow, QWidget#page, QWidget#tabpage, QStackedWidget {{ background: {c['bg']}; }}
QFrame#header {{ background: {c['header']}; }}
QFrame#header QLabel {{ color: #FFFFFF; background: transparent; }}
QFrame#header QLabel#logo {{ background: {c['accent']}; color: #FFFFFF; font-weight: 700; font-size: 13pt;
               border-radius: 6px; min-width: 30px; max-width: 30px; min-height: 30px; max-height: 30px; }}
QLabel#appname {{ font-size: 14pt; font-weight: 700; }}
QLabel#hdrsub {{ color: #AEB7C7; font-size: 9pt; }}
QPushButton#hdrbtn {{ background: {c['header_btn']}; color: #FFFFFF; border: none; border-radius: 6px;
                      padding: 7px 16px; font-weight: 600; }}
QPushButton#hdrbtn:hover {{ background: {c['accent']}; }}
QFrame#chipbar {{ background: {c['surface']}; border-bottom: 1px solid {c['border']}; }}
QFrame#chip {{ background: {c['bg']}; border: 1px solid {c['border']}; border-radius: 14px; }}
QFrame#chip:hover {{ border-color: {c['accent']}; }}
QFrame#chip QLabel, QFrame#chip QPushButton {{ background: transparent; }}
QPushButton#chipx {{ border: none; color: {c['subtle']}; padding: 0 4px; font-size: 9pt; }}
QPushButton#chipx:hover {{ color: {c['bad']}; }}
QScrollArea#side {{ background: {c['surface']}; border: none; border-right: 1px solid {c['border']}; }}
QWidget#sideinner {{ background: {c['surface']}; }}
QFrame#sidecol {{ background: {c['surface']}; border: none; }}
QFrame#sidefoot {{ background: {c['surface']}; border: none; border-top: 1px solid {c['border']};
    border-right: 1px solid {c['border']}; }}
QFrame#sidefoot QLabel {{ background: transparent; }}
QWidget#sideinner QLabel, QWidget#sideinner QCheckBox {{ background: transparent; }}
QFrame#card {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 10px; }}
QFrame#card QLabel, QFrame#card QCheckBox {{ background: transparent; }}
QFrame#hline {{ background: {c['border']}; max-height: 1px; min-height: 1px; border: none; }}
QLabel#section {{ color: {c['muted']}; font-weight: 700; font-size: 9pt; }}
QLabel#h2 {{ font-size: 11.5pt; font-weight: 700; }}
QLabel#bold {{ font-weight: 700; }}
QLabel#muted {{ color: {c['muted']}; font-size: 9pt; }}
QLabel#subtle {{ color: {c['subtle']}; font-size: 8.5pt; }}
QLabel#kpi {{ font-size: 16pt; font-weight: 700; }}
QLabel#kpibad {{ font-size: 16pt; font-weight: 700; color: {c['bad']}; }}
QLabel#kpi:disabled, QLabel#kpibad:disabled {{ color: {c['subtle']}; }}
QPushButton {{ background: {c['surface']}; border: 1px solid {c['border_strong']}; border-radius: 6px;
               padding: 6px 14px; }}
QPushButton:hover {{ border-color: {c['accent']}; background: {c['accent_soft']}; }}
QPushButton:disabled {{ color: {c['subtle']}; background: {c['bg']}; }}
QPushButton#accent {{ background: {c['accent']}; color: #FFFFFF; border: none; font-weight: 600; padding: 7px 18px; }}
QPushButton#accent:hover {{ background: {c['accent_hover']}; }}
QPushButton#small {{ padding: 4px 10px; font-size: 9pt; }}
QPushButton#link {{ border: none; background: transparent; color: {c['accent']}; padding: 2px 4px; font-size: 9pt; }}
QPushButton#link:hover {{ text-decoration: underline; }}
QFrame#seg {{ background: {c['bg']}; border: 1px solid {c['border_strong']}; border-radius: 7px; }}
QPushButton#segbtn {{ background: transparent; border: none; border-radius: 5px; padding: 4px 12px;
    color: {c['muted']}; font-size: 9pt; }}
QPushButton#segbtn:hover {{ color: {c['accent']}; background: transparent; }}
QPushButton#segbtn:checked {{ background: {c['accent']}; color: #FFFFFF; font-weight: 600; }}
QPushButton#segbtn:disabled {{ color: {c['subtle']}; }}
QLineEdit, QComboBox, QSpinBox {{ background: {c['surface']}; border: 1px solid {c['border_strong']};
                                  border-radius: 6px; padding: 3px 8px; min-height: 22px;
                                  selection-background-color: {c['accent_soft']}; selection-color: {c['text']}; }}
QLineEdit:disabled {{ background: {c['bg']}; color: {c['subtle']}; border-color: {c['border']}; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{ border-color: {c['accent']}; }}
QComboBox QAbstractItemView {{ background: {c['surface']}; border: 1px solid {c['border']};
                               selection-background-color: {c['accent_soft']}; selection-color: {c['text']}; }}
QFrame#cell {{ background: {c['bg']}; border: 1px solid {c['border']}; border-radius: 8px; }}
QFrame#cell[state="changed"] {{ background: {c['accent_soft']}; }}
QFrame#cell:hover, QFrame#cell[sel="true"] {{ border: 1px solid {c['accent']}; }}
QFrame#cell[sel="true"] {{ border: 2px solid {c['accent']}; }}
QFrame#cell QLineEdit {{ background: transparent; border: none; padding: 0; min-height: 20px; font-size: 11.5pt;
    color: {c['muted']}; }}
QFrame#cell[state="changed"] QLineEdit {{ color: {c['text']}; font-weight: 700; }}
QFrame#cellbox {{ background: {c['bg']}; border: none; border-radius: 10px; }}
QPushButton#step {{ padding: 0; min-width: 26px; max-width: 26px; min-height: 26px; max-height: 26px; }}
QLabel#sidehead {{ font-weight: 700; font-size: 10.5pt; }}
QWidget#sideinner QLabel#modetag {{ background: {c['bg']}; color: {c['muted']}; border-radius: 4px; font-size: 7.5pt; font-weight: 700; }}
QToolButton#fold {{ border: none; background: transparent; }}
QCheckBox {{ spacing: 6px; font-size: 9pt; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border: 1px solid {c['border_strong']}; border-radius: 4px;
                        background: {c['surface']}; }}
QCheckBox::indicator:checked {{ background: {c['accent']}; border-color: {c['accent']}; }}
QTabWidget::pane {{ border: none; top: -1px; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{ background: transparent; color: {c['muted']}; padding: 9px 18px; font-weight: 600;
                border: none; border-bottom: 2px solid transparent; margin-right: 2px; }}
QTabBar::tab:selected {{ color: {c['accent']}; border-bottom: 2px solid {c['accent']}; }}
QTabBar::tab:hover:!selected {{ color: {c['text']}; }}
QTreeWidget {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 6px; font-size: 10pt;
    outline: 0; }}
QTreeWidget::item {{ padding: 4px 2px; }}
QTreeWidget::item:selected {{ background: {c['accent_soft']}; color: {c['text']}; }}
QTableWidget {{ background: {c['surface']}; border: none; gridline-color: {c['border']}; font-size: 9pt;
                alternate-background-color: #FAFBFD; selection-background-color: {c['accent_soft']};
                selection-color: {c['text']}; }}
QHeaderView::section {{ background: {c['bg']}; color: {c['muted']}; border: none;
                        border-bottom: 1px solid {c['border']}; padding: 5px 8px; font-size: 9pt; font-weight: 600; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {c['border_strong']}; border-radius: 4px; min-height: 30px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: {c['border_strong']}; border-radius: 4px; min-width: 30px; margin: 2px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
QStatusBar {{ background: {c['surface']}; border-top: 1px solid {c['border']}; }}
QStatusBar QLabel {{ color: {c['muted']}; font-size: 9pt; padding: 0 8px; }}
QProgressBar {{ border: none; background: {c['border']}; border-radius: 3px; max-height: 6px; min-width: 180px; }}
QProgressBar::chunk {{ background: {c['accent']}; border-radius: 3px; }}
QMenuBar {{ background: {c['surface']}; border-bottom: 1px solid {c['border']}; }}
QMenuBar::item:selected {{ background: {c['accent_soft']}; }}
QMenu {{ background: {c['surface']}; border: 1px solid {c['border']}; padding: 4px; }}
QMenu::item {{ padding: 6px 20px; border-radius: 4px; }}
QMenu::item:selected {{ background: {c['accent_soft']}; }}
QToolTip {{ background: {c['header']}; color: #FFFFFF; border: none; padding: 5px 8px; }}
QDialog {{ background: {c['surface']}; }}
QPlainTextEdit {{ background: {c['surface']}; border: none; font-family: "DejaVu Sans Mono", "Consolas", monospace; }}
"""


def _fmt(v: float, nd: int) -> str:
    s = f"{v:.{nd}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _decimals(lo: float, hi: float) -> int:
    span = abs(hi - lo)
    return 1 if span >= 20 else (2 if span >= 1 else 3)


def _load_recent() -> Dict[str, Any]:
    try:
        return json.loads(RECENT_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_recent(d: Dict[str, Any]) -> None:
    try:
        RECENT_FILE.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="Vmin Studio (4단계 활용 GUI)")
    ap.add_argument("--config", help="node/cell/PDK (예: 8nm/HD/LPP_v1.1) 또는 설정 json. 그 02_train 모델을 연다")
    ap.add_argument("--work", help="내 모델을 찾을 작업 폴더 (기본: 현재 폴더)")
    ap.add_argument("--model", nargs="*", default=[], help="model.pkl 경로 (여러 개)")
    ap.add_argument("--vop-step", type=float, default=0.005, help="Vmin 계산용 Vop 격자 간격 V (기본 0.005)")
    ap.add_argument("--scale", type=float, default=None, help="화면 배율 (예: 1.25). 글자가 너무 작거나 클 때")
    ap.add_argument("--no-cache", action="store_true",
                    help="GP 행렬 캐시(model.pkl 옆 studio_cache/)를 쓰지도 만들지도 않음")
    ap.add_argument("--device", choices=["auto", "cpu", "cuda"], default=None,
                    help="계산 장치. auto(기본) = torch + CUDA GPU 가 있으면 GPU, 없으면 CPU")
    ap.add_argument("--bench", action="store_true",
                    help="화면 없이 계산 시간만 재서 출력 (모델 열기 / 현재 조건 / Contour 25×25 / sweep)")
    a = ap.parse_args(argv)
    if a.device:
        os.environ["VMINKIT_DEVICE"] = a.device
    if a.bench:
        from core.studio_engine import discover_models
        ps = (discover_models(a.config) if a.config else []) + [Path(p) for p in a.model]
        if not ps:
            raise SystemExit("--bench 는 --config 또는 --model 이 필요합니다")
        bench(ps, cache=not a.no_cache, vop_step=a.vop_step, config=a.config)
        return

    if a.scale:
        os.environ["QT_SCALE_FACTOR"] = str(a.scale)
    os.environ.setdefault("QT_API", "pyside6")
    try:
        from PySide6 import QtWidgets  # noqa: F401
    except ImportError as ex:
        raise SystemExit(f"PySide6 를 불러오지 못했습니다 ({ex}).\n"
                         "  Python 3.8: pip install \"PySide6<6.7\"   (6.6.x, glibc 2.28 이상 리눅스 필요)\n"
                         "  libEGL / libxkbcommon 등이 없다는 오류면 OS 의 Qt 의존 라이브러리가 필요합니다.")
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
                                                 or os.environ.get("QT_QPA_PLATFORM")):
        raise SystemExit("화면(DISPLAY)이 없습니다. MobaXterm / ssh -X / VNC 처럼 X11 화면이 있는 곳에서 실행하세요.")

    from PySide6 import QtWidgets
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    win = StudioWindow(vop_step=a.vop_step, cache=not a.no_cache, work=a.work)
    win.show()
    paths: List[Path] = []
    from core.studio_engine import discover_models
    if a.config:
        from core.library import preferred
        paths += preferred(discover_models(a.config))      # mode 마다 하나 (_all 우선). 다 열면 같은 mode 가 겹친다
        win.set_node_config(a.config)
        if not paths:
            print(f"[주의] {a.config} 의 학습 모델을 현재 폴더({Path.cwd()})에서 못 찾았습니다. 화면에서 고르세요.")
    paths += [Path(p) for p in a.model]
    if paths:
        from PySide6 import QtCore
        QtCore.QTimer.singleShot(150, lambda: win.load_models(paths))
    sys.exit(app.exec())


def _smooth_linear(D, sigma: float):
    """가우시안 smoothing (축마다). 가장자리는 홀수 반사(2·끝값 − 안쪽 값)로 채워 직선(평면) 추세는 그대로 둔다
    → 사선 등고선이 가장자리에서 휘지 않는다."""
    import numpy as np
    r = max(1, int(np.ceil(3 * sigma)))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    out = np.asarray(D, float)
    for axis in (0, 1):
        A = np.moveaxis(out, axis, 0)
        n = len(A)
        rr = min(r, n - 1)
        lo = 2 * A[0] - A[1:rr + 1][::-1]
        hi = 2 * A[-1] - A[-rr - 1:-1][::-1]
        P = np.concatenate([lo, A, hi])
        kk = k[r - rr:r + rr + 1] / k[r - rr:r + rr + 1].sum()
        S = sum(kk[j] * P[j:j + n] for j in range(len(kk)))
        out = np.moveaxis(S, 0, axis)
    return out


def _display_field(xs, ys, V, vb, up: int = 4, pad: float = 0.05, extrap=None, sigma: float = 1.5):
    """Contour 그림용 값. 계산값(V)은 그대로 두고 그리기만:
    1) Vop 범위 밖은 [하한 - pad, 상한 + pad] 로 부드럽게(tanh) 누른다. 2.0 V 같은 외삽값이나 'fail' 을 그대로 두면 이웃 격자점과
       선형 보간할 때 0.6 → 0.8 V 색 띠가 한 칸의 몇 % 안에 몰려 목표선 바로 옆에 fail 색이 붙어 보인다.
    2) 추정 못 한 점(NaN)은 이웃 값의 평균으로 메운다 (경계값 고정한 Laplace 반복) → 빈칸 없이 주변과 이어짐.
    3) 외삽 칸(extrap: 학습 범위 밖 축, 또는 Vop 범위 밖 값)만 살짝 smoothing. 외삽 GP 의 잔물결로 등고선이
       쭈글쭈글해지는 것을 줄인다. 계산값이 있는 범위 안 칸은 그대로 (경계에서 바깥으로 갈수록 0 → 1 로 섞음).
    4) 격자를 up 배로 촘촘히 해 bicubic 보간 (격자점 값은 그대로) → 매끈한 경계."""
    import numpy as np
    from scipy.interpolate import RectBivariateSpline
    lo, hi = vb[0] - pad, vb[1] + pad
    # Vop 범위 밖은 tanh 로 부드럽게 눌러 [하한 - pad, 상한 + pad] 안에 넣는다 (범위 안 값은 그대로).
    # 예전처럼 딱 잘라(clip) 평평한 고원을 만들면 고원 가장자리에서 cubic 보간이 출렁여 등고선이 꺾여 보였다.
    D = np.asarray(V, float).copy()
    with np.errstate(invalid="ignore"):
        up_, dn_ = D > vb[1], D < vb[0]
    D[up_] = vb[1] + pad * np.tanh((D[up_] - vb[1]) / pad)
    D[dn_] = vb[0] - pad * np.tanh((vb[0] - D[dn_]) / pad)
    nan = np.isnan(D)
    if nan.all():
        D = np.full(D.shape, hi)
    elif nan.any():
        D[nan] = hi
        for _ in range(400):
            P = np.pad(D, 1, mode="edge")
            D[nan] = ((P[:-2, 1:-1] + P[2:, 1:-1] + P[1:-1, :-2] + P[1:-1, 2:]) / 4.0)[nan]
    if len(xs) < 4 or len(ys) < 4:
        return np.asarray(xs), np.asarray(ys), D
    M = np.zeros(D.shape, bool) if extrap is None else np.asarray(extrap, bool).reshape(D.shape).copy()
    with np.errstate(invalid="ignore"):
        M |= (np.asarray(V, float) > vb[1] + 1e-9) | (np.asarray(V, float) < vb[0] - 1e-9) | nan
    if M.any() and not M.all() and sigma > 0:
        from scipy.ndimage import distance_transform_edt
        w = np.clip(distance_transform_edt(M) / 2.0, 0.0, 1.0)     # 범위 안 0, 한 칸 밖 0.5, 두 칸 밖부터 1
        D = (1 - w) * D + w * _smooth_linear(D, sigma)
    fx = np.linspace(xs[0], xs[-1], (len(xs) - 1) * up + 1)
    fy = np.linspace(ys[0], ys[-1], (len(ys) - 1) * up + 1)
    F = RectBivariateSpline(ys, xs, D, kx=3, ky=3, s=0)(fy, fx)
    return fx, fy, np.clip(F, lo, hi)


def bench(paths: List[Path], cache: bool = True, vop_step: float = 0.005,
          config: Optional[str] = None) -> Dict[str, float]:
    """화면 없이 GUI 와 같은 계산의 시간을 잰다 (속도 문제를 알려 줄 때 이 출력을 붙여 주세요)."""
    import time

    import numpy as np

    from core import accel
    from core.studio_engine import Engine, find_corners, load_corners, load_model
    print(f"계산 장치: {accel.describe()}")
    eng = Engine(vop_step=vop_step)
    out: Dict[str, float] = {}
    t = time.time()
    for p in paths:
        t1 = time.time()
        s = load_model(p, cache=cache)
        eng.add(s)
        print(f"  열기 {s.name}: {time.time() - t1:.2f} s  (train {len(s.surr.x_train):,}행)")
    out["load"] = time.time() - t
    cond = {a: eng.default_value(a) for a in eng.axes()}
    z = eng.default_z() or 6.0
    sets: Dict[str, Any] = {}
    from core.studio_engine import corners_per_temperature
    for cp in find_corners([s.path for s in eng.slots.values()], corners_per_temperature(config)):
        d = load_corners(cp)
        sets[f"{d['mode']}@{d.get('temperature_C')}"] = d

    def run(name, fn):
        fn()                                   # 첫 호출(준비) 은 빼고
        t0 = time.time()
        fn()
        out[name] = time.time() - t0
        print(f"  {name:<24s} {out[name]:6.2f} s")
    run("현재 조건 (곡선+불확도)", lambda: [eng.curves(s, cond, z) for s in eng.slots.values()])
    if sets:
        run("corner 표", lambda: eng.corner_vmin(cond, sets, 0.0, z))
    xa, ya = ([a for a in ("cn", "pu") if a in cond] + list(cond))[:2]
    xs = np.linspace(*eng.axis_range(xa), 25)
    ys = np.linspace(*eng.axis_range(ya), 25)
    run(f"Contour 25x25 ({xa}, {ya})", lambda: eng.plane(cond, xa, xs, ya, ys, z))
    run(f"단일축 81점 ({xa})", lambda: eng.sweep(cond, xa, np.linspace(*eng.axis_range(xa), 81), z))
    run("민감도", lambda: eng.required_change(cond, z, sum(eng.vop_bounds()) / 2))
    return out


def _mpl_setup(font: Optional[str]) -> None:
    import logging

    import matplotlib as mpl
    os.environ.setdefault("QT_API", "pyside6")
    mpl.use("QtAgg")
    from matplotlib import font_manager
    logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)
    names = {f.name for f in font_manager.fontManager.ttflist}
    fam = next((f for f in FONT_CANDIDATES if f in names), None)
    mpl.rcParams.update({
        "font.size": 9, "axes.titlesize": 10, "axes.titleweight": "bold", "axes.labelsize": 9,
        "axes.edgecolor": C["border_strong"], "axes.labelcolor": C["muted"], "axes.titlecolor": C["text"],
        "xtick.color": C["muted"], "ytick.color": C["muted"], "axes.grid": True, "grid.color": "#ECEFF4",
        "grid.linewidth": 0.8, "axes.spines.top": False, "axes.spines.right": False,
        "legend.frameon": False, "legend.fontsize": 8, "figure.facecolor": C["surface"],
        "axes.facecolor": C["surface"], "savefig.facecolor": "white", "axes.unicode_minus": False,
        "axes.axisbelow": True,
    })
    if fam:
        mpl.rcParams["font.family"] = [fam, "DejaVu Sans"]


# ---------------------------------------------------------------------------
# 화면
# ---------------------------------------------------------------------------
try:
    from PySide6 import QtCore, QtGui, QtWidgets
    from PySide6.QtCore import Qt
    _QT = True
except ImportError:  # 화면 없이 batch_predict 등만 쓰는 시험을 위해
    _QT = False

if _QT:
    QW = QtWidgets

    def _lab(text: str = "", name: str = "", wrap: bool = False) -> "QW.QLabel":
        w = QW.QLabel(text)
        if name:
            w.setObjectName(name)
        if wrap:
            w.setWordWrap(True)
        return w

    def _btn(text: str, cb: Callable, name: str = "") -> "QW.QPushButton":
        b = QW.QPushButton(text)
        if name:
            b.setObjectName(name)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(lambda *_: cb())
        return b

    def _hline() -> "QW.QFrame":
        f = QW.QFrame()
        f.setObjectName("hline")
        return f

    def _card(margins=(16, 12, 16, 12), spacing: int = 6):
        f = QW.QFrame()
        f.setObjectName("card")
        lay = QW.QVBoxLayout(f)
        lay.setContentsMargins(*margins)
        lay.setSpacing(spacing)
        return f, lay

    def _repolish(w) -> None:
        w.style().unpolish(w)
        w.style().polish(w)

    class Canvas(QW.QWidget):
        """matplotlib 그림 한 장."""

        def __init__(self, size=(9, 4)) -> None:
            super().__init__()
            from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
            from matplotlib.figure import Figure
            self.fig = Figure(figsize=size, dpi=100, constrained_layout=True)
            self.canvas = FigureCanvasQTAgg(self.fig)
            self.canvas.setStyleSheet("background: transparent;")
            lay = QW.QVBoxLayout(self)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.addWidget(self.canvas)

        def draw(self) -> None:
            self.canvas.draw_idle()

    class AxisCombo(QW.QComboBox):
        """축 고르기: 화면에는 왼쪽 슬라이더와 같은 이름, 코드에는 축 이름(cn, pu …).
        currentText() / setCurrentText() 는 축 이름으로 주고받는다."""

        def __init__(self, axes: List[str]) -> None:
            super().__init__()
            from core.studio_engine import axis_label
            for a in axes:
                self.addItem(axis_label(a), a)
                self.setItemData(self.count() - 1, a, Qt.ItemDataRole.ToolTipRole)

        def currentText(self) -> str:  # noqa: N802
            d = self.currentData()
            return str(d) if d is not None else super().currentText()

        def setCurrentText(self, text: str) -> None:  # noqa: N802
            i = self.findData(text)
            if i >= 0:
                self.setCurrentIndex(i)
            else:
                super().setCurrentText(text)

        def block(self, axis: str, instead: str) -> None:
            """axis 항목을 고를 수 없게 한다 ('' = 모두 가능). 지금 고른 축이면 instead 로 바꾼다."""
            for i in range(self.count()):
                self.model().item(i).setEnabled(self.itemData(i) != axis)
            if axis and self.currentText() == axis and self.findData(instead) >= 0:
                self.setCurrentText(instead)

    class Track(QW.QWidget):
        """슬라이더: 기준값 눈금에서 현재 값까지만 채운다. 더블클릭 = 기준값. 휠은 무시 (패널 스크롤 중 값이 바뀌지 않게)."""
        moved = QtCore.Signal(float)

        def __init__(self, knob: float = 6.5, thick: float = 4, height: int = 24, live: bool = True) -> None:
            super().__init__()
            self.knob, self.thick, self.live = knob, thick, live
            self.lo, self.hi, self.base, self.v = 0.0, 1.0, 0.0, 0.0
            self.setFixedHeight(height)
            self.setMinimumWidth(40)
            self.setSizePolicy(QW.QSizePolicy.Policy.Expanding, QW.QSizePolicy.Policy.Fixed)
            if live:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        def set_state(self, lo: float, hi: float, base: float, v: float) -> None:
            self.lo, self.hi, self.base, self.v = lo, hi, base, v
            self.update()

        def _x(self, v: float) -> float:
            m = self.knob + 2
            t = (min(max(v, self.lo), self.hi) - self.lo) / ((self.hi - self.lo) or 1.0)
            return m + (self.width() - 2 * m) * t

        def _move(self, ev) -> None:
            m = self.knob + 2
            t = (ev.position().x() - m) / max(1.0, self.width() - 2 * m)
            self.moved.emit(self.lo + (self.hi - self.lo) * min(1.0, max(0.0, t)))

        def mousePressEvent(self, ev) -> None:  # noqa: N802
            if ev.button() == Qt.MouseButton.LeftButton:
                self._move(ev)

        def mouseMoveEvent(self, ev) -> None:  # noqa: N802
            if ev.buttons() & Qt.MouseButton.LeftButton:
                self._move(ev)

        def mouseDoubleClickEvent(self, _ev) -> None:  # noqa: N802
            self.moved.emit(self.base)

        def paintEvent(self, _ev) -> None:  # noqa: N802
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            y, h = self.height() / 2.0, self.thick
            col = QtGui.QColor(C["accent"] if self.isEnabled() else C["border_strong"])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QtGui.QColor(C["border"]))
            x0, x1 = self._x(self.lo), self._x(self.hi)
            p.drawRoundedRect(QtCore.QRectF(x0, y - h / 2, x1 - x0, h), h / 2, h / 2)
            a, b = sorted((self._x(self.base), self._x(self.v)))
            p.setBrush(col)
            p.drawRect(QtCore.QRectF(a, y - h / 2, b - a, h))
            p.setBrush(QtGui.QColor(C["subtle"]))
            p.drawRect(QtCore.QRectF(self._x(self.base) - 0.75, y - h / 2 - 3, 1.5, h + 6))
            if self.live:
                p.setBrush(QtGui.QColor("#FFFFFF"))
                p.setPen(QtGui.QPen(col, 2))
                p.drawEllipse(QtCore.QPointF(self._x(self.v), y), self.knob, self.knob)
            p.end()

    class ResetButton(QW.QAbstractButton):
        """기준값으로 되돌리는 화살표 (글꼴에 따라 깨지지 않게 직접 그린다)."""
        def __init__(self) -> None:
            super().__init__()
            self.setFixedSize(16, 22)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            pol = self.sizePolicy()
            pol.setRetainSizeWhenHidden(True)
            self.setSizePolicy(pol)

        def paintEvent(self, _ev) -> None:  # noqa: N802
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            col = QtGui.QColor(C["accent_hover"] if self.underMouse() else C["accent"])
            p.setPen(QtGui.QPen(col, 1.6))
            p.drawArc(QtCore.QRectF(3, 6, 10, 10), 120 * 16, -290 * 16)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(2.0, 7.6), QtCore.QPointF(6.8, 3.4),
                                           QtCore.QPointF(7.4, 9.2)]))
            p.end()

    class AxisCtl(QW.QFrame):
        """값 하나 (입력칸 + 범위 막대). changed = 사용자가 바꿈, updated = 화면 값이 바뀜 (코드가 바꾼 경우 포함)."""
        changed = QtCore.Signal(str, float)
        updated = QtCore.Signal()
        signed = False

        def __init__(self, name: str, title: str, lo: float, hi: float, base: float, unit: str) -> None:
            super().__init__()
            self.name, self.title, self.lo, self.hi, self.base, self.unit = name, title, lo, hi, base, unit
            self.nd = _decimals(lo, hi)
            self.step = 1.0 if unit in ("mV", "%") else 0.01
            self.value = base
            self.edit = QW.QLineEdit()
            self.edit.editingFinished.connect(self._on_edit)
            self.edit.installEventFilter(self)

        @property
        def is_changed(self) -> bool:
            return abs(self.value - round(self.base, self.nd)) > 1e-12

        def text(self) -> str:
            t = _fmt(self.value, self.nd)
            return "+" + t if self.signed and self.unit == "mV" and self.value > 0 else t

        def range_text(self) -> str:
            u = f" {self.unit}" if self.unit in ("mV", "%") else ""
            rng = f"{_fmt(self.lo, self.nd)} … {_fmt(self.hi, self.nd)}{u}"
            return f"범위 {rng}"

        def eventFilter(self, obj, ev) -> bool:  # noqa: N802
            if obj is self.edit and ev.type() == QtCore.QEvent.Type.KeyPress and \
                    ev.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                self.nudge(1 if ev.key() == Qt.Key.Key_Up else -1)
                return True
            return super().eventFilter(obj, ev)

        def nudge(self, d: int) -> None:
            self.set_value(self.value + d * self.step)

        def reset(self) -> None:
            self.set_value(self.base)

        def set_value(self, v: float, emit: bool = True) -> None:
            self.value = round(float(v), self.nd)
            self.show_state()
            if emit:
                self.changed.emit(self.name, self.value)

        def slide(self, v: float) -> None:
            """슬라이더 값. 끝에서 반올림 때문에 학습 범위를 넘지 않게 안쪽으로 자른다."""
            q = 10.0 ** self.nd
            self.set_value(min(max(v, math.ceil(self.lo * q - 1e-6) / q), math.floor(self.hi * q + 1e-6) / q))

        def show_state(self) -> None:
            self.edit.setText(self.text())
            self.track.set_state(self.lo, self.hi, self.base, self.value)
            self._style()
            self.updated.emit()

        def commit_text(self, t: str) -> None:
            try:
                v = float(t.strip().replace("−", "-"))
                if not math.isfinite(v):
                    raise ValueError
            except ValueError:
                self.show_state()
                return
            if abs(v - self.value) > 1e-12:
                self.set_value(v)
            else:
                self.show_state()

        def _on_edit(self) -> None:
            self.commit_text(self.edit.text())

    class AxisRow(AxisCtl):
        """한 줄: 이름 · R/W · 슬라이더 · 입력칸 · 단위 · 되돌리기."""
        def __init__(self, name: str, title: str, lo: float, hi: float, base: float, unit: str,
                     label: Optional[str] = None, modes: str = "", tip: str = "") -> None:
            super().__init__(name, title, lo, hi, base, unit)
            h = QW.QHBoxLayout(self)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(6)
            self.lab = _lab(label or title)
            self.lab.setMinimumWidth(42)
            h.addWidget(self.lab)
            if modes:
                m = _lab(modes, "modetag")
                m.setAlignment(Qt.AlignmentFlag.AlignCenter)
                m.setFixedSize(30, 17)
                h.addWidget(m)
            self.track = Track()
            self.track.moved.connect(self.slide)
            h.addWidget(self.track, 1)
            self.edit.setFixedWidth(58)
            self.edit.setAlignment(Qt.AlignmentFlag.AlignRight)
            h.addWidget(self.edit)
            u = _lab(unit if unit in ("mV", "%") else "", "muted")
            u.setFixedWidth(20)
            h.addWidget(u)
            self.btn = ResetButton()
            self.btn.setToolTip(f"기준값 {_fmt(base, self.nd)} 으로")
            self.btn.clicked.connect(self.reset)
            h.addWidget(self.btn)
            self.setToolTip("\n".join(x for x in (f"{title}  [{name}]", self.range_text(), tip) if x))
            self.show_state()

        def _style(self) -> None:
            self.lab.setStyleSheet("font-weight:700;" if self.is_changed else f"color:{C['muted']};")
            self.btn.setVisible(self.is_changed)

    def _sens_value(v: float, unit: str) -> str:
        return f"{v:.1f} {unit}" if unit in ("mV", "%") else f"{v:.3f}"

    class ZoneBar(QW.QWidget):
        """민감도 표의 막대: 학습 범위(회색), 목표 만족 구간(초록), 현재값(○), 필요한 이동(화살표)."""

        def __init__(self, r: Dict[str, Any]) -> None:
            super().__init__()
            self.r = r

        def paintEvent(self, _e) -> None:
            r, p = self.r, QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            w, y = self.width() - 28, self.height() / 2

            def x(d: float) -> float:
                return 14 + w * (d - r["lo"]) / max(r["hi"] - r["lo"], 1e-12)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QtGui.QColor(C["border"]))
            p.drawRect(QtCore.QRectF(14, y - 5, w, 10))
            p.setBrush(QtGui.QColor("#7CC79A"))
            for a, b in r["zones"]:
                p.drawRect(QtCore.QRectF(x(a), y - 5, max(x(b) - x(a), 2.0), 10))
            if r["need"] is not None:
                p.setPen(QtGui.QPen(QtGui.QColor(C["accent"]), 2))
                a, b = x(0.0), x(r["need"])
                k = 6 if b < a else -6
                for q in ((a, y), (b + k, y - 4), (b + k, y + 4)):
                    p.drawLine(QtCore.QPointF(*q), QtCore.QPointF(b, y))
            p.setPen(QtGui.QPen(QtGui.QColor(C["text"]), 2))
            p.setBrush(QtGui.QColor(C["surface"]))
            p.drawEllipse(QtCore.QRectF(x(0.0) - 5, y - 5, 10, 10))
            p.end()

    class AxisCell(AxisCtl):
        """PU / PG / PD 표의 한 칸. 누르면 선택되고 바로 입력할 수 있다."""
        selected = QtCore.Signal(object)
        signed = True

        def __init__(self, *a, **k) -> None:
            super().__init__(*a, **k)
            self.setObjectName("cell")
            self.setFixedHeight(48)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            v = QW.QVBoxLayout(self)
            v.setContentsMargins(6, 5, 6, 3)
            v.setSpacing(0)
            self.edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.edit.setMinimumWidth(30)
            v.addWidget(self.edit)
            self.track = Track(knob=0, thick=3, height=12, live=False)
            v.addWidget(self.track)
            self.note = ""
            self.set_selected(False)
            self.show_state()

        def _style(self) -> None:
            self.setProperty("state", "changed" if self.is_changed else "")
            self.setToolTip("\n".join(x for x in (f"{self.title}  [{self.name}]", self.range_text(), self.note) if x))
            _repolish(self)
            _repolish(self.edit)

        def set_selected(self, on: bool) -> None:
            self.setProperty("sel", "true" if on else "false")
            _repolish(self)

        def eventFilter(self, obj, ev) -> bool:  # noqa: N802
            if obj is self.edit and ev.type() == QtCore.QEvent.Type.FocusIn:
                self.selected.emit(self)
            return super().eventFilter(obj, ev)

        def mousePressEvent(self, ev) -> None:  # noqa: N802
            if ev.button() == Qt.MouseButton.LeftButton:
                self.edit.setFocus()
                self.edit.selectAll()

    class CellEditor(QW.QFrame):
        """표에서 선택한 칸을 크게: − / 입력 / + 와 슬라이더."""
        def __init__(self) -> None:
            super().__init__()
            self.setObjectName("cellbox")
            self.cell: Optional[AxisCell] = None
            v = QW.QVBoxLayout(self)
            v.setContentsMargins(12, 9, 12, 7)
            v.setSpacing(1)
            h = QW.QHBoxLayout()
            h.setSpacing(5)
            self.title = _lab("", "bold")
            h.addWidget(self.title)
            self.btn = ResetButton()
            self.btn.clicked.connect(lambda: self.cell and self.cell.reset())
            h.addWidget(self.btn)
            h.addStretch(1)
            self.edit = QW.QLineEdit()
            self.edit.setFixedWidth(62)
            self.edit.setAlignment(Qt.AlignmentFlag.AlignRight)
            self.edit.editingFinished.connect(lambda: self.cell and self.cell.commit_text(self.edit.text()))
            self.edit.installEventFilter(self)
            for w in (_btn("−", lambda: self._nudge(-1), "step"), self.edit, _btn("+", lambda: self._nudge(1), "step")):
                h.addWidget(w)
            self.unit = _lab("", "muted")
            h.addWidget(self.unit)
            v.addLayout(h)
            self.track = Track(knob=8, thick=5, height=28)
            self.track.moved.connect(lambda x: self.cell and self.cell.slide(x))
            v.addWidget(self.track)
            h = QW.QHBoxLayout()
            self.lo, self.hi = _lab("", "subtle"), _lab("", "subtle")
            h.addWidget(self.lo)
            h.addStretch(1)
            h.addWidget(self.hi)
            v.addLayout(h)

        def _nudge(self, d: int) -> None:
            if self.cell:
                self.cell.nudge(d)

        def eventFilter(self, obj, ev) -> bool:  # noqa: N802
            if obj is self.edit and ev.type() == QtCore.QEvent.Type.KeyPress and \
                    ev.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                self._nudge(1 if ev.key() == Qt.Key.Key_Up else -1)
                return True
            return super().eventFilter(obj, ev)

        def bind(self, cell: "AxisCell") -> None:
            if self.cell is not None and self.cell is not cell:
                self.cell.set_selected(False)
            self.cell = cell
            cell.set_selected(True)
            self.title.setText(cell.title)
            self.unit.setText(cell.unit if cell.unit == "mV" else "")
            self.lo.setText(_fmt(cell.lo, cell.nd))
            self.hi.setText(_fmt(cell.hi, cell.nd))
            self.sync()

        def sync(self) -> None:
            c = self.cell
            if c is None:
                return
            self.edit.setText(c.text())
            self.track.set_state(c.lo, c.hi, c.base, c.value)
            self.btn.setVisible(c.is_changed)

    class Fold(QW.QWidget):
        """접는 묶음: 제목 줄에 요약, 누르면 펼친다. 상태는 store 에 남겨 패널을 다시 만들어도 유지."""
        def __init__(self, title: str, store: Dict[str, bool], tip: str = "") -> None:
            super().__init__()
            self.key, self.store = title, store
            v = QW.QVBoxLayout(self)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(6)
            self.head = QW.QWidget()
            self.head.setCursor(Qt.CursorShape.PointingHandCursor)
            self.head.installEventFilter(self)
            h = QW.QHBoxLayout(self.head)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(6)
            t = _lab(title, "sidehead")
            t.setToolTip(tip)
            h.addWidget(t)
            h.addStretch(1)
            self.summary = _lab("", "muted")
            h.addWidget(self.summary)
            self.arrow = QW.QToolButton()
            self.arrow.setObjectName("fold")
            self.arrow.setFixedSize(16, 16)
            self.arrow.clicked.connect(self.toggle)
            h.addWidget(self.arrow)
            v.addWidget(self.head)
            self.body = QW.QWidget()
            self.lay = QW.QVBoxLayout(self.body)
            self.lay.setContentsMargins(0, 0, 0, 2)
            self.lay.setSpacing(6)
            v.addWidget(self.body)
            self._show()

        def _show(self) -> None:
            on = self.store.get(self.key, False)
            self.body.setVisible(on)
            self.arrow.setArrowType(Qt.ArrowType.UpArrow if on else Qt.ArrowType.DownArrow)

        def toggle(self) -> None:
            self.store[self.key] = not self.store.get(self.key, False)
            self._show()

        def eventFilter(self, obj, ev) -> bool:  # noqa: N802
            if obj is self.head and ev.type() == QtCore.QEvent.Type.MouseButtonRelease:
                self.toggle()
                return True
            return super().eventFilter(obj, ev)

    class StudioWindow(QW.QMainWindow):
        def __init__(self, vop_step: float = 0.005, cache: bool = True, work: Optional[str] = None) -> None:
            super().__init__()
            self.work = Path(work).expanduser().resolve() if work else Path.cwd()   # 내 모델을 찾을 작업 폴더
            self.cache = cache
            from core.studio_engine import Engine
            self.engine = Engine(vop_step=vop_step)
            self.values: Dict[str, float] = {}
            self.colors: Dict[str, str] = {}
            self.rows: Dict[str, AxisRow] = {}
            self.jobs: "queue.Queue[tuple]" = queue.Queue()
            self.busy = False
            self.dirty = {"sweep": True, "map": True, "sens": True}
            self.last: Dict[str, Any] = {}
            self.yield_state: Optional[Dict[str, Any]] = None
            self.per_temp = False      # 설정 corners.per_temperature: 온도별 corners.json (기본: 25°C 하나)
            self.corner_sets: Dict[str, Dict[str, Any]] = {}   # mode ('read', 'write', '*') → corners.json
            self.improve = 0.0
            self.basis = "tt"                                  # 'tt' | 'worst' (현재 조건·sweep·Contour 탭 공통)
            self.basis_btns: List[tuple] = []
            from core.studio_engine import AGING_KEYS
            self.eol_on = False                                # T0 / EOL (현재 조건·단일축·Contour 탭 공통)
            self.eol = {k: 0.0 for k in AGING_KEYS + ("gb",)}  # EOL 열화량 + Guard band (mV)
            self.eol_btns: List[tuple] = []
            self.pending = False
            self.folds: Dict[str, bool] = {}                   # 접는 묶음 제목 → 펼침
            self.sel_cell = ""                                 # 표에서 선택한 칸 이름
            self.pair_rows: Dict[str, tuple] = {}              # 공통 축 → (PG row, PD row)

            fams = set(QtGui.QFontDatabase.families())
            self.family = next((f for f in FONT_CANDIDATES if f in fams), QW.QApplication.font().family())
            QW.QApplication.instance().setStyle("Fusion")
            self.setStyleSheet(qss(self.family))
            _mpl_setup(self.family)

            self.setWindowTitle("Vmin Studio")
            self.resize(1440, 900)
            self.setMinimumSize(1120, 720)
            self._menu()
            self._layout()

            self.t_refresh = self._timer(80, True, self.refresh)
            self.t_auto = self._timer(450, True, self._auto_tabs)
            self.t_poll = self._timer(50, False, self._poll)
            self.t_poll.start()
            self.t_tick = self._timer(1000, False, self._tick)
            self.t_tick.start()
            # 모델 / correction.pkl / corners.json 이 바뀌면 (재학습 등) 자동으로 다시 불러온다
            self._watch: Dict[str, Any] = {}
            self._watch_pending: Dict[str, Any] = {}
            self.t_watch = self._timer(3000, False, self._check_files)
            self.t_watch.start()
            self._rebuild()

        def _timer(self, ms: int, single: bool, fn: Callable) -> "QtCore.QTimer":
            t = QtCore.QTimer(self)
            t.setInterval(ms)
            t.setSingleShot(single)
            t.timeout.connect(lambda: fn())
            return t

        # -- 뼈대 -----------------------------------------------------------------
        def _menu(self) -> None:
            mb = self.menuBar()
            fm = mb.addMenu("파일")
            fm.addAction("모델 고르기…", self.open_library, QtGui.QKeySequence("Ctrl+O"))
            fm.addAction("model.pkl 직접 추가…", self.open_models)
            fm.addAction("설정 JSON 에서 모델 찾기…", self.open_config)
            fm.addSeparator()
            fm.addAction("조건 저장…", self.save_condition, QtGui.QKeySequence("Ctrl+S"))
            fm.addAction("조건 불러오기…", self.load_condition)
            fm.addAction("조건 복사", self.copy_condition)
            fm.addSeparator()
            fm.addAction("종료", self.close, QtGui.QKeySequence("Ctrl+Q"))
            hm = mb.addMenu("도움말")
            hm.addAction("사용법", self.show_help)

        def _layout(self) -> None:
            root = QW.QWidget()
            root.setObjectName("page")
            v = QW.QVBoxLayout(root)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(0)
            self.setCentralWidget(root)

            hdr = QW.QFrame()
            hdr.setObjectName("header")
            hdr.setFixedHeight(56)
            h = QW.QHBoxLayout(hdr)
            h.setContentsMargins(18, 0, 18, 0)
            h.setSpacing(10)
            logo = _lab("V", "logo")
            logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
            h.addWidget(logo)
            h.addWidget(_lab("Vmin Studio", "appname"))
            self.hdr_sub = _lab("", "hdrsub")
            h.addSpacing(6)
            h.addWidget(self.hdr_sub)
            h.addStretch(1)
            h.addWidget(_btn("모델 고르기", self.open_library, "hdrbtn"))
            v.addWidget(hdr)

            self.chipbar = QW.QFrame()
            self.chipbar.setObjectName("chipbar")
            self.chip_lay = QW.QHBoxLayout(self.chipbar)
            self.chip_lay.setContentsMargins(16, 8, 16, 8)
            self.chip_lay.setSpacing(8)
            v.addWidget(self.chipbar)

            body = QW.QHBoxLayout()
            body.setContentsMargins(0, 0, 0, 0)
            body.setSpacing(0)
            v.addLayout(body, 1)
            sidecol = QW.QFrame()
            sidecol.setObjectName("sidecol")
            sidecol.setFixedWidth(360)
            sc = QW.QVBoxLayout(sidecol)
            sc.setContentsMargins(0, 0, 0, 0)
            sc.setSpacing(0)
            self.side = QW.QScrollArea()
            self.side.setObjectName("side")
            self.side.setWidgetResizable(True)
            self.side.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            sc.addWidget(self.side, 1)
            # 왼쪽 값은 바꿔도 바로 계산하지 않는다. 아래 [계산] (Ctrl+Enter) 을 눌러야 모든 탭에 반영.
            foot = QW.QFrame()
            foot.setObjectName("sidefoot")
            fl = QW.QVBoxLayout(foot)
            fl.setContentsMargins(18, 10, 18, 12)
            fl.setSpacing(4)
            self.pending_label = _lab("", "muted")
            fr = QW.QHBoxLayout()
            fr.setSpacing(2)
            fr.addWidget(self.pending_label)
            fr.addStretch(1)
            self.cond_btns = [_btn(t, cb, "link") for t, cb in (
                ("저장", self.save_condition), ("열기", self.load_condition), ("복사", self.copy_condition))]
            for b, t in zip(self.cond_btns, ("조건을 JSON 으로 저장", "저장한 조건 불러오기", "조건을 클립보드에 복사")):
                b.setToolTip(t)
                fr.addWidget(b)
            fl.addLayout(fr)
            self.btn_apply = _btn("계산", self.apply_conditions, "accent")
            self.btn_apply.setToolTip("왼쪽 조건으로 다시 계산합니다 (Ctrl+Enter)")
            fl.addWidget(self.btn_apply)
            sc.addWidget(foot)
            body.addWidget(sidecol)
            for ks in ("Ctrl+Return", "Ctrl+Enter"):
                QtGui.QShortcut(QtGui.QKeySequence(ks), self, activated=self.apply_conditions)
            self.stack = QW.QStackedWidget()
            body.addWidget(self.stack, 1)

            sb = self.statusBar()
            sb.setSizeGripEnabled(False)
            self.status = _lab("준비")
            sb.addWidget(self.status, 1)
            self.pbar = QW.QProgressBar()
            self.pbar.setRange(0, 1000)
            self.pbar.setTextVisible(False)
            self.pbar.setVisible(False)
            sb.addPermanentWidget(self.pbar)

        def _clear_layout(self, lay) -> None:
            while lay.count():
                it = lay.takeAt(0)
                w = it.widget()
                if w is not None:
                    w.hide()
                    w.setParent(None)
                    w.deleteLater()

        # -- 모델이 바뀔 때 전체 다시 만들기 -------------------------------------------
        def _rebuild(self) -> None:
            names = list(self.engine.slots)
            for n in names:
                self.colors.setdefault(n, MODEL_COLORS[len(self.colors) % len(MODEL_COLORS)])
            self.hdr_sub.setText(self._source_text() if names else "")
            self._chips()
            while self.stack.count():
                w = self.stack.widget(0)
                self.stack.removeWidget(w)
                w.deleteLater()
            if not names:
                self.rows = {}
                self._empty()
                self._update_pending()
                return
            axes = self.engine.axes()
            self.values = {a: self.values.get(a, self.engine.default_value(a)) for a in axes}
            self._sidebar(axes)
            self._tabs(axes)
            self.dirty = {k: True for k in self.dirty}
            self.refresh()

        def _source_text(self) -> str:
            """지금 열린 모델이 어디 것인지: '추천 모델 · 8nm / HD / LPP_v1.1'."""
            from core.library import is_shared, title_of
            out = []
            for s in self.engine.slots.values():
                x = f"{'추천 모델 (공용)' if is_shared(s.path) else '내 모델'}  ·  {title_of(s.path, s.node)}"
                if x not in out:
                    out.append(x)
            return "     ".join(out) + ("     ⚠ 서로 다른 모델이 섞여 있음" if len(out) > 1 else "")

        def _chips(self) -> None:
            lay = self.chip_lay
            self._clear_layout(lay)
            self.chipbar.setVisible(bool(self.engine.slots))
            if not self.engine.slots:
                return
            titles = [s.title for s in self.engine.slots.values()]
            lay.addWidget(_lab("모델", "section"))
            lay.addSpacing(4)
            for n, s in self.engine.slots.items():
                chip = QW.QFrame()
                chip.setObjectName("chip")
                chip.setCursor(Qt.CursorShape.PointingHandCursor)
                chip.setToolTip(f"{n}\n누르면 모델 정보")
                cl = QW.QHBoxLayout(chip)
                cl.setContentsMargins(10, 3, 6, 3)
                cl.setSpacing(6)
                dot = _lab("●")
                dot.setStyleSheet(f"color:{self.colors[n]}; font-size: 11pt;")
                cl.addWidget(dot)
                t = s.title + (f"   {s.temperature:g}°C" if s.temperature is not None else "")
                cl.addWidget(_lab(t, "bold"))
                if titles.count(s.title) > 1:      # 같은 모드 모델이 둘 이상일 때만 폴더 이름으로 구분
                    cl.addWidget(_lab(n, "subtle"))
                x = _btn("✕", lambda nm=n: self.remove_model(nm), "chipx")
                x.setToolTip("이 모델 닫기")
                cl.addWidget(x)
                chip.mousePressEvent = lambda e, nm=n: self.show_model_info(nm)
                lay.addWidget(chip)
            lay.addStretch(1)
            from core.library import find_by_dir
            dirs = list(dict.fromkeys(str(find_by_dir(s.path)) for s in self.engine.slots.values()))
            pl = _lab("", "subtle")
            pl.setText(pl.fontMetrics().elidedText("  ·  ".join(dirs), Qt.TextElideMode.ElideMiddle, 560))
            pl.setToolTip("모델 폴더\n" + "\n".join(dirs))
            lay.addWidget(pl)

        def _empty(self) -> None:
            inner = QW.QWidget()
            inner.setObjectName("sideinner")
            l = QW.QVBoxLayout(inner)
            l.setContentsMargins(20, 18, 16, 18)
            l.addStretch(1)
            self.side.setWidget(inner)

            page = QW.QWidget()
            page.setObjectName("page")
            pl = QW.QVBoxLayout(page)
            pl.addStretch(2)
            row = QW.QHBoxLayout()
            row.addStretch(1)
            card, cl = _card((36, 30, 36, 30), 8)
            card.setMinimumWidth(760)
            card.setMaximumWidth(860)
            self._library_view(cl)
            row.addWidget(card)
            row.addStretch(1)
            pl.addLayout(row, 12)
            pl.addStretch(3)
            self.stack.addWidget(page)

        # -- 모델 목록 (추천 모델 / 내 모델) ---------------------------------------------
        def _library_view(self, l, done: Optional[Callable] = None) -> None:
            """node → cell → PDK 트리. 첫 화면과 [모델 고르기] 창이 같이 쓴다."""
            from core import library
            l.addWidget(_lab("사용할 모델을 고르세요", "h2"))
            tr = QW.QTreeWidget()
            tr.setHeaderLabels(["node / cell / PDK", "모델", "학습일", ""])
            tr.setMinimumHeight(330)
            tr.setAlternatingRowColors(False)
            hd = tr.header()
            hd.setStretchLastSection(True)
            tr.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            for i, w in enumerate((300, 180, 110)):
                tr.setColumnWidth(i, w)
            l.addWidget(tr, 1)

            wr = QW.QHBoxLayout()
            wr.addWidget(_lab("작업 폴더", "section"))
            cb = QW.QComboBox()
            cb.setSizeAdjustPolicy(QW.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(30)
            wr.addWidget(cb, 1)
            wr.addWidget(_btn("폴더 선택…", lambda: pick_folder(), "small"))
            wr.addWidget(_btn("새로고침", lambda: fill(), "small"))
            l.addLayout(wr)

            br = QW.QHBoxLayout()
            ob = _btn("열기", lambda: go(), "accent")
            br.addWidget(ob)
            br.addWidget(_btn("model.pkl 직접 추가", lambda: (done() if done else None, self.open_models()), "link"))
            br.addWidget(_btn("설정 JSON 에서 찾기", lambda: (done() if done else None, self.open_config()), "link"))
            br.addStretch(1)
            l.addLayout(br)
            role = Qt.ItemDataRole.UserRole

            def group(label: str, entries, empty: str, first: List[Any]) -> None:
                top = QW.QTreeWidgetItem([label])
                f = top.font(0)
                f.setBold(True)
                top.setFont(0, f)
                tr.addTopLevelItem(top)
                top.setFirstColumnSpanned(True)
                if not entries:
                    it = QW.QTreeWidgetItem([empty])
                    it.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    it.setForeground(0, QtGui.QColor(C["subtle"]))
                    top.addChild(it)
                    it.setFirstColumnSpanned(True)
                par: Dict[tuple, Any] = {}
                for e in entries:
                    p, key = top, ()
                    names = [x for x in (e.node, e.cell, e.pdk) if x]
                    for nm in names[:-1]:
                        key += (nm,)
                        if key not in par:
                            par[key] = QW.QTreeWidgetItem([nm])
                            p.addChild(par[key])
                        p = par[key]
                    it = QW.QTreeWidgetItem([names[-1], ", ".join(e.modes()), e.created[:10], "최신" if e.latest else ""])
                    it.setData(0, role, e)
                    it.setToolTip(0, str(e.dir))
                    it.setForeground(3, QtGui.QColor(C["ok"]))
                    p.addChild(it)
                    if e.latest or not e.pdk:
                        first.append(it)
                top.setExpanded(True)

            def fill() -> None:
                rec = [w for w in _load_recent().get("works", []) if Path(w).is_dir()]
                cb.blockSignals(True)
                cb.clear()
                cb.addItems(list(dict.fromkeys([str(self.work)] + rec)))
                cb.blockSignals(False)
                tr.clear()
                first: List[Any] = []
                sh = library.shared_models()
                group("추천 모델 (공용 폴더)", library.scan(sh), f"없음  ({sh})", first)
                # 작업 폴더에서 실행했으면 그 안의 work/ 를, work/ 나 그 아래를 골랐으면 그 폴더를 본다
                root = self.work / "work" if (self.work / "work").is_dir() else self.work
                group("내 모델 (작업 폴더)", library.scan(root, exclude=sh),
                      "없음", first)
                tr.expandAll()
                if first:
                    tr.setCurrentItem(first[0])
                changed()

            def cur():
                it = tr.currentItem()
                return it.data(0, role) if it is not None else None

            def changed() -> None:
                ob.setEnabled(cur() is not None and not self.busy)

            def go() -> None:
                e = cur()
                if e is not None and not self.busy:
                    if done:
                        done()
                    self.open_entry(e)

            def set_work(d: str) -> None:
                self.work = Path(d)
                self._remember_work(self.work)
                fill()

            def pick_folder() -> None:
                d = QW.QFileDialog.getExistingDirectory(self, "작업 폴더 선택 (work 폴더가 있는 곳)", str(self.work))
                if d:
                    set_work(d)
            cb.activated.connect(lambda i: set_work(cb.itemText(i)))
            tr.currentItemChanged.connect(lambda *_: changed())
            tr.itemDoubleClicked.connect(lambda *_: go())
            self.lib = {"tree": tr, "fill": fill, "go": go, "set_work": set_work, "open": ob}
            fill()

        @staticmethod
        def _remember_work(d: Path) -> None:
            rec = _load_recent()
            rec["works"] = ([str(d)] + [w for w in rec.get("works", []) if w != str(d)])[:8]
            _save_recent(rec)

        def open_library(self) -> None:
            if self.busy:
                self.set_status("계산이 끝난 뒤 다시 누르세요", "warn")
                return
            if not self.engine.slots:          # 첫 화면이 이미 목록
                self.lib["fill"]()
                return
            dlg = QW.QDialog(self)
            dlg.setWindowTitle("모델 고르기")
            dlg.resize(820, 580)
            l = QW.QVBoxLayout(dlg)
            l.setContentsMargins(24, 20, 24, 18)
            self._library_view(l, done=dlg.accept)
            dlg.show()

        def open_entry(self, e) -> None:
            """목록에서 고른 cell·PDK 로 바꾼다 (열려 있던 모델은 닫음: 섞이면 Vmin 이 두 cell 의 최댓값이 된다)."""
            from core.library import is_shared, preferred
            if not is_shared(e.dir / "02_train"):
                self._remember_work(self.work)
            cfg = e.dir / "config.json"
            self.set_node_config(cfg if cfg.is_file() else None)
            self.load_models(preferred(e.models), replace=True)

        # -- 왼쪽 패널 ------------------------------------------------------------------
        def _sidebar(self, axes: List[str]) -> None:
            from core.studio_engine import ASSIST_AXES, axis_label, axis_unit
            inner = QW.QWidget()
            inner.setObjectName("sideinner")
            l = QW.QVBoxLayout(inner)
            l.setContentsMargins(18, 14, 18, 12)
            l.setSpacing(7)

            def line() -> None:
                l.addSpacing(3)
                l.addWidget(_hline())
                l.addSpacing(3)

            self.yield_fold = Fold("수율 목표", self.folds)
            l.addWidget(self.yield_fold)
            if self.yield_state is None:
                yt = self.engine.default_yield() or {"array_mb": 128, "yield": 0.99}
                z0 = self.engine.default_z()
                self.yield_state = {"mb": _fmt(float(yt.get("array_mb", 128)), 3),
                                    "yield": _fmt(float(yt.get("yield", 0.99)) * 100, 4),
                                    "direct": "z" in yt and yt["z"] is not None,
                                    "z": _fmt(z0 if z0 is not None else 6.0, 3)}
            ys = self.yield_state
            g = QW.QGridLayout()
            g.setHorizontalSpacing(6)
            self.e_mb, self.e_yield, self.e_z = QW.QLineEdit(ys["mb"]), QW.QLineEdit(ys["yield"]), QW.QLineEdit(ys["z"])
            for i, (lab, e, unit) in enumerate((("Array", self.e_mb, "Mb"), ("Yield", self.e_yield, "%"))):
                e.setFixedWidth(76)
                e.setAlignment(Qt.AlignmentFlag.AlignRight)
                g.addWidget(_lab(lab), 0, i * 3)
                g.addWidget(e, 0, i * 3 + 1)
                g.addWidget(_lab(unit, "muted"), 0, i * 3 + 2)
            g.setColumnStretch(6, 1)
            self.yield_fold.lay.addLayout(g)
            zr = QW.QHBoxLayout()
            self.cb_z = QW.QCheckBox("z 직접 입력")
            self.cb_z.setChecked(bool(ys["direct"]))
            zr.addWidget(self.cb_z)
            self.e_z.setFixedWidth(76)
            self.e_z.setAlignment(Qt.AlignmentFlag.AlignRight)
            zr.addWidget(self.e_z)
            zr.addStretch(1)
            self.yield_fold.lay.addLayout(zr)
            self.z_label = _lab("", "muted")
            self.yield_fold.lay.addWidget(self.z_label)
            for e in (self.e_mb, self.e_yield, self.e_z):
                e.editingFinished.connect(self._mark_pending)
                e.textEdited.connect(self._mark_pending)
            self.cb_z.toggled.connect(lambda *_: (self.e_z.setEnabled(self.cb_z.isChecked()), self._mark_pending()))
            line()

            hr = QW.QHBoxLayout()
            t = _lab("공정 변수", "sidehead")
            t.setToolTip("막대 = 학습 범위, 눈금 = 기준값. 범위 밖 값도 입력 가능\n"
                         "↑/↓ = 1 mV, 0.01 step · 슬라이더 더블클릭 = 기준값")
            hr.addWidget(t)
            hr.addStretch(1)
            b = _btn("전체 기준값으로", self.reset_values, "link")
            b.setToolTip("공정 변수와 Assist 를 모두 기준값으로")
            hr.addWidget(b)
            l.addLayout(hr)
            self._axis_table(l, axes)
            assist = [a for a in axes if a in ASSIST_AXES]
            if assist:
                line()
                l.addWidget(_lab("Assist", "sidehead"))
                tips = {"nbl": "z = (μ + Vop·NBL) / σ, write 만 반영",
                        "cpl": "VDDA = Vop × (1 − CPL), write 학습값 (read 미반영)"}
                for a in assist:
                    lo, hi = self.engine.axis_range(a)
                    used = {sl.mode for sl in self.engine.slots.values() if self.engine.applies(sl, a)}
                    r = AxisRow(a, axis_label(a), lo, hi, self.engine.default_value(a), axis_unit(a),
                                label=axis_label(a).split()[0],
                                modes=" ".join(m for m, k in (("R", "read"), ("W", "write")) if k in used),
                                tip=tips.get(a, ""))
                    r.changed.connect(self._on_axis)
                    self.rows[a] = r
                    l.addWidget(r)
            line()
            self._eol_section(l, axes)
            line()
            self._corner_section(l)
            l.addStretch(1)
            self._sync_rows()
            self.side.setWidget(inner)

        def _axis_table(self, l, axes: List[str]) -> None:
            """공정 변수 표: 행 = Vt shift / Local / Mobility, 열 = PU / PG / PD. 표에 없는 축은 아래에 한 줄씩."""
            from core.studio_engine import ASSIST_AXES, PGPD_PAIRS, axis_label, axis_unit, to_pgpd
            self.rows, self.pair_rows = {}, {}
            grid = QW.QGridLayout()
            grid.setSpacing(6)
            grid.setColumnMinimumWidth(0, 60)
            self.cell_editor = CellEditor()
            cells: List[AxisCell] = []
            shown = set()

            def cell(row: int, col: int, *a) -> "AxisCell":
                c = AxisCell(*a)
                c.selected.connect(self._select_cell)
                c.updated.connect(lambda c=c: self.cell_editor.sync() if self.cell_editor.cell is c else None)
                grid.addWidget(c, row, col)
                cells.append(c)
                return c

            n = 0
            for pu, (com, sk, what, unit) in zip(("pu", "lpu", "mpu"), PGPD_PAIRS):
                has_pair = com in axes and sk in axes
                if not has_pair and pu not in axes:
                    continue
                n += 1
                grid.addWidget(_lab(f"<b>{what.split(' var')[0]}</b>" + (
                    f"<br><span style='color:{C['subtle']}'>{unit}</span>" if unit else "")), n, 0)
                if pu in axes:
                    lo, hi = self.engine.axis_range(pu)
                    c = cell(n, 1, pu, f"PU {what}", lo, hi, self.engine.default_value(pu), unit)
                    c.changed.connect(self._on_axis)
                    self.rows[pu] = c
                    shown.add(pu)
                if has_pair:
                    # NFET 계열은 PG / PD 따로만 입력 (모델 축 cn·sk 등은 (PG±PD)/2 로 바꿔 넣는다)
                    (clo, chi), (slo, shi) = self.engine.axis_range(com), self.engine.axis_range(sk)
                    base = to_pgpd(self.engine.default_value(com), self.engine.default_value(sk))
                    pair = []
                    for j, (side, b, sign) in enumerate((("PG", base[0], "+"), ("PD", base[1], "−"))):
                        c = cell(n, 2 + j, f"{com} {sign} {sk}", f"{side} {what}", clo + slo, chi + shi, b, unit)
                        c.changed.connect(lambda _n, _v, k=com: self._on_pair(k))
                        pair.append(c)
                    self.pair_rows[com] = (pair[0], pair[1])
                    shown.update((com, sk))
            if cells:
                for j, t in enumerate(("PU", "PG", "PD")):
                    h = _lab(t, "bold")
                    h.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    grid.addWidget(h, 0, j + 1)
                    grid.setColumnStretch(j + 1, 1)
                l.addLayout(grid)
                l.addWidget(self.cell_editor)
                self._select_cell(next((c for c in cells if c.name == self.sel_cell), cells[0]))
            for a in axes:
                if a in shown or a in ASSIST_AXES:
                    continue
                lo, hi = self.engine.axis_range(a)
                r = AxisRow(a, axis_label(a), lo, hi, self.engine.default_value(a), axis_unit(a))
                r.changed.connect(self._on_axis)
                self.rows[a] = r
                l.addWidget(r)

        def _select_cell(self, c: "AxisCell") -> None:
            self.sel_cell = c.name
            self.cell_editor.bind(c)

        # -- EOL ---------------------------------------------------------------------
        def _eol_section(self, l, axes: List[str]) -> None:
            """EOL 열화량 (행 = Vt shift / Local, 열 = PU / PG / PD) 과 Guard band."""
            from core.studio_engine import AGING_DEVICES
            self.eol_fold = Fold("EOL 열화", self.folds,
                                 "T0 조건에 더하는 열화량\nVt shift: + = slow\nLocal: T0 값 대비 증가율\n"
                                 "EOL 목표 Vmin = T0 목표 Vmin + Guard band")
            l.addWidget(self.eol_fold)
            g = QW.QGridLayout()
            g.setHorizontalSpacing(6)
            g.setVerticalSpacing(5)
            self.eol_edits: Dict[str, Any] = {}

            def edit(key: str, row: int, col: int) -> None:
                e = QW.QLineEdit(_fmt(self.eol[key], 2))
                e.setAlignment(Qt.AlignmentFlag.AlignRight)
                e.editingFinished.connect(lambda k=key: self._on_eol(k))
                g.addWidget(e, row, col)
                self.eol_edits[key] = e
            for j, d in enumerate(AGING_DEVICES):
                h = _lab(d, "bold")
                h.setAlignment(Qt.AlignmentFlag.AlignCenter)
                g.addWidget(h, 0, j + 1)
                g.setColumnStretch(j + 1, 1)
            for i, (kind, lab, unit, pu, com) in enumerate((("vt", "Vt shift", "mV", "pu", "cn"),
                                                            ("loc", "Local", "%", "lpu", "l_com"))):
                g.addWidget(_lab(lab), i + 1, 0)
                g.addWidget(_lab(unit, "muted"), i + 1, 4)
                for j, d in enumerate(AGING_DEVICES):
                    edit(f"{kind}_{d}", i + 1, j + 1)
                    self.eol_edits[f"{kind}_{d}"].setEnabled((pu if d == "PU" else com) in axes)
            g.addWidget(_lab("Guard band"), 3, 0)
            edit("gb", 3, 1)
            g.addWidget(_lab("mV", "muted"), 3, 2)
            self.eol_fold.lay.addLayout(g)
            self._eol_head()

        def _eol_head(self) -> None:
            v = self.eol
            t = []
            for kind, lab in (("vt", "Vt"), ("loc", "Local")):
                xs = [v[f"{kind}_{d}"] for d in ("PU", "PG", "PD")]
                if any(xs):
                    t.append(f"{lab} " + "/".join(_fmt(x, 2) for x in xs))
            if v["gb"]:
                t.append(f"GB {_fmt(v['gb'], 2)}")
            self.eol_fold.summary.setText(" · ".join(t) or "입력 없음")

        def _on_eol(self, key: str) -> None:
            try:
                v = float(self.eol_edits[key].text())
                if not math.isfinite(v) or (key.startswith("loc") and v <= -100) or (key == "gb" and v < 0):
                    raise ValueError
            except ValueError:
                v = self.eol[key]
                self.set_status("EOL 입력값을 확인하세요", "bad")
            self.eol_edits[key].setText(_fmt(v, 2))
            if v == self.eol[key]:
                return
            self.eol[key] = v
            self._eol_head()
            self.set_status("")
            if self.eol_on:
                self._mark_pending()
                self._mark_eol_stale()

        def _eol_toggle(self, row) -> None:
            """[T0 | EOL] 버튼. 탭마다 하나씩 있고 서로 같이 움직인다."""
            _l, _b, btns = self._segment(row, "시점", (("t0", "T0"), ("eol", "EOL")),
                                         lambda k: self.set_eol(k == "eol"))
            btns[1].setToolTip("EOL: T0 조건 + EOL 열화, 목표 Vmin = T0 목표 + Guard band")
            self.eol_btns.append(tuple(btns))
            self._sync_eol()

        def _sync_eol(self) -> None:
            alive = []
            for b0, b1 in self.eol_btns:
                try:
                    b0.setChecked(not self.eol_on)
                    b1.setChecked(self.eol_on)
                    alive.append((b0, b1))
                except RuntimeError:       # 화면을 다시 만들며 지워진 버튼
                    pass
            self.eol_btns = alive

        def set_eol(self, on: bool) -> None:
            changed = on != self.eol_on
            self.eol_on = on
            self._sync_eol()
            if on and not any(self.eol.values()):      # 아직 열화량을 안 넣음 → 입력칸을 펼쳐 준다
                if not self.folds.get(self.eol_fold.key, False):
                    self.eol_fold.toggle()
                QW.QApplication.processEvents(QtCore.QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
                self.side.ensureWidgetVisible(self.eol_fold)
                self.eol_edits["vt_PU"].setFocus()
                self.eol_edits["vt_PU"].selectAll()
                self.set_status("왼쪽 EOL 열화에 Vt shift, Local, Guard band 를 입력하세요", "warn")
            if changed:
                self._mark_pending()
                self._mark_eol_stale()

        def _mark_eol_stale(self) -> None:
            """EOL 을 쓰는 단일축 / Contour 만 '조건 변경됨' (Assist, 민감도는 T0 그대로)."""
            self.dirty["sweep"] = True
            self._mark_map_stale()
            if "sweep" in self.last:
                self.sw_result.setText("조건 변경됨")
                self.sw_result.setVisible(True)
                self.sw_result.setStyleSheet(f"color:{C['warn']}; font-weight:600;")

        def _eol(self) -> Optional[Dict[str, Any]]:
            """EOL 분석이면 {"aging": 열화량, "gb": Guard band (V)}, T0 면 None."""
            if not self.eol_on:
                return None
            return {"aging": {k: v for k, v in self.eol.items() if k != "gb"}, "gb": self.eol["gb"] / 1e3}

        @staticmethod
        def _eol_info(eol: Optional[Dict[str, Any]]) -> Dict[str, Any]:
            """CSV 조건 표에 넣는 EOL 입력값."""
            if eol is None:
                return {"시점": "T0"}
            out: Dict[str, Any] = {"시점": "EOL"}
            for k, v in eol["aging"].items():
                kind, d = k.split("_")
                out[f"EOL {d} " + ("Vt shift (mV)" if kind == "vt" else "Local 증가 (%)")] = v
            out["Guard band (mV)"] = round(eol["gb"] * 1e3, 6)
            return out

        def _corner_section(self, l) -> None:
            self.corner_fold = Fold("Global corner", self.folds,
                                    "corners.json: TT 대비 Vtsat shift (cn · sk · pu)\n"
                                    "Worst corner: Read FSG / Write SFG\n"
                                    "Global 개선 %: corner 를 TT 쪽으로 축소")
            l.addWidget(self.corner_fold)
            l = self.corner_fold.lay
            row = QW.QHBoxLayout()
            self.corner_label = _lab("", "muted")
            self.corner_label.setWordWrap(True)
            row.addWidget(self.corner_label, 1)
            row.addWidget(_btn("열기…", self.open_corners, "small"))
            l.addLayout(row)
            row = QW.QHBoxLayout()
            row.addWidget(_lab("Global 개선"))
            self.e_improve = QW.QLineEdit(_fmt(self.improve, 2))
            self.e_improve.setFixedWidth(64)
            self.e_improve.setAlignment(Qt.AlignmentFlag.AlignRight)
            self.e_improve.editingFinished.connect(self._on_improve)
            row.addWidget(self.e_improve)
            row.addWidget(_lab("%", "muted"))
            row.addStretch(1)
            l.addLayout(row)
            # signoff corner 보정 (00d_corner_mc/<mode>/correction.pkl). model.pkl 은 그대로라 보정 전/후를 바꿔 볼 수 있다.
            # 보정 파일이 없어도 항상 보이고, 못 쓰면 비활성 + 이유.
            withc = [sl for sl in self.engine.slots.values() if sl.corr is not None]
            row = QW.QHBoxLayout()
            row.addWidget(_lab("MC corner 보정"))
            self.cb_corr = QW.QComboBox()
            self.corr_keys = ["worst", "on", "off"]
            self.cb_corr.addItems(["Worst (보정 전/후 중 높은 Vmin)", "보정 후", "보정 전"])
            self.cb_corr.setCurrentIndex(self.corr_keys.index(self.engine.corr_mode) if withc else 2)
            self.cb_corr.setEnabled(bool(withc))
            notes = [f"{sl.title}: {sl.corr_note or '보정 없음'}" for sl in self.engine.slots.values()]
            self.cb_corr.setToolTip("corner MC 잔차(μ, σ)를 GP 예측에 가산. 가중치 TT 0 → corner 1.\n"
                                    "보정 전 = model.pkl 그대로. Contour 점선 = 보정 전 목표선.\n" + "\n".join(notes))
            self.cb_corr.currentIndexChanged.connect(lambda i: self._on_corr(self.corr_keys[i]))
            row.addWidget(self.cb_corr, 1)
            l.addLayout(row)
            if any(sl.corr is not None or any(k in (sl.corr_note or "") for k in ("다른 모델", "읽지 못함"))
                   for sl in self.engine.slots.values()):
                def short(sl) -> str:
                    if sl.corr is None:
                        return "읽기 실패" if "읽지 못함" in (sl.corr_note or "") else "파일 없음"
                    names = ", ".join(getattr(k, "name", "?") for k in getattr(sl.corr, "corners", []))
                    return names + ("  ⚠ 다른 모델 기준" if "다른 모델" in (sl.corr_note or "") else "")
                st = _lab("<br>".join(f"{sl.title}: {short(sl)}" for sl in self.engine.slots.values()), "subtle",
                          wrap=True)
                st.setToolTip("\n".join(notes))
                l.addWidget(st)
            self._update_corner_label()

        def _update_corner_label(self) -> None:
            if not hasattr(self, "corner_label"):
                return
            try:
                self.corner_label.objectName()
            except RuntimeError:           # 사이드바를 다시 만드는 중
                return
            if self.corner_sets:
                lines = []
                for m, d in self.corner_sets.items():
                    t = f"  ·  {d['temperature_C']:g}°C" if d.get("temperature_C") is not None else ""
                    mode = "read·write 공통" if d["mode"] == "*" else d["mode"]
                    lines.append(f"<b>{mode}</b>{t}  ·  {', '.join(d['corners'])}")
                    for w in d.get("warnings") or []:
                        lines.append(f"<span style='color:{C['warn']}'>⚠ {w}</span>")
                from core.studio_engine import pick_corner_set
                for sl in self.engine.slots.values():
                    d = pick_corner_set(self.corner_sets, sl.mode, sl.temperature) or {}
                    tc = d.get("temperature_C")
                    if self.per_temp and sl.temperature is not None and \
                            (tc is None or abs(float(tc) - sl.temperature) > 0.5):
                        lines.append(f"<span style='color:{C['warn']}'>⚠ {sl.title} {sl.temperature:g}°C: "
                                     f"{('%g°C' % tc) if tc is not None else '온도 미상'} corner 사용</span>")
                self.corner_label.setText("<br>".join(lines))
                self.corner_label.setToolTip("\n".join(d["path"] for d in self.corner_sets.values()))
            else:
                self.corner_label.setText("corners.json 없음")
                self.corner_label.setToolTip("")
            self.e_improve.setEnabled(bool(self.corner_sets))
            self._corner_head()
            self._sync_basis()
            self._update_abs_box()

        def _corner_head(self) -> None:
            """접힌 Global corner 제목 줄의 요약. 경고가 있으면 접혀 있어도 보이게."""
            slots = list(self.engine.slots.values())
            parts = []
            if self.corner_sets:
                ts = sorted({float(d["temperature_C"]) for d in self.corner_sets.values()
                             if d.get("temperature_C") is not None})
                if ts:
                    parts.append("/".join(f"{t:g}" for t in ts) + "°C")
                if self.improve:
                    parts.append(f"개선 {_fmt(self.improve, 2)} %")
            else:
                parts.append("없음")
            if any(sl.corr is not None for sl in slots):
                parts.append({"worst": "보정 Worst", "on": "보정 후", "off": "보정 전"}[self.engine.corr_mode])
            warn = "⚠" in self.corner_label.text() or any(
                k in (sl.corr_note or "") for sl in slots for k in ("다른 모델", "읽지 못함"))
            self.corner_fold.summary.setText(("⚠ " if warn else "") + " · ".join(parts))
            self.corner_fold.summary.setStyleSheet(f"color:{C['warn']};" if warn else "")

        def _on_corr(self, mode: str) -> None:
            self.engine.corr_mode = mode
            self._corner_head()
            self._mark_pending()
            self._mark_stale_tabs()

        def _on_improve(self) -> None:
            try:
                v = min(100.0, max(0.0, float(self.e_improve.text())))
            except ValueError:
                v = self.improve
            self.e_improve.setText(_fmt(v, 2))
            if v != self.improve:
                self.improve = v
                self._corner_head()
                self._mark_pending()

        def open_corners(self) -> None:
            p, _ = QW.QFileDialog.getOpenFileName(self, "corners.json", "", "corners (*.json);;모든 파일 (*)")
            if p:
                self.set_corners([p])

        def set_corners(self, paths, quiet: bool = False) -> None:
            """corners.json 을 mode 별로 읽는다 (같은 mode 는 새 파일로 바꿈)."""
            from core.studio_engine import load_corners
            known = set(self.engine.axes())
            msgs = []
            for path in paths:
                try:
                    d = load_corners(path)
                except Exception as ex:  # noqa: BLE001
                    if not quiet:
                        QW.QMessageBox.warning(self, "Vmin Studio", f"corners.json 을 읽지 못했습니다.\n{path}\n{ex}")
                    continue
                self.corner_sets[f"{d['mode']}@{d.get('temperature_C')}"] = d
                unused = sorted({a for c in d["corners"].values() for a in c} - known)
                msgs.append(f"{d['mode']}: {Path(path).name}" + (f" (모델에 없는 축 무시: {', '.join(unused)})"
                                                                 if unused else ""))
            self._update_corner_label()
            if msgs and not quiet:
                self.set_status("corner 불러옴  " + ";  ".join(msgs), "ok")
            if msgs and self.rows and not quiet:
                self.refresh()

        # -- 기준 (TT / worst corner) ------------------------------------------------------
        def _segment(self, row, title: str, options, cb: Callable) -> tuple:
            """이름 + 이어 붙인 선택 버튼. options = ((key, 글자), ...). → (이름표, 틀, [버튼])."""
            box = QW.QFrame()
            box.setObjectName("seg")
            bl = QW.QHBoxLayout(box)
            bl.setContentsMargins(2, 2, 2, 2)
            bl.setSpacing(0)
            grp = QW.QButtonGroup(box)
            grp.setExclusive(True)
            btns = []
            for key, text in options:
                b = QW.QPushButton(text)
                b.setObjectName("segbtn")
                b.setCheckable(True)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.clicked.connect(lambda _=False, k=key: cb(k))
                b.setMinimumWidth(b.fontMetrics().horizontalAdvance(text) + 30)
                grp.addButton(b)
                bl.addWidget(b)
                btns.append(b)
            box.setSizePolicy(QW.QSizePolicy.Policy.Fixed, QW.QSizePolicy.Policy.Fixed)
            lab = _lab(title)
            row.addWidget(lab)
            row.addWidget(box)
            row.addSpacing(10)
            return lab, box, btns

        def _basis_toggle(self, row) -> List[Any]:
            """[TT | Worst corner] 버튼. 탭마다 하나씩 있고 서로 같이 움직인다. → 만든 위젯 (숨길 때 쓴다)."""
            lab, box, (bt, bw) = self._segment(row, "기준", (("tt", "TT"), ("worst", "Worst corner")), self.set_basis)
            bt.setToolTip("TT: 설정 공정 point 의 Vmin")
            self.basis_btns.append((bt, bw))
            self._sync_basis()
            return [lab, box]

        def _sync_basis(self) -> None:
            if not self.corner_sets:
                self.basis = "tt"
            alive = []
            for bt, bw in self.basis_btns:
                try:
                    bt.setChecked(self.basis == "tt")
                    bw.setChecked(self.basis == "worst")
                    bw.setEnabled(bool(self.corner_sets))
                    bw.setToolTip(
                        f"Worst corner: 공정 shift window 내 worst Vmin (Read FSG / Write SFG, "
                        f"Global 개선 {_fmt(self.improve, 2)} %)"
                        if self.corner_sets else "corners.json 이 없어 쓸 수 없습니다 (왼쪽 Global corner → 열기…)")
                    alive.append((bt, bw))
                except RuntimeError:       # 화면을 다시 만들며 지워진 버튼
                    pass
            self.basis_btns = alive

        def set_basis(self, key: str) -> None:
            if key == "worst" and not self.corner_sets:
                key = "tt"
            changed = key != self.basis
            self.basis = key
            self._sync_basis()
            if changed:                    # 계산은 각 탭의 [계산] 에서
                self._mark_pending()
                self._mark_stale_tabs()

        def _by_mode(self) -> Optional[Dict[str, Dict[str, Any]]]:
            return dict(self.corner_sets) if (self.basis == "worst" and self.corner_sets) else None

        def _basis_text(self) -> str:
            if self._by_mode() is None:
                return "TT"
            return f"worst corner (Global 개선 {_fmt(self.improve, 2)} %)"

        def _on_axis(self, a: str, v: float) -> None:
            self.values[a] = v
            self._sync_assist()
            self._mark_pending()

        def _sync_assist(self) -> None:
            """NBL / CPL 은 하나만: 한쪽을 쓰는 동안 (≠ 0) 다른 쪽 입력과 축 선택을 끈다. 0 으로 되돌리면 둘 다 가능."""
            from core.studio_engine import WRITE_ASSIST, blocked_assist
            off = blocked_assist(self.values)
            used = next((a for a in WRITE_ASSIST if a != off), "") if off else ""
            for a in WRITE_ASSIST:
                if a in self.rows:
                    self.rows[a].setEnabled(a != off)
            for name in ("sw_axis", "mp_x", "mp_y", "as_x"):
                try:
                    getattr(self, name).block(off, used)
                except (AttributeError, RuntimeError):   # 탭을 아직 안 만들었거나 다시 만드는 중
                    pass

        def _pair_sk(self, com: str) -> str:
            from core.studio_engine import PGPD_PAIRS
            return next(pp[1] for pp in PGPD_PAIRS if pp[0] == com)

        def _on_pair(self, com: str) -> None:
            """PG / PD 입력 → 모델 축 (공통, skew)."""
            from core.studio_engine import from_pgpd
            pg, pd = self.pair_rows[com]
            self.values[com], self.values[self._pair_sk(com)] = from_pgpd(pg.value, pd.value)
            self._pair_note(com)
            self._mark_pending()

        def _pair_note(self, com: str) -> None:
            """PG / PD 칸 툴팁: 모델에 실제로 들어가는 값."""
            sk = self._pair_sk(com)
            nd = _decimals(*self.engine.axis_range(com)) + 1
            for c in self.pair_rows[com]:
                c.note = f"모델 입력: {com} {_fmt(self.values[com], nd)}, {sk} {_fmt(self.values[sk], nd)}"
                c.show_state()

        def _sync_rows(self) -> None:
            """self.values → 화면의 입력칸 (PG / PD 줄 포함)."""
            from core.studio_engine import to_pgpd
            for a, r in self.rows.items():
                r.set_value(self.values[a], emit=False)
            for com, (pg, pd) in self.pair_rows.items():
                g, d = to_pgpd(self.values[com], self.values[self._pair_sk(com)])
                pg.set_value(g, emit=False)
                pd.set_value(d, emit=False)
                self._pair_note(com)
            self._sync_assist()

        def _mark_pending(self, *_a) -> None:
            """왼쪽 값이 바뀜: 계산은 하지 않고 [계산] 버튼만 강조한다 (값 표시는 바로 바뀜)."""
            if not self.rows:
                return
            self.pending = True
            self._update_pending()
            self.z_target()                # 수율 목표 요약도 바로 바뀌게

        def _update_pending(self) -> None:
            if not hasattr(self, "btn_apply"):
                return
            if self.pending:
                self.btn_apply.setText("계산   (조건 바뀜)")
                self.btn_apply.setStyleSheet(f"background:{C['warn']};")
                self.pending_label.setText("")
            else:
                self.btn_apply.setText("계산")
                self.btn_apply.setStyleSheet("")
                n = sum(c.is_changed for c in list(self.rows.values()) + [c for t in self.pair_rows.values()
                                                                          for c in t[:2]]) if self.rows else 0
                self.pending_label.setText(f"변경 {n}개" if n else "")
                self.pending_label.setToolTip("기준값과 다른 공정 변수 · Assist 수")
            try:                               # 아직 다시 계산하지 않은 값은 흐리게
                for k in getattr(self, "kpi", {}).values():
                    k["val"].setEnabled(not self.pending)
            except RuntimeError:               # 탭을 다시 만드는 중
                pass
            for b in [self.btn_apply] + self.cond_btns:
                b.setEnabled(bool(self.rows))

        def apply_conditions(self) -> None:
            if self.focusWidget() is not None and isinstance(self.focusWidget(), QW.QLineEdit):
                self.focusWidget().editingFinished.emit()      # 입력 중인 값도 반영
            self.refresh()

        def reset_values(self) -> None:
            for a in self.values:
                self.values[a] = self.engine.default_value(a)
            self._sync_rows()
            self._mark_pending()

        def cond(self) -> Dict[str, float]:
            return dict(self.values)

        def z_target(self) -> float:
            z = self._read_z()
            bad = self.z_label.text().startswith("⚠")
            self.z_label.setVisible(bad)       # z 값은 제목 줄에 있다
            src = "⚠ 입력 오류" if bad else "직접 입력" if self.cb_z.isChecked() else \
                f"{self.e_mb.text()} Mb · {self.e_yield.text()} %"
            self.yield_fold.summary.setText(f"{src} &nbsp;<b style='color:{C['accent']}'>z {z:.2f}</b>")
            self.yield_fold.summary.setStyleSheet(f"color:{C['warn']};" if bad else "")
            return z

        def _read_z(self) -> float:
            from core.studio_engine import z_from_yield
            self.yield_state = {"mb": self.e_mb.text(), "yield": self.e_yield.text(),
                                "direct": self.cb_z.isChecked(), "z": self.e_z.text()}
            self.e_z.setEnabled(self.cb_z.isChecked())
            try:
                if self.cb_z.isChecked():
                    z = float(self.e_z.text())
                    self.z_label.setText(f"z = {z:.3f}")
                    return z
                mb, y = float(self.e_mb.text()), float(self.e_yield.text()) / 100
                if not (mb > 0 and 0 < y < 1):
                    raise ValueError
                z = z_from_yield(mb, y)
                self.e_z.setText(_fmt(z, 3))
                self.z_label.setText(f"z = {z:.3f}")
                return z
            except ValueError:
                try:
                    z = float(self.e_z.text())
                except ValueError:
                    z = 6.0
                self.z_label.setText(f"⚠ 입력 오류 → z = {z:.3f} 사용")
                return z

        # -- 탭 ------------------------------------------------------------------------
        def _tabs(self, axes: List[str]) -> None:
            page = QW.QWidget()
            page.setObjectName("page")
            pl = QW.QVBoxLayout(page)
            pl.setContentsMargins(16, 10, 16, 12)
            self.tabs = QW.QTabWidget()
            self.tabs.setDocumentMode(True)
            pl.addWidget(self.tabs)
            self.stack.addWidget(page)
            for title, build in (("현재 조건 Vmin", self._build_pred), ("단일축", lambda p: self._build_sweep(p, axes)),
                                 ("Contour", lambda p: self._build_map(p, axes)),
                                 ("Assist 평가", lambda p: self._build_assist(p, axes)), ("민감도", self._build_sens),
                                 ("일괄 예측", self._build_batch)):
                t = QW.QWidget()
                t.setObjectName("tabpage")
                lay = QW.QVBoxLayout(t)
                lay.setContentsMargins(0, 12, 0, 0)
                lay.setSpacing(12)
                build(lay)
                self.tabs.addTab(t, title)
            self._sync_assist()

        def _bar(self, title: str):
            """카드 머리줄: 제목 왼쪽, 버튼 넣을 오른쪽 레이아웃."""
            row = QW.QHBoxLayout()
            row.addWidget(_lab(title, "bold"), 1)
            return row

        # ---- 예측 ----
        def _build_pred(self, lay) -> None:
            # 위 한 줄: 왼쪽 = Read / Write / Vmin, 오른쪽 = Global corner 표. 나머지 높이는 모두 Vop 곡선.
            # 창이 낮으면 곡선을 찌그러뜨리지 않고 스크롤.
            sc = QW.QScrollArea()
            sc.setWidgetResizable(True)
            sc.setFrameShape(QW.QFrame.Shape.NoFrame)
            inner = QW.QWidget()
            inner.setObjectName("tabpage")
            sc.setWidget(inner)
            lay.addWidget(sc)
            lay = QW.QVBoxLayout(inner)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(12)
            self.pred_top = QW.QHBoxLayout()
            self.pred_top.setSpacing(10)
            lay.addLayout(self.pred_top)
            card, cl = _card((14, 10, 14, 10))
            row = QW.QHBoxLayout()
            self._eol_toggle(row)
            self._basis_toggle(row)
            row.addStretch(1)
            row.addWidget(_btn("CSV 내보내기", self.save_point, "small"))
            cl.addLayout(row)
            g = QW.QGridLayout()
            g.setHorizontalSpacing(12)
            g.setVerticalSpacing(2)
            g.setColumnStretch(5, 1)
            cl.addLayout(g, 1)
            self.kpi: Dict[str, Dict[str, Any]] = {}
            # EOL 분석이면 T0 / EOL / 차이 열과 목표 Vmin, 마진 줄이 더 나온다
            self.eol_cells: List[Any] = []
            right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter

            def eol_cell(w, i: int, j: int):
                g.addWidget(w, i, j, right if j > 1 else Qt.AlignmentFlag.AlignVCenter)
                self.eol_cells.append(w)
                w.setVisible(False)
                return w
            for j, t in ((2, "T0"), (3, "EOL"), (4, "Δ")):
                eol_cell(_lab(t, "bold"), 0, j)
            names = list(self.engine.slots)
            for i, n in enumerate(names + (["__chip__"] if len(names) > 1 else [])):
                bar = QW.QFrame()
                bar.setFixedSize(3, 20)
                bar.setStyleSheet(f"background:{C['text'] if n == '__chip__' else self.colors[n]}; border:none;")
                if n == "__chip__":
                    title = "Vmin"
                else:
                    s = self.engine.slots[n]
                    title = s.title + (f"  {s.temperature:g}°C" if s.temperature is not None else "")
                k = {"val": _lab("—", "kpi"), "sub": _lab("", "muted"), "t0": eol_cell(_lab("", "kpi"), i + 1, 2),
                     "dv": eol_cell(_lab("", "bold"), i + 1, 4)}
                name = _lab(title, "bold")
                if n == "__chip__":
                    name.setToolTip("Read / Write 중 높은 값")
                for j, w in ((0, bar), (1, name), (3, k["val"]), (5, k["sub"])):
                    g.addWidget(w, i + 1, j, right if j == 3 else Qt.AlignmentFlag.AlignVCenter)
                self.kpi[n] = k
            nr = len(self.kpi) + 1
            self.pr_target = QW.QLineEdit(_fmt(round(sum(self.engine.vop_bounds()) / 2, 2), 3))
            self.pr_target.setFixedWidth(66)
            self.pr_target.setAlignment(Qt.AlignmentFlag.AlignRight)
            self.pr_target.setToolTip("T0 목표 Vmin (Guard band 포함)")
            self.pr_target.textEdited.connect(lambda *_: self._draw_margin())
            eol_cell(_lab("목표 Vmin (V)", "bold"), nr, 1)
            eol_cell(self.pr_target, nr, 2)
            self.pr_target_eol = eol_cell(_lab("", "bold"), nr, 3)
            self.pr_gb = eol_cell(_lab("", "bold"), nr, 4)
            eol_cell(_lab("마진 (mV)", "bold"), nr + 1, 1)
            self.pr_margin = (eol_cell(_lab("", "bold"), nr + 1, 2), eol_cell(_lab("", "bold"), nr + 1, 3))
            self.pred_top.addWidget(card)

            # Global corner 표 (corners.json 이 있을 때)
            self.corner_card, cl = _card((14, 10, 14, 10))
            self.corner_head = _lab("Global corner Vmin (V)", "bold")
            cl.addWidget(self.corner_head)
            self.corner_table = QW.QTableWidget()
            self.corner_table.verticalHeader().setVisible(False)
            self.corner_table.setEditTriggers(QW.QAbstractItemView.EditTrigger.NoEditTriggers)
            self.corner_table.setShowGrid(False)
            self.corner_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.corner_table.setSelectionMode(QW.QAbstractItemView.SelectionMode.NoSelection)
            cl.addWidget(self.corner_table)
            cl.addStretch(1)
            self.pred_top.addWidget(self.corner_card, 1)
            self._pred_flow()

            card, cl = _card((14, 12, 14, 8))
            row = self._bar("Vop 곡선")
            row.addWidget(_btn("곡선 CSV", self.save_curves, "small"))
            row.addWidget(_btn("그림 저장", lambda: self.save_fig(self.cv_pred.fig, "vop_curves"), "small"))
            cl.addLayout(row)
            self.cv_pred = Canvas((10, 3.6))
            self.cv_pred.setMinimumHeight(190)
            cl.addWidget(self.cv_pred, 1)
            lay.addWidget(card, 1)

        def _pred_flow(self) -> None:
            """창이 좁으면 Vmin 값과 corner 표를 위아래로 놓는다."""
            D = QW.QBoxLayout.Direction
            self.pred_top.setDirection(D.LeftToRight if self.width() >= 1360 else D.TopToBottom)

        def resizeEvent(self, ev) -> None:  # noqa: N802
            super().resizeEvent(ev)
            try:
                self._pred_flow()
            except (AttributeError, RuntimeError):      # 탭을 아직 안 만들었거나 다시 만드는 중
                pass

        def _draw_corners(self, cond: Dict[str, float], z_t: float) -> Optional[Dict[str, Any]]:
            """TT + Global corner 점의 Vmin 표 (corners.json 이 있으면 기준과 상관없이 보여 준다)."""
            import numpy as np
            if not self.corner_sets:
                self.corner_card.setVisible(False)
                self.last.pop("corner", None)
                return None
            self.corner_card.setVisible(True)
            vlo, vhi = self.engine.vop_bounds()
            r = self.engine.corner_vmin(cond, self.corner_sets, self.improve, z_t)
            self.last["corner"] = r
            names = list(self.engine.slots)
            t = self.corner_table
            # 가로 = TT + corner + Worst, 세로 = 모드 (+ Vmin = read / write 중 큰 값). 모드마다 자기 온도의 corner 파일.
            from core.studio_engine import pick_corner_set
            vfmt = lambda v: ("fail" if not np.isfinite(v) else (f"≤{vlo:.2f}" if v <= vlo + 1e-9 else f"{v:.3f}"))
            rows = []
            wv = []
            for n in names:
                sl = self.engine.slots[n]
                cs = pick_corner_set(self.corner_sets, sl.mode, sl.temperature) or {}
                t_c = cs.get("temperature_C")
                wc = r["worst_of"][n]
                w = r["vmin"][n][r["names"].index(wc)]
                wv.append(np.inf if np.isnan(w) else w)
                rows.append((sl.title + (f"  {t_c:g}°C" if t_c is not None else ""), list(r["vmin"][n]),
                             (wc, w), r["names"].index(wc)))
            if len(names) > 1:
                chip_w = max(wv)
                rows.append(("Vmin", list(r["chip"]),
                             ("", chip_w if np.isfinite(chip_w) else np.nan), None))
            heads = ["", *r["names"], "Worst"]
            t.setColumnCount(len(heads))
            t.setRowCount(len(rows))
            t.setHorizontalHeaderLabels(heads)
            for i, (lab, vals, (wc, w), mj) in enumerate(rows):
                last = i == len(rows) - 1 and len(names) > 1
                cells = [lab] + [vfmt(v) for v in vals] + [(f"{wc}  " if wc else "") + vfmt(w)]
                for j, tx in enumerate(cells):
                    it = QW.QTableWidgetItem(tx)
                    it.setTextAlignment(int((Qt.AlignmentFlag.AlignLeft if j == 0 else Qt.AlignmentFlag.AlignCenter)
                                            | Qt.AlignmentFlag.AlignVCenter))
                    f = it.font()
                    if (mj is not None and j - 1 == mj) or j == len(cells) - 1:   # 지정 worst corner / Worst 열
                        it.setForeground(QtGui.QColor(C["warn"]))
                        f.setBold(True)
                    if j == len(cells) - 1:
                        it.setBackground(QtGui.QColor(C["warn_soft"]))
                    if last:
                        f.setBold(True)
                    it.setFont(f)
                    t.setItem(i, j, it)
            hd = t.horizontalHeader()
            hd.setStretchLastSection(False)
            hd.setSectionResizeMode(0, QW.QHeaderView.ResizeMode.ResizeToContents)
            for j in range(1, len(heads)):
                hd.setSectionResizeMode(j, QW.QHeaderView.ResizeMode.Stretch)   # 값 칸은 모두 같은 폭
            t.resizeRowsToContents()
            hh = max(hd.height(), hd.sizeHint().height())
            t.setFixedHeight(hh + t.verticalHeader().length() + 2 * t.frameWidth() + 4)
            self.corner_head.setText("Global corner Vmin (V)" + ("  ·  EOL" if self.eol_on else "") + (f"  ·  개선 {_fmt(self.improve, 2)} %" if self.improve
                                                                else ""))
            return r

        def _pred_points(self, cond: Dict[str, float], cr: Optional[Dict[str, Any]]) -> Dict[str, tuple]:
            """모델마다 곡선을 그릴 점: TT 기준이면 왼쪽 조건, worst 기준이면 그 mode 의 worst corner 점."""
            import numpy as np
            from core.studio_engine import corners_for
            bm = self._by_mode()
            out = {}
            for n, s in self.engine.slots.items():
                if bm is None or cr is None:
                    out[n] = ("TT", cond)
                    continue
                offs = corners_for(bm, s.mode, s.temperature) or {}
                cn = cr["worst_of"][n]
                pc = cond if cn == "TT" else self.engine.corner_points(cond, {cn: offs[cn]}, self.improve)[1][1]
                out[n] = (cn, pc)
            return out

        def _draw_pred(self, z_t: float) -> None:
            import numpy as np
            from core.studio_engine import status_text
            vlo, vhi = self.engine.vop_bounds()
            from core.studio_engine import age_condition
            cond0, eol = self.cond(), self._eol()
            cond = age_condition(cond0, eol["aging"]) if eol else cond0
            cr = self._draw_corners(cond, z_t)
            worst = self._by_mode() is not None
            pts = self._pred_points(cond, cr)
            res = {n: self.engine.curves(s, pts[n][1], z_t) for n, s in self.engine.slots.items()}
            self.last["curves"] = res
            pts0, res0 = pts, None
            if eol:                                        # 비교용 T0
                cr0 = self.engine.corner_vmin(cond0, self.corner_sets, self.improve, z_t) if worst else None
                pts0 = self._pred_points(cond0, cr0)
                res0 = {n: self.engine.curves(s, pts0[n][1], z_t) for n, s in self.engine.slots.items()}
            self.last["curves_t0"] = res0
            eff = {}
            for n, r in res.items():
                s = self.engine.slots[n]
                k = self.kpi[n]
                fail = not (np.isfinite(r["vmin"]) or r["censored"])
                k["val"].setText(status_text(r["vmin"], r["censored"], vlo, vhi))
                k["val"].setObjectName("kpibad" if fail else "kpi")
                _repolish(k["val"])
                k["sub"].setText(f"<b>{pts[n][0]}</b>" if worst else "")
                eff[n] = vlo if r["censored"] else r["vmin"]
            self.last["pred"] = {"cond": dict(cond0), "eol": eol, "pts0": pts0, "res0": res0, "z": z_t, "basis": "Worst corner" if worst else "TT",
                                 "pts": pts, "res": res, "corner": cr, "improve": self.improve}
            if "__chip__" in self.kpi:
                k = self.kpi["__chip__"]
                if any(not np.isfinite(v) for v in eff.values()):
                    k["val"].setText(f"> {vhi:g} V")
                    k["val"].setObjectName("kpibad")
                else:
                    nb = max(eff, key=lambda n: eff[n])
                    k["val"].setText(status_text(eff[nb], all(res[n]["censored"] for n in eff), vlo, vhi))
                    k["val"].setObjectName("kpi")
                _repolish(k["val"])
            self._draw_eol_kpi(res, res0)

            fig = self.cv_pred.fig
            fig.clear()
            axs = fig.subplots(1, 3)
            for n, r in res.items():
                c = self.colors[n]
                s = self.engine.slots[n]
                lab = s.title + (f" @ {pts[n][0]}" if worst else "")
                nbl = pts[n][1].get("nbl", 0.0)
                if nbl and self.engine.applies(s, "nbl"):
                    lab += f"  (+NBL {_fmt(nbl, 2)} %)"
                v = r["vop"]
                if res0:
                    for ax, key in zip(axs, ("mu", "sigma", "z")):
                        ax.plot(v, res0[n][key], color=c, lw=1.3, ls="--", alpha=0.6)
                axs[0].plot(v, r["mu"], color=c, lw=2, label=lab)
                axs[1].plot(v, r["sigma"], color=c, lw=2, label=lab)
                axs[2].plot(v, r["z"], color=c, lw=2, label=lab)
                tv = np.array(self.engine.slots[n].vops)
                for ax, key in ((axs[0], "mu"), (axs[1], "sigma"), (axs[2], "z")):
                    ax.plot(tv, np.interp(tv, v, r[key]), "o", ms=4, mfc="white", mec=c, mew=1.5)
                if np.isfinite(r["vmin"]) and not r["censored"]:
                    axs[2].axvline(r["vmin"], color=c, lw=1, ls=":")
                    axs[2].text(r["vmin"], 0.98, f" Vmin {r['vmin']:.3f} V", transform=axs[2].get_xaxis_transform(),
                                color=c, fontsize=8, fontweight="bold", va="top", ha="left", rotation=90)
            axs[2].axhline(z_t, color=C["text"], lw=1.2, ls="--")
            axs[2].text(vhi, z_t, f"target z = {z_t:.2f} ", va="top", ha="right", fontsize=8, color=C["text"])
            for ax, t in zip(axs, ("μ  (mV)", "σ  (mV)", "z = μ / σ")):
                ax.set_title(t, loc="left")
                ax.set_xlabel("Vop (V)")
                ax.set_xlim(vlo, vhi)
            if res0:
                axs[0].plot([], [], color=C["muted"], lw=2, label="EOL")
                axs[0].plot([], [], color=C["muted"], lw=1.3, ls="--", label="T0")
            axs[0].legend(loc="upper left")
            self.cv_pred.draw()

        def _draw_eol_kpi(self, res, res0) -> None:
            """현재 조건 Vmin 의 T0 / EOL 비교 칸. res0 이 없으면 (T0 분석) 숨긴다."""
            import numpy as np
            from core.studio_engine import status_text
            for w in self.eol_cells:
                w.setVisible(res0 is not None)
            self.last.pop("eol_kpi", None)
            if res0 is None:
                return
            vlo, vhi = self.engine.vop_bounds()

            def values(rr) -> Dict[str, tuple]:
                """이름 → (Vmin, 하한 통과). fail = NaN. Vmin 줄은 Read / Write 중 높은 값."""
                d = {n: (vlo if r["censored"] else r["vmin"], r["censored"]) for n, r in rr.items()}
                bad = [t for t in d.values() if not np.isfinite(t[0])]
                d["__chip__"] = bad[0] if bad else max(d.values(), key=lambda t: (t[0], not t[1]))
                return d
            v0, v1 = values(res0), values(res)
            for n, k in self.kpi.items():
                (a, ca), (b, cb) = v0[n], v1[n]
                k["t0"].setText(status_text(math.nan if ca else a, ca, vlo, vhi))
                k["t0"].setObjectName("kpi" if np.isfinite(a) else "kpibad")
                _repolish(k["t0"])
                # 한쪽이라도 Vop 범위 밖이면 차이를 알 수 없다
                k["dv"].setText("—" if ca or cb or not np.isfinite(a + b) else f"{(b - a) * 1e3:+.0f} mV")
            self.last["eol_kpi"] = (v0["__chip__"], v1["__chip__"])
            self._draw_margin()

        def _draw_margin(self) -> None:
            """목표 Vmin (T0 → EOL = T0 + Guard band) 과 마진. 목표만 바꾸면 다시 계산하지 않는다."""
            import numpy as np
            if "eol_kpi" not in self.last:
                return
            gb = self.last["pred"]["eol"]["gb"]
            try:
                tgt = float(self.pr_target.text())
            except ValueError:
                tgt = math.nan
            ok = math.isfinite(tgt)
            self.pr_target_eol.setText(f"{tgt + gb:.3f}" if ok else "—")
            self.pr_gb.setText(f"{gb * 1e3:+.0f} mV")
            vlo, vhi = self.engine.vop_bounds()
            for w, (v, cens), t in zip(self.pr_margin, self.last["eol_kpi"], (tgt, tgt + gb)):
                if not ok:
                    w.setText("—")
                    w.setStyleSheet("")
                    continue
                fail = not np.isfinite(v)
                m = (t - (vhi if fail else v)) * 1e3
                # 범위 밖: Vmin 이 Vop 하한 이하면 마진은 m 이상, 상한 초과면 m 미만
                unknown = (cens and m < 0) or (fail and m > 0)
                w.setText("—" if unknown else ("≥ " if cens else "< " if fail else "") + f"{m:+.0f}"
                          + ("  FAIL" if m < 0 or fail else "  PASS"))
                w.setStyleSheet("" if unknown else f"color:{C['bad'] if m < 0 or fail else C['ok']};")

        # ---- sweep ----
        def _controls(self):
            card, cl = _card((14, 10, 14, 10))
            row = QW.QHBoxLayout()
            row.setSpacing(6)
            cl.addLayout(row)
            return card, row

        def _field(self, row, label: str, w, width: int = 0) -> None:
            if label:
                row.addWidget(_lab(label))
            if width:
                w.setFixedWidth(width)
            row.addWidget(w)
            row.addSpacing(10)

        def _build_sweep(self, lay, axes: List[str]) -> None:
            card, row = self._controls()
            self.sw_axis = AxisCombo(axes)
            self.sw_lo, self.sw_hi = QW.QLineEdit(), QW.QLineEdit()
            self.sw_n = QW.QLineEdit("61")
            self.sw_target = QW.QLineEdit(_fmt(round(sum(self.engine.vop_bounds()) / 2, 2), 3))
            self._field(row, "축", self.sw_axis, 140)
            for lab, e, w in (("from", self.sw_lo, 60), ("to", self.sw_hi, 60), ("점", self.sw_n, 44),
                              ("목표 Vmin (V)", self.sw_target, 66)):
                e.setAlignment(Qt.AlignmentFlag.AlignRight)
                e.returnPressed.connect(self.run_sweep)
                self._field(row, lab, e, w)
            row.addWidget(_btn("계산", self.run_sweep, "accent"))
            row.addStretch(1)
            row.addWidget(_btn("CSV 내보내기", self.save_sweep, "small"))
            row.addWidget(_btn("그림 저장", lambda: self.save_fig(self.cv_sw.fig, "sweep"), "small"))
            row2 = QW.QHBoxLayout()
            row2.setSpacing(6)
            card.layout().addLayout(row2)
            self._eol_toggle(row2)
            self._basis_toggle(row2)
            row2.addStretch(1)
            self.sw_axis.currentTextChanged.connect(lambda *_: (self._sweep_defaults(), self._mark_stale_tabs()))
            self._sweep_defaults()
            lay.addWidget(card)
            card, cl = _card((14, 10, 14, 8))
            self.sw_result = _lab("", wrap=True)
            self.sw_result.setVisible(False)
            cl.addWidget(self.sw_result)
            self.cv_sw = Canvas((10, 4.2))
            cl.addWidget(self.cv_sw, 1)
            lay.addWidget(card, 1)

        def _sweep_defaults(self) -> None:
            lo, hi = self.engine.axis_range(self.sw_axis.currentText())
            nd = _decimals(lo, hi)
            self.sw_lo.setText(_fmt(lo, nd))
            self.sw_hi.setText(_fmt(hi, nd))

        def run_sweep(self) -> None:
            import numpy as np
            try:
                a = self.sw_axis.currentText()
                lo, hi, n = float(self.sw_lo.text()), float(self.sw_hi.text()), int(self.sw_n.text())
                tgt = float(self.sw_target.text()) if self.sw_target.text().strip() else None
                if n < 3 or hi <= lo:
                    raise ValueError
            except ValueError:
                self.set_status("sweep 입력값을 확인하세요 (from < to, 점 ≥ 3)", "bad")
                return
            xs = np.linspace(lo, hi, n)
            cond, z_t = self.cond(), self.z_target()
            bm, imp, basis = self._by_mode(), self.improve, self._basis_text()
            eol = self._eol()

            def work(p):
                if eol is None:
                    return self.engine.sweep(cond, a, xs, z_t, p, by_mode=bm, improve_pct=imp), None
                return (self.engine.sweep(cond, a, xs, z_t, lambda f: p(f / 2), by_mode=bm, improve_pct=imp,
                                          aging=eol["aging"]),
                        self.engine.sweep(cond, a, xs, z_t, lambda f: p(0.5 + f / 2), by_mode=bm, improve_pct=imp))
            self._run(f"단일축 ({'EOL, ' if eol else ''}{basis})", work,
                      lambda r: self._draw_sweep(a, xs, r[0], cond, tgt, z_t, basis, eol, r[1]))

        def _draw_sweep(self, a: str, xs, res, cond, tgt, z_t, basis: str = "TT", eol=None, res0=None) -> None:
            """eol 이 있으면 res = EOL (실선), res0 = T0 (흐린 점선). 가로축은 T0 값."""
            import numpy as np
            from core.studio_engine import axis_label, axis_title, axis_unit, chip_vmin, effective_vmin
            self.dirty["sweep"] = False
            self.sw_result.setStyleSheet("")
            vb = self.engine.vop_bounds()
            fig = self.cv_sw.fig
            fig.clear()
            ax = fig.subplots(1, 1)
            for n, r in res.items():
                ax.plot(xs, effective_vmin(r, vb), color=self.colors[n], lw=2,
                        label=self.engine.slots[n].title + ("  EOL" if eol else ""))
            chip, _ = chip_vmin(res, vb)
            chip0 = chip_vmin(res0, vb)[0] if eol else None
            for n, r in (res0 or {}).items():
                ax.plot(xs, effective_vmin(r, vb), color=self.colors[n], lw=1.4, ls=(0, (2, 2)), alpha=0.65,
                        label=f"{self.engine.slots[n].title}  T0")
            lines = []
            if len(res) > 1:
                ax.plot(xs, chip, color=C["text"], lw=1.4, ls="--", label="Vmin" + ("  EOL" if eol else ""))
            ax.axhspan(vb[0] - 0.05, vb[0], color="#ECEFF4", lw=0)
            ax.text(xs[0], vb[0], f" ≤ {vb[0]:g} V", va="top", fontsize=7, color=C["muted"])
            unit = axis_unit(a)
            if tgt is not None:
                nd = _decimals(xs[0], xs[-1])
                u = f" {unit}" if unit == "mV" else ""

                def spans(ok) -> str:
                    segs = _segments(xs, ok)
                    return (axis_label(a) + " " + ",  ".join(f"[{_fmt(s0, nd)}, {_fmt(s1, nd)}]" for s0, s1 in segs)
                            + u) if segs else "없음"
                # (이름, 목표, Vmin). EOL 분석이면 T0 / EOL 목표를 따로 보고 둘 다 만족하는 구간을 칠한다
                goals = [("", tgt, chip)] if not eol else [("T0 ", tgt, chip0), ("EOL ", tgt + eol["gb"], chip)]
                ok = np.ones(len(xs), bool)
                parts = []
                for g, (name, t, v) in enumerate(goals):
                    first = eol and g == 0
                    ax.axhline(t, color=C["bad"], lw=1.2, ls=(0, (2, 2)) if first else "--", alpha=0.65 if first else 1)
                    ax.text(xs[-1], t, f"{name}target {t:.3f} V ", ha="right", va="top" if first else "bottom",
                            fontsize=8, color=C["bad"])
                    good = np.isfinite(v) & (v <= t)
                    ok &= good
                    parts.append(f"<b>{name}Vmin ≤ {t:.3f} V:</b>  {spans(good)}")
                if eol:
                    parts.append(f"<b>T0 · EOL 모두 만족:</b>  {spans(ok)}")
                lines.append(" &nbsp;&nbsp;|&nbsp;&nbsp; ".join(parts))
                if ok.any():
                    ax.fill_between(xs, vb[0] - 0.05, vb[1] + 0.05, where=ok, color=C["ok"], alpha=0.07, lw=0,
                                    step="mid")
            cur = cond[a]
            ax.axvline(cur, color=C["muted"], lw=1, ls=":")
            ax.text(cur, vb[1] + 0.04, f" now {_fmt(cur, 3)}", fontsize=8, color=C["muted"], va="top")
            ax.set_xlabel(axis_title(a) + ("   @ T0" if eol else ""))
            ax.set_ylabel("Vmin (V)")
            ax.set_ylim(vb[0] - 0.05, vb[1] + 0.05)
            ax.set_xlim(xs[0], xs[-1])
            bt = "TT" if basis == "TT" else "worst corner: read FSG / write SFG"
            ax.set_title(f"Vmin vs {axis_label(a)}   [{'EOL, ' if eol else ''}{bt}]   (others fixed, target z = {z_t:.2f})", loc="left")
            ax.legend(loc="upper left")
            self.sw_result.setText("<br>".join(lines))
            self.sw_result.setVisible(bool(lines))
            self.cv_sw.draw()
            self.last["sweep"] = (a, xs, res, chip)
            self.last["sweep_basis"] = basis
            self.last["sweep_eol"] = (eol, res0)
            self.last["sweep_cond"] = dict(cond)

        # ---- Contour ----
        def _build_map(self, lay, axes: List[str]) -> None:
            card, row = self._controls()
            names = list(self.engine.slots)
            self.mp_x, self.mp_y = AxisCombo(axes), AxisCombo(axes)
            self.mp_y.setCurrentIndex(2 if len(axes) > 2 else len(axes) - 1)
            self.mp_n = QW.QComboBox()
            self.mp_n.addItems(["15", "21", "25", "31", "41", "51"])
            self.mp_n.setCurrentText("25")
            self.mp_target = QW.QLineEdit(_fmt(round(sum(self.engine.vop_bounds()) / 2, 2), 3))
            self.mp_target.setAlignment(Qt.AlignmentFlag.AlignRight)
            self.mp_target.returnPressed.connect(self._redraw_map)
            self.mp_view = QW.QComboBox()
            self.mp_view_keys = (["__chip__"] if len(names) > 1 else []) + names
            self.mp_view.addItems((["Vmin"] if len(names) > 1 else []) +
                                  [f"{self.engine.slots[n].title}  [{n}]" for n in names])
            self.mp_view.currentIndexChanged.connect(lambda *_: self._redraw_map())
            self._field(row, "X", self.mp_x, 150)
            self._field(row, "Y", self.mp_y, 150)
            self._field(row, "격자", self.mp_n, 64)
            self._field(row, "목표 Vmin (V)", self.mp_target, 66)
            self._field(row, "보기", self.mp_view, 160)
            row.addWidget(_btn("계산", self.run_map, "accent"))
            row.addStretch(1)
            row.addWidget(_btn("CSV 내보내기", self.save_map, "small"))
            row.addWidget(_btn("그림 저장", lambda: self.save_fig(self.cv_map.fig, "map"), "small"))
            # 둘째 줄: 그릴 범위 (학습 범위 밖도 가능), 절대 Vt 표시
            row2 = QW.QHBoxLayout()
            row2.setSpacing(6)
            card.layout().addLayout(row2)
            self.mp_rng = {}
            for key, cb in (("x", self.mp_x), ("y", self.mp_y)):
                lo_e, hi_e = QW.QLineEdit(), QW.QLineEdit()
                for e in (lo_e, hi_e):
                    e.setAlignment(Qt.AlignmentFlag.AlignRight)
                    e.setFixedWidth(64)
                    e.setToolTip("TT 대비 shift")
                    e.returnPressed.connect(self.run_map)
                    e.textEdited.connect(lambda *_: self._mark_map_stale())
                row2.addWidget(_lab(f"{key.upper()} 범위"))
                row2.addWidget(lo_e)
                row2.addWidget(_lab("~", "muted"))
                row2.addWidget(hi_e)
                row2.addSpacing(12)
                self.mp_rng[key] = (cb, lo_e, hi_e)
            row2.addWidget(self._map_kind_toggle())
            row2.addSpacing(12)
            self.mp_abs = QW.QCheckBox("Vt 절대값")
            self.mp_abs.setToolTip("corners.json 의 TT Vtsat 을 더해 NFET / PFET Vt 축을 절대값(mV)으로 그립니다")
            self.mp_abs.setChecked(True)
            self.mp_abs.toggled.connect(lambda *_: self._redraw_map())
            row2.addWidget(self.mp_abs)
            row2.addSpacing(12)
            self.mp_box = QW.QCheckBox("Corner box")
            self.mp_box.setToolTip("corners.json 의 FFG / FSG / SSG / SFG 점을 box 로 그리고 각 점의 Vmin 을 씁니다")
            self.mp_box.setChecked(True)
            self.mp_box.toggled.connect(lambda *_: self._redraw_map())
            row2.addWidget(self.mp_box)
            row2.addSpacing(12)
            self._eol_toggle(row2)
            self.mp_basis = self._basis_toggle(row2)
            row2.addStretch(1)
            for cb in (self.mp_x, self.mp_y):
                cb.currentIndexChanged.connect(lambda *_: (self._map_range_defaults(), self._sync_map_basis(),
                                                         self._mark_map_stale()))
            self._map_range_defaults()
            self._sync_map_basis()
            lay.addWidget(card)
            card, cl = _card((14, 10, 14, 8))
            self.mp_result = _lab("", wrap=True)
            self.mp_result.setVisible(False)
            cl.addWidget(self.mp_result)
            self.cv_map = Canvas((10, 5))
            cl.addWidget(self.cv_map, 1)
            lay.addWidget(card, 1)

        EOL_T0_LINE = "#7B2CBF"     # EOL Contour 에 겹치는 T0 목표선
        MAP_WIDE = {"cn": (-100.0, 100.0), "pu": (-100.0, 100.0)}   # Vt shift 축은 외삽이어도 ±100 mV 까지

        MAP_FAIL = "#EE9A94"              # Pass/Fail map 의 fail (pass 는 흰색)

        def _map_kind_toggle(self) -> "QW.QFrame":
            """[Vmin | Pass/Fail]: 같은 계산 결과를 Vmin 색 / 목표 Vmin 합격 여부로 그린다 (다시 계산하지 않음)."""
            box = QW.QFrame()
            box.setObjectName("seg")
            bl = QW.QHBoxLayout(box)
            bl.setContentsMargins(2, 2, 2, 2)
            bl.setSpacing(0)
            grp = QW.QButtonGroup(box)
            grp.setExclusive(True)
            self.mp_kind = {}
            for key, text in (("vmin", "Vmin"), ("pf", "Pass/Fail")):
                b = QW.QPushButton(text)
                b.setObjectName("segbtn")
                b.setCheckable(True)
                b.setChecked(key == "vmin")
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setMinimumWidth(b.fontMetrics().horizontalAdvance(text) + 30)
                b.clicked.connect(lambda *_: self._redraw_map())
                grp.addButton(b)
                bl.addWidget(b)
                self.mp_kind[key] = b
            box.setSizePolicy(QW.QSizePolicy.Policy.Fixed, QW.QSizePolicy.Policy.Fixed)
            return box

        VT_AXES = ("cn", "sk", "pu")      # Vtsat 축 = Global corner 가 움직이는 축

        def _vt_plane(self, xa: str, ya: str) -> bool:
            """두 축이 모두 Vtsat: map 이 점별 Vmin 이고 corner 가 이 평면 위의 점이다 → 기준 선택 없음."""
            return xa in self.VT_AXES and ya in self.VT_AXES

        def _sync_map_basis(self) -> None:
            """Vtsat 평면이면 corner box, 아니면 기준 (TT / Worst corner) 선택을 쓴다."""
            vt = self._vt_plane(self.mp_x.currentText(), self.mp_y.currentText())
            for w in self.mp_basis:
                w.setVisible(not vt)
            self.mp_box.setVisible(vt)
            self.mp_box.setEnabled(bool(self.corner_sets))

        def _map_range_defaults(self) -> None:
            for key, (cb, lo_e, hi_e) in self.mp_rng.items():
                a = cb.currentText()
                lo, hi = self.engine.axis_range(a)
                if a in self.MAP_WIDE:
                    lo, hi = min(lo, self.MAP_WIDE[a][0]), max(hi, self.MAP_WIDE[a][1])
                nd = _decimals(lo, hi)
                lo_e.setText(_fmt(lo, nd))
                hi_e.setText(_fmt(hi, nd))
            self._update_abs_box()

        ABS_REF_T = 25.0     # cn / pu 축은 25°C Vt 기준 (00c_corners/corners.json) → 절대값도 25°C TT

        def _tt_abs_set(self) -> Optional[Dict[str, Any]]:
            """절대 Vt 축에 쓸 corners.json: 25°C 파일 (없으면 25°C 에 가장 가까운 파일).
            온도별 파일(T125, Tm40)의 TT 는 그 온도의 Vtsat 이라 축 중심으로 쓰면 안 된다."""
            cands = [d for d in self.corner_sets.values() if d.get("tt_abs")]
            if not cands:
                return None

            def dist(d):
                t = d.get("temperature_C")
                return abs(float(t) - self.ABS_REF_T) if t is not None else 500.0
            return min(cands, key=dist)

        def _tt_abs(self) -> Dict[str, float]:
            d = self._tt_abs_set()
            return d["tt_abs"] if d else {}

        def _update_abs_box(self) -> None:
            if not hasattr(self, "mp_abs"):
                return
            try:
                ref = self._tt_abs()
                ok = any(cb.currentText() in ref for cb, _l, _h in self.mp_rng.values())
                self.mp_abs.setEnabled(ok)
                self.mp_abs.setToolTip("corners.json 의 TT Vtsat 을 더해 NFET / PFET Vt 축을 절대값(mV)으로 그립니다"
                                       if ok else "corners.json 의 TT Vtsat (vtsat_mV) 이 있고 X/Y 가 cn·pu 일 때 쓸 수 있습니다")
            except RuntimeError:
                pass

        def _mark_map_stale(self) -> None:
            self.dirty["map"] = True
            if "map" in self.last:
                self.mp_result.setText("조건 변경됨")
                self.mp_result.setVisible(True)
                self.mp_result.setStyleSheet(f"color:{C['warn']}; font-weight:600;")

        def run_map(self) -> None:
            import numpy as np
            from core.studio_engine import age_condition
            xa, ya = self.mp_x.currentText(), self.mp_y.currentText()
            if xa == ya:
                self.set_status("X 와 Y 를 다른 축으로 고르세요", "bad")
                return
            if {xa, ya} == {"nbl", "cpl"}:
                self.set_status("NBL 과 CPL 은 함께 쓸 수 없습니다. 한 축을 바꾸세요", "bad")
                return
            n = int(self.mp_n.currentText())
            try:
                xr = (float(self.mp_rng["x"][1].text()), float(self.mp_rng["x"][2].text()))
                yr = (float(self.mp_rng["y"][1].text()), float(self.mp_rng["y"][2].text()))
                if xr[1] <= xr[0] or yr[1] <= yr[0]:
                    raise ValueError
            except ValueError:
                self.set_status("Contour 범위를 확인하세요 (from < to)", "bad")
                return
            xs = np.linspace(*xr, n)
            ys = np.linspace(*yr, n)
            cond, z_t = self.cond(), self.z_target()
            # Vtsat 평면은 항상 각 점 자체의 Vmin. 한 축이라도 Vtsat 이 아니면 고른 기준 (TT / Worst corner)
            bm, imp, basis = self._by_mode(), self.improve, self._basis_text()
            if self._vt_plane(xa, ya):
                bm, basis = None, "TT"
            sets = dict(self.corner_sets)
            eol = self._eol()
            aging = eol["aging"] if eol else None
            rows = n * n * len(self.engine.slots) * (2 if eol else 1)

            def work(p):
                # Vtsat 평면의 map 은 기준(TT / Worst)과 상관없이 '그 (x, y) 점 자체' 의 Vmin. corner box 점의 값(= 그 corner 의
                # Vtsat 으로 구한 cn, pu 에서 예측한 Vmin)과 같은 점·같은 계산이라 색과 숫자가 맞는다.
                # (예전 Worst map 은 각 점을 TT 로 보고 worst corner 만큼 한 번 더 옮긴 값이라 box 위에서 corner 가
                #  두 번 적용되어 색이 숫자보다 훨씬 나빴다.)
                # 그 밖의 평면에서 Worst 기준이면 각 점을 TT 로 보고 worst corner 로 옮긴 Vmin (단일축, Assist 와 같은 정의).
                both = self.engine.has_correction() and self.engine.corr_mode != "off"
                # EOL 분석이면 색 = EOL Vmin (x, y 는 T0 값), T0 평면은 목표선 비교용
                steps = 1 + both + (eol is not None)
                part = lambda i: (lambda f: p((i + f) / steps))
                res = self.engine.plane(cond, xa, xs, ya, ys, z_t, part(0), by_mode=bm, improve_pct=imp, aging=aging)
                # 보정을 쓰는 중이면 보정 전 평면도 계산해 목표선을 점선으로 겹친다 (보정 영향 비교)
                raw = self.engine.plane_uncorrected(cond, xa, xs, ya, ys, z_t, part(1), by_mode=bm, improve_pct=imp,
                                                    aging=aging) if both else None
                res0 = self.engine.plane(cond, xa, xs, ya, ys, z_t, part(steps - 1), by_mode=bm,
                                         improve_pct=imp) if eol else None
                cr = self.engine.corner_vmin(age_condition(cond, aging), sets, imp, z_t) if sets else None
                return res, cr, raw, res0
            self._run(f"Contour ({'EOL, ' if eol else ''}{basis}, {rows:,} 조건)", work,
                      lambda r: self._store_map(xa, xs, ya, ys, r[0], cond, z_t, basis, r[1], sets, imp, r[2],
                                                eol, r[3]))

        def _store_map(self, xa, xs, ya, ys, res, cond, z_t, basis="TT", cr=None, sets=None, imp=0.0,
                       raw=None, eol=None, res0=None) -> None:
            self.dirty["map"] = False
            self.last["map_eol"] = (eol, res0)
            self.last["map"] = (xa, xs, ya, ys, res, cond, z_t)
            self.last["map_raw"] = raw            # 보정 전 평면 (보정을 안 쓰면 None)
            self.last["map_corner"] = (basis, cr, sets or {}, imp)
            self.mp_result.setStyleSheet("")
            self.mp_result.setVisible(False)
            self._redraw_map()

        def _redraw_map(self) -> None:
            import numpy as np
            from matplotlib.lines import Line2D
            from matplotlib.patches import Patch
            from core.studio_engine import axis_label, axis_title, extended_vmin
            if "map" not in self.last:
                return
            xa, xs, ya, ys, res, cond, z_t = self.last["map"]
            vb = self.engine.vop_bounds()
            try:
                tgt: Optional[float] = float(self.mp_target.text())
            except ValueError:
                tgt = None
            pf = self.mp_kind["pf"].isChecked()
            if pf and tgt is None:
                self.set_status("목표 Vmin 을 숫자로 입력하세요", "bad")
                return
            key = self.mp_view_keys[max(0, self.mp_view.currentIndex())]
            eol, res0 = self.last.get("map_eol", (None, None))
            tgt0 = tgt
            if eol and tgt is not None:
                tgt = tgt + eol["gb"]              # EOL 목표 = T0 목표 + Guard band
            tag = "EOL " if eol else ""
            shape = (len(ys), len(xs))
            # 그림은 Vop 범위 밖도 z 를 직선 연장해 추정한 값으로 끊김 없이 (fail / ≤ 하한 도 색으로)
            ext = {n: extended_vmin(r, vb) for n, r in res.items()}
            if key != "__chip__" and key not in res:
                return

            def pick(e):
                """[보기] 에서 고른 값: Vmin (모드 중 높은 값, 하나라도 추정 못 하면 NaN) 또는 모드 하나."""
                if key != "__chip__":
                    return e.get(key)
                E = np.vstack(list(e.values()))
                return np.where(np.isnan(E).any(axis=0), np.nan, np.max(np.where(np.isnan(E), -np.inf, E), axis=0))
            V = pick(ext)
            title = tag + ("Vmin (Read / Write max)" if key == "__chip__" else f"{self.engine.slots[key].title} Vmin")
            V = V.reshape(shape)
            basis, cr, sets, imp = self.last.get("map_corner", ("TT", None, {}, 0.0))
            if pf:
                title += f" ≤ {tgt:.3f} V"
            vt = self._vt_plane(xa, ya)
            if not vt:
                title += "   [TT]" if basis == "TT" else "   [worst corner: read FSG / write SFG]"
            self.last["map_V"] = (key, V)          # 지금 그린 값 (색) — 검증용
            # 절대 Vt: corners.json 의 TT Vtsat 을 더해 그린다 (계산은 shift 그대로)
            ref = self._tt_abs() if (self.mp_abs.isEnabled() and self.mp_abs.isChecked()) else {}
            ox, oy = ref.get(xa, 0.0), ref.get(ya, 0.0)
            fig = self.cv_map.fig
            fig.clear()
            # 정사각형 그림 | color bar | legend (그림 밖 오른쪽)
            gs = fig.add_gridspec(1, 3, width_ratios=[1.0, 0.035, 0.62], wspace=0.06,
                                  left=0.07, right=0.99, top=0.93, bottom=0.11)
            ax = fig.add_subplot(gs[0])
            ax.set_box_aspect(1)
            ax.set_anchor("E")                     # 정사각형으로 줄어든 그림을 color bar 쪽에 붙인다
            cax = fig.add_subplot(gs[1])
            lax = fig.add_subplot(gs[2])
            lax.axis("off")
            # 그릴 값: Vop 범위 밖은 그 경계 근처로 눌러(clip) 주고, 추정 못 한 점(NaN)은 이웃 값으로 메운 뒤
            # 4배 촘촘한 격자로 cubic 보간 → 외삽 부분도 주변과 이어지고, 목표선 옆에 fail 색이 붙어 보이지 않는다.
            (txl_, txh_), (tyl_, tyh_) = self.engine.axis_range(xa), self.engine.axis_range(ya)
            XXg, YYg = np.meshgrid(xs, ys)
            exm = (XXg < txl_ - 1e-9) | (XXg > txh_ + 1e-9) | (YYg < tyl_ - 1e-9) | (YYg > tyh_ + 1e-9)

            def field(v, t=tgt):
                v = np.asarray(v, float).reshape(shape)
                if not pf:
                    return _display_field(xs, ys, v, vb, extrap=exm)
                # Pass/Fail: 추정 못 한 점은 fail, 목표가 Vop 범위 밖이어도 누른 값과 비교되지 않게 범위를 넓힌다
                b = (min(vb[0], t), max(vb[1], t))
                return _display_field(xs, ys, np.where(np.isnan(v), b[1] + 1.0, v), b, extrap=exm)
            fx, fy, D = field(V)
            XX, YY = np.meshgrid(fx + ox, fy + oy)
            handles = []
            if pf:
                ax.contourf(XX, YY, D, levels=[-np.inf, tgt, np.inf], colors=["white", self.MAP_FAIL])
                cax.axis("off")
                handles += [Patch(fc="white", ec=C["muted"], label=f"pass  (Vmin ≤ {tgt:.3f} V)"),
                            Patch(fc=self.MAP_FAIL, ec=C["muted"], label="fail")]
            else:
                import matplotlib.pyplot as _plt
                cmap = _plt.get_cmap("RdYlGn_r").copy()
                cmap.set_over("#7A0019")
                cmap.set_under("#004D25")
                cf = ax.contourf(XX, YY, D, levels=np.linspace(vb[0], vb[1], 17), cmap=cmap, extend="both")
                cb = fig.colorbar(cf, cax=cax, extend="both")
                cb.set_label(f"Vmin (V)   (> {vb[1]:g} = fail)")
            if tgt is not None:
                if np.isfinite(D).any() and np.nanmin(D) <= tgt <= np.nanmax(D):
                    cs = ax.contour(XX, YY, D, levels=[tgt], colors=C["text"], linewidths=2.2)
                    ax.clabel(cs, fmt=lambda v: f"{v:.3f} V", fontsize=8)
                handles.append(Line2D([], [], color=C["text"], lw=2.2, label=f"{tag}target {tgt:.3f} V"))
                if key == "__chip__":
                    for n, r in res.items():
                        Di = field(ext[n])[2]
                        if np.nanmin(Di) <= tgt <= np.nanmax(Di):
                            ax.contour(XX, YY, Di, levels=[tgt], colors=self.colors[n], linewidths=1.4,
                                       linestyles="--")
                        handles.append(Line2D([], [], color=self.colors[n], lw=1.4, ls="--",
                                              label=f"{tag}{self.engine.slots[n].title} limit"))

                def overlay(rr, t: float, color: str, lw: float, ls, label: str) -> None:
                    """다른 조건 평면의 목표선을 겹친다."""
                    Vx = pick({n: extended_vmin(r, vb) for n, r in rr.items()})
                    if Vx is None:
                        return
                    Dx = field(Vx, t)[2]
                    if np.nanmin(Dx) <= t <= np.nanmax(Dx):
                        ax.contour(XX, YY, Dx, levels=[t], colors=color, linewidths=lw, linestyles=ls)
                    handles.append(Line2D([], [], color=color, lw=lw, ls=ls, label=label))
                if res0:
                    overlay(res0, tgt0, self.EOL_T0_LINE, 2.2, "-", f"T0 target {tgt0:.3f} V")
                raw = self.last.get("map_raw")
                if raw:     # 보정 전 (메인 모델 그대로) 목표선: 보정이 목표선을 얼마나 옮기는지 비교
                    overlay(raw, tgt, C["text"], 1.3, ":", f"{tag}target (보정 전)")
                frac = (np.isfinite(V) & (V <= tgt)).mean()
                # 목표선 근처 실제 기울기 (계산값 그대로, 그림 보정 전): |∇Vmin| mV / mV. 크면 경계가 정말 가파른 것
                gy_, gx_ = np.gradient(V * 1e3, ys, xs)
                gm = np.hypot(gx_, gy_)
                near = np.isfinite(gm) & (np.abs(V - tgt) < 0.03)
                slope = (f"목표선 ±30 mV 안 기울기 |∇Vmin| 중앙 {np.median(gm[near]):.1f}, "
                         f"최대 {np.max(gm[near]):.1f} mV/mV.   " if near.any() else "")
                if not self.dirty["map"]:
                    self.mp_result.setVisible(False)       # 그림 위 설명 없음 (요약 수치는 CSV 에)
                self.last["map_stats"] = {"area_ok": float(frac), "slope_med": float(np.median(gm[near])) if near.any()
                                          else float("nan")}
            if vt and cr is not None and self.mp_box.isChecked():
                handles += self._corner_boxes(ax, key, xa, ya, cond, cr, sets, imp, ox, oy, grid=(xs, ys, V),
                                              basis=basis)
            ax.plot([cond[xa] + ox], [cond[ya] + oy], marker="*", ms=15, color="white", mec=C["text"], mew=1.2, zorder=5)
            from scipy.interpolate import RegularGridInterpolator
            sv = float(RegularGridInterpolator((ys, xs), V, bounds_error=False, fill_value=np.nan)(
                [[cond[ya], cond[xa]]])[0])
            stxt = f"{sv:.3f}" if np.isfinite(sv) else ""
            if stxt:
                ax.annotate(stxt, (cond[xa] + ox, cond[ya] + oy), xytext=(8, -12), textcoords="offset points",
                            fontsize=8, fontweight="bold", color=C["text"], zorder=6, annotation_clip=True,
                            bbox=dict(boxstyle="round,pad=0.2", fc="white", ec=C["border"], alpha=0.9))
            handles.append(Line2D([], [], marker="*", ms=10, color="white", mec=C["text"], lw=0,
                                  label="현재 조건 (TT)" if cr is not None and basis == "TT" else "현재 조건"))
            lax.legend(handles=handles, loc="center left", frameon=True, facecolor="white", framealpha=0.95,
                       edgecolor=C["border"], borderaxespad=0.0)
            rs = self._tt_abs_set() or {}
            rt = rs.get("temperature_C")
            rt = f" @{rt:g}°C" if rt is not None else ""

            def lab(a, o):
                if a not in ref:
                    return axis_title(a)
                return (f"PFET |Vtsat|  (mV)   [TT{rt} {o:.1f} + {a}]" if a == "pu"
                        else f"NFET Vtsat = (PG+PD)/2  (mV)   [TT{rt} {o:.1f} + {a}]")
            ax.set_xlabel(lab(xa, ox) + ("   @ T0" if eol else ""))
            ax.set_ylabel(lab(ya, oy) + ("   @ T0" if eol else ""))
            ax.set_title(title, loc="left")
            ax.set_xlim(xs[0] + ox, xs[-1] + ox)
            ax.set_ylim(ys[0] + oy, ys[-1] + oy)
            ax.grid(False)
            self.cv_map.draw()

        def _corner_boxes(self, ax, key, xa, ya, cond, cr, sets, imp, ox=0.0, oy=0.0, grid=None,
                          basis: str = "TT") -> list:
            """corner box: ★(TT) 주위 FFG-FSG-SSG-SFG 사각형. corner 파일마다 하나 (mode 별 파일이면 mode 색).
            점 옆 숫자 = 그 점에서 지금 그린 map 값 (색과 같은 값). Worst 기준 map 은 각 점을 TT 로 보고 다시
            corner 로 옮긴 값이라 box 점의 숫자가 색과 뜻이 달라 숫자는 TT 기준일 때만 쓴다."""
            import numpy as np
            from matplotlib.lines import Line2D
            from core.studio_engine import corners_for
            groups: Dict[str, List[str]] = {}
            for n, s in self.engine.slots.items():
                cs = corners_for(sets, s.mode, s.temperature)
                gk = next((m for m, d in sets.items() if d["corners"] is cs), "*")
                groups.setdefault(gk, []).append(n)
            k = max(0.0, 1.0 - imp / 100.0)
            handles, notes = [], []
            vlo, vhi = self.engine.vop_bounds()

            def vtxt(v):
                if not np.isfinite(v):
                    return f">{vhi:g}"
                return f"{v:.3f}"
            for gk, members in groups.items():
                if key != "__chip__":
                    if key not in members:
                        continue
                    members = [key]
                offs = sets[gk]["corners"]
                if not any(abs(o.get(xa, 0.0)) + abs(o.get(ya, 0.0)) > 0 for o in offs.values()):
                    axes_used = sorted({a for o in offs.values() for a in o})
                    notes.append(f"corner 는 이 평면 밖 축({', '.join(axes_used)})에서 움직여 box 를 그릴 수 없습니다")
                    continue
                order = [c for c in ("FFG", "FSG", "SSG", "SFG") if c in offs] + \
                        [c for c in offs if c not in ("FFG", "FSG", "SSG", "SFG")]
                px = [cond[xa] + ox + k * offs[c].get(xa, 0.0) for c in order]
                py = [cond[ya] + oy + k * offs[c].get(ya, 0.0) for c in order]
                col = C["text"] if (len(groups) == 1 or len(members) > 1) else self.colors[members[0]]
                ax.plot(px + px[:1], py + py[:1], color=col, lw=1.4, ls=(0, (4, 3)), zorder=4, clip_on=True)
                for c, x, y in zip(order, px, py):
                    ax.plot([x], [y], "s", ms=7, color="white", mec=col, mew=1.4, zorder=5)
                    lab = c
                    if c in cr["names"]:
                        i = cr["names"].index(c)
                        if key != "__chip__":
                            v = cr["vmin"][key][i]
                            lab = f"{c} {vtxt(v)}"
                        else:
                            # 그 corner 에서 read / write 중 나쁜 값. 값은 그 값을 결정한 모드의 box 에만 쓴다.
                            vals = {m: cr["vmin"][m][i] for m in self.engine.slots}
                            dec = max(vals, key=lambda m: np.inf if np.isnan(vals[m]) else vals[m])
                            if dec in members:
                                lab = f"{c} {vtxt(vals[dec])}" + (f" ({self.engine.slots[dec].mode})"
                                                                   if len(groups) > 1 else "")
                    ax.annotate(lab, (x, y), xytext=(6, 6), textcoords="offset points", fontsize=8,
                                fontweight="bold", color=col, zorder=6, annotation_clip=True,
                                bbox=dict(boxstyle="round,pad=0.2", fc="white", ec=C["border"], alpha=0.9))
                who = "" if len(groups) == 1 else f" · {', '.join(self.engine.slots[m].title for m in members)}"
                t = sets[gk].get("temperature_C")
                handles.append(Line2D([], [], color=col, lw=1.4, ls=(0, (4, 3)), marker="s", mfc="white",
                                      label=f"Global corner{who}" + (f" @{t:g}°C" if t is not None else "")
                                            + f" (개선 {_fmt(imp, 2)} %)"))
            return handles

        # ---- Assist 평가 ----
        ASSIST_PASS = "#2F6FD6"     # pass: 파란색 계열
        ASSIST_FAIL = "#454B54"     # fail: 진한 회색 계열
        ASSIST_PASS_R = "#A9C6F5"   # pass, read 가 Vmin 결정 (assist 가 못 바꾸는 칸): 옅은 파랑
        ASSIST_FAIL_R = "#80868F"   # fail, read 가 결정: 옅은 회색

        def _build_assist(self, lay, axes: List[str]) -> None:
            """WLUD (세로, 위 = 1.00) × NBL 또는 CPL (가로, 왼쪽 = 0 %) 1 % 격자에서 목표 Vmin pass / fail."""
            xs_ok = [a for a in ("nbl", "cpl") if a in axes and self.engine.axis_range(a)[1] > 0]
            self.as_ok = "wl_ratio" in axes and bool(xs_ok)
            if not self.as_ok:
                card, cl = _card()
                miss = (["WLUD (wl_ratio 축)"] if "wl_ratio" not in axes else []) + \
                       (["NBL / CPL (write 모델)"] if not xs_ok else [])
                cl.addWidget(_lab("Assist 평가", "h2"))
                cl.addWidget(_lab(f"불러온 모델에 {', '.join(miss)} 이 없어 쓸 수 없습니다.", "muted", wrap=True))
                lay.addWidget(card)
                lay.addStretch(1)
                return
            card, row = self._controls()
            names = list(self.engine.slots)
            self.as_target = QW.QLineEdit(_fmt(round(sum(self.engine.vop_bounds()) / 2, 2), 3))
            self.as_wl_lo = QW.QLineEdit(f"{min(0.99, self.engine.axis_range('wl_ratio')[0]):.2f}")
            self.as_x = AxisCombo(xs_ok)
            self.as_x.setItemText(0, "NBL" if xs_ok[0] == "nbl" else "CPL")
            if len(xs_ok) > 1:
                self.as_x.setItemText(1, "CPL")
            self.as_nbl_hi = QW.QLineEdit()
            self._assist_x_default()
            self.as_x.currentIndexChanged.connect(lambda *_: (self._assist_x_default(), self._mark_assist_stale()))
            for e in (self.as_target, self.as_wl_lo, self.as_nbl_hi):
                e.setAlignment(Qt.AlignmentFlag.AlignRight)
            for e in (self.as_wl_lo, self.as_nbl_hi):
                e.returnPressed.connect(self.run_assist)
            self.as_target.returnPressed.connect(self._redraw_assist)      # 목표만 바꾸면 다시 그리기만
            self.as_view = QW.QComboBox()
            self.as_view_keys = (["__chip__"] if len(names) > 1 else []) + names
            self.as_view.addItems((["Vmin"] if len(names) > 1 else []) +
                                  [f"{self.engine.slots[n].title}  [{n}]" for n in names])
            self.as_view.currentIndexChanged.connect(lambda *_: self._redraw_assist())
            self._field(row, "목표 Vmin (V)", self.as_target, 66)
            self._field(row, "WLUD 1.00 ~", self.as_wl_lo, 56)
            self._field(row, "가로", self.as_x, 64)
            self._field(row, "0 ~", self.as_nbl_hi, 44)
            row.addWidget(_lab("%", "muted"))
            row.addSpacing(10)
            self._basis_toggle(row)
            self._field(row, "보기", self.as_view, 160)
            row.addWidget(_btn("계산", self.run_assist, "accent"))
            row.addStretch(1)
            row.addWidget(_btn("CSV 내보내기", self.save_assist, "small"))
            row.addWidget(_btn("그림 저장", lambda: self.save_fig(self.cv_as.fig, "assist"), "small"))
            self.as_vals = QW.QCheckBox("셀 Vmin 표시 (mV)")
            self.as_vals.toggled.connect(lambda *_: self._redraw_assist())
            lay.addWidget(card)
            card, cl = _card((14, 10, 14, 8))
            self.as_result = _lab("", wrap=True)
            row = QW.QHBoxLayout()
            row.addWidget(self.as_result, 1)
            row.addWidget(self.as_vals)
            cl.addLayout(row)
            self.cv_as = Canvas((10, 5))
            cl.addWidget(self.cv_as, 1)
            lay.addWidget(card, 1)

        def _assist_x_default(self) -> None:
            """가로축 상한 기본값: NBL 20 %, CPL 학습 상한 (반올림 정수 %)."""
            import math
            hi = self.engine.axis_range(self.as_x.currentText())[1]
            self.as_nbl_hi.setText(str(max(1, int(round(hi)))))

        def _assist_grid(self):
            """→ (WLUD 값: 1.00 부터 내려감, NBL 값: 0 부터 올라감), 둘 다 1 % 간격."""
            import numpy as np
            wl_lo, nbl_hi = float(self.as_wl_lo.text()), float(self.as_nbl_hi.text())
            if not (0 < wl_lo < 1.0) or not (0 < nbl_hi < 100):
                raise ValueError
            nw = int(round((1.0 - wl_lo) / 0.01))
            nn = int(round(nbl_hi))
            if nw < 1 or nn < 1:
                raise ValueError
            return np.round(1.0 - 0.01 * np.arange(nw + 1), 4), np.arange(nn + 1, dtype=float)

        def _mark_assist_stale(self) -> None:
            if "assist" in self.last and getattr(self, "as_result", None) is not None:
                try:
                    self.as_result.setText("조건 변경됨")
                    self.as_result.setStyleSheet(f"color:{C['warn']}; font-weight:600;")
                except RuntimeError:
                    pass

        def run_assist(self) -> None:
            try:
                ws, ns = self._assist_grid()
            except ValueError:
                self.set_status("WLUD 하한은 0 ~ 1 사이, 가로축 상한은 1 ~ 99 % 로 입력하세요", "bad")
                return
            xa = self.as_x.currentText()
            cond, z_t = self.cond(), self.z_target()
            bm, imp, basis = self._by_mode(), self.improve, self._basis_text()
            rows = len(ws) * len(ns) * len(self.engine.slots)
            self._run(f"Assist 평가 ({basis}, {rows:,} 조건)",
                      lambda p: self.engine.plane(cond, xa, ns, "wl_ratio", ws, z_t, p,
                                                  by_mode=bm, improve_pct=imp),
                      lambda res: self._store_assist(ws, ns, res, cond, z_t, basis, xa))

        def _store_assist(self, ws, ns, res, cond, z_t, basis, xa="nbl") -> None:
            self.last["assist"] = (ws, ns, res, cond, z_t, basis)
            self.last["assist_x"] = xa
            self.as_result.setStyleSheet("")
            self._redraw_assist()

        def _assist_vmin(self, key: str):
            """보기 (Vmin = 모드 max / 모드 하나) 의 Vmin (len(ws), len(ns)). 추정도 못 하면 NaN (fail).
            Contour 와 같은 값: Vop 범위 밖(하한에서 이미 통과 / 상한까지 미달)도 z(Vop) 직선 연장 추정값.
            (예전에는 하한 통과를 모두 Vop 하한 값으로 눌러서 pass 구간에 같은 숫자가 반복됐다.)"""
            import numpy as np
            from core.studio_engine import extended_vmin
            ws, ns, res, _c, _z, _b = self.last["assist"]
            vb = self.engine.vop_bounds()
            ext = {n: extended_vmin(r, vb) for n, r in res.items()}
            V = self._chip_ext(ext) if key == "__chip__" else ext[key]
            return np.asarray(V, float).reshape(len(ws), len(ns))

        def _redraw_assist(self) -> None:
            import numpy as np
            from matplotlib.colors import ListedColormap
            from matplotlib.patches import Patch
            from matplotlib.lines import Line2D
            if "assist" not in self.last:
                return
            ws, ns, res, cond, z_t, basis = self.last["assist"]
            try:
                tgt = float(self.as_target.text())
            except ValueError:
                self.set_status("목표 Vmin 을 숫자로 입력하세요", "bad")
                return
            key = self.as_view_keys[max(0, self.as_view.currentIndex())]
            if key != "__chip__" and key not in res:
                return
            V = self._assist_vmin(key)
            P = np.isfinite(V) & (V <= tgt + 1e-12)
            self.last["assist_pass"] = (key, tgt, P)
            # Vmin(모드 max) 보기: 칸마다 어느 모드가 Vmin 을 정했는지. read 가 정한 칸은 NBL / CPL (write 만 반영) 을
            # 바꿔도 값이 그대로라 같은 숫자가 줄지어 나온다 → 옅은 색으로 구분한다.
            Rl = np.zeros(P.shape, bool)
            if key == "__chip__":
                from core.studio_engine import extended_vmin
                vb_ = self.engine.vop_bounds()
                names_ = list(res)
                E = np.vstack([np.where(np.isnan(e), np.inf, e) for e in
                               (extended_vmin(res[n], vb_) for n in names_)])
                dec = np.array([self.engine.slots[n].mode for n in names_])[np.argmax(E, axis=0)]
                Rl = (dec == "read").reshape(P.shape)
            self.last["assist_read_limited"] = Rl
            fig = self.cv_as.fig
            fig.clear()
            gs = fig.add_gridspec(1, 2, width_ratios=[1.0, 0.32], wspace=0.04,
                                  left=0.08, right=0.99, top=0.92, bottom=0.11)
            ax = fig.add_subplot(gs[0])
            lax = fig.add_subplot(gs[1])
            lax.axis("off")
            # 셀 경계: NBL 0, 1, … % / WLUD 1.00, 0.99, … 가 셀 가운데
            xe = np.concatenate([ns - 0.5, [ns[-1] + 0.5]])
            ye = np.concatenate([ws + 0.005, [ws[-1] - 0.005]])
            cmap = ListedColormap([self.ASSIST_FAIL, self.ASSIST_FAIL_R, self.ASSIST_PASS, self.ASSIST_PASS_R])
            cls = 2 * P.astype(float) + Rl.astype(float)
            ax.pcolormesh(xe, ye, cls, cmap=cmap, vmin=-0.5, vmax=3.5, edgecolors="white",
                          linewidth=0.4 if P.size <= 2500 else 0.0, shading="flat")
            ax.set_xlim(xe[0], xe[-1])
            ax.set_ylim(ye[-1], ye[0])              # 위 = WLUD 1.00
            ax.xaxis.set_label_position("top")
            ax.xaxis.tick_top()
            xa = self.last.get("assist_x", "nbl")
            xname = "NBL" if xa == "nbl" else "CPL"
            ax.set_xlabel(f"{xname} (%)")
            ax.set_ylabel("WLUD (VWL / VDD)")
            step = max(1, int(np.ceil(len(ns) / 21)))
            ax.set_xticks(ns[::step])
            ax.set_xticklabels([f"{x:g}" for x in ns[::step]])
            ystep = max(1, int(np.ceil(len(ws) / 21)))
            ax.set_yticks(ws[::ystep])
            ax.set_yticklabels([f"{w:.2f}" for w in ws[::ystep]])
            ax.tick_params(length=0)
            ax.grid(False)
            for s in ax.spines.values():
                s.set_visible(False)
            if self.as_vals.isChecked() and P.size <= 1200:
                fs = 7 if P.size <= 600 else 5.5
                for i, w in enumerate(ws):
                    for j, x in enumerate(ns):
                        v = V[i, j]
                        ax.text(x, w, f"{v * 1e3:.0f}" if np.isfinite(v) else "×", ha="center", va="center",
                                fontsize=fs, color=C["text"] if (Rl[i, j] and P[i, j]) else "white")
            # 현재 조건
            cw, cn_ = cond.get("wl_ratio", 1.0), cond.get(xa, 0.0)
            if ws[-1] - 0.005 <= cw <= 1.005 and -0.5 <= cn_ <= ns[-1] + 0.5:
                ax.plot([cn_], [cw], marker="*", ms=15, color="white", mec=C["text"], mew=1.2, zorder=5)
            bt = "TT" if basis == "TT" else "worst corner: read FSG / write SFG"
            view = "Vmin (Read / Write max)" if key == "__chip__" else f"{self.engine.slots[key].title} Vmin"
            ax.set_title(f"{view} ≤ {tgt:.3f} V   [{bt}]", loc="left", pad=28)
            if Rl.any():
                handles = [Patch(fc=self.ASSIST_PASS, ec="white", label=f"pass · write 결정  (Vmin ≤ {tgt:.3f} V)"),
                           Patch(fc=self.ASSIST_PASS_R, ec="white", label="pass · read 결정 (NBL/CPL 무관)"),
                           Patch(fc=self.ASSIST_FAIL, ec="white", label="fail · write 결정"),
                           Patch(fc=self.ASSIST_FAIL_R, ec="white", label="fail · read 결정")]
            else:
                handles = [Patch(fc=self.ASSIST_PASS, ec="white", label=f"pass  (Vmin ≤ {tgt:.3f} V)"),
                           Patch(fc=self.ASSIST_FAIL, ec="white", label="fail")]
            handles.append(Line2D([], [], marker="*", ms=10, color="white", mec=C["text"], lw=0, label="현재 조건"))
            lax.legend(handles=handles, loc="upper left", frameon=True, facecolor="white", framealpha=0.95,
                       edgecolor=C["border"], borderaxespad=0.0)
            # 요약: pass 셀 수, assist 없음(1.00, 0 %) 결과, WLUD 별 최소 NBL
            npass = int(P.sum())
            base = "pass" if P[0, 0] else "fail"
            lines = [f"<b>pass {npass} / {P.size}</b>"
                     f"   ·   assist 없음 (WLUD 1.00, {xname} 0 %): <b>{base}</b>"]
            if npass and not P[0, 0]:
                cost = np.add.outer((1.0 - ws) * 100, ns)            # 두 assist 합 (%) 이 가장 작은 pass 셀
                cost = np.where(P, cost, np.inf)
                i, j = np.unravel_index(int(np.argmin(cost)), cost.shape)
                lines.append(f"최소 assist: WLUD {ws[i]:.2f}, {xname} {ns[j]:g} %")
            self.as_result.setText("   ·   ".join(lines))
            self.as_result.setStyleSheet("")
            self.cv_as.draw()

        def save_assist(self) -> None:
            """Assist 평가: 조건, 격자 (WLUD, NBL, 모드별 Vmin, Vmin max, pass)."""
            if "assist" not in self.last:
                self.set_status("먼저 Assist 평가 [계산] 하세요", "warn")
                return
            p = self._save_csv("Assist 평가 CSV", "vmin_assist.csv")
            if not p:
                return
            import numpy as np
            import pandas as pd
            ws, ns, res, cond, z_t, basis = self.last["assist"]
            try:
                tgt = float(self.as_target.text())
            except ValueError:
                tgt = float("nan")
            WW, NN = np.meshgrid(ws, ns, indexing="ij")
            xa = self.last.get("assist_x", "nbl")
            df = pd.DataFrame({"WLUD (VWL / VDD)": WW.ravel(), f"{'NBL' if xa == 'nbl' else 'CPL'} (%)": NN.ravel()})
            cols = {n: self._filled(r) for n, r in res.items()}
            for n, v in cols.items():
                df[self._vcol(n)] = [self._vval(x) for x in v]
            if len(res) > 1:
                df["Vmin (Read / Write max) (V)"] = [self._vval(x) for x in self._chip_ext(cols)]
            for n in res:
                df[f"{self.engine.slots[n].title} pass"] = self._assist_vmin(n).ravel() <= tgt
            if len(res) > 1:
                df["pass"] = self._assist_vmin("__chip__").ravel() <= tgt
            self._write_tables(p, [("조건", self._cond_table(cond, skip=("wl_ratio", xa),
                                                             extra={"기준": "TT" if basis == "TT" else "Worst corner",
                                                                    "목표 Vmin (V)": tgt,
                                                                    "목표 z": round(z_t, 4)})),
                                   ("격자", df)])
            self.set_status(f"저장: {p}", "ok")

        # ---- 민감도 ----
        def _build_sens(self, lay) -> None:
            card, row = self._controls()
            self._basis_toggle(row)
            self.sens_target = QW.QLineEdit(_fmt(round(sum(self.engine.vop_bounds()) / 2, 2), 3))
            self.sens_target.setAlignment(Qt.AlignmentFlag.AlignRight)
            self.sens_target.returnPressed.connect(self.run_sens)
            self._field(row, "목표 Vmin (V)", self.sens_target, 66)
            row.addWidget(_btn("계산", self.run_sens, "accent"))
            row.addStretch(1)
            row.addWidget(_btn("CSV 내보내기", self.save_sens, "small"))
            row.addWidget(_btn("그림 저장", self.save_sens_fig, "small"))
            lay.addWidget(card)
            self.sens_card, cl = _card((14, 10, 14, 8))
            self.sens_note = _lab("")              # 현재 Vmin → 목표 요약. 조건이 바뀌면 '조건 변경됨'
            cl.addWidget(self.sens_note)
            t = self.sens_table = QW.QTableWidget()
            t.verticalHeader().setVisible(False)
            t.verticalHeader().setDefaultSectionSize(36)
            t.setEditTriggers(QW.QAbstractItemView.EditTrigger.NoEditTriggers)
            t.setShowGrid(False)
            t.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            t.setSelectionMode(QW.QAbstractItemView.SelectionMode.NoSelection)
            cl.addWidget(t, 1)
            lay.addWidget(self.sens_card, 1)

        def run_sens(self) -> None:
            cond, z_t = self.cond(), self.z_target()
            try:
                tgt = float(self.sens_target.text())
            except ValueError:
                tgt = math.nan
            if not math.isfinite(tgt):
                self.set_status("목표 Vmin 을 확인하세요", "bad")
                return
            bm, imp, basis = self._by_mode(), self.improve, self._basis_text()
            self._run(f"민감도 ({basis})",
                      lambda p: dict(self.engine.required_change(cond, z_t, tgt, bm, imp, progress=p),
                                     cond=cond, z=z_t, basis=basis), self._draw_sens)

        def _sens_vtext(self, v: float) -> str:
            lo, hi = self.engine.vop_bounds()
            return f"≤ {lo:.3f} V" if v <= lo else f"> {hi:.3f} V" if v > hi else f"{v:.3f} V"

        @staticmethod
        def _sens_text(r: Dict[str, Any], d: Optional[float] = None) -> str:
            """d 없음: 현재값. d: 변화량 (Vt = mV, 산포·Mobility = 현재값 대비 %, WLUD = 비율 차이, assist = %)."""
            u = r["unit"]
            if d is None:
                return _sens_value(r["now"], u)
            if u in ("mV", "%"):
                return f"{d:+.1f} {u}"
            if r["axis"] == "wl_ratio" or abs(r["now"]) < 1e-9:
                return f"{d:+.3f}"
            return f"{d / abs(r['now']) * 100:+.1f} %"

        def _draw_sens(self, out) -> None:
            self.dirty["sens"] = False
            self.last["sens"] = out
            ok, tgt, v0 = out["ok"], out["target"], out["vmin"]
            res = f"통과, 여유 {(tgt - v0) * 1e3:.0f} mV" if ok else \
                f"{(v0 - tgt) * 1e3:.0f} mV 낮춰야 함" if v0 <= self.engine.vop_bounds()[1] else "미달"
            by = self.engine.slots[out["by"]].title.split(" ")[0]
            self.sens_note.setStyleSheet("font-size:12pt; font-weight:700;")
            self.sens_note.setText(f"현재 {self._sens_vtext(v0)} ({by} 결정)  →  목표 {tgt:.3f} V  "
                                   f"<span style='color:{C['ok'] if ok else C['bad']}'>{res}</span>")

            def key(r):
                ds = [abs(x) for x in ((r["dn"], r["up"]) if ok else (r["need"],)) if x is not None]
                return (0, min(ds) / max(r["hi"] - r["lo"], 1e-9)) if ds else (1, r["best"])
            rows = out["rows"] = sorted(out["rows"], key=key)
            t = self.sens_table
            cols = ["항목", "현재"] + (["허용 하한", "허용 상한"] if ok else ["필요 값", "필요 변화량"]) + \
                ["목표 만족 구간", "단독 최저 Vmin", "민감도"]
            t.clear()
            t.setColumnCount(len(cols))
            t.setHorizontalHeaderLabels(cols)
            t.setRowCount(len(rows))
            t.horizontalHeaderItem(4).setToolTip("막대 = 학습 범위, 초록 = 목표 Vmin 만족, ○ = 현재값")
            t.horizontalHeaderItem(5).setToolTip("이 항목만 학습 범위 안에서 움직여 얻는 가장 낮은 Vmin")
            t.horizontalHeaderItem(6).setToolTip("현재값에서 조금 움직였을 때 Vmin 변화")
            right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            for i, r in enumerate(rows):
                at = lambda d: _sens_value(r["now"] + d, r["unit"])  # noqa: E731
                if ok:
                    mid = ["제한 없음" if d is None else f"{at(d)}  ({self._sens_text(r, d)})" for d in (r["dn"], r["up"])]
                elif r["need"] is None:
                    mid = ["단독 불가", "–"]
                else:
                    mid = [at(r["need"]), self._sens_text(r, r["need"])]
                sl = r["slope"] * 1e3
                sl = "–" if not math.isfinite(sl) else "0 mV" if abs(sl) < 0.05 else f"{sl:+.1f} mV"
                vals = [r["name"], self._sens_text(r), *mid, "",
                        self._sens_vtext(r["best"]), f"{sl} / {self._sens_text(r, r['step']).replace('.0 ', ' ')}"]
                for c, v in enumerate(vals):
                    it = QW.QTableWidgetItem(v)
                    if c:
                        it.setTextAlignment(right)
                    if not ok and c in (2, 3):
                        if r["need"] is None:
                            it.setForeground(QtGui.QColor(C["bad"]))
                        elif c == 3:
                            f = it.font()
                            f.setBold(True)
                            it.setFont(f)
                            it.setForeground(QtGui.QColor(C["accent"]))
                    t.setItem(i, c, it)
                t.setCellWidget(i, 4, ZoneBar(r))
            hd = t.horizontalHeader()
            for c in range(len(cols)):
                hd.setSectionResizeMode(c, QW.QHeaderView.ResizeMode.Stretch if c == 4
                                        else QW.QHeaderView.ResizeMode.ResizeToContents)

        def save_sens_fig(self) -> None:
            if "sens" not in self.last:
                return
            p, _ = QW.QFileDialog.getSaveFileName(self, "그림 저장", "sensitivity.png", "PNG (*.png)")
            if p:
                good = self.sens_card.grab().save(p)
                self.set_status(f"저장: {p}" if good else f"저장 실패: {p}", "ok" if good else "bad")

        # ---- 일괄 예측 ----
        def _build_batch(self, lay) -> None:
            card, cl = _card((14, 10, 14, 10))
            row = QW.QHBoxLayout()
            b = _btn("CSV 열기", self.open_batch, "accent")
            b.setToolTip("열 이름 = 축 이름 (" + ", ".join(self.engine.axes()) + "). 없는 축은 왼쪽 값으로 채움")
            row.addWidget(b)
            row.addWidget(_btn("결과 저장", self.save_batch))
            row.addWidget(_btn("양식 저장", self.save_batch_template))
            row.addStretch(1)
            cl.addLayout(row)
            lay.addWidget(card)
            card, cl = _card((14, 10, 14, 10))
            self.bt_info = _lab("", wrap=True)
            cl.addWidget(self.bt_info)
            self.bt_table = QW.QTableWidget()
            self.bt_table.setAlternatingRowColors(True)
            self.bt_table.verticalHeader().setVisible(False)
            self.bt_table.setEditTriggers(QW.QAbstractItemView.EditTrigger.NoEditTriggers)
            self.bt_table.setShowGrid(False)
            cl.addWidget(self.bt_table, 1)
            lay.addWidget(card, 1)

        def open_batch(self) -> None:
            p, _ = QW.QFileDialog.getOpenFileName(self, "조건 CSV", "", "CSV (*.csv);;모든 파일 (*)")
            if not p:
                return
            import pandas as pd
            try:
                df = pd.read_csv(p)
            except Exception as ex:  # noqa: BLE001
                self.set_status(f"CSV 를 읽지 못했습니다: {ex}", "bad")
                return
            self.run_batch(p, df)

        def run_batch(self, path: str, df) -> None:
            cond, z_t = self.cond(), self.z_target()
            self._run(f"일괄 예측 {len(df):,}행", lambda pr: batch_predict(self.engine, df, cond, z_t, pr),
                      lambda out: self._show_batch(path, out))

        def _show_batch(self, path, out) -> None:
            import numpy as np
            df, missing = out
            self.last["batch"] = (path, df)
            t = self.bt_table
            show = df.head(1000).drop(columns=["extrapolated_axes"], errors="ignore")   # 저장 CSV 에는 남는다
            cols = list(show.columns)
            t.clear()
            t.setColumnCount(len(cols))
            t.setRowCount(len(show))
            t.setHorizontalHeaderLabels(cols)
            for i, row in enumerate(show.itertuples(index=False)):
                for j, v in enumerate(row):
                    it = QW.QTableWidgetItem(_cell(v))
                    num = isinstance(v, (int, float, np.number)) and not isinstance(v, (bool, np.bool_))
                    al = Qt.AlignmentFlag.AlignRight if num else Qt.AlignmentFlag.AlignLeft
                    it.setTextAlignment(int(al | Qt.AlignmentFlag.AlignVCenter))
                    if cols[j] == "status" and (str(v).endswith("fail") or v == BOTH_ASSIST):
                        it.setForeground(QtGui.QColor(C["bad"]))
                    t.setItem(i, j, it)
            t.resizeColumnsToContents()
            n_fail = int(df["status"].str.endswith("fail").sum()) if "status" in df else 0
            msg = f"<b>{Path(path).name}</b>: {len(df):,}행 계산" + (" (화면에는 앞 1000행)" if len(df) > 1000 else "")
            if missing:
                msg += f"  ·  없는 축을 왼쪽 값으로 채움: {', '.join(missing)}"
            if n_fail:
                msg += f"  ·  <span style='color:{C['bad']}'>fail {n_fail}행</span>"
            n_both = int((df["status"] == BOTH_ASSIST).sum()) if "status" in df else 0
            if n_both:
                msg += f"  ·  <span style='color:{C['bad']}'>NBL, CPL 동시 입력 {n_both}행 (계산 안 함)</span>"
            self.bt_info.setText(msg)

        def save_batch(self) -> None:
            if "batch" not in self.last:
                self.set_status("먼저 CSV 를 열어 계산하세요", "warn")
                return
            src, df = self.last["batch"]
            p, _ = QW.QFileDialog.getSaveFileName(self, "결과 저장", str(Path(src).with_name(Path(src).stem + "_vmin.csv")),
                                                  "CSV (*.csv)")
            if p:
                df.to_csv(p, index=False)
                self.set_status(f"저장: {p}", "ok")

        def save_batch_template(self) -> None:
            p, _ = QW.QFileDialog.getSaveFileName(self, "빈 양식", "conditions.csv", "CSV (*.csv)")
            if p:
                axes = self.engine.axes()
                with open(p, "w", encoding="utf-8") as f:
                    f.write("name," + ",".join(axes) + "\n")
                    f.write("now," + ",".join(_fmt(self.values[a], 6) for a in axes) + "\n")
                self.set_status(f"저장: {p}", "ok")

        # -- 갱신 ------------------------------------------------------------------------
        def refresh(self, all_tabs: bool = False) -> None:
            if not self.engine.slots or not (self.rows or self.pair_rows):
                return
            self.pending = False
            self._update_pending()
            z_t = self.z_target()
            try:
                self._draw_pred(z_t)
            except Exception as ex:  # noqa: BLE001
                traceback.print_exc()
                self.set_status(f"예측 실패: {ex}", "bad")
                return
            self._mark_stale_tabs()

        def _current_tab(self) -> str:
            if not hasattr(self, "tabs") or self.stack.count() == 0:
                return ""
            try:
                return ["pred", "sweep", "map", "assist", "sens", "batch"][self.tabs.currentIndex()]
            except (IndexError, RuntimeError):
                return ""

        def _auto_tabs(self) -> None:
            """탭을 바꿔도 계산하지 않는다 (사용자 요청: 각 탭의 [계산] 버튼을 눌러야만 계산)."""
            return

        def _mark_stale_tabs(self) -> None:
            """조건·기준이 바뀌면 sweep / Contour / 민감도 결과에 '다시 계산' 안내만 띄운다."""
            self.dirty["sweep"] = self.dirty["sens"] = True
            self._mark_map_stale()
            self._mark_assist_stale()
            msg = "조건 변경됨"
            for key, lab in (("sweep", "sw_result"), ("sens", "sens_note")):
                w = getattr(self, lab, None)
                if w is None or (key == "sweep" and "sweep" not in self.last) or \
                        (key == "sens" and "sens" not in self.last):
                    continue
                try:
                    w.setText(msg)
                    w.setVisible(True)
                    w.setStyleSheet(f"color:{C['warn']}; font-weight:600;")
                except RuntimeError:
                    pass

        # -- 백그라운드 작업 (GP 계산은 스레드, 화면은 메인 스레드) ---------------------------
        def _run(self, label: str, fn: Callable, done: Callable) -> None:
            if self.busy:
                self.set_status("다른 계산이 진행 중입니다. 끝난 뒤 다시 누르세요.", "warn")
                return
            import time
            self.busy = True
            self._job_t0, self._job_msg = time.time(), f"{label} 계산 중…"
            self.set_status(self._job_msg)
            self.pbar.setValue(0)
            self.pbar.setVisible(True)
            QW.QApplication.setOverrideCursor(Qt.CursorShape.BusyCursor)

            def work() -> None:
                try:
                    r = fn(lambda f: self.jobs.put(("progress", f)))
                    self.jobs.put(("done", label, done, r))
                except Exception as ex:  # noqa: BLE001
                    traceback.print_exc()
                    self.jobs.put(("error", label, ex))
            threading.Thread(target=work, daemon=True).start()

        def _poll(self) -> None:
            try:
                while True:
                    m = self.jobs.get_nowait()
                    if m[0] == "progress":
                        self.pbar.setValue(int(m[1] * 1000))
                        continue
                    if m[0] == "msg":
                        self._job_msg = m[1]
                        continue
                    self.busy = False
                    self.pbar.setVisible(False)
                    QW.QApplication.restoreOverrideCursor()
                    import time
                    took = time.time() - self._job_t0
                    if m[0] == "done":
                        try:
                            m[2](m[3])
                            self.set_status(f"{m[1]} 완료 ({took:.1f} s)", "ok")
                        except Exception as ex:  # noqa: BLE001
                            traceback.print_exc()
                            self.set_status(f"{m[1]} 표시 실패: {ex}", "bad")
                    else:
                        self.set_status(f"{m[1]} 실패: {m[2]}", "bad")
            except queue.Empty:
                pass

        def _tick(self) -> None:
            """계산 중에는 지금 단계와 걸린 시간을 1초마다 보여 준다 (멈춘 것처럼 보이지 않게)."""
            if not self.busy:
                return
            import time
            sec = int(time.time() - self._job_t0)
            self.set_status(f"{self._job_msg}   ·   {sec} s")

        def set_status(self, text: str, kind: str = "info") -> None:
            col = {"ok": C["ok"], "bad": C["bad"], "warn": C["warn"]}.get(kind, C["muted"])
            self.status.setText(text)
            self.status.setStyleSheet(f"color:{col};")

        # -- 모델 열기 ---------------------------------------------------------------------
        def open_models(self) -> None:
            ps, _ = QW.QFileDialog.getOpenFileNames(self, "model.pkl 열기 (여러 개 선택 가능)", "",
                                                    "vminkit 모델 (model.pkl *.pkl);;모든 파일 (*)")
            if ps:
                self.load_models([Path(p) for p in ps])

        def open_config(self) -> None:
            from core.studio_engine import discover_models
            p, _ = QW.QFileDialog.getOpenFileName(self, "노드 설정 (json)", "", "노드 설정 (*.json);;모든 파일 (*)")
            if not p:
                return
            try:
                found = discover_models(p)
            except Exception as ex:  # noqa: BLE001
                QW.QMessageBox.critical(self, "Vmin Studio", f"설정을 읽지 못했습니다.\n{ex}")
                return
            if not found:
                QW.QMessageBox.information(self, "Vmin Studio",
                                           "이 설정의 work_dir/02_train 에서 model.pkl 을 찾지 못했습니다.\n"
                                           "작업 폴더가 다르면 [모델 고르기] 에서 작업 폴더를 선택하세요.\n"
                                           f"(지금 찾은 위치: {Path.cwd()})")
                return
            self.set_node_config(p)
            self.pick_models(found)

        def set_node_config(self, path) -> None:
            """노드 설정에서 corners.per_temperature 를 읽는다 (없으면 False = 25°C corners.json 하나)."""
            from core.studio_engine import corners_per_temperature
            pt = corners_per_temperature(path)
            if pt != self.per_temp:
                self.per_temp = pt
                self.corner_sets = {}          # 다음 모델 불러오기 때 이 규칙으로 다시 찾음

        def pick_models(self, found: List[Path]) -> None:
            """찾은 모델이 여럿이면 고르는 창. 기본: mode 마다 _all(전체 데이터) 이 있으면 그것."""
            if len({p.parent.name.split("_")[0] for p in found}) == len(found):
                self.load_models(found)
                return
            dlg = QW.QDialog(self)
            dlg.setWindowTitle("불러올 모델 고르기")
            l = QW.QVBoxLayout(dlg)
            l.setContentsMargins(24, 20, 24, 18)
            l.addWidget(_lab("불러올 모델", "h2"))
            l.addSpacing(8)
            modes: Dict[str, List[str]] = {}
            for p in found:
                modes.setdefault(p.parent.name.split("_")[0], []).append(p.parent.name)
            prefer = {next((n for n in ns if n.endswith("_all")), ns[0]) for ns in modes.values()}
            boxes = []
            for p in found:
                info = ""
                try:
                    mt = json.loads((p.parent / "meta.json").read_text(encoding="utf-8"))
                    info = f"   ·  {mt.get('metric', '')}  ·  train {mt.get('n_train', '?')}행  ·  {mt.get('created', '')}"
                except Exception:
                    pass
                cb = QW.QCheckBox(f"{p.parent.name}{info}")
                cb.setChecked(p.parent.name in prefer)
                if p.parent.name.endswith("_all"):
                    cb.setToolTip("hold-out 없이 전체 데이터로 학습 (권장)")
                l.addWidget(cb)
                boxes.append((cb, p))
            l.addSpacing(10)
            bb = QW.QDialogButtonBox(QW.QDialogButtonBox.StandardButton.Ok | QW.QDialogButtonBox.StandardButton.Cancel)
            bb.button(QW.QDialogButtonBox.StandardButton.Ok).setText("불러오기")
            bb.button(QW.QDialogButtonBox.StandardButton.Ok).setObjectName("accent")
            bb.button(QW.QDialogButtonBox.StandardButton.Cancel).setText("취소")
            bb.accepted.connect(dlg.accept)
            bb.rejected.connect(dlg.reject)
            l.addWidget(bb)
            if dlg.exec() == QW.QDialog.DialogCode.Accepted:
                sel = [p for cb, p in boxes if cb.isChecked()]
                if sel:
                    self.load_models(sel)

        def load_models(self, paths: List[Path], label: Optional[str] = None, replace: bool = False) -> None:
            """replace: 새 모델을 하나라도 열었으면 전에 열려 있던 모델과 corner 를 모두 닫고 바꾼다."""
            from core.studio_engine import load_model

            def work(prog):
                out, errs = [], []
                for i, p in enumerate(paths):
                    try:
                        out.append(load_model(p, cache=self.cache,
                                              log=lambda m, i=i: self.jobs.put(("msg", f"[{i + 1}/{len(paths)}] {m}"))))
                    except Exception as ex:  # noqa: BLE001
                        errs.append(f"{p}: {ex}")
                    prog((i + 1) / len(paths))
                return out, errs

            def done(r):
                slots, errs = r
                if replace and slots:
                    for n in list(self.engine.slots):
                        self.engine.remove(n)
                    self.colors.clear()
                    self.corner_sets = {}
                    self.last.clear()
                    self.yield_state = None
                    self.values = {}
                for s in slots:
                    if any(o.path == s.path for o in self.engine.slots.values()):
                        continue
                    name, k = s.name, 2
                    while name in self.engine.slots:
                        name = f"{s.name}#{k}"
                        k += 1
                    s.name = name
                    self.engine.add(s)
                if not self.rows or replace:          # 처음 연 모델이면 수율 목표를 그 모델 meta 에서
                    self.yield_state = None
                from core.studio_engine import find_corners
                new = [c for c in find_corners([s.path for s in self.engine.slots.values()], self.per_temp)
                       if str(c) not in {d["path"] for d in self.corner_sets.values()}]
                if new:                    # work_dir/00c_corners/<mode>/corners.json 자동으로
                    self.set_corners(new, quiet=True)
                self._snapshot_files()
                self._rebuild()
                if errs:
                    QW.QMessageBox.warning(self, "Vmin Studio", "못 연 모델:\n\n" + "\n".join(errs))
            from core import accel
            self._run(label or f"모델 {len(paths)}개 불러오기 [계산 장치: {accel.describe()}]", work, done)

        # -- 파일 바뀜 감시 ----------------------------------------------------------
        @staticmethod
        def _file_sig(p) -> Optional[Tuple[int, int]]:
            try:
                st = Path(p).stat()
                return (st.st_size, st.st_mtime_ns)
            except OSError:
                return None

        def _watched(self) -> Dict[str, Tuple[str, str]]:
            """감시할 파일 → (종류, 모델 이름 또는 corner set 키). correction.pkl 은 아직 없어도 생기면 잡는다."""
            from core.corner_correction import FILE_NAME
            out: Dict[str, Tuple[str, str]] = {}
            for n, sl in self.engine.slots.items():
                out[str(sl.path)] = ("model", n)
                wd = Path(sl.path).resolve().parent.parent.parent
                out[str(wd / "00d_corner_mc" / sl.mode / FILE_NAME)] = ("model", n)
            for k, d in self.corner_sets.items():
                if d.get("path"):
                    out[str(d["path"])] = ("corners", k)
            return out

        def _snapshot_files(self) -> None:
            self._watch = {p: self._file_sig(p) for p in self._watched()}
            self._watch_pending = {}

        def _check_files(self) -> None:
            """3초마다: 바뀐 파일이 있고 다음 확인 때도 그대로면(쓰는 중이 아니면) 해당 모델 / corner 를 다시 불러온다."""
            if self.busy or not self.engine.slots:
                return
            changed = {}
            for p, what in self._watched().items():
                sig = self._file_sig(p)
                if p not in self._watch:            # 새로 감시할 파일 (예: 손으로 연 corners.json)
                    self._watch[p] = sig
                elif sig != self._watch[p]:
                    changed[p] = (what, sig)
            if not changed:
                self._watch_pending = {}
                return
            stable = {p: v for p, v in changed.items() if self._watch_pending.get(p) == v[1]}
            self._watch_pending = {p: v[1] for p, v in changed.items()}
            if not stable or len(stable) != len(changed):
                return                      # 아직 쓰는 중일 수 있으니 한 번 더 확인
            models = sorted({w[1] for w, _ in changed.values() if w[0] == "model" and w[1] in self.engine.slots})
            corners = [p for p, (w, sig) in changed.items() if w[0] == "corners" and sig is not None]
            names = [f"{Path(p).parent.name}/{Path(p).name}" for p in changed]
            msg = f"파일이 바뀌어 다시 불러오기 ({', '.join(names)}) — [계산] 을 다시 누르세요"
            self._watch_pending = {}
            if corners:
                self.set_corners(corners, quiet=True)
            if models:
                paths = [Path(self.engine.slots[n].path) for n in models]
                for n in models:
                    self.engine.remove(n)
                self.last.clear()
                self.load_models(paths, label=msg)
            else:
                self.last.clear()
                self._snapshot_files()
                self._rebuild()
                self.set_status(msg, "warn")

        def remove_model(self, name: str) -> None:
            self.engine.remove(name)
            self.colors.pop(name, None)
            self.last.clear()
            self._rebuild()

        def show_model_info(self, name: str) -> None:
            s = self.engine.slots[name]
            m = s.meta
            lines = [f"{s.title}   [{name}]", "", f"파일      {s.path}", f"노드      {s.node}",
                     f"온도      {m.get('temperature_C')} °C", f"생성      {m.get('created')}",
                     f"데이터    {m.get('dataset')}",
                     f"행        전체 {m.get('n_rows')}, train {m.get('n_train')}, hold-out {m.get('n_holdout')}",
                     f"z 목표    {m.get('z_target')}  ({m.get('yield_target')})",
                     f"Vop       {', '.join(_fmt(v, 3) for v in s.vops)}",
                     f"계산 장치 {__import__('core.accel', fromlist=['describe']).describe()}",
                     f"sigma 열  {m.get('sigma_col')}   sigma QC {m.get('sigma_qc')}"]
            nz = m.get("noise", {})
            if nz:
                lines.append(f"MC 잡음   mu {nz.get('mu_mc_sd_mV_median', float('nan')):.3f} mV (고정, 중앙값) + "
                             f"{nz.get('mu_extra_noise_sd_mV', float('nan')):.3f} mV (학습된 추가)")
            lines += ["", f"{'축':<10}{'범위':>26}{'l(mu)':>12}{'l(sigma)':>12}", "-" * 62]
            for a in m.get("axes", []):
                r = m.get("ranges", {}).get(a, [math.nan, math.nan])
                lines.append(f"{a:<10}{_fmt(r[0], 4):>12} ~ {_fmt(r[1], 4):<11}"
                             f"{m.get('lengthscale_mu', {}).get(a, math.nan):>12.3f}"
                             f"{m.get('lengthscale_sigma', {}).get(a, math.nan):>12.3f}")
            lines += ["", "l = lengthscale (표준화 단위). 작을수록 그 축에 민감.",
                      f"상수 축: {m.get('constant_axes') or '없음'}"]
            lines += [f"- {n}" for n in m.get("notes", [])]
            dlg = QW.QDialog(self)
            dlg.setWindowTitle(f"모델 정보 — {name}")
            dlg.resize(820, 600)
            l = QW.QVBoxLayout(dlg)
            l.setContentsMargins(8, 8, 8, 8)
            te = QW.QPlainTextEdit("\n".join(lines))
            te.setReadOnly(True)
            l.addWidget(te)
            dlg.show()

        # -- 저장 / 불러오기 ------------------------------------------------------------------
        def save_fig(self, fig, stem: str) -> None:
            p, _ = QW.QFileDialog.getSaveFileName(self, "그림 저장", f"{stem}.png", "PNG (*.png);;PDF (*.pdf);;SVG (*.svg)")
            if p:
                fig.savefig(p, dpi=200)
                self.set_status(f"저장: {p}", "ok")

        def _save_csv(self, title: str, name: str) -> Optional[str]:
            p, _ = QW.QFileDialog.getSaveFileName(self, title, name, "CSV (*.csv)")
            return p or None

        def save_curves(self) -> None:
            if "curves" not in self.last:
                return
            p = self._save_csv("곡선 CSV", "vop_curves.csv")
            if not p:
                return
            import pandas as pd
            frames = [pd.DataFrame({"model": n, "vop": r["vop"], "mu_mV": r["mu"], "mu_sd_mV": r["mu_sd"],
                                    "sigma_mV": r["sigma"], "sigma_sd_mV": r["sigma_sd"], "z": r["z"]})
                      for n, r in self.last["curves"].items()]
            if self.last.get("curves_t0"):
                for f in frames:
                    f.insert(1, "time", "EOL")
                frames += [pd.DataFrame({"model": n, "time": "T0", "vop": r["vop"], "mu_mV": r["mu"],
                                         "mu_sd_mV": r["mu_sd"], "sigma_mV": r["sigma"], "sigma_sd_mV": r["sigma_sd"],
                                         "z": r["z"]}) for n, r in self.last["curves_t0"].items()]
            df = pd.concat(frames)
            for a, v in self.cond().items():
                df[a] = v
            df["z_target"] = self.z_target()
            df.to_csv(p, index=False)
            self.set_status(f"저장: {p}", "ok")

        @staticmethod
        def _write_tables(path: str, tables: List[Tuple[str, Any]]) -> None:
            """여러 표를 CSV 하나에: 표 제목 줄, 표, 빈 줄. Excel 에서 한글이 깨지지 않게 utf-8-sig."""
            import csv
            import io
            buf = io.StringIO()
            for i, (title, df) in enumerate(tables):
                if i:
                    buf.write("\n")
                if title:
                    csv.writer(buf, lineterminator="\n").writerow([title])
                df.to_csv(buf, index=False, float_format="%.4f")
            Path(path).write_text(buf.getvalue(), encoding="utf-8-sig")

        def _vcol(self, n: str) -> str:
            return f"{self.engine.slots[n].title} Vmin (V)"

        @staticmethod
        def _vval(v: float) -> Any:
            """CSV 값: Vmin (Vop 범위 밖은 외삽 추정값 그대로), 추정도 못 하면 'fail'."""
            import numpy as np
            return round(float(v), 4) if np.isfinite(v) else "fail"

        def _vflag(self, v: float) -> str:
            """Vmin 칸 표시: Vop 상한 초과(= 원래 빈칸, 외삽값으로 채움) / 하한 통과 / fail. 빈칸 = Vop 범위 안 계산값."""
            import numpy as np
            vlo, vhi = self.engine.vop_bounds()
            if not np.isfinite(v):
                return "fail"
            return f"Vop>{vhi:g} 외삽" if v > vhi + 1e-9 else (f"≤{vlo:g}" if v <= vlo + 1e-9 else "")

        def _filled(self, res) -> Any:
            """CSV 용 Vmin: 계산값(하한 통과 = 하한) 그대로, 비어 있는(Vop 상한까지 미달) 칸만 외삽 추정값으로 채움."""
            import numpy as np
            from core.studio_engine import effective_vmin, extended_vmin
            vb = self.engine.vop_bounds()
            v = effective_vmin(res, vb)
            return np.where(np.isnan(v), extended_vmin(res, vb), v)

        def _flags(self, cols: Dict[str, Any], axis_out=None) -> List[str]:
            """모드별 Vop 외삽 + 축(학습 범위) 외삽 → '외삽' 열 (예: 'Read Vop>0.8; 축')."""
            import numpy as np
            names = list(cols)
            n = len(next(iter(cols.values()))) if cols else 0
            out = []
            for i in range(n):
                parts = []
                for nm in names:
                    f = self._vflag(cols[nm][i])
                    if f:
                        parts.append(f"{self.engine.slots[nm].title.split(' ·')[0]} {f}")
                if axis_out is not None and bool(np.asarray(axis_out)[i]):
                    parts.append("축 외삽")
                out.append("; ".join(parts))
            return out

        def _chip_ext(self, cols: Dict[str, Any]):
            """모드별 (외삽 포함) Vmin 중 큰 값, 하나라도 fail 이면 NaN."""
            import numpy as np
            E = np.vstack([np.asarray(v, float) for v in cols.values()])
            return np.where(np.isnan(E).any(axis=0), np.nan, np.max(np.where(np.isnan(E), -np.inf, E), axis=0))

        def _cond_table(self, cond: Dict[str, float], skip=(), extra: Optional[Dict[str, Any]] = None):
            import pandas as pd
            rows = [{"항목": self._csv_axis(a), "값": v} for a, v in cond.items() if a not in skip]
            for k, v in (extra or {}).items():
                rows.append({"항목": k, "값": v})
            return pd.DataFrame(rows)

        @staticmethod
        def _corner_filled(cr: Dict[str, Any]) -> Dict[str, Any]:
            """corner Vmin: 계산값 그대로, 비어 있는 것만 외삽 추정값."""
            import numpy as np
            ext = cr.get("ext") or {}
            return {n: np.where(np.isnan(v), ext.get(n, v), v) for n, v in cr["vmin"].items()}

        def _corner_frame(self, cr: Dict[str, Any]):
            """Global corner 표 (화면 표와 같은 모양): 행 = 모드 (+ Vmin), 열 = TT, corner..., Worst."""
            import numpy as np
            import pandas as pd
            rows = []
            wv = []
            ext = self._corner_filled(cr)
            for n, sl in self.engine.slots.items():
                wc = cr["worst_of"][n]
                w = ext[n][cr["names"].index(wc)]
                wv.append(np.inf if np.isnan(w) else w)
                row = {"": sl.title}
                row.update({c: self._vval(v) for c, v in zip(cr["names"], ext[n])})
                row["Worst"] = self._vval(w)
                row["Worst corner"] = wc
                row["비고"] = ", ".join(f"{c} {self._vflag(v)}" for c, v in zip(cr["names"], ext[n]) if self._vflag(v))
                rows.append(row)
            if len(self.engine.slots) > 1:
                ch = np.where(np.isnan(cr["chip"]), self._chip_ext(ext), cr["chip"])
                row = {"": "Vmin (Read / Write max)"}
                row.update({c: self._vval(v) for c, v in zip(cr["names"], ch)})
                mw = max(wv)
                row["Worst"] = self._vval(mw if np.isfinite(mw) else np.nan)
                row["Worst corner"] = ""
                row["비고"] = ", ".join(f"{c} {self._vflag(v)}" for c, v in zip(cr["names"], ch) if self._vflag(v))
                rows.append(row)
            return pd.DataFrame(rows)

        def save_point(self) -> None:
            """현재 조건 Vmin 탭: 조건, 모드별 Vmin (±1σ), Global corner 표."""
            if "pred" not in self.last:
                self.set_status("먼저 [계산] 하세요", "warn")
                return
            p = self._save_csv("현재 조건 Vmin CSV", "vmin_point.csv")
            if not p:
                return
            import numpy as np
            import pandas as pd
            d = self.last["pred"]
            vlo, vhi = self.engine.vop_bounds()
            from core.studio_engine import _extend_vmin

            def vmin_rows(res, pts) -> List[Dict[str, Any]]:
                rows = []
                xv = {}
                for n, r in res.items():
                    # 계산값은 그대로, 비어 있는(Vop 상한까지 미달) 경우만 Contour 와 같은 방식의 외삽 추정값으로 채운다
                    if r["censored"]:
                        x = vlo
                    elif np.isfinite(r["vmin"]):
                        x = float(r["vmin"])
                    else:
                        x = float(_extend_vmin(np.asarray(r["z"], float)[None], d["z"], np.asarray(r["vop"], float),
                                               np.array([np.nan]), np.array([False]))[0])
                    xv[n] = x
                    lo_ok, hi_ok = np.isfinite(r["vmin_lo"]), np.isfinite(r["vmin_hi"])
                    in_rng = np.isfinite(r["vmin"]) and not r["censored"]
                    rows.append({"모드": self.engine.slots[n].title, "기준점": pts[n][0],
                                 "Vmin (V)": self._vval(x),
                                 "−1σ (V)": self._vval(r["vmin_lo"]) if (in_rng and lo_ok) else "",
                                 "+1σ (V)": self._vval(r["vmin_hi"]) if (in_rng and hi_ok) else "",
                                 "비고": "; ".join(t for t in (self._vflag(x), ", ".join(
                                     "축 외삽 " + a for a in self.engine.out_of_range(self.engine.slots[n], pts[n][1])))
                                     if t)})
                if len(rows) > 1:
                    v = float(self._chip_ext({n: [x] for n, x in xv.items()})[0])
                    rows.append({"모드": "Vmin (Read / Write max)", "기준점": "", "Vmin (V)": self._vval(v),
                                 "비고": self._vflag(v)})
                return rows
            rows = vmin_rows(d["res"], d["pts"])
            if d["eol"]:
                rows = [{"시점": "T0", **r} for r in vmin_rows(d["res0"], d["pts0"])] + \
                       [{"시점": "EOL", **r} for r in rows]
            goal = {}
            if d["eol"]:
                try:
                    t = float(self.pr_target.text())
                    goal = {"T0 목표 Vmin (V)": t, "EOL 목표 Vmin (V)": round(t + d["eol"]["gb"], 6)}
                except ValueError:
                    pass
            tables = [("조건", self._cond_table(d["cond"], extra={**self._eol_info(d["eol"]), **goal, "기준": d["basis"],
                                                                  "목표 z": round(d["z"], 4),
                                                                  "Global 개선 (%)": d["improve"],
                                                                  "MC corner 보정": self.engine.corr_mode
                                                                  if self.engine.has_correction() else "없음"})),
                      ("Vmin", pd.DataFrame(rows))]
            if d.get("corner") is not None:
                tables.append(("Global corner Vmin (V)" + (" EOL" if d["eol"] else ""), self._corner_frame(d["corner"])))
            self._write_tables(p, tables)
            self.set_status(f"저장: {p}", "ok")

        def _add_t0(self, df, res0) -> None:
            """EOL 결과 표에 비교용 T0 Vmin 열 (Vmin 열 자체는 EOL)."""
            cols = {n: self._filled(r) for n, r in res0.items()}
            for n, v in cols.items():
                df["T0 " + self._vcol(n)] = [self._vval(x) for x in v]
            if len(cols) > 1:
                df["T0 Vmin (Read / Write max) (V)"] = [self._vval(x) for x in self._chip_ext(cols)]

        def _aged_out(self, cond: Dict[str, float], moved: Dict[str, Any], eol: Dict[str, Any]):
            """점마다 EOL 열화를 더한 조건이 학습 범위 밖인가. moved = 움직인 축 → 점마다의 T0 값."""
            import numpy as np
            from core.studio_engine import age_conditions
            ax = list(cond)
            conds = np.tile([float(cond[a]) for a in ax], (len(next(iter(moved.values()))), 1))
            for a, v in moved.items():
                conds[:, ax.index(a)] = v
            return self.engine.out_mask(age_conditions(conds, ax, eol["aging"]), ax)

        def save_sweep(self) -> None:
            """단일축: 조건, 축 값별 모드 Vmin + Vmin (max)."""
            if "sweep" not in self.last:
                self.set_status("먼저 [계산] 하세요", "warn")
                return
            p = self._save_csv("단일축 CSV", "vmin_sweep.csv")
            if not p:
                return
            import numpy as np
            import pandas as pd
            a, xs, res, chip = self.last["sweep"]
            from core.studio_engine import extended_vmin
            vb = self.engine.vop_bounds()
            df = pd.DataFrame({self._csv_axis(a): xs})
            cols = {n: self._filled(r) for n, r in res.items()}   # 비어 있는 칸만 외삽 추정값
            for n, v in cols.items():
                df[self._vcol(n)] = [self._vval(x) for x in v]
            if len(res) > 1:
                df["Vmin (Read / Write max) (V)"] = [self._vval(x) for x in self._chip_ext(cols)]
            lo, hi = self.engine.axis_range(a)
            out = np.array([(x < lo - 1e-9 or x > hi + 1e-9) for x in xs])
            eol, res0 = self.last.get("sweep_eol", (None, None))
            if eol:
                self._add_t0(df, res0)
                out |= self._aged_out(self.last["sweep_cond"], {a: xs}, eol)
            df["비고"] = self._flags(cols, out)
            basis = self.last.get("sweep_basis", "TT")
            self._write_tables(p, [("조건", self._cond_table(self.cond(), skip=(a,),
                                                             extra={**self._eol_info(eol),
                                                                    "기준": "TT" if basis == "TT" else "Worst corner",
                                                                    "목표 z": round(self.z_target(), 4)})),
                                   ("Vmin", df)])
            self.set_status(f"저장: {p}", "ok")

        @staticmethod
        def _csv_axis(a: str) -> str:
            """CSV 열 이름: 슬라이더 이름 [축] (단위)."""
            from core.studio_engine import axis_label, axis_unit
            u = axis_unit(a)
            return f"{axis_label(a)} [{a}]" + (f" ({u})" if u else "")

        def save_map(self) -> None:
            """Contour: 조건, Global corner 표 (corner 위치 + Vmin), 격자 표 (설정한 격자 수, 점마다 Vmin)."""
            if "map" not in self.last:
                self.set_status("먼저 Contour [계산] 하세요", "warn")
                return
            p = self._save_csv("Contour CSV", "vmin_contour.csv")
            if not p:
                return
            import numpy as np
            import pandas as pd
            from core.studio_engine import chip_vmin, corners_for, extended_vmin
            xa, xs, ya, ys, res, cond, z_t = self.last["map"]
            vb = self.engine.vop_bounds()
            ref = self._tt_abs() if (self.mp_abs.isEnabled() and self.mp_abs.isChecked()) else {}
            ox, oy = ref.get(xa, 0.0), ref.get(ya, 0.0)
            cx, cy = self._csv_axis(xa), self._csv_axis(ya)
            XX, YY = np.meshgrid(xs, ys)
            g = pd.DataFrame({cx: XX.ravel(), cy: YY.ravel()})
            if ref:
                g[f"{cx} 절대값"] = XX.ravel() + ox
                g[f"{cy} 절대값"] = YY.ravel() + oy
            # Vmin = 계산값 그대로, 비어 있는(Vop 상한까지 미달) 칸만 외삽 추정값으로 채움 (외삽 열에 표시)
            cols = {n: self._filled(r) for n, r in res.items()}
            for n, v in cols.items():
                g[self._vcol(n)] = [self._vval(x) for x in v]
            if len(res) > 1:
                g["Vmin (Read / Write max) (V)"] = [self._vval(x) for x in self._chip_ext(cols)]
            try:
                tgt = float(self.mp_target.text())
            except ValueError:
                tgt = float("nan")
            eol, res0 = self.last.get("map_eol", (None, None))
            tgt0 = tgt
            goal: Dict[str, Any] = {"목표 Vmin (V)": tgt}
            if eol:
                tgt = tgt0 + eol["gb"]             # EOL 목표 = T0 목표 + Guard band
                goal = {"T0 목표 Vmin (V)": tgt0, "EOL 목표 Vmin (V)": round(tgt, 6)}
            ext = {n: extended_vmin(r, vb) for n, r in res.items()}        # 화면 Pass/Fail 과 같은 값으로 판정
            for n, v in ext.items():
                g[f"{self.engine.slots[n].title} pass"] = v <= tgt
            if len(res) > 1:
                g["pass"] = self._chip_ext(ext) <= tgt
            if eol:
                self._add_t0(g, res0)
                ext0 = {n: extended_vmin(r, vb) for n, r in res0.items()}
                g["T0 pass"] = (self._chip_ext(ext0) if len(res) > 1 else next(iter(ext0.values()))) <= tgt0
            for n, r in (self.last.get("map_raw") or {}).items():         # 보정 전 (메인 모델 그대로)
                g[f"{self.engine.slots[n].title} Vmin 보정 전 (V)"] = [self._vval(x) for x in self._filled(r)]
            (txl, txh), (tyl, tyh) = self.engine.axis_range(xa), self.engine.axis_range(ya)
            out = (XX.ravel() < txl - 1e-9) | (XX.ravel() > txh + 1e-9) | \
                  (YY.ravel() < tyl - 1e-9) | (YY.ravel() > tyh + 1e-9)
            if eol:
                out |= self._aged_out(cond, {xa: XX.ravel(), ya: YY.ravel()}, eol)
            g["비고"] = self._flags(cols, out)
            basis, cr, sets, imp = self.last.get("map_corner", ("TT", None, {}, 0.0))
            tables = [("조건", self._cond_table(cond, skip=(xa, ya), extra={**self._eol_info(eol), "목표 z": round(z_t, 4),
                                                                              "기준": basis, **goal}))]
            n_c = 0
            if cr is not None:
                # 모드마다 자기 corner 파일의 점 (화면 box 와 같은 점·같은 값)
                k = max(0.0, 1.0 - imp / 100.0)
                cf_v = self._corner_filled(cr)
                cf_chip = np.where(np.isnan(cr["chip"]), self._chip_ext(cf_v), cr["chip"])
                rows = []
                for c in cr["names"]:
                    i = cr["names"].index(c)
                    row: Dict[str, Any] = {"Corner": c}
                    for n, sl in self.engine.slots.items():
                        off = (corners_for(sets, sl.mode, sl.temperature) or {}).get(c, {})
                        if "X" not in row:
                            row["X"], row["Y"] = cond[xa] + k * off.get(xa, 0.0), cond[ya] + k * off.get(ya, 0.0)
                        row[self._vcol(n)] = self._vval(cf_v[n][i])
                    if len(self.engine.slots) > 1:
                        row["Vmin (Read / Write max) (V)"] = self._vval(cf_chip[i])
                    row["비고"] = self._flags({n: [cf_v[n][i]] for n in self.engine.slots})[0]
                    rows.append(row)
                cf = pd.DataFrame(rows).rename(columns={"X": cx, "Y": cy})
                if ref:
                    cf.insert(3, f"{cy} 절대값", cf[cy] + oy)
                    cf.insert(3, f"{cx} 절대값", cf[cx] + ox)
                tables.append((f"Global corner Vmin (Global 개선 {_fmt(imp, 2)} %)", cf))
                n_c = len(cf)
            tables.append((f"격자 Vmin ({len(xs)} x {len(ys)})", g))
            self._write_tables(p, tables)
            self.set_status(f"저장: {p}  (격자 {len(xs)}×{len(ys)} + corner {n_c} 점)", "ok")

        def save_sens(self) -> None:
            """민감도 CSV: 조건 + 항목별 필요 변화량 (미달) / 허용 범위 (통과)."""
            if "sens" not in self.last:
                return
            p = self._save_csv("민감도 CSV", "sensitivity.csv")
            if not p:
                return
            import pandas as pd
            out = self.last["sens"]
            rows = []
            for r in out["rows"]:
                u = f" ({r['unit']})" if r["unit"] in ("mV", "%") else ""
                at = lambda d: None if d is None else r["now"] + d  # noqa: E731
                rows.append({"항목": r["name"] + u, "현재": r["now"], "필요 값": at(r["need"]), "필요 변화량": r["need"],
                             "허용 하한": at(r["dn"]), "허용 상한": at(r["up"]),
                             "범위 하한": at(r["lo"]), "범위 상한": at(r["hi"]),
                             "목표 만족 구간": " / ".join(f"{at(a):.4g} ~ {at(b):.4g}" for a, b in r["zones"]),
                             "단독 최저 Vmin (V)": self._vval(r["best"]), "최저일 때 값": at(r["best_at"]),
                             "민감도 step": r["step"], "ΔVmin (mV)": r["slope"] * 1e3})
            info = {"기준": out["basis"], "목표 z": round(out["z"], 4), "목표 Vmin (V)": out["target"],
                    "현재 Vmin (V)": self._vval(out["vmin"]), "결정": self.engine.slots[out["by"]].title}
            self._write_tables(p, [("조건", self._cond_table(out["cond"], extra=info)), ("민감도", pd.DataFrame(rows))])
            self.set_status(f"저장: {p}", "ok")

        def save_condition(self) -> None:
            if not self.values:
                return
            p, _ = QW.QFileDialog.getSaveFileName(self, "조건 저장", "condition.json", "JSON (*.json)")
            if p:
                d = {"axes": self.cond(), "eol": dict(self.eol), "z_target": self.z_target(),
                     "yield_target": {"array_mb": self.e_mb.text(), "yield_pct": self.e_yield.text(),
                                      "z_direct": self.cb_z.isChecked()},
                     "models": [str(s.path) for s in self.engine.slots.values()]}
                Path(p).write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
                self.set_status(f"저장: {p}", "ok")

        def load_condition(self) -> None:
            if not self.rows:
                self.set_status("모델을 먼저 불러오세요", "warn")
                return
            p, _ = QW.QFileDialog.getOpenFileName(self, "조건 불러오기", "", "JSON (*.json)")
            if not p:
                return
            d = json.loads(Path(p).read_text(encoding="utf-8"))
            ax = d.get("axes", d)
            skipped = [k for k in ax if k not in self.values]
            for k, v in ax.items():
                if k in self.values:
                    self.values[k] = float(v)
            both = bool(self.values.get("nbl") and self.values.get("cpl"))
            if both:                           # 예전에 둘 다 넣고 저장한 조건
                self.values["cpl"] = 0.0
            self._sync_rows()
            for k, v in (d.get("eol") or {}).items():
                if k in self.eol:
                    self.eol[k] = float(v)
                    self.eol_edits[k].setText(_fmt(self.eol[k], 2))
            self._eol_head()
            yt = d.get("yield_target")
            if isinstance(yt, dict):
                self.e_mb.setText(str(yt.get("array_mb", self.e_mb.text())))
                self.e_yield.setText(str(yt.get("yield_pct", self.e_yield.text())))
                self.cb_z.setChecked(bool(yt.get("z_direct", False)))
                if d.get("z_target") is not None:
                    self.e_z.setText(_fmt(float(d["z_target"]), 3))
            self.refresh(all_tabs=True)
            self.set_status(f"불러옴: {p}" + (f" (모델에 없는 축 무시: {', '.join(skipped)})" if skipped else "")
                            + ("  ·  NBL 과 CPL 이 모두 있어 CPL 을 0 으로 바꿨습니다" if both else ""), "warn" if both else "ok")

        def copy_condition(self) -> None:
            QW.QApplication.clipboard().setText(", ".join(f"{a}={_fmt(v, 4)}" for a, v in self.cond().items()))
            self.set_status("조건을 클립보드에 복사했습니다", "ok")

        def show_help(self) -> None:
            QW.QMessageBox.information(self, "Vmin Studio 사용법", (__doc__ or "").strip())


# ---------------------------------------------------------------------------
# 화면과 무관한 도우미 (시험에서도 쓴다)
# ---------------------------------------------------------------------------
def _segments(xs, ok) -> List[tuple]:
    segs, start, prev = [], None, None
    for x, o in zip(xs, ok):
        if o and start is None:
            start = x
        if not o and start is not None:
            segs.append((start, prev))
            start = None
        prev = x
    if start is not None:
        segs.append((start, xs[-1]))
    return segs


def _cell(v) -> str:
    if isinstance(v, float):
        if math.isnan(v):
            return ""
        return f"{v:.4f}" if abs(v) < 1e4 else f"{v:.4g}"
    return str(v)


BOTH_ASSIST = "오류: NBL, CPL 동시 입력"


def batch_predict(engine, df, cond: Dict[str, float], z_t: float, progress=None):
    """조건 DataFrame → (결과 DataFrame, 채운 축 목록). Vmin = 모드 중 최댓값."""
    import numpy as np
    from core.studio_engine import chip_vmin
    axes = engine.axes()
    missing = [a for a in axes if a not in df.columns]
    X = np.column_stack([df[a].astype(float).to_numpy() if a in df.columns else np.full(len(df), cond[a])
                         for a in axes]) if len(df) else np.zeros((0, len(axes)))
    # NBL / CPL 은 하나만: 왼쪽 값으로 채운 쪽은 CSV 가 다른 쪽을 쓰는 행에서 0, CSV 에 둘 다 있으면 그 행은 오류
    both = np.zeros(len(df), bool)
    if "nbl" in axes and "cpl" in axes and len(df):
        i, j = axes.index("nbl"), axes.index("cpl")
        both = (np.abs(X[:, i]) > 1e-12) & (np.abs(X[:, j]) > 1e-12)
        for k, a in ((i, "nbl"), (j, "cpl")):
            if a in missing:
                X[both, k] = 0.0
                both[:] = False
    out = df.copy()
    res = {}
    names = list(engine.slots)
    vb = engine.vop_bounds()
    for i, n in enumerate(names):
        s = engine.slots[n]
        r = engine.vmin_batch(s, X, axes, z_t,
                              progress=(lambda f, i=i: progress((i + f) / len(names))) if progress else None)
        res[n] = r
        out[f"vmin_{n}_V"] = np.round(np.where(r.censored, vb[0], r.vmin), 5)
        out[f"status_{n}"] = np.where(r.censored, f"<={vb[0]:g}V", np.where(np.isnan(r.vmin), f">{vb[1]:g}V fail", "ok"))
    if names:
        chip, idx = chip_vmin(res, vb)
        out["vmin_V"] = np.round(chip, 5)
        out["binding"] = [names[k] if np.isfinite(v) else "" for k, v in zip(idx, chip)]
        allc = np.all([res[n].censored for n in names], axis=0)
        out["status"] = np.where(np.isnan(chip), f">{vb[1]:g}V fail", np.where(allc, f"<={vb[0]:g}V", "ok"))
        ext = []
        for row in X:
            c = dict(zip(axes, row))
            bad = sorted({a for n in names for a in engine.out_of_range(engine.slots[n], c)})
            ext.append(" ".join(bad))
        out["extrapolated_axes"] = ext
        if both.any():
            out.loc[both, [c for c in out.columns if c == "vmin_V" or c in {f"vmin_{n}_V" for n in names}]] = np.nan
            out.loc[both, "binding"] = ""
            out.loc[both, ["status"] + [f"status_{n}" for n in names]] = BOTH_ASSIST
    out.attrs["z_target"] = z_t
    return out, missing


if __name__ == "__main__":
    main()
