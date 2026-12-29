"""4단계(활용) 계산부: 학습된 model.pkl → mu / sigma / z 곡선, Vmin, sweep, 2D map, 민감도, 일괄 예측.

GUI(04_studio.py)와 분리해 두어서 화면 없이도 시험할 수 있다. 축·Vop·z 목표는 전부 모델의
meta(02_train 이 저장)에서 가져오고 코드에 박지 않는다. 그래서 축 이름이나 개수가 다른 노드·모델도 그대로 연다.

Vmin 규칙은 03_evaluate 와 같은 core.vmin.vmin_from_z (z 가 목표를 처음 넘는 Vop 를 선형 보간) 이고,
Vop 격자만 학습 Vop(예: 0.4, 0.5, ... 0.8) 대신 그 사이를 촘촘히(기본 5 mV) 나눈 것을 쓴다.
GP 는 Vop 도 입력축이라 학습 Vop 사이도 연속으로 예측한다.
"""
from __future__ import annotations

import glob
import json
import math
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from statistics import NormalDist
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy.interpolate import CubicSpline

from . import accel
from .gp import MODEL_FILE, Surrogate
from .vmin import vmin_from_z

# 알려진 축의 화면 이름 (모르는 축은 이름 그대로 보여 준다, 범용). (이름, 단위, 그룹)
AXIS_INFO: Dict[str, Tuple[str, str]] = {
    "cn": ("NFET Vt shift", "mV"),
    "pu": ("PFET Vt shift", "mV"),
    "sk": ("PD,PG skew", "mV"),
    "lpu": ("PFET Local variation", "x"),
    "l_com": ("NFET Local variation", "x"),
    "l_sk": ("PD,PG Local skew", "x"),
    "mpu": ("PFET Mobility", "x"),
    "m_com": ("NFET Mobility", "x"),
    "m_sk": ("PD,PG Mobility skew", "x"),
    "wl_ratio": ("WLUD  (VWL / VDD)", "x"),
    "nbl": ("NBL  (write assist)", "%"),
    "cpl": ("CPL  (write assist)", "%"),
}
# assist 축: 화면에서 따로 묶는다
ASSIST_AXES = ("wl_ratio", "nbl", "cpl")
# write assist 는 하나만 쓴다: 한쪽이 0 이 아니면 다른 쪽은 0 이어야 한다
WRITE_ASSIST = ("nbl", "cpl")


def blocked_assist(cond: Dict[str, float]) -> str:
    """지금 조건에서 쓸 수 없는 write assist 축 ('' = 없음). NBL 을 쓰면 'cpl', CPL 을 쓰면 'nbl'."""
    a, b = WRITE_ASSIST
    if a not in cond or b not in cond:
        return ""
    return b if abs(cond[a]) > 1e-12 else a if abs(cond[b]) > 1e-12 else ""


# 모델에 없는 가상 축. NBL(negative bitline, write assist) 은 학습 데이터에 없고 계산으로 반영한다:
#   write 의 z = (mu + Vop × NBL%) / sigma      (read 에는 영향 없음)
# WLUD 는 모델 입력축(wl_ratio)이라 read / write 둘 다에 학습된 대로 들어간다.
VIRTUAL_AXES: Dict[str, Dict[str, Any]] = {
    "nbl": {"range": (0.0, 20.0), "default": 0.0, "modes": ("write",)},
}

COARSE_VOPS = 9          # 여러 조건 Vmin 을 구할 때 GP 를 직접 계산하는 Vop 점 수

# 모드별 이름 (모르는 모드는 meta 의 metric 을 그대로 쓴다)
MODE_LABEL = {"read": "Read", "write": "Write"}

# Global corner (corners.json, CLI 추출 단계가 씀): TT 대비 Vtsat 차이(mV) 를 모델 축 단위로
CORNER_NAMES = ("FFG", "SSG", "FSG", "SFG")


# PG / PD 따로 입력: 덱은 PG = 공통 + skew, PD = 공통 - skew (core/doe.py deck_params) 로 만든다.
# 모델은 (공통, skew) 축으로 학습돼 있으므로 공통 = (PG + PD)/2, skew = (PG - PD)/2 로 바꿔 넣으면 된다.
#   (공통 축, skew 축, 화면 이름 뒷부분, 단위)
PGPD_PAIRS: Tuple[Tuple[str, str, str, str], ...] = (
    ("cn", "sk", "Vt shift", "mV"),
    ("l_com", "l_sk", "Local variation", ""),
    ("m_com", "m_sk", "Mobility", ""),
)


def to_pgpd(com: float, skew: float) -> Tuple[float, float]:
    return com + skew, com - skew


def from_pgpd(pg: float, pd: float) -> Tuple[float, float]:
    return (pg + pd) / 2.0, (pg - pd) / 2.0


# EOL 열화: T0 조건에 더하는 양. Vt shift 는 mV (+ = slow, 모델 축 부호와 같음), Local 은 T0 값 대비 증가 %
AGING_DEVICES = ("PU", "PG", "PD")
AGING_KEYS = tuple(f"{k}_{d}" for k in ("vt", "loc") for d in AGING_DEVICES)


def age_conditions(conds: np.ndarray, axes: Sequence[str], aging: Optional[Dict[str, float]]) -> np.ndarray:
    """T0 조건 (N, len(axes)) → EOL 조건. aging: {"vt_PU": mV, ..., "loc_PU": %, ...} (없는 값 = 0).
    PG / PD 열화는 모델 축 (공통, skew) 으로 바꿔 넣는다. skew 축이 없는 모델이면 PG, PD 평균만 반영."""
    out = np.array(conds, float, copy=True)
    if not aging:
        return out
    ix = {a: i for i, a in enumerate(axes)}
    g = {k: float(aging.get(k, 0.0)) for k in AGING_KEYS}
    if "pu" in ix:
        out[:, ix["pu"]] += g["vt_PU"]
    if "lpu" in ix:
        out[:, ix["lpu"]] *= 1.0 + g["loc_PU"] / 100.0
    for com, sk, age in (("cn", "sk", lambda v, d: v + g[f"vt_{d}"]),
                         ("l_com", "l_sk", lambda v, d: v * (1.0 + g[f"loc_{d}"] / 100.0))):
        if com not in ix:
            continue
        pg, pd = to_pgpd(out[:, ix[com]], out[:, ix[sk]] if sk in ix else 0.0)
        c, k = from_pgpd(age(pg, "PG"), age(pd, "PD"))
        out[:, ix[com]] = c
        if sk in ix:
            out[:, ix[sk]] = k
    return out


def age_condition(cond: Dict[str, float], aging: Optional[Dict[str, float]]) -> Dict[str, float]:
    """한 조건의 EOL 값."""
    ax = list(cond)
    return dict(zip(ax, (float(v) for v in age_conditions(np.array([[cond[a] for a in ax]]), ax, aging)[0])))


def axis_label(name: str) -> str:
    return AXIS_INFO.get(name, (name, ""))[0]


def axis_unit(name: str) -> str:
    return AXIS_INFO.get(name, ("", ""))[1]


def axis_title(name: str) -> str:
    """그림 축 제목: 'NFET Vt shift  cn (mV)'."""
    u = axis_unit(name)
    unit = " (mV)" if u == "mV" else (" (%)" if u == "%" else "")
    lab = axis_label(name)
    return f"{lab}  [{name}]{unit}" if lab != name else f"{name}{unit}"


def load_corners(path: str | Path) -> Dict[str, Any]:
    """corners.json (00c_corners.py 가 씀) → {"mode", "corners": {name: {axis: offset}}, "warnings", "path", ...}.
    보통 work_dir/00c_corners/corners.json 하나 (25°C fixed corner, read·write 공통, "mode" 키 없음 → "*").
    mode 별 파일("mode": "read" 등)도 받는다.
    corners 값 = corner 의 Vtsat - TT Vtsat (mV, 모델 축 단위·부호: cn = NFET, pu = PFET, 양수 = 느림)."""
    p = Path(path)
    d = json.loads(p.read_text(encoding="utf-8"))
    cs = d.get("corners", {})
    if not isinstance(cs, dict) or not cs:
        raise ValueError(f"{p}: 'corners' 가 비어 있습니다")
    out = {k: {a: float(v) for a, v in c.items()} for k, c in cs.items()}
    mode = d.get("mode") or "*"
    ref = d.get("reference", "TT")
    return {"mode": mode, "corners": out, "reference": ref, "path": str(p),
            "temperature_C": d.get("temperature_C"), "warnings": list(d.get("warnings") or []),
            "tt_abs": tt_absolute(d.get("vtsat_mV", {}).get(ref))}


def tt_absolute(vt: Optional[Dict[str, float]]) -> Dict[str, float]:
    """TT 의 Vtsat (mV) → 모델 축 원점의 절대값: cn ↔ NFET (PG, PD 평균), pu ↔ |PFET|.
    (00c_corners: cn = (dPG + dPD)/2, pu = d|PU|.) 예전 키 nfet / pfet 도 받는다."""
    out: Dict[str, float] = {}
    if not isinstance(vt, dict):
        return out
    try:
        if "pg" in vt and "pd" in vt:
            out["cn"] = (float(vt["pg"]) + float(vt["pd"])) / 2.0
        elif "nfet" in vt:
            out["cn"] = float(vt["nfet"])
        if "pu" in vt:
            out["pu"] = abs(float(vt["pu"]))
        elif "pfet" in vt:
            out["pu"] = abs(float(vt["pfet"]))
    except (TypeError, ValueError):
        return {}
    return out


def find_corners(model_paths: Sequence[Path], per_temperature: bool = False) -> List[Path]:
    """모델의 work_dir (…/<work>/02_train/<mode>/model.pkl 의 두 단계 위) 의 corners.json.
    기본(per_temperature=False): work_dir/00c_corners/corners.json (25°C) 하나만 — 예전에 뽑아 둔 T125/, Tm40/
    파일이 있어도 쓰지 않는다 (signoff 온도 효과는 corner MC 보정이 맡음). 그 파일이 없으면 찾은 것 전부.
    per_temperature=True (설정 corners.per_temperature): 아래의 corners.json 전부 → 모델 온도에 맞는 파일을 고름."""
    out: List[Path] = []
    for mp in model_paths:
        wd = Path(mp).parent.parent.parent
        main = wd / "00c_corners" / "corners.json"
        if not per_temperature and main.is_file():
            hits = [str(main)]
        else:
            hits = sorted(glob.glob(str(wd / "**" / "corners.json"), recursive=True))
        for h in hits:
            if Path(h) not in out:
                out.append(Path(h))
    return out


def config_file(config: str | Path) -> Path:
    """설정 json 경로 또는 "8nm/HD/LPP_v1.1" → json 경로."""
    from .nodeconf import saved_config
    p = Path(config).expanduser()
    return p if p.is_file() else (saved_config(str(config)) or p)


def corners_per_temperature(config: Optional[str | Path]) -> bool:
    """노드 설정의 corners.per_temperature (없거나 못 읽으면 False)."""
    if not config:
        return False
    try:
        cfg = json.loads(config_file(config).read_text(encoding="utf-8"))
        return bool((cfg.get("corners") or {}).get("per_temperature", False))
    except Exception:  # noqa: BLE001
        return False


def pick_corner_set(by_mode: Dict[str, Dict[str, Any]], mode: str,
                    temperature: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """이 모델에 쓸 corners.json: 온도가 같은 파일 > 같은 mode > mode 없는 파일('*') > 가까운 온도.
    (corner 는 Vtsat 차이라 온도마다 다르다: read 125°C, write -40°C 처럼 모델 온도에 맞는 파일이 있으면 그것)"""
    if not by_mode:
        return None

    def score(d: Dict[str, Any]) -> float:
        t = d.get("temperature_C")
        sc = 0.0
        if temperature is not None and t is not None and abs(float(t) - float(temperature)) < 0.5:
            sc += 4
        if d.get("mode") == mode:
            sc += 2
        elif d.get("mode") in (None, "*"):
            sc += 1
        if temperature is not None and t is not None:        # 같은 온도가 없으면 가장 가까운 온도
            sc -= min(abs(float(t) - float(temperature)), 999.0) / 1000.0
        return sc
    return max(by_mode.values(), key=score)


def corners_for(by_mode: Dict[str, Dict[str, Any]], mode: str,
                temperature: Optional[float] = None) -> Optional[Dict[str, Dict[str, float]]]:
    d = pick_corner_set(by_mode, mode, temperature)
    return d["corners"] if d else None


# 모드별 worst corner (고정): read(SNM) 는 FSG (fast N / slow P), write(Vtrip) 는 SFG (slow N / fast P).
# 모르는 모드이거나 파일에 그 corner 가 없으면 corner 중 Vmin 이 가장 높은 점.
WORST_CORNER = {"read": "FSG", "write": "SFG"}


def z_from_yield(array_mb: float, yield_: float, bits_per_mb: float = 1e6) -> float:
    """core.config.z_target 과 같은 식 (Poisson): p = -ln(Y)/N, z = -Φ⁻¹(p)."""
    p = -math.log(float(yield_)) / (float(array_mb) * bits_per_mb)
    return -NormalDist().inv_cdf(p)


# ---------------------------------------------------------------------------
# 모델 찾기 / 불러오기
# ---------------------------------------------------------------------------
def discover_models(path: str | Path) -> List[Path]:
    """설정 json, work 폴더, 02_train 폴더, model.pkl 무엇을 줘도 model.pkl 목록을 돌려준다."""
    p = Path(path).expanduser()
    if not p.exists():
        from .nodeconf import saved_config
        p = saved_config(str(path)) or p          # "8nm/HD/LPP_v1.1"
    if p.is_file() and p.suffix == ".pkl":
        return [p.resolve()]
    roots: List[Path] = []
    if p.is_file() and p.suffix == ".json":
        cfg = json.loads(p.read_text(encoding="utf-8"))
        wd = Path(cfg.get("work_dir", f"work/{cfg.get('node', '')}")).expanduser()
        if wd.is_absolute():
            roots.append(wd)
        else:  # 02_train 은 실행한 위치 기준. 없으면 json 이 있는 폴더 (공용 코드 폴더 안의 json 은 빼고:
            # 거기 남아 있는 같은 이름의 다른 사람 결과를 말없이 열지 않게)
            kit = Path(__file__).resolve().parent.parent
            roots.append(Path.cwd() / wd)
            if kit not in p.resolve().parents:
                roots.append(p.parent / wd)
        if cfg.get("generated"):          # INI 로 만든 config.json: 결과는 항상 같은 폴더
            roots = [p.resolve().parent]
    elif p.is_dir():
        roots.append(p)
    found: List[Path] = []
    for r in roots:
        for pat in (f"02_train/*/{MODEL_FILE}", f"*/{MODEL_FILE}", MODEL_FILE, f"**/02_train/*/{MODEL_FILE}"):
            for f in sorted(glob.glob(str(r / pat), recursive=True)):
                fp = Path(f).resolve()
                if fp not in found:
                    found.append(fp)
        if found:
            break
    return found


_POOL: Optional[ThreadPoolExecutor] = None


def _pool() -> ThreadPoolExecutor:
    global _POOL
    if _POOL is None:
        _POOL = ThreadPoolExecutor(max(1, min(16, os.cpu_count() or 1)))
    return _POOL


class _FastMean:
    """GP 평균만 빠르게: Surrogate.predict(with_std=False) 와 같은 값.
    거리² 를 행렬곱(BLAS)으로 만들고, 행 블록을 여러 스레드로 나눠 바로 Ks @ a 까지 계산 (큰 Ks 를 만들지 않음)."""

    def __init__(self, surr: Surrogate) -> None:
        self.surr = surr
        self.tg = None                           # GPU 가 있으면 core.accel.TorchGP 두 개 (mu, log sigma)
        dev = accel.device()
        if dev is not None:
            try:
                self.tg = [accel.TorchGP(g, dev) for g in surr.models]
            except Exception as ex:  # noqa: BLE001
                accel.disable(str(ex))
        self.parts = []
        for g in surr.models:
            B = g.X / g.ls
            self.parts.append((g.ls, B, np.einsum("ij,ij->i", B, B), np.ravel(g.a) * g.c))

    @staticmethod
    def _one(Xs: np.ndarray, part, block: int = 256) -> np.ndarray:
        ls, B, bb, alpha = part

        def run(s: int) -> np.ndarray:
            A = Xs[s:s + block] / ls
            r = np.einsum("ij,ij->i", A, A)[:, None] + bb[None, :] - 2.0 * (A @ B.T)
            np.maximum(r, 0.0, out=r)
            r *= 5.0
            np.sqrt(r, out=r)                    # √5 · dist
            e = np.exp(-r)
            r *= (r / 3.0 + 1.0)
            r += 1.0
            r *= e                               # Matern 5/2
            return r @ alpha
        starts = list(range(0, len(Xs), block))
        if len(starts) == 1:
            return run(0)
        return np.concatenate(list(_pool().map(run, starts)))

    def _gpu(self, Xs: np.ndarray, with_std: bool):
        if self.tg is None:
            return None
        try:
            return self.tg[0].predict(Xs, with_std), self.tg[1].predict(Xs, with_std)
        except Exception as ex:  # noqa: BLE001  (GPU 메모리 부족 등 → 이후 CPU)
            accel.disable(str(ex))
            self.tg = None
            return None

    def __call__(self, X: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        su = self.surr
        Xs = su.scaler.transform(np.asarray(X, dtype=np.float64))
        r = self._gpu(Xs, False)
        if r is not None:
            a, b = r[0][0], r[1][0]
        else:
            a = self._one(Xs, self.parts[0])
            b = self._one(Xs, self.parts[1])
        return a * su.t_std[0] + su.t_mean[0], np.exp(b * su.t_std[1] + su.t_mean[1])

    def with_std(self, X: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Surrogate.predict(with_std=True) 와 같은 값 (GPU 가 있으면 GPU 에서)."""
        su = self.surr
        r = self._gpu(su.scaler.transform(np.asarray(X, dtype=np.float64)), True)
        if r is None:
            return su.predict(X, with_std=True)
        (a, sa), (b, sb) = r
        s0, s1 = su.t_std
        sg = np.exp(b * s1 + su.t_mean[1])
        return a * s0 + su.t_mean[0], sa * s0, sg, sg * sb * s1


@dataclass
class ModelSlot:
    """불러온 모델 하나 (read, write, read_all ...)."""
    name: str
    path: Path
    surr: Surrogate
    meta: Dict[str, Any]
    axes: List[str] = field(default_factory=list)       # Vop 를 뺀 입력축 (모델 순서)
    vops: List[float] = field(default_factory=list)
    ranges: Dict[str, Tuple[float, float]] = field(default_factory=dict)
    corr: Any = None          # 00d_corner_mc 의 signoff corner 보정 (CornerCorrection, 없으면 None)
    corr_path: Optional[Path] = None
    corr_note: str = ""       # 보정 상태 한 줄 (없음 / 읽기 실패 / 다른 모델용 등) — GUI 에 그대로 표시

    @property
    def fixed(self) -> Dict[str, float]:
        """학습 데이터에서 한 값으로 고정된 축 (예: read 모델의 cpl = 0, CPL 은 write 덱에만).
        이 모델은 그 축의 영향을 모르므로 예측 때 항상 학습값을 넣고, Vmin 에 영향 없는 축으로 본다."""
        return {a: lo for a, (lo, hi) in self.ranges.items() if a in self.axes and hi - lo <= 1e-12}

    @property
    def mode(self) -> str:
        return str(self.meta.get("mode", self.name))

    @property
    def metric(self) -> str:
        return str(self.meta.get("metric", ""))

    @property
    def title(self) -> str:
        m = MODE_LABEL.get(self.mode, self.mode)
        return f"{m} · {self.metric}" if self.metric else m

    @property
    def node(self) -> str:
        return str(self.meta.get("node", ""))

    @property
    def temperature(self) -> Optional[float]:
        t = self.meta.get("temperature_C")
        return None if t is None else float(t)

    def summary(self) -> str:
        m = self.meta
        t = f", {self.temperature:g}°C" if self.temperature is not None else ""
        c = ""
        if self.corr is not None:
            names = ", ".join(getattr(k, "name", "?") for k in getattr(self.corr, "corners", []))
            c = f" · corner 보정 적용됨 ({names})"
        return (f"{self.title}{t} · train {m.get('n_train', '?')}행 · "
                f"{m.get('created', '')}{c}")


CACHE_VERSION = 1


def _cache_dir(path: Path) -> Path:
    """모델 옆 studio_cache/ (쓸 수 없으면 ~/.cache/vminkit_studio/<해시>/)."""
    d = path.parent / "studio_cache"
    try:
        d.mkdir(exist_ok=True)
        probe = d / ".w"
        probe.write_bytes(b"")
        probe.unlink()
        return d
    except OSError:
        import hashlib
        h = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:16]
        d = Path.home() / ".cache" / "vminkit_studio" / h
        d.mkdir(parents=True, exist_ok=True)
        return d


def _load_surrogate(path: Path, cache: bool, log: Callable[[str], None]) -> Tuple[Surrogate, Dict[str, Any]]:
    """Surrogate.load 와 같은 결과. 다만 최종 GP 의 Cholesky 인수(L)와 a = K⁻¹t 를 처음 열 때
    studio_cache/ 에 저장해 두고, 다음부터는 다시 계산하지 않고 읽기만 한다
    (8500행이면 출력당 0.58 GB 파일, 여는 데 1초 안팎).
    model.pkl 이 바뀌면(크기·수정 시각·내용 해시) 캐시를 다시 만든다."""
    import pickle

    from . import gp as gpmod
    with open(path, "rb") as f:
        st = pickle.load(f)
    if st.get("backend") != gpmod.BACKEND or st.get("bundle_version") != gpmod.BUNDLE_VERSION:
        raise ValueError(f"{path}: 모델 형식이 다릅니다. 02_train.py 로 다시 학습하세요.")
    s = Surrogate()
    s.x_train, s.y_train, s.y_noise = st["x_train"], st["y_train"], st["y_noise"]
    s.scaler.mean_, s.scaler.std_ = st["scaler_mean"], st["scaler_std"]
    s.t_mean, s.t_std = np.asarray(st["t_mean"]), np.asarray(st["t_std"])
    s.theta = [np.asarray(t) for t in st["theta"]]
    n = len(s.x_train)
    import hashlib
    stat = path.stat()
    h = hashlib.sha1()
    with open(path, "rb") as f:                 # 내용 해시: 같은 크기·같은 초에 다시 학습해도 캐시를 새로
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    key = {"v": CACHE_VERSION, "bundle": gpmod.BUNDLE_VERSION, "size": stat.st_size,
           "mtime": int(stat.st_mtime), "sha1": h.hexdigest(), "n": n}
    cdir = _cache_dir(path) if cache else None
    ok = False
    if cdir is not None and (cdir / "key.json").exists():
        try:
            ok = json.loads((cdir / "key.json").read_text()) == key
        except Exception:
            ok = False
    for col, nm in ((0, "mu"), (1, "sigma")):
        if ok:
            try:
                L = np.load(cdir / f"L_{nm}.npy")   # mmap 은 예측 때마다 복사가 생겨 오히려 느림
                a = np.load(cdir / f"a_{nm}.npy")
                c, ls, _w = s._parts(col)
                g = gpmod._ExactGP.__new__(gpmod._ExactGP)
                g.X, g.c, g.ls, g.L, g.a = s.scaler.transform(s.x_train), c, ls, L, a
                s.models[col] = g
                log(f"{path.parent.name}: {nm} 캐시에서 열기")
                continue
            except Exception:
                ok = False
        dev = accel.device()
        log(f"{path.parent.name}: {nm} GP 행렬 계산 중 ({n:,}행, 처음 한 번만"
            + (", GPU" if dev is not None else "") + ")")
        s.models[col] = None
        if dev is not None:
            try:
                c, ls, w = s._parts(col)
                Xs = s.scaler.transform(s.x_train)
                t = (s._targets()[:, col] - s.t_mean[col]) / s.t_std[col]
                L, a = accel.final_gp(Xs, t, s.noise_sd(col) ** 2 + w + 1e-10, c, ls, dev)
                g = gpmod._ExactGP.__new__(gpmod._ExactGP)
                g.X, g.c, g.ls, g.L, g.a = Xs, c, ls, L, a
                s.models[col] = g
            except Exception as ex:  # noqa: BLE001
                log(f"GPU 로 못 해서 CPU 로 계산합니다: {ex}")
        if s.models[col] is None:
            s.models[col] = s._final(col)
        if cdir is not None:
            try:
                for arr, fn in ((s.models[col].L, f"L_{nm}.npy"), (s.models[col].a, f"a_{nm}.npy")):
                    tmp = cdir / (fn + ".tmp")
                    with open(tmp, "wb") as f:
                        np.save(f, arr)
                    tmp.replace(cdir / fn)
            except OSError:
                cdir = None
    if cdir is not None and not ok:
        (cdir / "key.json").write_text(json.dumps(key))
    return s, st["meta"]


def load_model(path: str | Path, cache: bool = True, log: Optional[Callable[[str], None]] = None) -> ModelSlot:
    path = Path(path).expanduser().resolve()
    surr, meta = _load_surrogate(path, cache, log or (lambda m: None))
    cols = list(meta["axes"])
    vc = int(meta.get("vop_col", len(cols) - 1))
    axes = [c for i, c in enumerate(cols) if i != vc]
    ranges = {c: (float(v[0]), float(v[1])) for c, v in meta.get("ranges", {}).items()}
    vops = [float(v) for v in meta.get("vops", [])] or [ranges["vop"][0], ranges["vop"][1]]
    slot = ModelSlot(name=path.parent.name, path=path, surr=surr, meta=meta, axes=axes,
                     vops=sorted(vops), ranges=ranges)
    # signoff corner 보정 (00d_corner_mc 가 만든 correction.pkl, 선택). 없거나 못 읽으면 보정 없이.
    # model.pkl 은 그대로이고 보정은 별도 파일이라, GUI 에서 보정 전 / 후를 언제든 바꿔 볼 수 있다.
    say = log or (lambda m: None)
    try:
        from .corner_correction import FILE_NAME, find_correction, fitted_on, load_correction
        cp = find_correction(path, slot.mode)
        if cp is None:
            wd = path.resolve().parent.parent.parent
            slot.corr_note = (f"보정 파일 없음 ({wd.name}/00d_corner_mc/{slot.mode}/{FILE_NAME}) "
                              f"→ 00d_corner_mc.py fit 후 자동 적용")
        else:
            slot.corr, slot.corr_path = load_correction(cp), cp
            names = ", ".join(getattr(k, "name", "?") for k in getattr(slot.corr, "corners", []))
            slot.corr_note = f"{names} 보정 ({cp.parent.name}/{cp.name})"
            info = getattr(slot.corr, "info", {}) or {}
            if not fitted_on(info, path):
                slot.corr_note += (f" · ⚠ 다른 모델로 만든 보정 ({Path(str(info.get('model', '?'))).parent.name}/model.pkl). "
                                   f"이 모델로 fit 을 다시 하세요: 00d_corner_mc.py fit --model {path}")
            say(f"corner 보정 불러옴: {cp}")
    except Exception as ex:  # noqa: BLE001
        slot.corr, slot.corr_path = None, None
        slot.corr_note = f"보정 파일을 읽지 못함: {ex}"
        say(f"corner 보정을 읽지 못해 보정 없이 씁니다: {ex}")
    return slot


# ---------------------------------------------------------------------------
# 예측
# ---------------------------------------------------------------------------
@dataclass
class VminResult:
    vmin: np.ndarray          # (N,) V. censored 면 vop 하한 - 0.05, fail 이면 NaN
    censored: np.ndarray      # (N,) bool: 가장 낮은 Vop 에서 이미 목표 z 를 넘음
    lo: Optional[np.ndarray] = None   # 모델 불확도 ±1σ 로 본 Vmin 하한/상한
    hi: Optional[np.ndarray] = None
    ext: Optional[np.ndarray] = None  # 그림용: Vop 범위 밖도 z 를 Vop 방향 직선 연장해 추정한 Vmin (안쪽은 vmin 과 같음)


def status_text(v: float, cens: bool, vlo: float, vhi: float) -> str:
    if cens:
        return f"≤ {vlo:.2f} V"
    if not np.isfinite(v):
        return f"> {vhi:.2f} V"
    return f"{v:.3f} V"


class Engine:
    """불러온 모델들과 Vop 격자를 들고 예측한다. 스레드 하나에서만 GP 를 부른다고 가정하지 않는다
    (predict 는 읽기만 하므로 동시에 불러도 된다)."""

    def __init__(self, vop_step: float = 0.005) -> None:
        self._fast: Dict[int, _FastMean] = {}
        # corner 보정(correction.pkl): 'worst' = 보정 전/후 중 z 가 낮은(Vmin 이 높은) 쪽, 'on' = 항상 보정, 'off'
        self.corr_mode = "worst"
        self._tl = threading.local()
        self.slots: Dict[str, ModelSlot] = {}
        self.vop_step = vop_step

    # -- 모델 ------------------------------------------------------------------
    def add(self, slot: ModelSlot) -> None:
        self.slots[slot.name] = slot

    def remove(self, name: str) -> None:
        s = self.slots.pop(name, None)
        if s is not None:
            self._fast.pop(id(s.surr), None)

    def axes(self) -> List[str]:
        """불러온 모델들의 입력축 합집합 (첫 모델 순서 우선) + 쓸 수 있는 가상 축 (NBL)."""
        out: List[str] = []
        for s in self.slots.values():
            for a in s.axes:
                if a not in out:
                    out.append(a)
        for a, v in VIRTUAL_AXES.items():
            if any(s.mode in v["modes"] for s in self.slots.values()):
                out.append(a)
        return out

    @staticmethod
    def applies(slot: ModelSlot, axis: str) -> bool:
        """이 축이 이 모델의 Vmin 에 영향을 주는가."""
        if axis in VIRTUAL_AXES:
            return slot.mode in VIRTUAL_AXES[axis]["modes"]
        return axis in slot.axes and axis not in slot.fixed

    def axis_range(self, axis: str) -> Tuple[float, float]:
        """학습 데이터 범위. 모델끼리 다르면 넓은 쪽 (각 모델의 외삽 여부는 따로 표시)."""
        if axis in VIRTUAL_AXES:
            return VIRTUAL_AXES[axis]["range"]
        lo, hi = math.inf, -math.inf
        for s in self.slots.values():
            if axis in s.ranges:
                lo, hi = min(lo, s.ranges[axis][0]), max(hi, s.ranges[axis][1])
        if not math.isfinite(lo):
            return (0.0, 1.0)
        return (lo, hi)

    def default_value(self, axis: str) -> float:
        """기준값: 범위 안에 0 이 있으면 0 (이동량 축), 아니면 1 (배율 축), 둘 다 없으면 가운데."""
        if axis in VIRTUAL_AXES:
            return VIRTUAL_AXES[axis]["default"]
        lo, hi = self.axis_range(axis)
        for v in (0.0, 1.0):
            if lo - 1e-12 <= v <= hi + 1e-12:
                return v
        return (lo + hi) / 2

    def vop_bounds(self) -> Tuple[float, float]:
        vs = [v for s in self.slots.values() for v in s.vops]
        return (min(vs), max(vs)) if vs else (0.4, 0.8)

    def vop_grid(self, step: Optional[float] = None) -> np.ndarray:
        lo, hi = self.vop_bounds()
        st = step or self.vop_step
        n = max(2, int(round((hi - lo) / st)) + 1)
        return np.linspace(lo, hi, n)

    def default_z(self) -> Optional[float]:
        for s in self.slots.values():
            if s.meta.get("z_target") is not None:
                return float(s.meta["z_target"])
        return None

    def default_yield(self) -> Optional[Dict[str, Any]]:
        for s in self.slots.values():
            yt = s.meta.get("yield_target")
            if isinstance(yt, dict):
                return yt
        return None

    def out_of_range(self, slot: ModelSlot, cond: Dict[str, float]) -> List[str]:
        bad = []
        for a in slot.axes:
            if a in slot.ranges and a in cond and a not in slot.fixed:
                lo, hi = slot.ranges[a]
                tol = 1e-9 * max(1.0, abs(hi - lo))
                if cond[a] < lo - tol or cond[a] > hi + tol:
                    bad.append(a)
        return bad

    def out_mask(self, conds: np.ndarray, axes: Sequence[str]) -> np.ndarray:
        """조건마다 학습 범위 밖인 축이 있는가 (모델 하나라도)."""
        bad = np.zeros(len(conds), bool)
        for s in self.slots.values():
            for j, a in enumerate(axes):
                if a in s.axes and a in s.ranges and a not in s.fixed:
                    lo, hi = s.ranges[a]
                    tol = 1e-9 * max(1.0, abs(hi - lo))
                    bad |= (conds[:, j] < lo - tol) | (conds[:, j] > hi + tol)
        return bad

    # -- 내부 -------------------------------------------------------------------
    @staticmethod
    def _matrix(slot: ModelSlot, conds: np.ndarray, cond_axes: Sequence[str], vops: np.ndarray) -> np.ndarray:
        """conds (N, len(cond_axes)) x vops → 모델 입력 (N*nv, d+1). 모델 축 순서로 맞춘다."""
        cols = list(slot.meta["axes"])
        vc = int(slot.meta.get("vop_col", len(cols) - 1))
        idx = {a: i for i, a in enumerate(cond_axes)}
        fixed = slot.fixed
        n, nv = len(conds), len(vops)
        X = np.empty((n * nv, len(cols)))
        for j, c in enumerate(cols):
            if j == vc:
                X[:, j] = np.tile(vops, n)
            elif c in fixed:  # 학습 때 한 값뿐인 축 (read 의 cpl 등): 조건과 상관없이 그 값
                X[:, j] = fixed[c]
            elif c in idx:
                X[:, j] = np.repeat(conds[:, idx[c]], nv)
            else:  # 이 모델에만 있는 축이 조건에 없으면 기준값
                lo, hi = slot.ranges.get(c, (0.0, 1.0))
                X[:, j] = 0.0 if lo <= 0 <= hi else (1.0 if lo <= 1 <= hi else (lo + hi) / 2)
        return X

    def _predict(self, slot: ModelSlot, conds: np.ndarray, cond_axes: Sequence[str], vops: np.ndarray,
                 with_std: bool) -> Tuple[np.ndarray, ...]:
        """→ mu, mu_sd, sigma, sigma_sd (N, nv), V. mu 에는 가상 축(NBL) assist 가 더해져 있다."""
        X = self._matrix(slot, conds, cond_axes, vops)
        fm = self._fast.get(id(slot.surr))
        if fm is None:
            fm = self._fast[id(slot.surr)] = _FastMean(slot.surr)
        if with_std:
            mu, mu_sd, sg, sg_sd = fm.with_std(X)
        else:
            mu, sg = fm(X)
            mu_sd = sg_sd = np.full(len(X), np.nan)
        n, nv = len(conds), len(vops)
        if "nbl" in cond_axes and self.applies(slot, "nbl"):
            # NBL: write margin 에 Vop × NBL% 가 더해진다 → z = (mu + Vop·NBL) / sigma
            nbl = np.asarray(conds, float)[:, list(cond_axes).index("nbl")] / 100.0
            add = (nbl[:, None] * np.asarray(vops, float)[None, :]).ravel()
        else:
            add = 0.0
        mode = (getattr(self._tl, "corr", None) or self.corr_mode) if slot.corr is not None else "off"
        if mode in ("on", "worst"):
            # 주 GP 는 그대로, corner MC 잔차를 더한다 (TT 에서 0, corner 방향으로 선형, std 는 그대로)
            mu_c, sg_c = slot.corr.apply(X, mu, sg)
            if mode == "worst":
                # 보정 전/후 중 z = (μ + NBL)/σ 가 낮은 쪽 (점마다) → Vmin 은 둘 중 높은(나쁜) 값 이상
                worse = (mu_c + add) / sg_c < (mu + add) / sg
                mu_c = np.where(worse, mu_c, mu)
                sg_c = np.where(worse, sg_c, sg)
            mu, sg = mu_c, sg_c
        mu = mu + add
        mu, mu_sd, sg, sg_sd = (a.reshape(n, nv) for a in (mu, mu_sd, sg, sg_sd))
        return mu, mu_sd, sg, sg_sd

    # -- 공개 API ----------------------------------------------------------------
    def has_correction(self) -> bool:
        return any(s.corr is not None for s in self.slots.values())

    def plane_uncorrected(self, cond: Dict[str, float], xa: str, xs: np.ndarray, ya: str, ys: np.ndarray,
                          z_target: float, progress: Optional[Callable[[float], None]] = None,
                          by_mode: Optional[Dict[str, Dict[str, Any]]] = None,
                          improve_pct: float = 0.0,
                          aging: Optional[Dict[str, float]] = None) -> Dict[str, VminResult]:
        """보정 전 (메인 모델 그대로) 평면 — 보정 후와 겹쳐 비교용."""
        self._tl.corr = "off"          # 이 스레드에서만 (GUI 의 선택값은 건드리지 않음)
        try:
            return self.plane(cond, xa, xs, ya, ys, z_target, progress, by_mode, improve_pct, aging)
        finally:
            self._tl.corr = None

    def curves(self, slot: ModelSlot, cond: Dict[str, float], z_target: float,
               vops: Optional[np.ndarray] = None) -> Dict[str, Any]:
        """한 조건의 Vop 곡선 (mV 단위) + Vmin (불확도 범위 포함)."""
        vops = self.vop_grid() if vops is None else np.asarray(vops, float)
        ax = list(cond.keys())
        c = np.array([[cond[a] for a in ax]], float)
        # 평균은 촘촘한 격자, 불확도(std)는 성긴 격자(최대 9점)에서 구해 보간한다.
        # std 는 학습 행 수² 의 삼각 풀이라 8500행에서 81점이면 0.3 s 가 넘어 슬라이더가 끊긴다.
        mu, _, sg, _ = (a[0] for a in self._predict(slot, c, ax, vops, False))
        coarse = np.linspace(vops[0], vops[-1], min(len(vops), 9))
        _, msd_c, _, ssd_c = (a[0] for a in self._predict(slot, c, ax, coarse, True))
        mu_sd, sg_sd = np.interp(vops, coarse, msd_c), np.interp(vops, coarse, ssd_c)
        z = mu / sg
        # 불확도: mu 가 1σ 낮고 sigma 가 1σ 큰 쪽(비관) / 반대(낙관)
        z_pes = (mu - mu_sd) / (sg + sg_sd)
        z_opt = (mu + mu_sd) / np.maximum(sg - sg_sd, 1e-12)
        v, cen = vmin_from_z(z[None], z_target, vops)
        vp, _ = vmin_from_z(z_pes[None], z_target, vops)
        vo, _ = vmin_from_z(z_opt[None], z_target, vops)
        return {"vop": vops, "mu": mu * 1e3, "mu_sd": mu_sd * 1e3, "sigma": sg * 1e3, "sigma_sd": sg_sd * 1e3,
                "z": z, "z_pes": z_pes, "z_opt": z_opt,
                "vmin": float(v[0]), "censored": bool(cen[0]), "vmin_hi": float(vp[0]), "vmin_lo": float(vo[0])}

    def vmin_batch(self, slot: ModelSlot, conds: np.ndarray, cond_axes: Sequence[str], z_target: float,
                   vops: Optional[np.ndarray] = None, chunk: int = 400,
                   progress: Optional[Callable[[float], None]] = None) -> VminResult:
        """여러 조건의 Vmin (불확도 없이, 빠름).
        GP 는 Vop 9 점에서만 계산하고 μ, log σ 를 Vop 방향 cubic spline 으로 촘촘한 격자(5 mV)에 펴서 Vmin 을 찾는다
        (Vop 41 점 직접 계산 대비 약 4.5 배 빠르고 Vmin 차이 < 0.1 mV)."""
        vops = self.vop_grid() if vops is None else np.asarray(vops, float)
        coarse = np.linspace(vops[0], vops[-1], COARSE_VOPS) if len(vops) > COARSE_VOPS else vops
        conds = np.atleast_2d(np.asarray(conds, float))
        n = len(conds)
        vm = np.full(n, np.nan)
        cen = np.zeros(n, bool)
        ext = np.full(n, np.nan)
        for s in range(0, n, chunk):
            e = min(n, s + chunk)
            mu, _, sg, _ = self._predict(slot, conds[s:e], cond_axes, coarse, False)
            if coarse is not vops:
                mu = CubicSpline(coarse, mu, axis=1)(vops)
                sg = np.exp(CubicSpline(coarse, np.log(sg), axis=1)(vops))
            z = mu / sg
            vm[s:e], cen[s:e] = vmin_from_z(z, z_target, vops)
            ext[s:e] = _extend_vmin(z, z_target, vops, vm[s:e], cen[s:e])
            if progress:
                progress(e / n)
        return VminResult(vm, cen, ext=ext)

    def worst_batch(self, slot: ModelSlot, conds: np.ndarray, cond_axes: Sequence[str], z_target: float,
                    by_mode: Dict[str, Dict[str, Any]], improve_pct: float, vops: Optional[np.ndarray] = None,
                    progress: Optional[Callable[[float], None]] = None) -> Tuple[VminResult, np.ndarray]:
        """각 조건을 TT 로 보고 이 mode 의 worst corner (WORST_CORNER: read FSG, write SFG) 점의 Vmin.
        지정 corner 가 없으면 TT + corner 점 중 가장 높은 Vmin (하나라도 fail 이면 fail).
        → (VminResult, 결정한 corner 이름 배열)."""
        ax = list(cond_axes)
        cs = corners_for(by_mode, slot.mode, slot.temperature) or {}
        k = max(0.0, 1.0 - improve_pct / 100.0)
        wc = WORST_CORNER.get(slot.mode)
        offs = [(wc, cs[wc])] if wc in cs else ([("TT", {})] + list(cs.items()))
        vb = self.vop_bounds()
        Vs, Cs, Es = [], [], []
        for i, (_n, off) in enumerate(offs):
            c2 = np.array(conds, float, copy=True)
            for a, v in off.items():
                if a in ax:
                    c2[:, ax.index(a)] += k * v
            r = self.vmin_batch(slot, c2, ax, z_target, vops=vops,
                                progress=(lambda f, i=i: progress((i + f) / len(offs))) if progress else None)
            Vs.append(_effective(r, vb))
            Cs.append(r.censored)
            Es.append(r.ext)
        V = np.vstack(Vs)
        E = np.vstack(Es)
        ext = np.where(np.isnan(E).any(axis=0), np.nan, np.max(np.where(np.isnan(E), -np.inf, E), axis=0))
        fail = np.isnan(V).any(axis=0)
        idx = np.argmax(np.where(np.isnan(V), np.inf, V), axis=0)
        vm = V[idx, np.arange(V.shape[1])]
        vm[fail] = np.nan
        cen = np.all(np.vstack(Cs), axis=0)
        return VminResult(vm, cen, ext=ext), np.array([offs[j][0] for j in idx])

    def sweep(self, cond: Dict[str, float], axis: str, values: np.ndarray, z_target: float,
              progress: Optional[Callable[[float], None]] = None,
              by_mode: Optional[Dict[str, Dict[str, Any]]] = None, improve_pct: float = 0.0,
              aging: Optional[Dict[str, float]] = None) -> Dict[str, VminResult]:
        """한 축 sweep. by_mode 를 주면 각 점에서 worst corner 기준 Vmin.
        aging 을 주면 각 점을 T0 값으로 보고 EOL 열화를 더한 Vmin."""
        ax = list(cond.keys())
        base = np.array([cond[a] for a in ax], float)
        conds = np.tile(base, (len(values), 1))
        conds[:, ax.index(axis)] = values
        conds = age_conditions(conds, ax, aging)
        out = {}
        names = list(self.slots)
        for i, nm in enumerate(names):
            pr = (lambda f, i=i: progress((i + f) / len(names))) if progress else None
            if by_mode:
                out[nm] = self.worst_batch(self.slots[nm], conds, ax, z_target, by_mode, improve_pct, progress=pr)[0]
            else:
                out[nm] = self.vmin_batch(self.slots[nm], conds, ax, z_target, progress=pr)
        return out

    def plane(self, cond: Dict[str, float], xa: str, xs: np.ndarray, ya: str, ys: np.ndarray, z_target: float,
              progress: Optional[Callable[[float], None]] = None,
              by_mode: Optional[Dict[str, Dict[str, Any]]] = None, improve_pct: float = 0.0,
              aging: Optional[Dict[str, float]] = None) -> Dict[str, VminResult]:
        """두 축 평면. by_mode 를 주면 각 격자점을 TT 로 보고 worst corner 기준 Vmin (보간 없이 직접 계산).
        aging 은 sweep 과 같다 (xs, ys = T0 값)."""
        ax = list(cond.keys())
        base = np.array([cond[a] for a in ax], float)
        XX, YY = np.meshgrid(xs, ys)
        conds = np.tile(base, (XX.size, 1))
        conds[:, ax.index(xa)] = XX.ravel()
        conds[:, ax.index(ya)] = YY.ravel()
        conds = age_conditions(conds, ax, aging)
        out = {}
        names = list(self.slots)
        for i, nm in enumerate(names):
            pr = (lambda f, i=i: progress((i + f) / len(names))) if progress else None
            if by_mode:
                out[nm] = self.worst_batch(self.slots[nm], conds, ax, z_target, by_mode, improve_pct, progress=pr)[0]
            else:
                out[nm] = self.vmin_batch(self.slots[nm], conds, ax, z_target, progress=pr)
        return out

    def solo_axes(self, cond: Dict[str, float]) -> List[Dict[str, Any]]:
        """단독으로 움직일 항목: PU / PG / PD 별 + 나머지 축. → [{"name", "unit", "move": {축: 계수}, "now"}].
        PG 만 d 만큼 = (공통 + d/2, skew + d/2), PD 만 d 만큼 = (공통 + d/2, skew - d/2).
        어느 모델에도 영향이 없는 항목과 못 쓰는 write assist 는 뺀다."""
        names: List[Tuple[str, Dict[str, float], str]] = []
        shown = set()

        def movable(a: str) -> bool:
            lo, hi = self.axis_range(a)
            return a in cond and hi - lo > 1e-9

        for pu, (com, sk, what, _u) in zip(("pu", "lpu", "mpu"), PGPD_PAIRS):
            if pu in cond:
                names.append((f"PU {what}", {pu: 1.0}, pu))
                shown.add(pu)
            if movable(com) and movable(sk):
                names += [(f"PG {what}", {com: 0.5, sk: 0.5}, com), (f"PD {what}", {com: 0.5, sk: -0.5}, com)]
                shown.update((com, sk))
        names += [(axis_label(a).split("  ")[0], {a: 1.0}, a) for a in cond if a not in shown]
        off = blocked_assist(cond)
        out = []
        for name, move, a0 in names:
            if off in move or not any(self.applies(s, a) for s in self.slots.values() for a in move):
                continue
            # 계수 0.5 두 개 (공통, skew) → PG / PD 값 = 공통 ± skew
            now = sum(cond[a] * (k if len(move) == 1 else math.copysign(1.0, k)) for a, k in move.items())
            out.append({"name": name, "unit": axis_unit(a0), "axis": a0, "move": move, "now": float(now)})
        return out

    def required_change(self, cond: Dict[str, float], z_target: float, vmin_target: float,
                        by_mode: Optional[Dict[str, Dict[str, Any]]] = None, improve_pct: float = 0.0, n: int = 61,
                        progress: Optional[Callable[[float], None]] = None) -> Dict[str, Any]:
        """한 항목만 움직여 Vmin (모델 중 큰 값) 이 목표 Vmin 이하가 되는 구간. 학습 범위 안만 본다.
        by_mode 를 주면 worst corner 기준.
        → {"vmin": 현재 Vmin, "by": 현재 Vmin 을 정한 모델, "ok": 통과 여부, "rows": [...]}
        row = solo_axes 항목 + {"lo", "hi": 움직일 수 있는 변화량, "zones": 목표 만족 구간 [(d0, d1), ...],
          "need": 미달일 때 목표에 닿는 가장 작은 변화량 (못 닿으면 None),
          "dn", "up": 통과일 때 아래 / 위로 버틸 수 있는 변화량 (범위 끝까지 통과면 None),
          "best": 단독으로 얻는 가장 낮은 Vmin, "best_at": 그때 변화량,
          "step", "slope": step 만큼 움직였을 때 Vmin 변화 (V)}. 변화량은 모두 현재값 기준."""
        ax = list(cond.keys())
        base = np.array([cond[a] for a in ax], float)
        vb = self.vop_bounds()
        rows = self.solo_axes(cond)
        grids: List[np.ndarray] = []
        conds = [base[None, :]]
        for r in rows:
            lo, hi = -math.inf, math.inf
            for a, k in r["move"].items():
                e = sorted((v - cond[a]) / k for v in self.axis_range(a))
                lo, hi = max(lo, e[0]), min(hi, e[1])
            lo, hi = min(lo, 0.0), max(hi, 0.0)             # 현재값이 학습 범위 밖이어도 현재값은 포함
            st = {"mV": 10.0, "%": 1.0}.get(r["unit"], 0.1 * abs(r["now"]) or 0.1)
            if r["axis"] == "wl_ratio":
                st = -0.01
            if not lo <= st <= hi and lo <= -st <= hi:
                st = -st
            d = np.union1d(np.linspace(lo, hi, n), [0.0, min(max(st, lo), hi)])
            r.update(lo=lo, hi=hi, step=min(max(st, lo), hi))
            X = np.tile(base, (len(d), 1))
            for a, k in r["move"].items():
                X[:, ax.index(a)] += k * d
            grids.append(d)
            conds.append(X)
        C = np.vstack(conds)
        V = []
        for i, s in enumerate(self.slots.values()):
            pr = (lambda f, i=i: progress((i + f) / len(self.slots))) if progress else None
            res = self.worst_batch(s, C, ax, z_target, by_mode, improve_pct, progress=pr)[0] if by_mode else \
                self.vmin_batch(s, C, ax, z_target, progress=pr)
            V.append(extended_vmin(res, vb))
        Vi = np.where(np.isnan(V), np.inf, V)
        chip = Vi.max(axis=0)
        v0 = float(chip[0])
        ok0 = v0 <= vmin_target
        i = 1
        for r, d in zip(rows, grids):
            v = chip[i:i + len(d)]
            i += len(d)
            zones: List[List[float]] = []
            for j, x in enumerate(d):
                if v[j] > vmin_target:
                    continue
                if j == 0 or v[j - 1] > vmin_target:
                    zones.append([_cross(d, v, j, j - 1, vmin_target) if j else float(x), float(x)])
                zones[-1][1] = _cross(d, v, j, j + 1, vmin_target) \
                    if j + 1 < len(d) and v[j + 1] > vmin_target else float(x)
            need = dn = up = None
            if ok0:
                z0 = next(z for z in zones if z[0] <= 0.0 <= z[1])
                dn = z0[0] if z0[0] > d[0] else None
                up = z0[1] if z0[1] < d[-1] else None
            elif zones:
                need = min((e for z in zones for e in z), key=abs)
            jb = int(np.argmin(v))
            v1 = v[int(np.argmin(np.abs(d - r["step"])))]
            r.update(zones=[tuple(z) for z in zones], need=need, dn=dn, up=up, best=float(v[jb]), best_at=float(d[jb]),
                     slope=float(v1 - v0) if np.isfinite(v1) and np.isfinite(v0) else math.nan)
        return {"vmin": v0, "by": list(self.slots)[int(Vi[:, 0].argmax())], "ok": ok0, "target": vmin_target,
                "rows": rows}

    # -- Global corner --------------------------------------------------------------
    @staticmethod
    def corner_points(cond: Dict[str, float], corners: Dict[str, Dict[str, float]],
                      improve_pct: float) -> List[Tuple[str, Dict[str, float]]]:
        """현재 조건(TT) + corner 오프셋 × (1 - 개선%). corners 의 축 중 조건에 없는 축은 무시."""
        k = max(0.0, 1.0 - improve_pct / 100.0)
        pts = [("TT", dict(cond))]
        for name, off in corners.items():
            c = dict(cond)
            for a, v in off.items():
                if a in c:
                    c[a] = c[a] + k * v
            pts.append((name, c))
        return pts

    def corner_vmin(self, cond: Dict[str, float], by_mode: Dict[str, Dict[str, Any]], improve_pct: float,
                    z_target: float) -> Dict[str, Any]:
        """mode 마다 그 mode 의 corner 파일(온도가 달라 Vtsat 도 다름)로 TT + corner 점의 Vmin.
        → {"names": [TT, FFG, ...], "vmin": {model: array(len(names))}, "chip": array, "worst": name}."""
        names: List[str] = ["TT"]
        per: Dict[str, Dict[str, float]] = {}
        per_x: Dict[str, Dict[str, float]] = {}       # Vop 범위 밖도 연장 추정한 값 (CSV 용)
        vb = self.vop_bounds()
        ax = list(cond.keys())
        for nm, s in self.slots.items():
            cs = corners_for(by_mode, s.mode, s.temperature) or {}
            pts = self.corner_points(cond, cs, improve_pct)
            conds = np.array([[c[a] for a in ax] for _, c in pts])
            rr = self.vmin_batch(s, conds, ax, z_target, vops=self.vop_grid())
            v = _effective(rr, vb)
            per[nm] = {p[0]: float(x) for p, x in zip(pts, v)}
            per_x[nm] = {p[0]: float(x) for p, x in zip(pts, extended_vmin(rr, vb))}
            names += [p[0] for p in pts if p[0] not in names]
        vmin = {nm: np.array([d.get(c, np.nan) for c in names]) for nm, d in per.items()}
        V = np.vstack(list(vmin.values()))
        P = np.vstack([[c in d for c in names] for d in per.values()])   # 그 mode 파일에 있는 corner 만
        fail = (np.isnan(V) & P).any(axis=0)
        chip = np.where(P, np.where(np.isnan(V), np.inf, V), -np.inf).max(axis=0)
        chip[fail | ~np.isfinite(chip)] = np.nan
        cc = np.where(np.isnan(chip), np.inf, chip)
        # 모델마다 쓸 worst corner (지정 corner, 없으면 그 모델에서 가장 높은 점)
        worst_of: Dict[str, str] = {}
        for nm, s in self.slots.items():
            wc = WORST_CORNER.get(s.mode)
            if wc in per[nm]:
                worst_of[nm] = wc
            else:
                vv = {c: (np.inf if np.isnan(v) else v) for c, v in per[nm].items()}
                worst_of[nm] = max(vv, key=vv.get)
        ext = {nm: np.array([d.get(c, np.nan) for c in names]) for nm, d in per_x.items()}
        X = np.vstack(list(ext.values()))
        chip_ext = np.where(P, np.where(np.isnan(X), np.inf, X), -np.inf).max(axis=0)
        chip_ext[((np.isnan(X) & P).any(axis=0)) | ~np.isfinite(chip_ext)] = np.nan
        return {"names": names, "vmin": vmin, "chip": chip, "worst": names[int(np.argmax(cc))],
                "worst_of": worst_of, "ext": ext, "chip_ext": chip_ext}


def _effective(res: VminResult, vb: Tuple[float, float]) -> np.ndarray:
    """그림용 Vmin: censored 는 Vop 하한, fail 은 NaN 그대로."""
    v = res.vmin.copy()
    v[res.censored] = vb[0]
    return v


EXT_SPAN = 0.05      # 직선 연장에 쓰는 Vop 끝 구간 (V)
EXT_MAX = 0.5        # Vop 범위 밖으로 최대 이만큼까지만 연장 (V)


def _extend_vmin(z: np.ndarray, z_target: float, vops: np.ndarray, vm: np.ndarray, cen: np.ndarray) -> np.ndarray:
    """그림(Contour)용 Vmin: Vop 범위 안이면 vm 그대로, 범위 밖(fail / censored)은 z(Vop) 를 끝 구간 최소제곱 기울기로
    직선 연장해 목표 z 를 지나는 Vop 를 추정 (기울기 ≤ 0 이면 NaN). Vop 범위 밖이라 참고용."""
    out = vm.astype(float).copy()
    k = max(1, int(round(EXT_SPAN / max(vops[1] - vops[0], 1e-9)))) if len(vops) > 1 else 1
    k = min(k, len(vops) - 1)
    if k < 1:
        return out
    fail = np.isnan(vm) & ~cen
    def ls_slope(zz: np.ndarray, vv: np.ndarray) -> np.ndarray:
        # 끝 구간 (k+1 점) 최소제곱 기울기: 두 점 차분보다 spline 끝의 출렁임에 덜 민감 → 외삽 등고선이 덜 꺾인다
        dv = vv - vv.mean()
        return (zz - zz.mean(axis=1, keepdims=True)) @ dv / float(dv @ dv)

    if fail.any():
        sl = ls_slope(z[fail][:, -1 - k:], vops[-1 - k:])
        v = vops[-1] + (z_target - z[fail, -1]) / np.where(sl > 0, sl, np.nan)
        out[fail] = np.where(v <= vops[-1] + EXT_MAX, v, np.nan)
    if cen.any():
        sl = ls_slope(z[cen][:, :k + 1], vops[:k + 1])
        v = vops[0] - (z[cen, 0] - z_target) / np.where(sl > 0, sl, np.nan)
        out[cen] = np.where(v >= vops[0] - EXT_MAX, v, vops[0] - EXT_MAX)
    return out


def extended_vmin(res: VminResult, vb: Tuple[float, float]) -> np.ndarray:
    """Contour 용: Vop 범위 밖도 연장 추정한 Vmin (없으면 effective)."""
    return res.ext.copy() if res.ext is not None else _effective(res, vb)


def _cross(d: np.ndarray, v: np.ndarray, i: int, j: int, target: float) -> float:
    """통과점 i 와 미달점 j 사이에서 Vmin = target 인 위치 (미달점이 fail 이면 통과점)."""
    if not np.isfinite(v[j]):
        return float(d[i])
    return float(d[i] + (target - v[i]) / (v[j] - v[i]) * (d[j] - d[i]))


def effective_vmin(res: VminResult, vb: Tuple[float, float]) -> np.ndarray:
    return _effective(res, vb)


def chip_vmin(results: Dict[str, VminResult], vb: Tuple[float, float]) -> Tuple[np.ndarray, np.ndarray]:
    """모델들 중 가장 높은 Vmin (칩이 동작하려면 모두 만족해야 하므로) → (vmin, 결정한 모델 index).
    하나라도 fail(NaN)이면 fail."""
    names = list(results)
    V = np.vstack([_effective(results[n], vb) for n in names])
    fail = np.isnan(V).any(axis=0)
    Vf = np.where(np.isnan(V), np.inf, V)
    idx = np.argmax(Vf, axis=0)
    out = Vf[idx, np.arange(V.shape[1])]
    out[fail] = np.nan
    return out, idx


def crossings(xs: np.ndarray, ys: np.ndarray, target: float) -> List[float]:
    """ys(xs) 가 target 을 지나는 x (선형 보간). NaN 구간은 건너뜀."""
    out = []
    for i in range(len(xs) - 1):
        a, b = ys[i] - target, ys[i + 1] - target
        if not (np.isfinite(a) and np.isfinite(b)):
            continue
        if a == 0:
            out.append(float(xs[i]))
        elif a * b < 0:
            out.append(float(xs[i] + (xs[i + 1] - xs[i]) * a / (a - b)))
    return out
