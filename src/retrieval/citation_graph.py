"""
Atıf grafı (data/processed/citations_graph.json) için tek ortak yükleyici — 07.12.2026.

Eskiden graf dört ayrı yerde (orkestratör — her kullanıcı için ayrı —, oturum yöneticisi,
arama motoru, sunucu) baştan okunuyordu. Artık süreç başına bir kez okunur ve
"bu maddenin atıf yaptıkları" / "bu maddeye atıf yapanlar" dizinleriyle birlikte paylaşılır.
Dizinlerdeki kenar sırası dosyadaki sırayla aynıdır.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Tuple

GRAPH_PATH = Path(__file__).resolve().parents[2] / "data" / "processed" / "citations_graph.json"

Edge = Dict[str, Any]


@lru_cache(maxsize=1)
def _load() -> Tuple[List[Edge], Dict[str, List[Edge]], Dict[str, List[Edge]]]:
    try:
        edges: List[Edge] = json.loads(GRAPH_PATH.read_text(encoding="utf-8")).get("edges", [])
    except (OSError, ValueError):
        edges = []
    out_idx: Dict[str, List[Edge]] = {}
    in_idx: Dict[str, List[Edge]] = {}
    for e in edges:
        src, dst = e.get("kaynak_madde_id"), e.get("hedef_madde_id")
        if src:
            out_idx.setdefault(src, []).append(e)
        if dst:
            in_idx.setdefault(dst, []).append(e)
    return edges, out_idx, in_idx


def all_edges() -> List[Edge]:
    """Bütün kenarlar (salt okunur kullanın)."""
    return _load()[0]


def out_edges(madde_id: str) -> List[Edge]:
    """Maddenin atıf yaptığı (dayandığı) maddelere giden kenarlar."""
    return _load()[1].get(madde_id, [])


def in_edges(madde_id: str) -> List[Edge]:
    """Maddeye atıf yapan (ona bağlı) maddelerden gelen kenarlar."""
    return _load()[2].get(madde_id, [])


def reload() -> None:
    """Külliyat yeniden kurulduktan sonra (build_corpus) önbelleği boşaltır."""
    _load.cache_clear()
