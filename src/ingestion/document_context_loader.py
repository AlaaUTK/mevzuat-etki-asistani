"""
2. Yol Haritası — Faz 1 (Adım 1.3): Tam Belge ve Komşu Madde Yükleyici
(src/ingestion/document_context_loader.py).

Yan yana PDF önizleme ve karşılaştırma ekranında (VS Code Split-Diff):
  - Hedef maddenin (ör. ODTÜ Lisans Yönetmeliği Madde 35) kutunun tam ortasında
    %100 net (opacity: 1.0) gösterilmesi,
  - Hemen üstündeki (ör. Madde 33, Madde 34) ve altındaki (ör. Madde 36, Madde 37)
    komşu maddelerin ise orijinal belge sırasıyla yarı şeffaf (opacity: 0.35)
    olarak getirilmesi için kullanılır.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional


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
            if json_file.name in ("citations_graph.json", "embeddings_4096_cache.json"):
                continue
            try:
                raw_data = json.loads(json_file.read_text(encoding="utf-8"))
            except Exception:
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

        # Ayrıca kanun_2547.json yoksa citations_graph.json içindeki üst norm maddelerini indeksle
        citations_file = self.processed_dir / "citations_graph.json"
        if citations_file.exists() and "mevzuat:kanun_2547" not in self.documents_by_id:
            try:
                c_data = json.loads(citations_file.read_text(encoding="utf-8"))
                ust_maddeler = c_data.get("ust_norm_maddeler") or c_data.get("ust_norm_2547_dugumleri") or []
                if ust_maddeler:
                    kanun_id = "mevzuat:kanun_2547"
                    self.documents_by_id[kanun_id] = {
                        "mevzuat_id": kanun_id,
                        "mevzuat_adi": "2547 Sayılı Yükseköğretim Kanunu",
                        "norm_turu": "Kanun",
                        "norm_seviyesi": 1,
                        "yururluk_tarihi": "1981-11-06",
                        "source_file": "citations_graph.json",
                        "maddeler": ust_maddeler,
                    }
                    for idx, madde in enumerate(ust_maddeler):
                        m_id = str(madde.get("madde_id") or "")
                        if m_id and m_id not in self.article_index_map:
                            self.article_index_map[m_id] = {
                                "mevzuat_id": kanun_id,
                                "index": idx,
                                "article": madde,
                            }
            except Exception:
                pass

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
        if len(self.documents_by_id) < 15:
            self._load_all_documents()
        docs: List[Dict[str, Any]] = []
        for mev_id, doc in self.documents_by_id.items():
            maddeler = doc.get("maddeler") or []
            first_m_id = maddeler[0]["madde_id"] if maddeler else ""
            prefix = ""
            if ":" in first_m_id and "_m" in first_m_id:
                prefix = first_m_id.split(":", 1)[1].rsplit("_m", 1)[0]
            docs.append(
                {
                    "mevzuat_id": mev_id,
                    "madde_prefix": prefix,
                    "mevzuat_adi": doc["mevzuat_adi"],
                    "norm_turu": doc["norm_turu"],
                    "norm_seviyesi": doc["norm_seviyesi"],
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
