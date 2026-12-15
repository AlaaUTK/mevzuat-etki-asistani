"""
Tam belge ve komşu madde yükleyici (src/ingestion/document_context_loader.py).

Yan yana karşılaştırma ekranında:
  - Hedef maddenin (ör. ODTÜ Lisans Yönetmeliği Madde 35) kutunun tam ortasında
    %100 net (opacity: 1.0) gösterilmesi,
  - Hemen üstündeki (ör. Madde 33, Madde 34) ve altındaki (ör. Madde 36, Madde 37)
    komşu maddelerin ise orijinal belge sırasıyla yarı şeffaf (opacity: 0.35)
    olarak getirilmesi için kullanılır.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from functools import lru_cache
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

PROCESSED_DIR = Path(__file__).resolve().parents[2] / "data" / "processed"
NON_DOCUMENT_FILES = {"citations_graph.json", "embeddings_index.json", "embeddings_4096_cache.json"}
# Norm seviyesi bu değere eşit veya küçük belgeler (Kanun, Cumhurbaşkanlığı/YÖK düzenlemeleri)
# ODTÜ tarafından değiştirilemez.
LOCKED_MAX_NORM_LEVEL = 2


def _prefix_from_doc(raw: Dict[str, Any]) -> str:
    if raw.get("madde_prefix"):
        return str(raw["madde_prefix"])
    maddeler = raw.get("maddeler") or []
    first = maddeler[0]["madde_id"] if maddeler else ""
    if ":" in first and "_m" in first:
        return first.split(":", 1)[1].rsplit("_m", 1)[0]
    return ""


@lru_cache(maxsize=1)
def corpus_document_index() -> Dict[str, Dict[str, Any]]:
    """
    mevzuat_id -> {madde_prefix, ad, kisa_ad, norm_seviyesi, degistirilemez} özet tablosu.
    Hiyerarşi ve kilit bilgisinin tek kaynağı işlenmiş belge JSON'larıdır.
    """
    index: Dict[str, Dict[str, Any]] = {}
    for f in sorted(PROCESSED_DIR.glob("*.json")):
        if f.name in NON_DOCUMENT_FILES:
            continue
        try:
            raw = json.loads(f.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("İşlenmiş belge okunamadı, atlandı: %s (%s)", f.name, exc)
            continue
        if not isinstance(raw, dict) or "maddeler" not in raw:
            continue
        level = int(raw.get("norm_seviyesi") or 4)
        index[str(raw["mevzuat_id"])] = {
            "madde_prefix": _prefix_from_doc(raw),
            "ad": raw.get("ad", ""),
            "kisa_ad": raw.get("kisa_ad") or raw.get("ad", ""),
            "norm_turu": raw.get("norm_turu", ""),
            "norm_seviyesi": level,
            "degistirilemez": bool(raw.get("degistirilemez", level <= LOCKED_MAX_NORM_LEVEL)),
        }
    return index


def prefix_norm_levels() -> Dict[str, int]:
    """madde_prefix -> norm_seviyesi (örn. 'odtu_lisans' -> 3)."""
    return {v["madde_prefix"]: v["norm_seviyesi"] for v in corpus_document_index().values() if v["madde_prefix"]}


def is_locked_article(madde_id: str) -> bool:
    """Madde değiştirilemez (Kanun / YÖK / Cumhurbaşkanlığı düzenlemesi) bir belgeye mi ait?"""
    body = madde_id.split(":", 1)[-1]
    for info in corpus_document_index().values():
        pref = info["madde_prefix"]
        if pref and (body.startswith(pref + "_m") or body.startswith(pref + "_em")
                     or body.startswith(pref + "_gm") or body == pref + "_giris"):
            return bool(info["degistirilemez"])
    return False


class DocumentContextLoader:
    """
    İşlenmiş mevzuat JSON dosyalarını (data/processed/*.json) belleğe yükler ve
    herhangi bir `madde_id` için belge üst bilgisini + alt/üst komşu maddeleri döndürür.
    """

    def __init__(self, processed_dir: Optional[Path] = None) -> None:
        project_root = Path(__file__).resolve().parents[2]
        self.processed_dir = processed_dir or (project_root / "data" / "processed")
        self.documents_by_id: Dict[str, Dict[str, Any]] = {}
        self.article_index_map: Dict[str, Dict[str, Any]] = {}
        self._load_all_documents()

    def _load_all_documents(self) -> None:
        if not self.processed_dir.exists():
            return

        for json_file in sorted(self.processed_dir.glob("*.json")):
            if json_file.name in NON_DOCUMENT_FILES:
                continue
            try:
                raw_data = json.loads(json_file.read_text(encoding="utf-8"))
            except Exception as exc:
                logger.warning("İşlenmiş belge okunamadı, atlandı: %s (%s)", json_file.name, exc)
                continue

            if not isinstance(raw_data, dict) or "maddeler" not in raw_data:
                continue

            mevzuat_id = str(raw_data.get("mevzuat_id") or f"mevzuat:{json_file.stem}")
            mevzuat_adi = str(raw_data.get("ad") or json_file.stem)
            norm_turu = str(raw_data.get("norm_turu") or "Mevzuat")
            norm_seviyesi = int(raw_data.get("norm_seviyesi") or 3)
            yururluk_tarihi = str(raw_data.get("yururluk_tarihi") or "")
            maddeler: List[Dict[str, Any]] = raw_data.get("maddeler") or []

            doc_record = {
                "mevzuat_id": mevzuat_id,
                "mevzuat_adi": mevzuat_adi,
                "kisa_ad": str(raw_data.get("kisa_ad") or mevzuat_adi),
                "madde_prefix": _prefix_from_doc(raw_data),
                "degistirilemez": bool(raw_data.get("degistirilemez", norm_seviyesi <= LOCKED_MAX_NORM_LEVEL)),
                "norm_turu": norm_turu,
                "norm_seviyesi": norm_seviyesi,
                "yururluk_tarihi": yururluk_tarihi,
                "source_file": json_file.name,
                "maddeler": maddeler,
            }
            self.documents_by_id[mevzuat_id] = doc_record

            for idx, madde in enumerate(maddeler):
                m_id = str(madde.get("madde_id") or "")
                if not m_id:
                    continue
                self.article_index_map[m_id] = {
                    "mevzuat_id": mevzuat_id,
                    "index": idx,
                    "article": madde,
                }


    def get_article(self, madde_id: str) -> Optional[Dict[str, Any]]:
        """Tek bir maddenin tam verisini ve ait olduğu mevzuat bilgisini döndürür."""
        loc = self.article_index_map.get(madde_id)
        if not loc:
            self._load_all_documents()
            loc = self.article_index_map.get(madde_id)
        if not loc:
            return None
        doc = self.documents_by_id[loc["mevzuat_id"]]
        art = dict(loc["article"])
        art.setdefault("mevzuat_id", doc["mevzuat_id"])
        art.setdefault("mevzuat_adi", doc["mevzuat_adi"])
        art.setdefault("norm_turu", doc["norm_turu"])
        art.setdefault("norm_seviyesi", doc["norm_seviyesi"])
        art.setdefault("degistirilemez", bool(doc.get("degistirilemez")))
        return art

    def get_article_with_neighbors(
        self,
        madde_id: str,
        neighbor_count: int = 2,
    ) -> Optional[Dict[str, Any]]:
        """
        Hedef maddeyi ve orijinal PDF sırasına göre hemen üstündeki / altındaki
        komşu maddeleri (`neighbor_count` kadar) görsel odak/şeffaflık bilgisiyle döndürür.
        """
        loc = self.article_index_map.get(madde_id)
        if not loc:
            self._load_all_documents()
            loc = self.article_index_map.get(madde_id)
        if not loc:
            return None

        doc = self.documents_by_id[loc["mevzuat_id"]]
        maddeler = doc["maddeler"]
        target_idx = int(loc["index"])
        total_count = len(maddeler)

        start_idx = max(0, target_idx - neighbor_count)
        end_idx = min(total_count, target_idx + neighbor_count + 1)

        previous_articles: List[Dict[str, Any]] = []
        for idx in range(start_idx, target_idx):
            item = dict(maddeler[idx])
            item["position"] = "before"
            item["distance_from_target"] = target_idx - idx
            item["display_opacity"] = 0.35 if (target_idx - idx) == 1 else 0.25
            previous_articles.append(item)

        target_article = dict(maddeler[target_idx])
        target_article["position"] = "target"
        target_article["distance_from_target"] = 0
        target_article["display_opacity"] = 1.0

        next_articles: List[Dict[str, Any]] = []
        for idx in range(target_idx + 1, end_idx):
            item = dict(maddeler[idx])
            item["position"] = "after"
            item["distance_from_target"] = idx - target_idx
            item["display_opacity"] = 0.35 if (idx - target_idx) == 1 else 0.25
            next_articles.append(item)

        return {
            "mevzuat_id": doc["mevzuat_id"],
            "mevzuat_adi": doc["mevzuat_adi"],
            "norm_turu": doc["norm_turu"],
            "norm_seviyesi": doc["norm_seviyesi"],
            "yururluk_tarihi": doc["yururluk_tarihi"],
            "target_madde_id": madde_id,
            "target_index": target_idx,
            "total_articles_in_document": total_count,
            "previous_articles": previous_articles,
            "target_article": target_article,
            "next_articles": next_articles,
        }

    def list_all_documents(self) -> List[Dict[str, Any]]:
        """
        Sistemdeki tüm mevzuat belgelerinin özet bilgisini norm seviyesine göre
        sıralı olarak döndürür (Sol menüdeki Belge Seçimi kutusu için).
        """
        if not self.documents_by_id:
            self._load_all_documents()
        docs: List[Dict[str, Any]] = []
        for mev_id, doc in self.documents_by_id.items():
            maddeler = doc.get("maddeler") or []
            docs.append(
                {
                    "mevzuat_id": mev_id,
                    "madde_prefix": doc.get("madde_prefix", ""),
                    "mevzuat_adi": doc["mevzuat_adi"],
                    "kisa_ad": doc.get("kisa_ad") or doc["mevzuat_adi"],
                    "norm_turu": doc["norm_turu"],
                    "norm_seviyesi": doc["norm_seviyesi"],
                    "degistirilemez": bool(doc.get("degistirilemez")),
                    "article_count": len(maddeler),
                }
            )
        docs.sort(key=lambda d: (d["norm_seviyesi"], d["mevzuat_adi"]))
        return docs

    def get_full_document(self, mevzuat_id: str) -> Optional[Dict[str, Any]]:
        """
        Seçilen mevzuat belgesinin tüm maddelerini (tam ortalı tekli PDF belge
        önizleme ekranı için) döndürür.
        """
        doc = self.documents_by_id.get(mevzuat_id)
        if not doc:
            self._load_all_documents()
            doc = self.documents_by_id.get(mevzuat_id)
        if not doc:
            return None
        return {
            "mevzuat_id": doc["mevzuat_id"],
            "mevzuat_adi": doc["mevzuat_adi"],
            "norm_turu": doc["norm_turu"],
            "norm_seviyesi": doc["norm_seviyesi"],
            "yururluk_tarihi": doc.get("yururluk_tarihi", ""),
            "article_count": len(doc.get("maddeler") or []),
            "maddeler": doc.get("maddeler") or [],
        }
