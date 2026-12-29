"""학습된 모델 목록: 공용 폴더의 추천 모델(models/)과 내 작업 폴더의 모델(work/).

두 곳의 폴더 구조가 같다:  <node>/<cell>/<PDK>/{config.json, 02_train, 00c_corners, 00d_corner_mc}
그래서 학습이 끝난 <PDK> 폴더를 공용 models/ 아래 같은 위치로 옮기기만 하면 GUI 목록에 나온다 (덱 폴더는 필요 없음).
예전 JSON 방식의 work/<이름>/02_train 도 읽는다.
"""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .nodeconf import CONFIG_NAME, natural, shared_root

MODEL_FILE = "model.pkl"
MAX_DEPTH = 5
MAX_DIRS = 5000          # 큰 폴더를 잘못 골라도 오래 멈추지 않게
SKIP = {"00_gen_decks", "00c_corners", "00d_corner_mc", "00s_simulate", "01_extract", "02b_budget", "03_evaluate",
        "studio_cache", "node_modules", "__pycache__", "decks"}


@dataclass
class Entry:
    dir: Path                            # 02_train 이 있는 폴더
    node: str
    cell: str = ""
    pdk: str = ""
    platform: str = ""
    models: List[Path] = field(default_factory=list)
    created: str = ""
    latest: bool = False                 # 같은 node·cell·platform 안에서 가장 높은 버전

    @property
    def title(self) -> str:
        return " / ".join(x for x in (self.node, self.cell, self.pdk) if x)

    def modes(self) -> List[str]:
        return [p.parent.name for p in preferred(self.models)]


def mode_of(p: Path) -> str:
    return p.parent.name.split("_")[0]


def preferred(paths: List[Path]) -> List[Path]:
    """mode 마다 하나: 전체 데이터로 학습한 _all 이 있으면 그것."""
    by: Dict[str, List[Path]] = {}
    for p in paths:
        by.setdefault(mode_of(p), []).append(p)
    return [next((p for p in ps if p.parent.name.endswith("_all")), ps[0]) for ps in by.values()]


def _json(p: Path) -> Dict[str, Any]:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _entry(d: Path, root: Path) -> Optional[Entry]:
    models = sorted(p for p in (d / "02_train").glob(f"*/{MODEL_FILE}"))
    if not models:
        return None
    metas = [_json(p.parent / "meta.json") for p in models]
    t = _json(d / CONFIG_NAME).get("target") or next((m["target"] for m in metas if m.get("target")), None) or {}
    rel = d.relative_to(root).parts
    if len(rel) >= 3 and not t:              # 손으로 옮긴 모델: 폴더 이름으로 판단
        t = {"node": rel[-3], "cell": rel[-2], "pdk": rel[-1]}
    pdk = str(t.get("pdk", ""))
    return Entry(dir=d, node=str(t.get("node") or next((m["node"] for m in metas if m.get("node")), "") or d.name),
                 cell=str(t.get("cell", "")), pdk=pdk, platform=str(t.get("platform") or pdk.rpartition("_")[0]),
                 models=models, created=max([str(m.get("created", "")) for m in metas] or [""]))


def scan(root: Path, exclude: Optional[Path] = None) -> List[Entry]:
    """root 아래 (깊이 5까지) 의 학습 모델. 덱 폴더 안은 보지 않는다."""
    root = Path(root).expanduser()
    if not root.is_dir():
        return []
    root = root.resolve()
    ex = exclude.resolve() if exclude else None
    out: List[Entry] = []
    level, seen = [root], 0
    for _ in range(MAX_DEPTH + 1):
        nxt: List[Path] = []
        for d in level:
            seen += 1
            if seen > MAX_DIRS:
                break
            try:
                with os.scandir(d) as it:
                    subs = sorted(e.name for e in it if e.is_dir())
            except OSError:
                continue
            if "02_train" in subs:
                e = _entry(d, root)
                if e:
                    out.append(e)
                continue
            nxt += [d / s for s in subs if not s.startswith(".") and s not in SKIP and (ex is None or d / s != ex)]
        level = nxt
    best: Dict[tuple, Entry] = {}
    for e in out:
        k = (e.node, e.cell, e.platform)
        if e.pdk and (k not in best or natural(e.pdk) > natural(best[k].pdk)):
            best[k] = e
    for e in best.values():
        e.latest = True
    # 새 버전이 위로
    out.sort(key=lambda e: natural(e.pdk), reverse=True)
    out.sort(key=lambda e: (natural(e.node), natural(e.cell), natural(e.platform)))
    return out


def shared_models() -> Path:
    return shared_root() / "models"


def find_by_dir(model: Path) -> Path:
    """…/<작업 폴더>/02_train/<mode>/model.pkl → 작업 폴더."""
    return Path(model).resolve().parent.parent.parent


def title_of(model: Path, default: str = "") -> str:
    """화면 이름 '8nm / HD / LPP_v1.1' (목록과 같은 규칙)."""
    d = find_by_dir(model)
    root = shared_models().resolve() if is_shared(model) else d.parent
    e = _entry(d, root)
    return e.title if e and e.cell else (default or d.name)


def is_shared(model: Path) -> bool:
    try:
        Path(model).resolve().relative_to(shared_models().resolve())
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# 공용 폴더로 올리기
# ---------------------------------------------------------------------------
def publish(src: Path, node: str, cell: str, pdk: str, log: Callable[[str], None] = print) -> Path:
    """GUI 에 필요한 파일만 (모델, corner, 보정, 리포트, 설정) 공용 models/ 로 복사. 덱·시뮬레이션 결과는 뺀다.
    임시 폴더에 다 복사한 뒤 이름을 바꿔서, 복사 중인 모델이 다른 사람 목록에 보이지 않게 한다."""
    src = Path(src).resolve()
    if not list((src / "02_train").glob(f"*/{MODEL_FILE}")):
        raise ValueError(f"학습된 모델이 없습니다: {src / '02_train'}")
    dst = shared_models() / node / cell / pdk
    if dst.exists() and dst.resolve() == src:
        raise ValueError("이미 공용 폴더에 있는 모델입니다")
    if dst.exists():
        raise FileExistsError(str(dst))
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.parent / f".{pdk}.tmp{os.getpid()}"
    try:
        files = [p for p in src.glob("config.json")]
        for pat in ("02_train/*/*", "00c_corners/corners.*", "00c_corners/T*/corners.*",
                    "00d_corner_mc/*/correction.pkl", "00d_corner_mc/*/fit_*", "01_extract/qc_*.md",
                    "03_evaluate/*/*"):
            files += [p for p in src.glob(pat) if p.is_file()]
        for p in files:
            q = tmp / p.relative_to(src)
            q.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, q)
        if not (tmp / CONFIG_NAME).exists():       # 예전 JSON 방식으로 학습한 모델
            (tmp / CONFIG_NAME).write_text(json.dumps(
                {"_comment": f"{src} 에서 복사", "node": f"{node} {cell} {pdk}",
                 "target": {"node": node, "cell": cell, "pdk": pdk, "platform": pdk.rpartition("_")[0]}},
                indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.rename(dst)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
    log(f"파일 {len(files)}개 → {dst}")
    return dst
