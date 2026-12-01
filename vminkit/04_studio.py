"""4단계(활용): Vmin Studio — 학습된 read / write 모델로 Vmin 을 보는 GUI.

    python vminkit/04_studio.py                                   # 화면에서 모델 열기
    python vminkit/04_studio.py --config vminkit/configs/my_node.json   # 그 노드의 02_train 모델 전부
    python vminkit/04_studio.py --model work/my_node/02_train/read_all/model.pkl work/.../write_all/model.pkl

화면
  - 왼쪽: 수율 목표(array Mb, yield → z)와 공정 조건. 축·범위·기준값은 모델 meta 에서 자동으로 온다.
  - 예측: 모드별 Vmin (모델 불확도 ±1σ), 칩 Vmin (= 모드 중 가장 높은 값), mu / sigma / z 곡선.
  - 1축 sweep: 한 축만 움직였을 때 Vmin, 목표 Vmin 을 만족하는 구간 (1축 inverse).
  - 2D map: 두 축 평면의 Vmin 지도와 목표 Vmin 경계 (process window).
  - 민감도: 축마다 학습 범위 끝까지 옮겼을 때 Vmin 변화 (tornado).
  - 일괄 예측: 조건 CSV → Vmin CSV.

tkinter(Python 표준) + matplotlib 만 쓴다. 추가 설치 없음. 리눅스 서버에서는 X11 화면(MobaXterm,
ssh -X, VNC 등)이 있어야 한다. 모델 파일(model.pkl)은 pickle 이라 직접 학습한 파일만 연다.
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
    "bad": "#D0312D", "bad_soft": "#FDECEC", "header": "#141A26",
}
MODEL_COLORS = ["#3451D1", "#E0661A", "#1E8E4E", "#9C36B5", "#0C8599", "#C2255C"]
FONT_CANDIDATES = ["Pretendard", "Noto Sans KR", "Noto Sans CJK KR", "NanumGothic", "NanumBarunGothic",
                   "Malgun Gothic", "맑은 고딕", "Apple SD Gothic Neo", "WenQuanYi Zen Hei",
                   "Segoe UI", "DejaVu Sans"]


def _fmt(v: float, nd: int) -> str:
    s = f"{v:.{nd}f}"
    return "0" if s in ("-0", "-0.0", "-0.00", "-0.000") else s.rstrip("0").rstrip(".") if "." in s else s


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
    ap.add_argument("--config", help="노드 설정 json. work_dir/02_train/*/model.pkl 을 찾아 연다")
    ap.add_argument("--model", nargs="*", default=[], help="model.pkl 경로 (여러 개)")
    ap.add_argument("--vop-step", type=float, default=0.005, help="Vmin 계산용 Vop 격자 간격 V (기본 0.005)")
    ap.add_argument("--scale", type=float, default=None, help="화면 배율 (예: 1.25). 글자가 너무 작거나 클 때")
    a = ap.parse_args(argv)

    try:
        import tkinter as tk
    except ImportError:
        raise SystemExit("tkinter 가 없습니다. 이 Python 에 Tk 가 빠져 있습니다 "
                         "(RHEL/CentOS: python38-tkinter, Ubuntu: python3.8-tk 패키지 필요).")
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        raise SystemExit("화면(DISPLAY)이 없습니다. MobaXterm / ssh -X / VNC 처럼 X11 화면이 있는 곳에서 실행하세요.")
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # 흐릿한 글자 방지
        except Exception:
            pass

    import matplotlib
    matplotlib.use("TkAgg")

    root = tk.Tk()
    if a.scale:
        root.tk.call("tk", "scaling", a.scale * 96 / 72)
    app = StudioApp(root, vop_step=a.vop_step)
    paths: List[Path] = []
    from core.studio_engine import discover_models
    if a.config:
        paths += discover_models(a.config)
        if not paths:
            print(f"[주의] {a.config} 의 work_dir 에서 model.pkl 을 못 찾았습니다.")
    paths += [Path(p) for p in a.model]
    if paths:
        root.after(200, lambda: app.load_models(paths))
    root.mainloop()


# ---------------------------------------------------------------------------
# 앱
# ---------------------------------------------------------------------------
class StudioApp:
    def __init__(self, root, vop_step: float = 0.005) -> None:
        import tkinter as tk
        from tkinter import ttk

        from core.studio_engine import Engine

        self.tk, self.ttk = tk, ttk
        self.root = root
        self.engine = Engine(vop_step=vop_step)
        self.values: Dict[str, float] = {}
        self.colors: Dict[str, str] = {}
        self.jobs: "queue.Queue[tuple]" = queue.Queue()
        self.busy = False
        self._refresh_after: Optional[str] = None
        self._auto_after: Optional[str] = None
        self.dirty = {"sweep": True, "map": True, "sens": True}
        self.last: Dict[str, Any] = {}

        root.title("Vmin Studio")
        root.geometry("1440x900")
        root.minsize(1120, 720)
        root.configure(bg=C["bg"])
        self._fonts()
        self._style()
        self._mpl_style()
        self._menu()
        self._layout()
        self._rebuild()
        root.after(60, self._poll)

    # -- 기본 모양 ----------------------------------------------------------------
    def _fonts(self) -> None:
        from tkinter import font as tkfont
        fams = set(tkfont.families(self.root))
        fam = next((f for f in FONT_CANDIDATES if f in fams), tkfont.nametofont("TkDefaultFont").actual()["family"])
        self.family = fam
        self.f = {
            "base": tkfont.Font(self.root, family=fam, size=10),
            "small": tkfont.Font(self.root, family=fam, size=9),
            "bold": tkfont.Font(self.root, family=fam, size=10, weight="bold"),
            "h1": tkfont.Font(self.root, family=fam, size=14, weight="bold"),
            "h2": tkfont.Font(self.root, family=fam, size=11, weight="bold"),
            "kpi": tkfont.Font(self.root, family=fam, size=24, weight="bold"),
            "logo": tkfont.Font(self.root, family=fam, size=13, weight="bold"),
        }
        for n in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            try:
                tkfont.nametofont(n).configure(family=fam, size=10)
            except Exception:
                pass

    def _style(self) -> None:
        ttk = self.ttk
        s = ttk.Style(self.root)
        s.theme_use("clam")
        f = self.f
        s.configure(".", background=C["bg"], foreground=C["text"], font=f["base"], bordercolor=C["border"],
                    lightcolor=C["border"], darkcolor=C["border"], troughcolor=C["border"], focuscolor=C["accent"])
        for name, bg in (("TFrame", C["bg"]), ("Card.TFrame", C["surface"]), ("Side.TFrame", C["surface"])):
            s.configure(name, background=bg)
        for name, bg, fg, font in (
                ("TLabel", C["bg"], C["text"], f["base"]), ("Muted.TLabel", C["bg"], C["muted"], f["small"]),
                ("H1.TLabel", C["bg"], C["text"], f["h1"]),
                ("Card.TLabel", C["surface"], C["text"], f["base"]),
                ("CardBold.TLabel", C["surface"], C["text"], f["bold"]),
                ("CardH2.TLabel", C["surface"], C["text"], f["h2"]),
                ("CardMuted.TLabel", C["surface"], C["muted"], f["small"]),
                ("CardSubtle.TLabel", C["surface"], C["subtle"], f["small"]),
                ("KPI.TLabel", C["surface"], C["text"], f["kpi"]),
                ("Section.TLabel", C["surface"], C["muted"], f["bold"])):
            s.configure(name, background=bg, foreground=fg, font=font)
        s.configure("TButton", padding=(12, 6), relief="solid", borderwidth=1, background=C["surface"],
                    foreground=C["text"],
                    bordercolor=C["border_strong"], lightcolor=C["surface"], darkcolor=C["surface"])
        s.map("TButton", background=[("active", C["accent_soft"]), ("disabled", C["bg"])],
              foreground=[("disabled", C["subtle"])], bordercolor=[("active", C["accent"])])
        s.configure("Accent.TButton", background=C["accent"], foreground="#FFFFFF", bordercolor=C["accent"],
                    lightcolor=C["accent"], darkcolor=C["accent"], font=f["bold"])
        s.map("Accent.TButton", background=[("active", C["accent_hover"]), ("disabled", C["border_strong"])],
              foreground=[("disabled", "#FFFFFF")], bordercolor=[("active", C["accent_hover"])])
        s.configure("Small.TButton", padding=(8, 3), font=f["small"])
        s.configure("Link.TButton", padding=(4, 2), background=C["surface"], foreground=C["accent"],
                    bordercolor=C["surface"], relief="flat", font=f["small"])
        s.map("Link.TButton", background=[("active", C["accent_soft"])], bordercolor=[("active", C["accent_soft"])])
        s.configure("TEntry", fieldbackground=C["surface"], bordercolor=C["border_strong"], padding=(6, 3),
                    insertcolor=C["text"])
        s.map("TEntry", bordercolor=[("focus", C["accent"])], lightcolor=[("focus", C["accent"])])
        s.configure("Bad.TEntry", fieldbackground=C["warn_soft"], bordercolor=C["warn"], foreground=C["warn"])
        s.configure("TCombobox", fieldbackground=C["surface"], background=C["surface"], padding=(6, 3),
                    bordercolor=C["border_strong"], arrowcolor=C["muted"])
        s.map("TCombobox", fieldbackground=[("readonly", C["surface"])], bordercolor=[("focus", C["accent"])])
        s.configure("TSpinbox", fieldbackground=C["surface"], padding=(6, 3), bordercolor=C["border_strong"],
                    arrowcolor=C["muted"])
        s.configure("Horizontal.TScale", background=C["surface"], troughcolor=C["border"],
                    bordercolor=C["surface"], lightcolor=C["surface"], darkcolor=C["surface"], sliderlength=16)
        s.configure("TCheckbutton", background=C["surface"], foreground=C["text"], font=f["small"])
        s.configure("TCheckbutton", indicatorbackground=C["surface"], indicatorforeground=C["accent"],
                    indicatormargin=(0, 0, 6, 0), upperbordercolor=C["border_strong"], lowerbordercolor=C["border_strong"])
        s.map("TCheckbutton", background=[("active", C["surface"])],
              indicatorbackground=[("selected", C["accent_soft"])])
        s.configure("TNotebook", background=C["bg"], borderwidth=0, tabmargins=(0, 0, 0, 0))
        s.configure("TNotebook.Tab", padding=(16, 8), background=C["bg"], foreground=C["muted"], borderwidth=0,
                    font=f["bold"], lightcolor=C["bg"], bordercolor=C["bg"])
        s.map("TNotebook.Tab", background=[("selected", C["surface"]), ("active", C["accent_soft"])],
              foreground=[("selected", C["accent"]), ("active", C["text"])],
              lightcolor=[("selected", C["accent"])], expand=[("selected", (0, 0, 0, 0))])
        s.configure("Treeview", background=C["surface"], fieldbackground=C["surface"], rowheight=24,
                    bordercolor=C["border"], font=f["small"])
        s.configure("Treeview.Heading", background=C["bg"], foreground=C["muted"], font=f["small"],
                    relief="flat", bordercolor=C["border"])
        s.map("Treeview", background=[("selected", C["accent_soft"])], foreground=[("selected", C["text"])])
        s.configure("Horizontal.TProgressbar", background=C["accent"], troughcolor=C["border"],
                    bordercolor=C["border"], lightcolor=C["accent"], darkcolor=C["accent"], thickness=6)
        s.configure("Vertical.TScrollbar", background=C["surface"], troughcolor=C["surface"],
                    bordercolor=C["surface"], arrowcolor=C["subtle"], lightcolor=C["surface"], darkcolor=C["surface"])

    def _mpl_style(self) -> None:
        import logging

        import matplotlib as mpl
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
            "axes.facecolor": C["surface"], "savefig.facecolor": "white", "axes.unicode_minus": False, "axes.axisbelow": True,
        })
        if fam:
            mpl.rcParams["font.family"] = [fam, "DejaVu Sans"]

    def _menu(self) -> None:
        tk = self.tk
        m = tk.Menu(self.root)
        fm = tk.Menu(m, tearoff=0)
        fm.add_command(label="모델 열기 (model.pkl)…", command=self.open_models, accelerator="Ctrl+O")
        fm.add_command(label="노드 설정에서 모델 찾기 (.json)…", command=self.open_config)
        fm.add_separator()
        fm.add_command(label="조건 저장…", command=self.save_condition)
        fm.add_command(label="조건 불러오기…", command=self.load_condition)
        fm.add_separator()
        fm.add_command(label="종료", command=self.root.destroy)
        m.add_cascade(label="파일", menu=fm)
        hm = tk.Menu(m, tearoff=0)
        hm.add_command(label="사용법", command=self.show_help)
        m.add_cascade(label="도움말", menu=hm)
        self.root.config(menu=m)
        self.root.bind("<Control-o>", lambda e: self.open_models())

    # -- 배치 ----------------------------------------------------------------------
    def _card(self, parent, padx: int = 14, pady: int = 12):
        tk = self.tk
        outer = tk.Frame(parent, bg=C["surface"], highlightbackground=C["border"], highlightcolor=C["border"],
                         highlightthickness=1, bd=0)
        inner = self.ttk.Frame(outer, style="Card.TFrame", padding=(padx, pady))
        inner.pack(fill="both", expand=True)
        return outer, inner

    def _layout(self) -> None:
        tk, ttk = self.tk, self.ttk
        # 헤더
        hdr = tk.Frame(self.root, bg=C["header"], height=56)
        hdr.pack(fill="x", side="top")
        hdr.pack_propagate(False)
        logo = tk.Label(hdr, text="V", bg=C["accent"], fg="#FFFFFF", font=self.f["logo"], width=2)
        logo.pack(side="left", padx=(18, 10), pady=12)
        tk.Label(hdr, text="Vmin Studio", bg=C["header"], fg="#FFFFFF", font=self.f["h1"]).pack(side="left")
        self.hdr_sub = tk.Label(hdr, text="", bg=C["header"], fg="#AEB7C7", font=self.f["small"])
        self.hdr_sub.pack(side="left", padx=14, pady=(4, 0))
        tk.Frame(hdr, bg=C["header"], width=8).pack(side="right")
        for txt, cmd in (("모델 열기", self.open_models), ("노드 설정에서 찾기", self.open_config)):
            b = tk.Label(hdr, text=txt, bg="#26304A", fg="#FFFFFF", font=self.f["bold"], padx=14, pady=6,
                         cursor="hand2")
            b.pack(side="right", padx=(0, 10), pady=12)
            b.bind("<Button-1>", lambda e, c=cmd: c())
            b.bind("<Enter>", lambda e, w=b: w.configure(bg=C["accent"]))
            b.bind("<Leave>", lambda e, w=b: w.configure(bg="#26304A"))

        # 모델 칩 줄
        self.chipbar = tk.Frame(self.root, bg=C["surface"], highlightthickness=0)
        self.chipbar.pack(fill="x", side="top")
        tk.Frame(self.root, bg=C["border"], height=1).pack(fill="x", side="top")

        # 상태 줄
        sb = tk.Frame(self.root, bg=C["surface"], height=28)
        sb.pack(fill="x", side="bottom")
        tk.Frame(self.root, bg=C["border"], height=1).pack(fill="x", side="bottom")
        self.status = tk.Label(sb, text="준비", bg=C["surface"], fg=C["muted"], font=self.f["small"], anchor="w")
        self.status.pack(side="left", padx=14, fill="x", expand=True)
        self.pbar = ttk.Progressbar(sb, length=180, mode="determinate", maximum=1.0)

        body = ttk.Frame(self.root)
        body.pack(fill="both", expand=True)
        # 왼쪽 패널 (스크롤)
        side_outer = tk.Frame(body, bg=C["surface"], width=350, highlightthickness=0)
        side_outer.pack(side="left", fill="y")
        side_outer.pack_propagate(False)
        tk.Frame(body, bg=C["border"], width=1).pack(side="left", fill="y")
        self.side_canvas = tk.Canvas(side_outer, bg=C["surface"], highlightthickness=0, bd=0)
        vs = ttk.Scrollbar(side_outer, orient="vertical", command=self.side_canvas.yview)
        self.side_canvas.configure(yscrollcommand=vs.set)
        vs.pack(side="right", fill="y")
        self.side_canvas.pack(side="left", fill="both", expand=True)
        self.side = ttk.Frame(self.side_canvas, style="Side.TFrame", padding=(18, 14, 14, 18))
        win = self.side_canvas.create_window(0, 0, window=self.side, anchor="nw")
        self.side.bind("<Configure>", lambda e: self.side_canvas.configure(scrollregion=self.side_canvas.bbox("all")))
        self.side_canvas.bind("<Configure>", lambda e: self.side_canvas.itemconfigure(win, width=e.width))
        self._wheel(self.side_canvas)

        # 메인
        self.main = ttk.Frame(body, padding=(16, 12, 16, 12))
        self.main.pack(side="left", fill="both", expand=True)

    def _wheel(self, canvas) -> None:
        def on(e):
            if getattr(e, "num", None) == 4:
                d = -1
            elif getattr(e, "num", None) == 5:
                d = 1
            else:
                d = -1 if e.delta > 0 else 1
            canvas.yview_scroll(d * 2, "units")

        def bind(_e):
            canvas.bind_all("<MouseWheel>", on)
            canvas.bind_all("<Button-4>", on)
            canvas.bind_all("<Button-5>", on)

        def unbind(_e):
            for ev in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                canvas.unbind_all(ev)
        canvas.bind("<Enter>", bind)
        canvas.bind("<Leave>", unbind)

    # -- 모델이 바뀔 때 전체 다시 만들기 ----------------------------------------------
    def _rebuild(self) -> None:
        for w in list(self.side.winfo_children()) + list(self.main.winfo_children()) + \
                list(self.chipbar.winfo_children()):
            w.destroy()
        names = list(self.engine.slots)
        for i, n in enumerate(names):
            self.colors.setdefault(n, MODEL_COLORS[len(self.colors) % len(MODEL_COLORS)])
        nodes = sorted({s.node for s in self.engine.slots.values() if s.node})
        self.hdr_sub.configure(text=(" · ".join(nodes) + f"   모델 {len(names)}개") if names else "모델 없음")
        self._chips()
        if not names:
            self._empty()
            return
        axes = self.engine.axes()
        self.values = {a: self.values.get(a, self.engine.default_value(a)) for a in axes}
        self._sidebar(axes)
        self._tabs(axes)
        self.dirty = {k: True for k in self.dirty}
        self.refresh()

    def _chips(self) -> None:
        tk = self.tk
        bar = self.chipbar
        inner = tk.Frame(bar, bg=C["surface"])
        inner.pack(fill="x", padx=14, pady=8)
        if not self.engine.slots:
            tk.Label(inner, text="불러온 모델이 없습니다", bg=C["surface"], fg=C["subtle"],
                     font=self.f["small"]).pack(side="left")
            return
        tk.Label(inner, text="모델", bg=C["surface"], fg=C["muted"], font=self.f["bold"]).pack(side="left", padx=(4, 10))
        for n, s in self.engine.slots.items():
            chip = tk.Frame(inner, bg=C["bg"], highlightbackground=C["border"], highlightthickness=1)
            chip.pack(side="left", padx=(0, 8))
            tk.Label(chip, text="●", fg=self.colors[n], bg=C["bg"], font=self.f["base"]).pack(side="left", padx=(8, 2))
            t = f"{s.title}"
            if s.temperature is not None:
                t += f"  {s.temperature:g}°C"
            lab = tk.Label(chip, text=t, bg=C["bg"], fg=C["text"], font=self.f["bold"], cursor="hand2")
            lab.pack(side="left", padx=(0, 4), pady=3)
            sub = tk.Label(chip, text=n, bg=C["bg"], fg=C["subtle"], font=self.f["small"], cursor="hand2")
            sub.pack(side="left", padx=(0, 6))
            for w in (lab, sub):
                w.bind("<Button-1>", lambda e, nm=n: self.show_model_info(nm))
            x = tk.Label(chip, text="✕", bg=C["bg"], fg=C["subtle"], font=self.f["small"], cursor="hand2")
            x.pack(side="left", padx=(0, 8))
            x.bind("<Button-1>", lambda e, nm=n: self.remove_model(nm))
            x.bind("<Enter>", lambda e, w=x: w.configure(fg=C["bad"]))
            x.bind("<Leave>", lambda e, w=x: w.configure(fg=C["subtle"]))
        tk.Label(inner, text="이름을 누르면 모델 정보", bg=C["surface"], fg=C["subtle"],
                 font=self.f["small"]).pack(side="right")

    def _empty(self) -> None:
        ttk = self.ttk
        ttk.Label(self.side, text="모델을 먼저 불러오세요", style="CardMuted.TLabel").pack(anchor="w")
        wrap = ttk.Frame(self.main)
        wrap.place(relx=0.5, rely=0.42, anchor="center")
        outer, card = self._card(wrap, padx=36, pady=30)
        outer.pack()
        ttk.Label(card, text="학습한 모델을 불러오세요", style="CardH2.TLabel").pack(anchor="w")
        ttk.Label(card, text="02_train.py 가 만든 work/<노드>/02_train/<mode>/model.pkl 을 엽니다.\n"
                             "노드 설정(json)을 고르면 그 노드의 read / write 모델을 한 번에 찾습니다.",
                  style="CardMuted.TLabel", justify="left").pack(anchor="w", pady=(6, 18))
        row = ttk.Frame(card, style="Card.TFrame")
        row.pack(anchor="w")
        ttk.Button(row, text="노드 설정에서 찾기", style="Accent.TButton", command=self.open_config).pack(side="left")
        ttk.Button(row, text="model.pkl 직접 열기", command=self.open_models).pack(side="left", padx=8)
        rec = _load_recent().get("models", [])
        rec = [p for p in rec if Path(p).exists()]
        if rec:
            ttk.Label(card, text="최근에 연 모델", style="Section.TLabel").pack(anchor="w", pady=(22, 4))
            for p in rec[:6]:
                ttk.Label(card, text=p, style="CardSubtle.TLabel").pack(anchor="w")
            ttk.Button(card, text="최근 모델 다시 열기", command=lambda: self.load_models([Path(p) for p in rec])
                       ).pack(anchor="w", pady=(10, 0))

    # -- 왼쪽 패널 --------------------------------------------------------------------
    def _section(self, text: str, pady=(0, 8)) -> None:
        self.ttk.Label(self.side, text=text, style="Section.TLabel").pack(anchor="w", pady=pady)

    def _sidebar(self, axes: List[str]) -> None:
        tk, ttk = self.tk, self.ttk
        from core.studio_engine import axis_label, axis_unit

        # 수율 목표
        self._section("수율 목표")
        yt = self.engine.default_yield() or {"array_mb": 128, "yield": 0.99}
        z0 = self.engine.default_z()
        if not hasattr(self, "v_mb"):
            self.v_mb = tk.StringVar(value=_fmt(float(yt.get("array_mb", 128)), 3))
            self.v_yield = tk.StringVar(value=_fmt(float(yt.get("yield", 0.99)) * 100, 4))
            self.v_zdirect = tk.BooleanVar(value=("z" in yt and yt["z"] is not None))
            self.v_z = tk.StringVar(value=_fmt(z0 if z0 is not None else 6.0, 3))
        box = ttk.Frame(self.side, style="Side.TFrame")
        box.pack(fill="x")
        for i, (lab, var, unit) in enumerate((("Array", self.v_mb, "Mb"), ("Yield", self.v_yield, "%"))):
            ttk.Label(box, text=lab, style="Card.TLabel").grid(row=0, column=i * 3, sticky="w")
            e = ttk.Entry(box, textvariable=var, width=8, justify="right")
            e.grid(row=0, column=i * 3 + 1, padx=(6, 2))
            ttk.Label(box, text=unit, style="CardMuted.TLabel").grid(row=0, column=i * 3 + 2, sticky="w", padx=(0, 12))
            e.bind("<Return>", lambda ev: self.refresh(all_tabs=True))
            e.bind("<FocusOut>", lambda ev: self.refresh(all_tabs=True))
        row = ttk.Frame(self.side, style="Side.TFrame")
        row.pack(fill="x", pady=(8, 0))
        ttk.Checkbutton(row, text="z 직접 입력", variable=self.v_zdirect,
                        command=lambda: self.refresh(all_tabs=True)).pack(side="left")
        ez = ttk.Entry(row, textvariable=self.v_z, width=8, justify="right")
        ez.pack(side="left", padx=6)
        ez.bind("<Return>", lambda ev: self.refresh(all_tabs=True))
        ez.bind("<FocusOut>", lambda ev: self.refresh(all_tabs=True))
        self.z_label = ttk.Label(self.side, text="", style="CardMuted.TLabel")
        self.z_label.pack(anchor="w", pady=(6, 0))
        tk.Frame(self.side, bg=C["border"], height=1).pack(fill="x", pady=16)

        # 공정 조건
        head = ttk.Frame(self.side, style="Side.TFrame")
        head.pack(fill="x", pady=(0, 6))
        ttk.Label(head, text="공정 조건", style="Section.TLabel").pack(side="left")
        ttk.Button(head, text="기준값으로", style="Link.TButton", command=self.reset_values).pack(side="right")
        ttk.Label(self.side, text="막대 끝 = 학습 데이터 범위. 범위 밖 값도 입력할 수 있지만 외삽입니다.",
                  style="CardSubtle.TLabel", wraplength=300, justify="left").pack(anchor="w", pady=(0, 10))
        self.axis_w: Dict[str, Dict[str, Any]] = {}
        for a in axes:
            lo, hi = self.engine.axis_range(a)
            nd = _decimals(lo, hi)
            fr = ttk.Frame(self.side, style="Side.TFrame")
            fr.pack(fill="x", pady=(0, 10))
            fr.columnconfigure(1, weight=1)
            ttk.Label(fr, text=a, style="CardBold.TLabel").grid(row=0, column=0, sticky="w")
            ttk.Label(fr, text=axis_label(a) if axis_label(a) != a else "", style="CardMuted.TLabel"
                      ).grid(row=0, column=1, sticky="w", padx=(8, 0))
            sv = tk.StringVar(value=_fmt(self.values[a], nd))
            ent = ttk.Entry(fr, textvariable=sv, width=8, justify="right")
            ent.grid(row=0, column=2, sticky="e")
            dv = Slider(fr, lo, hi, self.values[a], self.engine.default_value(a),
                        command=lambda val, ax=a: self._on_scale(ax, val))
            dv.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(2, 0))
            unit = axis_unit(a)
            rng = ttk.Label(fr, text=f"{_fmt(lo, nd)}  …  {_fmt(hi, nd)} {unit if unit == 'mV' else ''}".rstrip(),
                            style="CardSubtle.TLabel")
            rng.grid(row=2, column=0, columnspan=2, sticky="w")
            flag = ttk.Label(fr, text="", style="CardSubtle.TLabel")
            flag.grid(row=2, column=2, sticky="e")
            ent.bind("<Return>", lambda ev, ax=a: self._on_entry(ax))
            ent.bind("<FocusOut>", lambda ev, ax=a: self._on_entry(ax))
            ent.bind("<Up>", lambda ev, ax=a: self._nudge(ax, +1))
            ent.bind("<Down>", lambda ev, ax=a: self._nudge(ax, -1))
            self.axis_w[a] = {"sv": sv, "dv": dv, "ent": ent, "flag": flag, "lo": lo, "hi": hi, "nd": nd}
        tk.Frame(self.side, bg=C["border"], height=1).pack(fill="x", pady=(8, 12))
        row = ttk.Frame(self.side, style="Side.TFrame")
        row.pack(fill="x")
        ttk.Button(row, text="조건 저장", style="Small.TButton", command=self.save_condition).pack(side="left")
        ttk.Button(row, text="조건 불러오기", style="Small.TButton", command=self.load_condition).pack(side="left", padx=6)
        ttk.Button(row, text="복사", style="Small.TButton", command=self.copy_condition).pack(side="left")

    def _set_value(self, a: str, v: float, from_scale: bool = False) -> None:
        w = self.axis_w[a]
        v = round(v, w["nd"])
        self.values[a] = v
        w["sv"].set(_fmt(v, w["nd"]))
        if not from_scale:
            w["dv"].set(v)
        out = v < w["lo"] - 1e-9 or v > w["hi"] + 1e-9
        w["ent"].configure(style="Bad.TEntry" if out else "TEntry")
        w["flag"].configure(text="외삽" if out else "", foreground=C["warn"])

    def _on_scale(self, a: str, v: float) -> None:
        self._set_value(a, v, from_scale=True)
        self.schedule_refresh()

    def _on_entry(self, a: str) -> None:
        w = self.axis_w[a]
        try:
            v = float(w["sv"].get())
        except ValueError:
            w["sv"].set(_fmt(self.values[a], w["nd"]))
            return
        if abs(v - self.values[a]) > 1e-12:
            self._set_value(a, v)
            self.schedule_refresh()

    def _nudge(self, a: str, d: int) -> None:
        w = self.axis_w[a]
        self._set_value(a, self.values[a] + d * (w["hi"] - w["lo"]) / 100)
        self.schedule_refresh()

    def reset_values(self) -> None:
        for a in self.axis_w:
            self._set_value(a, self.engine.default_value(a))
        self.schedule_refresh()

    def cond(self) -> Dict[str, float]:
        return dict(self.values)

    def z_target(self) -> float:
        from core.studio_engine import z_from_yield
        try:
            if self.v_zdirect.get():
                z = float(self.v_z.get())
                self.z_label.configure(text=f"목표 z = {z:.3f}  (직접 입력)")
                return z
            mb, y = float(self.v_mb.get()), float(self.v_yield.get()) / 100
            if not (mb > 0 and 0 < y < 1):
                raise ValueError
            z = z_from_yield(mb, y)
            self.v_z.set(_fmt(z, 3))
            self.z_label.configure(text=f"목표 z = {z:.3f}  ({_fmt(mb, 3)} Mb 어레이가 {_fmt(y * 100, 4)} % 수율)")
            return z
        except ValueError:
            z = float(self.v_z.get() or 6.0)
            self.z_label.configure(text=f"입력값을 읽을 수 없어 z = {z:.3f} 사용")
            return z

    # -- 탭 ----------------------------------------------------------------------------
    def _tabs(self, axes: List[str]) -> None:
        ttk = self.ttk
        nb = ttk.Notebook(self.main)
        nb.pack(fill="both", expand=True)
        self.nb = nb
        self.tab_pred = ttk.Frame(nb, padding=(0, 12, 0, 0))
        self.tab_sweep = ttk.Frame(nb, padding=(0, 12, 0, 0))
        self.tab_map = ttk.Frame(nb, padding=(0, 12, 0, 0))
        self.tab_sens = ttk.Frame(nb, padding=(0, 12, 0, 0))
        self.tab_batch = ttk.Frame(nb, padding=(0, 12, 0, 0))
        for t, name in ((self.tab_pred, "  예측  "), (self.tab_sweep, "  1축 sweep  "), (self.tab_map, "  2D map  "),
                        (self.tab_sens, "  민감도  "), (self.tab_batch, "  일괄 예측  ")):
            nb.add(t, text=name)
        nb.bind("<<NotebookTabChanged>>", lambda e: self._auto_tabs())
        self._build_pred()
        self._build_sweep(axes)
        self._build_map(axes)
        self._build_sens()
        self._build_batch()

    def _figure(self, parent, size=(9, 4)):
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
        from matplotlib.figure import Figure
        fig = Figure(figsize=size, dpi=100, constrained_layout=True)
        cv = FigureCanvasTkAgg(fig, master=parent)
        cv.get_tk_widget().configure(highlightthickness=0, bd=0, bg=C["surface"])
        cv.get_tk_widget().pack(fill="both", expand=True)
        return fig, cv

    def _toolbar(self, parent, title: str, sub: str = ""):
        ttk = self.ttk
        bar = ttk.Frame(parent, style="Card.TFrame")
        bar.pack(fill="x", pady=(0, 8))
        left = ttk.Frame(bar, style="Card.TFrame")
        left.pack(side="left")
        ttk.Label(left, text=title, style="CardH2.TLabel").pack(anchor="w")
        if sub:
            ttk.Label(left, text=sub, style="CardMuted.TLabel").pack(anchor="w")
        return bar

    # ---- 예측 ----
    def _build_pred(self) -> None:
        tk, ttk = self.tk, self.ttk
        t = self.tab_pred
        kpi = ttk.Frame(t)
        kpi.pack(fill="x")
        self.kpi: Dict[str, Dict[str, Any]] = {}
        names = list(self.engine.slots)
        cols = names + (["__chip__"] if len(names) > 1 else [])
        for i, n in enumerate(cols):
            kpi.columnconfigure(i, weight=1, uniform="kpi")
            outer, card = self._card(kpi, padx=16, pady=12)
            outer.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 10, 0))
            if n == "__chip__":
                tk.Frame(card, bg=C["text"], height=3).pack(fill="x", pady=(0, 8))
                ttk.Label(card, text="칩 Vmin  (모든 모드 만족)", style="CardBold.TLabel").pack(anchor="w")
            else:
                s = self.engine.slots[n]
                tk.Frame(card, bg=self.colors[n], height=3).pack(fill="x", pady=(0, 8))
                t_ = s.title + (f"  ·  {s.temperature:g}°C" if s.temperature is not None else "")
                ttk.Label(card, text=t_, style="CardBold.TLabel").pack(anchor="w")
            val = ttk.Label(card, text="—", style="KPI.TLabel")
            val.pack(anchor="w", pady=(2, 0))
            sub = ttk.Label(card, text="", style="CardMuted.TLabel")
            sub.pack(anchor="w")
            badge = tk.Label(card, text="", font=self.f["small"], padx=8, pady=2)
            badge.pack(anchor="w", pady=(8, 0))
            self.kpi[n] = {"val": val, "sub": sub, "badge": badge}

        outer, card = self._card(t, padx=10, pady=8)
        outer.pack(fill="both", expand=True, pady=(12, 0))
        bar = self._toolbar(card, "Vop 곡선", "μ, σ 는 GP 예측 (띠 = 모델 불확도 ±1σ). z = μ/σ 가 목표 z 를 넘는 Vop 가 Vmin.")
        ttk.Button(bar, text="그림 저장", style="Small.TButton",
                   command=lambda: self.save_fig(self.fig_pred, "vop_curves")).pack(side="right")
        ttk.Button(bar, text="곡선 CSV", style="Small.TButton", command=self.save_curves).pack(side="right", padx=6)
        self.fig_pred, self.cv_pred = self._figure(card, (10, 3.6))

    def _badge(self, w, kind: str, text: str) -> None:
        fg, bg = {"ok": (C["ok"], C["ok_soft"]), "warn": (C["warn"], C["warn_soft"]),
                  "bad": (C["bad"], C["bad_soft"]), "info": (C["accent"], C["accent_soft"])}[kind]
        w.configure(text=text, fg=fg, bg=bg)

    def _draw_pred(self, z_t: float) -> None:
        import numpy as np
        from core.studio_engine import status_text
        vlo, vhi = self.engine.vop_bounds()
        cond = self.cond()
        res = {}
        for n, s in self.engine.slots.items():
            res[n] = self.engine.curves(s, cond, z_t)
        self.last["curves"] = res
        # KPI
        eff = {}
        for n, r in res.items():
            s = self.engine.slots[n]
            k = self.kpi[n]
            k["val"].configure(text=status_text(r["vmin"], r["censored"], vlo, vhi),
                               foreground=C["bad"] if not (np.isfinite(r["vmin"]) or r["censored"]) else C["text"])
            if r["censored"]:
                k["sub"].configure(text=f"가장 낮은 Vop {vlo:g} V 에서 이미 목표 z 를 넘음")
            elif not np.isfinite(r["vmin"]):
                k["sub"].configure(text=f"Vop {vhi:g} V 까지 목표 z 를 못 넘음")
            else:
                lo = r["vmin_lo"] if np.isfinite(r["vmin_lo"]) else vlo
                hi = r["vmin_hi"]
                ht = f"{hi:.3f}" if np.isfinite(hi) else f">{vhi:g}"
                k["sub"].configure(text=f"모델 불확도 ±1σ  {lo:.3f} ~ {ht} V")
            bad = self.engine.out_of_range(s, cond)
            if bad:
                self._badge(k["badge"], "warn", "외삽: " + ", ".join(bad))
            else:
                self._badge(k["badge"], "ok", "학습 범위 안")
            eff[n] = vlo if r["censored"] else r["vmin"]
        if "__chip__" in self.kpi:
            k = self.kpi["__chip__"]
            if any(not np.isfinite(v) for v in eff.values()):
                failing = [self.engine.slots[n].title for n, v in eff.items() if not np.isfinite(v)]
                k["val"].configure(text=f"> {vhi:g} V", foreground=C["bad"])
                k["sub"].configure(text="fail: " + ", ".join(failing))
                self._badge(k["badge"], "bad", "목표 수율 미달")
            else:
                nb = max(eff, key=lambda n: eff[n])
                cens = all(res[n]["censored"] for n in eff)
                k["val"].configure(text=status_text(eff[nb], cens, vlo, vhi), foreground=C["text"])
                others = [f"{self.engine.slots[n].title} {status_text(res[n]['vmin'], res[n]['censored'], vlo, vhi)}"
                          for n in eff if n != nb]
                k["sub"].configure(text="다른 모드: " + ", ".join(others))
                self._badge(k["badge"], "info", f"결정: {self.engine.slots[nb].title}")

        # 그림
        fig = self.fig_pred
        fig.clear()
        axs = fig.subplots(1, 3)
        for n, r in res.items():
            c = self.colors[n]
            lab = self.engine.slots[n].title
            v = r["vop"]
            axs[0].plot(v, r["mu"], color=c, lw=2, label=lab)
            axs[0].fill_between(v, r["mu"] - r["mu_sd"], r["mu"] + r["mu_sd"], color=c, alpha=0.15, lw=0)
            axs[1].plot(v, r["sigma"], color=c, lw=2, label=lab)
            axs[1].fill_between(v, r["sigma"] - r["sigma_sd"], r["sigma"] + r["sigma_sd"], color=c, alpha=0.15, lw=0)
            axs[2].plot(v, r["z"], color=c, lw=2, label=lab)
            axs[2].fill_between(v, r["z_pes"], r["z_opt"], color=c, alpha=0.15, lw=0)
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
        axs[0].legend(loc="upper left")
        self.cv_pred.draw_idle()

    # ---- sweep ----
    def _build_sweep(self, axes: List[str]) -> None:
        tk, ttk = self.tk, self.ttk
        t = self.tab_sweep
        outer, card = self._card(t, padx=14, pady=10)
        outer.pack(fill="x")
        self.sw_axis = tk.StringVar(value=axes[0])
        self.sw_lo, self.sw_hi = tk.StringVar(), tk.StringVar()
        self.sw_n = tk.StringVar(value="61")
        self.sw_target = tk.StringVar(value=_fmt(round(sum(self.engine.vop_bounds()) / 2, 2), 3))
        r = ttk.Frame(card, style="Card.TFrame")
        r.pack(fill="x")
        ttk.Label(r, text="축", style="Card.TLabel").pack(side="left")
        cb = ttk.Combobox(r, textvariable=self.sw_axis, values=axes, state="readonly", width=10)
        cb.pack(side="left", padx=(6, 16))
        cb.bind("<<ComboboxSelected>>", lambda e: (self._sweep_defaults(), self._mark_dirty("sweep", True),
                                                          self._auto_tabs()))
        for lab, var, w in (("from", self.sw_lo, 8), ("to", self.sw_hi, 8), ("점", self.sw_n, 5),
                            ("목표 Vmin (V)", self.sw_target, 7)):
            ttk.Label(r, text=lab, style="Card.TLabel").pack(side="left")
            e = ttk.Entry(r, textvariable=var, width=w, justify="right")
            e.pack(side="left", padx=(6, 16))
            e.bind("<Return>", lambda ev: self.run_sweep())
        ttk.Button(r, text="계산", style="Accent.TButton", command=self.run_sweep).pack(side="left")
        ttk.Button(r, text="그림 저장", style="Small.TButton",
                   command=lambda: self.save_fig(self.fig_sw, "sweep")).pack(side="right")
        ttk.Button(r, text="CSV", style="Small.TButton", command=self.save_sweep).pack(side="right", padx=6)
        self._sweep_defaults()
        outer, card = self._card(t, padx=10, pady=8)
        outer.pack(fill="both", expand=True, pady=(12, 0))
        self.sw_result = ttk.Label(card, text="", style="Card.TLabel", justify="left")
        self.sw_result.pack(anchor="w", padx=6, pady=(2, 6))
        self.fig_sw, self.cv_sw = self._figure(card, (10, 4.2))

    def _sweep_defaults(self) -> None:
        a = self.sw_axis.get()
        lo, hi = self.engine.axis_range(a)
        nd = _decimals(lo, hi)
        self.sw_lo.set(_fmt(lo, nd))
        self.sw_hi.set(_fmt(hi, nd))

    def run_sweep(self) -> None:
        import numpy as np
        try:
            a = self.sw_axis.get()
            lo, hi, n = float(self.sw_lo.get()), float(self.sw_hi.get()), int(self.sw_n.get())
            tgt = float(self.sw_target.get()) if self.sw_target.get().strip() else None
            if n < 3 or hi <= lo:
                raise ValueError
        except ValueError:
            self.set_status("sweep 입력값을 확인하세요 (from < to, 점 ≥ 3)", "bad")
            return
        xs = np.linspace(lo, hi, n)
        cond, z_t = self.cond(), self.z_target()
        self._run("1축 sweep", lambda p: self.engine.sweep(cond, a, xs, z_t, p),
                  lambda res: self._draw_sweep(a, xs, res, cond, tgt, z_t))

    def _draw_sweep(self, a: str, xs, res, cond, tgt, z_t) -> None:
        import numpy as np
        from core.studio_engine import axis_unit, chip_vmin, crossings, effective_vmin
        self.dirty["sweep"] = False
        vb = self.engine.vop_bounds()
        fig = self.fig_sw
        fig.clear()
        ax = fig.subplots(1, 1)
        for n, r in res.items():
            ax.plot(xs, effective_vmin(r, vb), color=self.colors[n], lw=2, label=self.engine.slots[n].title)
        chip, _ = chip_vmin(res, vb)
        lines = []
        if len(res) > 1:
            ax.plot(xs, chip, color=C["text"], lw=1.4, ls="--", label="chip (max)")
        ax.axhspan(vb[0] - 0.05, vb[0], color="#ECEFF4", lw=0)
        ax.text(xs[0], vb[0], " ≤ Vop lower bound (censored)", va="top", fontsize=7, color=C["muted"])
        unit = axis_unit(a)
        if tgt is not None:
            ax.axhline(tgt, color=C["bad"], lw=1.2, ls="--")
            ax.text(xs[-1], tgt, f"target {tgt:.3f} V ", ha="right", va="bottom", fontsize=8, color=C["bad"])
            ok = np.isfinite(chip) & (chip <= tgt)
            if ok.any():
                ax.fill_between(xs, vb[0] - 0.05, vb[1] + 0.05, where=ok, color=C["ok"], alpha=0.07, lw=0, step="mid")
            segs = _segments(xs, ok)
            nd = _decimals(xs[0], xs[-1])
            if segs:
                lines.append(f"목표 {tgt:.3f} V 를 만족하는 {a} 구간:  " +
                             ",  ".join(f"[{_fmt(s0, nd)}, {_fmt(s1, nd)}]" for s0, s1 in segs) + f" {unit if unit == 'mV' else ''}")
            else:
                lines.append(f"이 범위에서는 {a} 만 움직여서 목표 {tgt:.3f} V 를 만족할 수 없습니다.")
            for n, r in res.items():
                cr = crossings(xs, effective_vmin(r, vb), tgt)
                if cr:
                    lines.append(f"   {self.engine.slots[n].title}: {a} = " + ", ".join(_fmt(c, nd + 1) for c in cr)
                                 + " 에서 목표와 만남")
        cur = cond[a]
        ax.axvline(cur, color=C["muted"], lw=1, ls=":")
        ax.text(cur, vb[1] + 0.04, f" now {_fmt(cur, 3)}", fontsize=8, color=C["muted"], va="top")
        ax.set_xlabel(f"{a}" + (f" ({unit})" if unit == "mV" else " (×)"))
        ax.set_ylabel("Vmin (V)")
        ax.set_ylim(vb[0] - 0.05, vb[1] + 0.05)
        ax.set_xlim(xs[0], xs[-1])
        ax.set_title(f"Vmin vs {a}   (others fixed, target z = {z_t:.2f})", loc="left")
        ax.legend(loc="upper left")
        self.sw_result.configure(text="\n".join(lines) or "목표 Vmin 을 입력하면 만족 구간을 계산합니다.")
        self.cv_sw.draw_idle()
        self.last["sweep"] = (a, xs, res, chip)

    # ---- 2D map ----
    def _build_map(self, axes: List[str]) -> None:
        tk, ttk = self.tk, self.ttk
        t = self.tab_map
        outer, card = self._card(t, padx=14, pady=10)
        outer.pack(fill="x")
        names = list(self.engine.slots)
        self.mp_x = tk.StringVar(value=axes[0])
        self.mp_y = tk.StringVar(value=axes[2] if len(axes) > 2 else axes[-1])
        self.mp_n = tk.StringVar(value="25")
        self.mp_target = tk.StringVar(value=_fmt(round(sum(self.engine.vop_bounds()) / 2, 2), 3))
        views = (["chip (max)"] if len(names) > 1 else []) + [self.engine.slots[n].title + f"  [{n}]" for n in names]
        self.mp_view = tk.StringVar(value=views[0])
        r = ttk.Frame(card, style="Card.TFrame")
        r.pack(fill="x")
        for lab, var, vals, w in (("X", self.mp_x, axes, 9), ("Y", self.mp_y, axes, 9)):
            ttk.Label(r, text=lab, style="Card.TLabel").pack(side="left")
            cb = ttk.Combobox(r, textvariable=var, values=vals, state="readonly", width=w)
            cb.pack(side="left", padx=(6, 14))
            cb.bind("<<ComboboxSelected>>", lambda e: self._mark_dirty("map", True))
        ttk.Label(r, text="격자", style="Card.TLabel").pack(side="left")
        ttk.Spinbox(r, from_=9, to=61, increment=2, textvariable=self.mp_n, width=4).pack(side="left", padx=(6, 14))
        ttk.Label(r, text="목표 Vmin (V)", style="Card.TLabel").pack(side="left")
        e = ttk.Entry(r, textvariable=self.mp_target, width=7, justify="right")
        e.pack(side="left", padx=(6, 14))
        e.bind("<Return>", lambda ev: self._redraw_map())
        ttk.Label(r, text="보기", style="Card.TLabel").pack(side="left")
        cv = ttk.Combobox(r, textvariable=self.mp_view, values=views, state="readonly", width=20)
        cv.pack(side="left", padx=(6, 14))
        cv.bind("<<ComboboxSelected>>", lambda e: self._redraw_map())
        ttk.Button(r, text="계산", style="Accent.TButton", command=self.run_map).pack(side="left")
        ttk.Button(r, text="그림 저장", style="Small.TButton",
                   command=lambda: self.save_fig(self.fig_map, "map")).pack(side="right")
        ttk.Button(r, text="CSV", style="Small.TButton", command=self.save_map).pack(side="right", padx=6)
        outer, card = self._card(t, padx=10, pady=8)
        outer.pack(fill="both", expand=True, pady=(12, 0))
        self.mp_result = ttk.Label(card, text="축 두 개를 고르고 [계산] 을 누르세요. 나머지 축은 왼쪽 값으로 고정됩니다.",
                                   style="Card.TLabel", justify="left")
        self.mp_result.pack(anchor="w", padx=6, pady=(2, 6))
        self.fig_map, self.cv_map = self._figure(card, (10, 5))

    def run_map(self) -> None:
        import numpy as np
        xa, ya = self.mp_x.get(), self.mp_y.get()
        if xa == ya:
            self.set_status("X 와 Y 를 다른 축으로 고르세요", "bad")
            return
        try:
            n = max(5, min(81, int(self.mp_n.get())))
        except ValueError:
            n = 25
        xs = np.linspace(*self.engine.axis_range(xa), n)
        ys = np.linspace(*self.engine.axis_range(ya), n)
        cond, z_t = self.cond(), self.z_target()
        rows = n * n * len(self.engine.slots)
        self._run(f"2D map ({rows:,} 조건)", lambda p: self.engine.plane(cond, xa, xs, ya, ys, z_t, p),
                  lambda res: self._store_map(xa, xs, ya, ys, res, cond, z_t))

    def _store_map(self, xa, xs, ya, ys, res, cond, z_t) -> None:
        self.dirty["map"] = False
        self.last["map"] = (xa, xs, ya, ys, res, cond, z_t)
        self._redraw_map()

    def _redraw_map(self) -> None:
        import numpy as np
        from matplotlib.lines import Line2D
        from core.studio_engine import axis_unit, chip_vmin, effective_vmin
        if "map" not in self.last:
            return
        xa, xs, ya, ys, res, cond, z_t = self.last["map"]
        vb = self.engine.vop_bounds()
        try:
            tgt = float(self.mp_target.get())
        except ValueError:
            tgt = None
        view = self.mp_view.get()
        shape = (len(ys), len(xs))
        if view.startswith("chip"):
            V, _ = chip_vmin(res, vb)
            title = "chip Vmin = max over modes"
        else:
            nm = view.split("[")[-1].rstrip("]")
            if nm not in res:
                return
            V = effective_vmin(res[nm], vb)
            title = f"{self.engine.slots[nm].title} Vmin"
        V = V.reshape(shape)
        fig = self.fig_map
        fig.clear()
        ax = fig.subplots(1, 1)
        XX, YY = np.meshgrid(xs, ys)
        ax.add_patch(__import__("matplotlib.patches", fromlist=["Rectangle"]).Rectangle(
            (xs[0], ys[0]), xs[-1] - xs[0], ys[-1] - ys[0], hatch="////", fill=False, ec="#C9CFDA", lw=0, zorder=0))
        levels = np.linspace(vb[0], vb[1], 17)
        Vm = np.ma.masked_invalid(V)
        cf = ax.contourf(XX, YY, Vm, levels=levels, cmap="RdYlGn_r", extend="neither", alpha=0.92)
        cb = fig.colorbar(cf, ax=ax, pad=0.01)
        cb.set_label("Vmin (V)")
        handles = []
        if tgt is not None:
            if np.nanmin(V) <= tgt <= np.nanmax(V):
                cs = ax.contour(XX, YY, Vm, levels=[tgt], colors=C["text"], linewidths=2.2)
                ax.clabel(cs, fmt=lambda v: f"{v:.3f} V", fontsize=8)
            handles.append(Line2D([], [], color=C["text"], lw=2.2, label=f"target {tgt:.3f} V"))
            if view.startswith("chip") and len(res) > 1:
                for n, r in res.items():
                    Vi = np.ma.masked_invalid(effective_vmin(r, vb).reshape(shape))
                    if Vi.count() and Vi.min() <= tgt <= Vi.max():
                        ax.contour(XX, YY, Vi, levels=[tgt], colors=self.colors[n], linewidths=1.4, linestyles="--")
                    handles.append(Line2D([], [], color=self.colors[n], lw=1.4, ls="--",
                                          label=f"{self.engine.slots[n].title} limit"))
            ok = np.isfinite(V) & (V <= tgt)
            frac = ok.mean()
            self.mp_result.configure(
                text=f"목표 {tgt:.3f} V 를 만족하는 면적: {frac:.0%} (격자 {len(xs)}×{len(ys)}).  "
                     f"빗금 = Vop {vb[1]:g} V 까지 목표 z 를 못 넘는 영역.  ★ = 현재 조건.")
        cx, cy = cond[xa], cond[ya]
        ax.plot([cx], [cy], marker="*", ms=15, color="white", mec=C["text"], mew=1.2, zorder=5)
        handles.append(Line2D([], [], marker="*", ms=10, color="white", mec=C["text"], lw=0, label="now"))
        ax.legend(handles=handles, loc="upper right", frameon=True, facecolor="white", framealpha=0.85,
                  edgecolor=C["border"])
        ux, uy = axis_unit(xa), axis_unit(ya)
        ax.set_xlabel(f"{xa}" + (" (mV)" if ux == "mV" else " (×)"))
        ax.set_ylabel(f"{ya}" + (" (mV)" if uy == "mV" else " (×)"))
        ax.set_title(f"{title}   (others fixed, target z = {z_t:.2f})", loc="left")
        ax.grid(False)
        self.cv_map.draw_idle()

    # ---- 민감도 ----
    def _build_sens(self) -> None:
        ttk = self.ttk
        t = self.tab_sens
        outer, card = self._card(t, padx=10, pady=8)
        outer.pack(fill="both", expand=True)
        bar = self._toolbar(card, "축별 민감도",
                            "한 축만 학습 범위 하한 / 상한으로 옮겼을 때 Vmin 변화 (나머지 축은 왼쪽 값). 긴 막대일수록 Vmin 을 크게 움직이는 축.")
        ttk.Button(bar, text="그림 저장", style="Small.TButton",
                   command=lambda: self.save_fig(self.fig_sens, "sensitivity")).pack(side="right")
        self.fig_sens, self.cv_sens = self._figure(card, (10, 4.6))

    def run_sens(self) -> None:
        cond, z_t = self.cond(), self.z_target()
        self._run("민감도", lambda p: self.engine.sensitivity(cond, z_t), lambda r: self._draw_sens(r, z_t))

    def _draw_sens(self, res, z_t) -> None:
        import numpy as np
        from matplotlib.colors import to_rgba
        self.dirty["sens"] = False
        vb = self.engine.vop_bounds()
        fig = self.fig_sens
        fig.clear()
        names = list(res)
        axs = fig.subplots(1, len(names), squeeze=False)[0]
        for ax, n in zip(axs, names):
            d = res[n]
            items = []
            for a, (b, lo, hi) in d.items():
                dl = (lo - b) * 1e3 if np.isfinite(lo) and np.isfinite(b) else np.nan
                dh = (hi - b) * 1e3 if np.isfinite(hi) and np.isfinite(b) else np.nan
                items.append((a, dl, dh, lo, hi))
            items.sort(key=lambda t: max(abs(np.nan_to_num(t[1], nan=1e3)), abs(np.nan_to_num(t[2], nan=1e3))))
            ys = np.arange(len(items))
            col = self.colors[n]
            ax.barh(ys, [np.nan_to_num(t[1]) for t in items], color=to_rgba(col, 0.35), height=0.62, label="axis at min")
            ax.barh(ys, [np.nan_to_num(t[2]) for t in items], color=col, height=0.62, label="axis at max")
            for y, (a, dl, dh, lo, hi) in zip(ys, items):
                for dv, raw in ((dl, lo), (dh, hi)):
                    if not np.isfinite(dv):
                        ax.text(0, y, "  fail" if not np.isfinite(raw) else "", va="center", fontsize=7, color=C["bad"])
                    elif abs(raw - vb[0]) < 1e-9:
                        ax.text(dv, y, "≤", va="center", ha="right" if dv < 0 else "left", fontsize=7, color=C["muted"])
            ax.set_yticks(ys)
            ax.set_yticklabels([t[0] for t in items])
            ax.axvline(0, color=C["text"], lw=1)
            b = next(iter(d.values()))[0] if d else math.nan
            ax.set_title(f"{self.engine.slots[n].title}   (now {b:.3f} V)" if np.isfinite(b)
                         else self.engine.slots[n].title, loc="left")
            ax.set_xlabel("ΔVmin (mV)")
            ax.grid(axis="y", visible=False)
            ax.legend(loc="lower right")
        self.cv_sens.draw_idle()

    # ---- 일괄 예측 ----
    def _build_batch(self) -> None:
        ttk = self.ttk
        t = self.tab_batch
        outer, card = self._card(t, padx=14, pady=12)
        outer.pack(fill="x")
        ttk.Label(card, text="조건 CSV → Vmin", style="CardH2.TLabel").pack(anchor="w")
        ttk.Label(card, text="열 이름이 축 이름(" + ", ".join(self.engine.axes()) + ")인 CSV 를 엽니다. "
                             "없는 축은 왼쪽 패널 값으로 채우고, 다른 열(이름, 메모 등)은 그대로 둡니다.",
                  style="CardMuted.TLabel", wraplength=900, justify="left").pack(anchor="w", pady=(2, 10))
        r = ttk.Frame(card, style="Card.TFrame")
        r.pack(fill="x")
        ttk.Button(r, text="CSV 열기", style="Accent.TButton", command=self.open_batch).pack(side="left")
        ttk.Button(r, text="결과 저장", command=self.save_batch).pack(side="left", padx=8)
        ttk.Button(r, text="빈 양식 저장 (현재 조건 1행)", command=self.save_batch_template).pack(side="left")
        outer, card = self._card(t, padx=10, pady=8)
        outer.pack(fill="both", expand=True, pady=(12, 0))
        self.bt_info = ttk.Label(card, text="", style="Card.TLabel")
        self.bt_info.pack(anchor="w", padx=4, pady=(0, 6))
        fr = ttk.Frame(card, style="Card.TFrame")
        fr.pack(fill="both", expand=True)
        self.bt_tree = ttk.Treeview(fr, show="headings")
        vs = ttk.Scrollbar(fr, orient="vertical", command=self.bt_tree.yview)
        hs = ttk.Scrollbar(fr, orient="horizontal", command=self.bt_tree.xview)
        self.bt_tree.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        self.bt_tree.grid(row=0, column=0, sticky="nsew")
        vs.grid(row=0, column=1, sticky="ns")
        hs.grid(row=1, column=0, sticky="ew")
        fr.rowconfigure(0, weight=1)
        fr.columnconfigure(0, weight=1)

    def open_batch(self) -> None:
        from tkinter import filedialog
        p = filedialog.askopenfilename(title="조건 CSV", filetypes=[("CSV", "*.csv"), ("모든 파일", "*.*")])
        if not p:
            return
        import pandas as pd
        try:
            df = pd.read_csv(p)
        except Exception as ex:
            self.set_status(f"CSV 를 읽지 못했습니다: {ex}", "bad")
            return
        cond, z_t = self.cond(), self.z_target()
        self._run(f"일괄 예측 {len(df):,}행", lambda pr: batch_predict(self.engine, df, cond, z_t, pr),
                  lambda out: self._show_batch(p, out))

    def _show_batch(self, path, out) -> None:
        df, missing = out
        self.last["batch"] = (path, df)
        tree = self.bt_tree
        tree.delete(*tree.get_children())
        cols = list(df.columns)
        tree["columns"] = cols
        for c in cols:
            tree.heading(c, text=c)
            tree.column(c, width=max(70, min(160, 9 * len(c))), anchor="e", stretch=False)
        for _, row in df.head(1000).iterrows():
            tree.insert("", "end", values=[_cell(v) for v in row.tolist()])
        n_fail = int(df["status_chip"].str.endswith("fail").sum()) if "status_chip" in df else 0
        msg = f"{Path(path).name}: {len(df):,}행 계산" + (" (화면에는 앞 1000행)" if len(df) > 1000 else "")
        if missing:
            msg += f" · 없는 축을 왼쪽 값으로 채움: {', '.join(missing)}"
        if n_fail:
            msg += f" · fail {n_fail}행"
        self.bt_info.configure(text=msg)

    def save_batch(self) -> None:
        from tkinter import filedialog
        if "batch" not in self.last:
            self.set_status("먼저 CSV 를 열어 계산하세요", "bad")
            return
        src, df = self.last["batch"]
        p = filedialog.asksaveasfilename(title="결과 저장", defaultextension=".csv",
                                         initialfile=Path(src).stem + "_vmin.csv", filetypes=[("CSV", "*.csv")])
        if p:
            df.to_csv(p, index=False)
            self.set_status(f"저장: {p}", "ok")

    def save_batch_template(self) -> None:
        from tkinter import filedialog
        p = filedialog.asksaveasfilename(title="빈 양식", defaultextension=".csv", initialfile="conditions.csv",
                                         filetypes=[("CSV", "*.csv")])
        if p:
            axes = self.engine.axes()
            with open(p, "w", encoding="utf-8") as f:
                f.write("name," + ",".join(axes) + "\n")
                f.write("now," + ",".join(_fmt(self.values[a], 6) for a in axes) + "\n")
            self.set_status(f"저장: {p}", "ok")

    # -- 갱신 ------------------------------------------------------------------------
    def schedule_refresh(self) -> None:
        if self._refresh_after:
            self.root.after_cancel(self._refresh_after)
        self._refresh_after = self.root.after(90, self.refresh)

    def refresh(self, all_tabs: bool = False) -> None:
        self._refresh_after = None
        if not self.engine.slots:
            return
        z_t = self.z_target()
        try:
            self._draw_pred(z_t)
        except Exception as ex:
            self.set_status(f"예측 실패: {ex}", "bad")
            traceback.print_exc()
            return
        for k in self.dirty:
            self._mark_dirty(k, True)
        if self._auto_after:
            self.root.after_cancel(self._auto_after)
        self._auto_after = self.root.after(450, self._auto_tabs)

    def _mark_dirty(self, k: str, v: bool) -> None:
        self.dirty[k] = v
        if k == "map" and v and "map" in self.last and hasattr(self, "mp_result"):
            self.mp_result.configure(text="조건이 바뀌었습니다. [계산] 을 눌러 지도를 다시 그리세요.",
                                     foreground=C["warn"])
        elif k == "map" and hasattr(self, "mp_result"):
            self.mp_result.configure(foreground=C["text"])

    def _current_tab(self) -> str:
        if not hasattr(self, "nb"):
            return ""
        try:
            idx = self.nb.index(self.nb.select())
        except Exception:
            return ""
        return ["pred", "sweep", "map", "sens", "batch"][idx]

    def _auto_tabs(self) -> None:
        """보이는 탭이 가벼운 계산(sweep, 민감도)이면 조건이 바뀔 때 자동으로 다시 계산."""
        self._auto_after = None
        tab = self._current_tab()
        if self.busy:
            return
        if tab == "sweep" and self.dirty["sweep"]:
            self.run_sweep()
        elif tab == "sens" and self.dirty["sens"]:
            self.run_sens()
        elif tab == "map":
            self.mp_result.configure(foreground=C["warn"] if self.dirty["map"] and "map" in self.last else C["text"])

    # -- 백그라운드 작업 ---------------------------------------------------------------
    def _run(self, label: str, fn: Callable, done: Callable) -> None:
        if self.busy:
            self.set_status("다른 계산이 진행 중입니다. 끝난 뒤 다시 누르세요.", "warn")
            return
        self.busy = True
        self.set_status(f"{label} 계산 중…")
        self.pbar.configure(value=0)
        self.pbar.pack(side="right", padx=14)

        def prog(f: float) -> None:
            self.jobs.put(("progress", f))

        def work() -> None:
            try:
                r = fn(prog)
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
                    self.pbar.configure(value=m[1])
                elif m[0] == "done":
                    self.busy = False
                    self.pbar.pack_forget()
                    try:
                        m[2](m[3])
                        self.set_status(f"{m[1]} 완료", "ok")
                    except Exception as ex:  # noqa: BLE001
                        traceback.print_exc()
                        self.set_status(f"{m[1]} 표시 실패: {ex}", "bad")
                elif m[0] == "error":
                    self.busy = False
                    self.pbar.pack_forget()
                    self.set_status(f"{m[1]} 실패: {m[2]}", "bad")
        except queue.Empty:
            pass
        self.root.after(60, self._poll)

    def set_status(self, text: str, kind: str = "info") -> None:
        self.status.configure(text=text, fg={"ok": C["ok"], "bad": C["bad"], "warn": C["warn"]}.get(kind, C["muted"]))

    # -- 모델 열기 ---------------------------------------------------------------------
    def open_models(self) -> None:
        from tkinter import filedialog
        ps = filedialog.askopenfilenames(title="model.pkl 열기 (여러 개 선택 가능)",
                                         filetypes=[("vminkit 모델", "model.pkl"), ("pickle", "*.pkl")])
        if ps:
            self.load_models([Path(p) for p in ps])

    def open_config(self) -> None:
        from tkinter import filedialog, messagebox
        from core.studio_engine import discover_models
        p = filedialog.askopenfilename(title="노드 설정 (json) 또는 work 폴더의 아무 파일",
                                       filetypes=[("노드 설정", "*.json"), ("모든 파일", "*.*")])
        if not p:
            return
        try:
            found = discover_models(p)
        except Exception as ex:  # noqa: BLE001
            messagebox.showerror("Vmin Studio", f"설정을 읽지 못했습니다.\n{ex}")
            return
        if not found:
            messagebox.showinfo("Vmin Studio", "이 설정의 work_dir/02_train 에서 model.pkl 을 찾지 못했습니다.\n"
                                               "02_train.py 를 먼저 실행했는지, 실행 위치(work_dir 기준)를 확인하세요.")
            return
        self.pick_models(found)

    def pick_models(self, found: List[Path]) -> None:
        """찾은 모델이 여럿이면 고르는 창. 기본: mode 마다 _all(전체 데이터) 이 있으면 그것."""
        tk, ttk = self.tk, self.ttk
        if len(found) <= 2 and len({p.parent.name.split("_")[0] for p in found}) == len(found):
            self.load_models(found)
            return
        win = tk.Toplevel(self.root)
        win.title("불러올 모델 고르기")
        win.configure(bg=C["surface"])
        win.transient(self.root)
        fr = ttk.Frame(win, style="Card.TFrame", padding=20)
        fr.pack(fill="both", expand=True)
        ttk.Label(fr, text="불러올 모델", style="CardH2.TLabel").pack(anchor="w")
        ttk.Label(fr, text="_all = hold-out 없이 전체 데이터로 학습한 모델 (활용에 권장)",
                  style="CardMuted.TLabel").pack(anchor="w", pady=(2, 12))
        modes = {}
        for p in found:
            modes.setdefault(p.parent.name.split("_")[0], []).append(p.parent.name)
        prefer = set()
        for m, ns in modes.items():
            prefer.add(next((n for n in ns if n.endswith("_all")), ns[0]))
        vars_ = []
        for p in found:
            v = tk.BooleanVar(value=p.parent.name in prefer)
            meta_p = p.parent / "meta.json"
            info = ""
            try:
                mt = json.loads(meta_p.read_text(encoding="utf-8"))
                info = f"   {mt.get('metric', '')} · train {mt.get('n_train', '?')}행 · {mt.get('created', '')}"
            except Exception:
                pass
            ttk.Checkbutton(fr, text=f"{p.parent.name}{info}", variable=v).pack(anchor="w", pady=2)
            vars_.append((v, p))
        row = ttk.Frame(fr, style="Card.TFrame")
        row.pack(fill="x", pady=(16, 0))

        def ok():
            sel = [p for v, p in vars_ if v.get()]
            win.destroy()
            if sel:
                self.load_models(sel)
        ttk.Button(row, text="불러오기", style="Accent.TButton", command=ok).pack(side="right")
        ttk.Button(row, text="취소", command=win.destroy).pack(side="right", padx=8)

    def load_models(self, paths: List[Path]) -> None:
        from core.studio_engine import load_model

        def work(prog):
            out, errs = [], []
            for i, p in enumerate(paths):
                try:
                    out.append(load_model(p))
                except Exception as ex:  # noqa: BLE001
                    errs.append(f"{p}: {ex}")
                prog((i + 1) / len(paths))
            return out, errs

        def done(r):
            slots, errs = r
            for s in slots:
                name = s.name
                k = 2
                while name in self.engine.slots and self.engine.slots[name].path != s.path:
                    name = f"{s.name}#{k}"
                    k += 1
                s.name = name
                self.engine.add(s)
            rec = _load_recent()
            rec["models"] = [str(s.path) for s in self.engine.slots.values()]
            _save_recent(rec)
            self._rebuild()
            if errs:
                from tkinter import messagebox
                messagebox.showwarning("Vmin Studio", "못 연 모델:\n\n" + "\n".join(errs))
        self._run(f"모델 {len(paths)}개 불러오기", work, done)

    def remove_model(self, name: str) -> None:
        self.engine.remove(name)
        self.colors.pop(name, None)
        self.last.clear()
        self._rebuild()

    def show_model_info(self, name: str) -> None:
        tk = self.tk
        s = self.engine.slots[name]
        m = s.meta
        win = tk.Toplevel(self.root)
        win.title(f"모델 정보 — {name}")
        win.configure(bg=C["surface"])
        txt = tk.Text(win, width=92, height=30, bg=C["surface"], fg=C["text"], relief="flat",
                      font=("Courier", 10), padx=16, pady=14, wrap="none")
        txt.pack(fill="both", expand=True)
        lines = [f"{s.title}   [{name}]", f"파일      {s.path}", f"노드      {s.node}",
                 f"온도      {m.get('temperature_C')} °C", f"생성      {m.get('created')}",
                 f"데이터    {m.get('dataset')}",
                 f"행        전체 {m.get('n_rows')}, train {m.get('n_train')}, hold-out {m.get('n_holdout')}",
                 f"z 목표    {m.get('z_target')}  ({m.get('yield_target')})",
                 f"Vop       {', '.join(_fmt(v, 3) for v in s.vops)}",
                 f"sigma 열  {m.get('sigma_col')}   sigma QC {m.get('sigma_qc')}"]
        nz = m.get("noise", {})
        if nz:
            lines.append(f"MC 잡음   mu {nz.get('mu_mc_sd_mV_median', float('nan')):.3f} mV (고정, 중앙값) + "
                         f"{nz.get('mu_extra_noise_sd_mV', float('nan')):.3f} mV (학습된 추가)")
        lines += ["", f"{'축':<10}{'범위':>26}{'l(mu)':>12}{'l(sigma)':>12}", "-" * 60]
        for a in m.get("axes", []):
            r = m.get("ranges", {}).get(a, [math.nan, math.nan])
            lines.append(f"{a:<10}{_fmt(r[0], 4):>12} ~ {_fmt(r[1], 4):<11}"
                         f"{m.get('lengthscale_mu', {}).get(a, math.nan):>12.3f}"
                         f"{m.get('lengthscale_sigma', {}).get(a, math.nan):>12.3f}")
        lines += ["", "l = lengthscale (표준화 단위). 작을수록 그 축에 민감.",
                  f"상수 축: {m.get('constant_axes') or '없음'}"]
        for n in m.get("notes", []):
            lines.append(f"- {n}")
        txt.insert("1.0", "\n".join(lines))
        txt.configure(state="disabled")

    # -- 저장 / 불러오기 ------------------------------------------------------------------
    def save_fig(self, fig, stem: str) -> None:
        from tkinter import filedialog
        p = filedialog.asksaveasfilename(title="그림 저장", defaultextension=".png", initialfile=f"{stem}.png",
                                         filetypes=[("PNG", "*.png"), ("PDF", "*.pdf"), ("SVG", "*.svg")])
        if p:
            fig.savefig(p, dpi=200)
            self.set_status(f"저장: {p}", "ok")

    def save_curves(self) -> None:
        from tkinter import filedialog
        if "curves" not in self.last:
            return
        p = filedialog.asksaveasfilename(title="곡선 CSV", defaultextension=".csv", initialfile="vop_curves.csv",
                                         filetypes=[("CSV", "*.csv")])
        if not p:
            return
        import pandas as pd
        frames = []
        for n, r in self.last["curves"].items():
            frames.append(pd.DataFrame({"model": n, "vop": r["vop"], "mu_mV": r["mu"], "mu_sd_mV": r["mu_sd"],
                                        "sigma_mV": r["sigma"], "sigma_sd_mV": r["sigma_sd"], "z": r["z"]}))
        df = pd.concat(frames)
        for a, v in self.cond().items():
            df[a] = v
        df["z_target"] = self.z_target()
        df.to_csv(p, index=False)
        self.set_status(f"저장: {p}", "ok")

    def save_sweep(self) -> None:
        from tkinter import filedialog
        if "sweep" not in self.last:
            return
        p = filedialog.asksaveasfilename(title="sweep CSV", defaultextension=".csv", initialfile="sweep.csv",
                                         filetypes=[("CSV", "*.csv")])
        if not p:
            return
        import pandas as pd
        a, xs, res, chip = self.last["sweep"]
        df = pd.DataFrame({a: xs})
        for n, r in res.items():
            df[f"vmin_{n}_V"] = r.vmin
            df[f"censored_{n}"] = r.censored
        df["vmin_chip_V"] = chip
        df.to_csv(p, index=False)
        self.set_status(f"저장: {p}", "ok")

    def save_map(self) -> None:
        from tkinter import filedialog
        if "map" not in self.last:
            return
        p = filedialog.asksaveasfilename(title="map CSV", defaultextension=".csv", initialfile="map.csv",
                                         filetypes=[("CSV", "*.csv")])
        if not p:
            return
        import numpy as np
        import pandas as pd
        from core.studio_engine import chip_vmin
        xa, xs, ya, ys, res, cond, z_t = self.last["map"]
        XX, YY = np.meshgrid(xs, ys)
        df = pd.DataFrame({xa: XX.ravel(), ya: YY.ravel()})
        for n, r in res.items():
            df[f"vmin_{n}_V"] = r.vmin
            df[f"censored_{n}"] = r.censored
        df["vmin_chip_V"] = chip_vmin(res, self.engine.vop_bounds())[0]
        df.to_csv(p, index=False)
        self.set_status(f"저장: {p}", "ok")

    def save_condition(self) -> None:
        from tkinter import filedialog
        if not self.values:
            return
        p = filedialog.asksaveasfilename(title="조건 저장", defaultextension=".json", initialfile="condition.json",
                                         filetypes=[("JSON", "*.json")])
        if p:
            d = {"axes": self.cond(), "z_target": self.z_target(),
                 "yield_target": {"array_mb": self.v_mb.get(), "yield_pct": self.v_yield.get(),
                                  "z_direct": bool(self.v_zdirect.get())},
                 "models": [str(s.path) for s in self.engine.slots.values()]}
            Path(p).write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
            self.set_status(f"저장: {p}", "ok")

    def load_condition(self) -> None:
        from tkinter import filedialog
        if not self.values:
            self.set_status("모델을 먼저 불러오세요", "warn")
            return
        p = filedialog.askopenfilename(title="조건 불러오기", filetypes=[("JSON", "*.json")])
        if not p:
            return
        d = json.loads(Path(p).read_text(encoding="utf-8"))
        ax = d.get("axes", d)
        skipped = [k for k in ax if k not in self.axis_w]
        for k, v in ax.items():
            if k in self.axis_w:
                self._set_value(k, float(v))
        yt = d.get("yield_target")
        if isinstance(yt, dict):
            self.v_mb.set(str(yt.get("array_mb", self.v_mb.get())))
            self.v_yield.set(str(yt.get("yield_pct", self.v_yield.get())))
            self.v_zdirect.set(bool(yt.get("z_direct", False)))
            if d.get("z_target") is not None:
                self.v_z.set(_fmt(float(d["z_target"]), 3))
        self.refresh(all_tabs=True)
        self.set_status(f"불러옴: {p}" + (f" (모델에 없는 축 무시: {', '.join(skipped)})" if skipped else ""), "ok")

    def copy_condition(self) -> None:
        txt = ", ".join(f"{a}={_fmt(v, 4)}" for a, v in self.cond().items())
        self.root.clipboard_clear()
        self.root.clipboard_append(txt)
        self.set_status("조건을 클립보드에 복사했습니다", "ok")

    def show_help(self) -> None:
        from tkinter import messagebox
        messagebox.showinfo("Vmin Studio 사용법", __doc__.strip())


class Slider:
    """둥근 손잡이 + 채워진 막대 (ttk.Scale 보다 읽기 쉬움). 기준값 위치에 작은 눈금."""

    H = 22

    def __init__(self, parent, lo: float, hi: float, value: float, nominal: Optional[float],
                 command: Callable[[float], None]) -> None:
        import tkinter as tk
        self.lo, self.hi, self.v, self.nom, self.cmd = lo, hi, value, nominal, command
        self.c = tk.Canvas(parent, height=self.H, bg=C["surface"], highlightthickness=0, bd=0, cursor="hand2")
        self.c.bind("<Configure>", lambda e: self._draw())
        self.c.bind("<Button-1>", self._click)
        self.c.bind("<B1-Motion>", self._click)
        self.c.bind("<Enter>", lambda e: self._draw(hover=True))
        self.c.bind("<Leave>", lambda e: self._draw())

    def grid(self, **kw) -> None:
        self.c.grid(**kw)

    def _x(self, v: float) -> float:
        w = max(self.c.winfo_width(), 40)
        t = 0.0 if self.hi == self.lo else (min(max(v, self.lo), self.hi) - self.lo) / (self.hi - self.lo)
        return 8 + t * (w - 16)

    def _draw(self, hover: bool = False) -> None:
        c = self.c
        c.delete("all")
        w, y = max(c.winfo_width(), 40), self.H / 2
        c.create_line(8, y, w - 8, y, fill=C["border"], width=4, capstyle="round")
        x0 = self._x(self.nom if self.nom is not None and self.lo <= self.nom <= self.hi else self.lo)
        x = self._x(self.v)
        out = self.v < self.lo or self.v > self.hi
        col = C["warn"] if out else C["accent"]
        c.create_line(x0, y, x, y, fill=col, width=4, capstyle="round")
        if self.nom is not None and self.lo < self.nom < self.hi:
            c.create_line(x0, y - 6, x0, y + 6, fill=C["border_strong"], width=1)
        r = 8 if hover else 7
        c.create_oval(x - r, y - r, x + r, y + r, fill="#FFFFFF", outline=col, width=2)

    def _click(self, e) -> None:
        w = max(self.c.winfo_width(), 40)
        t = min(max((e.x - 8) / (w - 16), 0.0), 1.0)
        self.v = self.lo + t * (self.hi - self.lo)
        self._draw(hover=True)
        self.cmd(self.v)

    def set(self, v: float) -> None:
        self.v = v
        self._draw()


# ---------------------------------------------------------------------------
# 화면과 무관한 도우미 (시험에서도 쓴다)
# ---------------------------------------------------------------------------
def _segments(xs, ok) -> List[tuple]:
    segs, start = [], None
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


def batch_predict(engine, df, cond: Dict[str, float], z_t: float, progress=None):
    """조건 DataFrame → (결과 DataFrame, 채운 축 목록). 칩 Vmin = 모드 중 최댓값."""
    import numpy as np
    from core.studio_engine import chip_vmin
    axes = engine.axes()
    missing = [a for a in axes if a not in df.columns]
    X = np.column_stack([df[a].astype(float).to_numpy() if a in df.columns else np.full(len(df), cond[a])
                         for a in axes]) if len(df) else np.zeros((0, len(axes)))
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
        out["vmin_chip_V"] = np.round(chip, 5)
        out["binding"] = [names[k] if np.isfinite(v) else "" for k, v in zip(idx, chip)]
        allc = np.all([res[n].censored for n in names], axis=0)
        out["status_chip"] = np.where(np.isnan(chip), f">{vb[1]:g}V fail", np.where(allc, f"<={vb[0]:g}V", "ok"))
        ext = []
        for row in X:
            c = dict(zip(axes, row))
            bad = sorted({a for n in names for a in engine.out_of_range(engine.slots[n], c)})
            ext.append(" ".join(bad))
        out["extrapolated_axes"] = ext
    out.attrs["z_target"] = z_t
    return out, missing


if __name__ == "__main__":
    main()
