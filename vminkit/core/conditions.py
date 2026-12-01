"""00_gen_decks 가 덱과 함께 쓴 conditions_<mode>.csv 찾기/읽기."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional


def find_conditions(cfg: Dict[str, Any], mode: str) -> List[Path]:
    m = cfg["modes"][mode]
    cands = [Path(d) / f"conditions_{mode}.csv" for d in m.get("sim_dirs") or []]
    cands.append(Path(m.get("deck_out_dir") or Path(cfg["work_dir"]) / "00_gen_decks" / mode)
                 / f"conditions_{mode}.csv")
    out: List[Path] = []
    for f in cands:
        if f.exists() and f.resolve() not in [x.resolve() for x in out]:
            out.append(f)
    return out


def load_conditions(cfg: Dict[str, Any], mode: str):
    """→ (deck 이름을 index 로 한 DataFrame 또는 None, 읽은 파일 목록)."""
    import pandas as pd

    files = find_conditions(cfg, mode)
    if not files:
        return None, files
    c = pd.concat([pd.read_csv(f) for f in files], ignore_index=True)
    c["deck"] = c["deck_file"].astype(str).str.replace(r"\.in$", "", regex=True)
    return c.drop_duplicates("deck").set_index("deck"), files
