"""
Faz 4 (Pazartesi - Görev 2): 3 Katmanlı Hibrit Retriever (Graf Gezinmesi + 4096-Dim Vektör Arama)
ve Qwen3 Reranker (Cross-Encoder) Entegrasyonu.

Katmanlar:
  1. Katman (_graph_traversal): SurrealDB üzerinde hedef maddenin üst norm dayanaklarını
     (->atif_yapar->) ve 1./2. derece alt domino komşularını (<-atif_yapar<-) tek sorguda çeker
     ve taban güven skoru (1.0) ile ilişki tipini atar.
  2. Katman (_vector_search): Kullanıcı sorgusunu "query: {query_text}" önekiyle
     qwen3-embedding-8b modelinden geçirerek 4096 boyutlu vektöre dönüştürür ve SurrealDB'de
     vector::similarity::cosine() ile en yakın K=15 aday maddeyi getirir.
  3. Katman (_fuse_candidates & _rerank): Graf ve vektör sonuçlarını madde_id bazında tekilleştirir,
     ardından Evren API /v1/rerank uç noktasındaki qwen3-reranker-8b (Cross-Encoder) modeliyle
     yeniden sıralayarak en alakalı Top-N bağlam maddesini döndürür.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from dotenv import load_dotenv

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.utils.text_excerpt import relevant_excerpt  # noqa: E402

# Rerank'e madde başına gönderilen azami karakter (≈1.500 token; model sınırı 4096 token)
RERANK_DOC_CHAR_LIMIT = 3500


class HybridRetriever:
    """
    Açık graf gezinmesi (SurrealQL RELATE), anlamsal vektör araması (qwen3-embedding-8b, 4096-dim)
    ve Cross-Encoder yeniden sıralamayı (qwen3-reranker-8b) birleştiren Hibrit RAG motoru.
    """

    def __init__(self, timeout: float = 60.0) -> None:
        # SurrealDB bağlantı ayarları
        self.surreal_url = os.getenv("SURREALDB_URL", "http://localhost:8000").rstrip("/")
        self.surreal_user = os.getenv("SURREALDB_USER", "root")
        self.surreal_pass = os.getenv("SURREALDB_PASS", "root")
        self.surreal_ns = os.getenv("SURREALDB_NS", "mevzuat_ns")
        self.surreal_db = os.getenv("SURREALDB_DB", "mevzuat_db")

        # Evren API ayarları
        self.evren_base_url = os.getenv(
            "EVREN_BASE_URL", "https://evren-llmapi.ssyz.org.tr/v1"
        ).rstrip("/")
        self.evren_api_key = os.getenv("EVREN_API_KEY", "")
        self.model_embedding = os.getenv("MODEL_EMBEDDING", "qwen3-embedding-8b")
        self.model_reranker = os.getenv("MODEL_RERANKER", "qwen3-reranker-8b")

        # Senkron HTTP istemcisi
        self.client = httpx.Client(timeout=timeout)
        self.last_metrics: Dict[str, Any] = {}

        # Arka uç: "local" (varsayılan) = data/processed altındaki embedding matrisi + atıf grafı
        # bellekte aranır, Docker/SurrealDB gerekmez. "surrealdb" = eski SurrealDB sorguları.
        self.backend = os.getenv("RETRIEVER_BACKEND", "local").strip().lower()
        if self.backend == "surrealdb":
            self._ensure_surrealdb_ready()
        else:
            self.backend = "local"
            self._load_local_corpus()

    # ------------------------------------------------------------------------
    # YEREL (BELLEK İÇİ) ARKA UÇ
    # ------------------------------------------------------------------------
    def _load_local_corpus(self) -> None:
        from src.ingestion.embedding_builder import load_documents, load_embeddings

        processed = PROJECT_ROOT / "data" / "processed"
        self._articles: Dict[str, Dict[str, Any]] = {}
        for doc in load_documents(processed):
            for m in doc["maddeler"]:
                self._articles[m["madde_id"]] = {
                    "madde_id": m["madde_id"],
                    "madde_no": m.get("madde_no", ""),
                    "madde_basligi": m.get("madde_basligi", ""),
                    "bolum": m.get("bolum", ""),
                    "tam_metin": m.get("tam_metin", ""),
                    "mevzuat_id": doc["mevzuat_id"],
                    "mevzuat_adi": doc.get("ad", ""),
                    "norm_turu": doc.get("norm_turu", ""),
                    "norm_seviyesi": int(doc.get("norm_seviyesi") or 4),
                }
        try:
            self._emb_ids, self._emb_matrix, _ = load_embeddings(processed)
        except Exception as exc:  # tutarsız dosya: vektör araması devre dışı, graf çalışır
            print(f"[HybridRetriever] Embedding dosyaları okunamadı: {exc}")
            self._emb_ids, self._emb_matrix = [], None
        self._out_edges: Dict[str, List[Dict[str, Any]]] = {}
        self._in_edges: Dict[str, List[Dict[str, Any]]] = {}
        cpath = processed / "citations_graph.json"
        if cpath.exists():
            for e in json.loads(cpath.read_text(encoding="utf-8")).get("edges", []):
                self._out_edges.setdefault(e["kaynak_madde_id"], []).append(e)
                self._in_edges.setdefault(e["hedef_madde_id"], []).append(e)

    def _local_node(self, madde_id: str, **extra: Any) -> Optional[Dict[str, Any]]:
        art = self._articles.get(madde_id)
        if not art:
            return None
        node = dict(art)
        node.update(extra)
        return node

    def _vector_search_local(self, query_text: str, top_k: int) -> List[Dict[str, Any]]:
        import numpy as np
        from src.ingestion.embedding_builder import embed_texts, format_query

        if self._emb_matrix is None or not self._emb_ids:
            self.last_metrics["vector_backend"] = "yok (embedding dosyası bulunamadı)"
            return []
        t0 = time.perf_counter()
        q = embed_texts([format_query(query_text)], client=self.client)[0]
        t_emb = time.perf_counter() - t0
        scores = self._emb_matrix @ q
        order = np.argsort(-scores)[: int(top_k)]
        self.last_metrics["embedding_latency_ms"] = round(t_emb * 1000, 2)
        self.last_metrics["vector_backend"] = "local"
        results: List[Dict[str, Any]] = []
        for i in order:
            node = self._local_node(
                self._emb_ids[int(i)],
                vektor_skoru=round(float(scores[int(i)]), 6),
                taban_skor=round(float(scores[int(i)]), 6),
                iliski_tipi="VEKTOR_BENZERLIGI",
                graf_yonu="VEKTOR",
                kaynak_katman="VEKTOR",
            )
            if node:
                results.append(node)
        return results

    def _graph_traversal_local(self, target_madde_id: str) -> List[Dict[str, Any]]:
        center = self._local_node(
            target_madde_id, vektor_skoru=1.0, taban_skor=1.0, iliski_tipi="MERKEZ_HEDEF_MADDE",
            graf_yonu="MERKEZ", kaynak_katman="GRAF",
        )
        if not center:
            return []
        nodes = [center]
        for e in self._out_edges.get(target_madde_id, []):
            n = self._local_node(
                e["hedef_madde_id"], vektor_skoru=0.0, taban_skor=1.0, iliski_tipi=e.get("iliski_tipi", "DAYANAK_ALIR"),
                graf_yonu="CIKAN_OK_UST_NORM", atif_metni=e.get("atif_metni", ""), kaynak_katman="GRAF",
            )
            if n:
                nodes.append(n)
        for e in self._in_edges.get(target_madde_id, []):
            n = self._local_node(
                e["kaynak_madde_id"], vektor_skoru=0.0, taban_skor=1.0, iliski_tipi=e.get("iliski_tipi", "DAYANAK_ALIR"),
                graf_yonu="GELEN_OK_DOMINO_1", atif_metni=e.get("atif_metni", ""), kaynak_katman="GRAF",
            )
            if n:
                nodes.append(n)
            for e2 in self._in_edges.get(e["kaynak_madde_id"], []):
                n2 = self._local_node(
                    e2["kaynak_madde_id"], vektor_skoru=0.0, taban_skor=0.9, iliski_tipi=e2.get("iliski_tipi", "DAYANAK_ALIR"),
                    graf_yonu="GELEN_OK_DOMINO_2", atif_metni=e2.get("atif_metni", ""), kaynak_katman="GRAF",
                )
                if n2:
                    nodes.append(n2)
        return nodes

    def get_local_article(self, madde_id: str) -> Optional[Dict[str, Any]]:
        """Yerel külliyattan maddenin kopyasını döndürür (yerel arka uç dışında None)."""
        return self._local_node(madde_id) if self.backend == "local" else None

    def article_relations(self, madde_id: str, limit: int = 6) -> Dict[str, List[Dict[str, Any]]]:
        """
        Atıf grafından bir maddenin
          - dayandığı üst normları (madde → atıf yaptığı maddeler) ve
          - değişirse etkilenebilecek maddeleri (bu maddeye atıf yapan 1. derece maddeler)
        döndürür. Sohbet ajanının fikir danışma modunda kullanılır.
        """
        if self.backend != "local":
            return {"ust_normlar": [], "etkilenenler": []}
        ust: List[Dict[str, Any]] = []
        for e in self._out_edges.get(madde_id, []):
            n = self._local_node(e["hedef_madde_id"], iliski_tipi=e.get("iliski_tipi", ""), atif_metni=e.get("atif_metni", ""))
            if n and all(x["madde_id"] != n["madde_id"] for x in ust):
                ust.append(n)
        etk: List[Dict[str, Any]] = []
        for e in self._in_edges.get(madde_id, []):
            n = self._local_node(e["kaynak_madde_id"], iliski_tipi=e.get("iliski_tipi", ""), atif_metni=e.get("atif_metni", ""))
            if n and all(x["madde_id"] != n["madde_id"] for x in etk):
                etk.append(n)
        return {"ust_normlar": ust[:limit], "etkilenenler": etk[:limit]}

    def _ensure_surrealdb_ready(self) -> None:
        """SurrealDB 8000 portunda yanıt vermiyorsa (yalnızca Docker/konteyner kuruluysa) ayağa kaldırır."""
        import shutil

        try:
            r = self.client.get(f"{self.surreal_url}/version", timeout=2.0)
            if r.status_code == 200 and "surrealdb" in r.text.lower():
                return
        except Exception:
            pass

        if not shutil.which("docker"):
            return

        # Docker daemon ayakta mı kontrol et; kapalıysa sunucu açılışını kilitlemeden yerel modda devam et
        daemon_check = subprocess.run(
            ["docker", "info"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
            check=False,
        )
        if daemon_check.returncode != 0:
            return

        has_container = subprocess.run(
            ["docker", "ps", "-a", "-q", "-f", "name=mevzuat_surrealdb"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if not (has_container.stdout or "").strip():
            return

        subprocess.run(
            ["docker", "start", "mevzuat_surrealdb"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> "HybridRetriever":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def _evren_headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.evren_api_key}",
            "Content-Type": "application/json",
        }

    def _execute_surql(self, sql_query: str) -> List[Dict[str, Any]]:
        headers = {
            "Accept": "application/json",
            "surreal-ns": self.surreal_ns,
            "surreal-db": self.surreal_db,
        }
        resp = self.client.post(
            f"{self.surreal_url}/sql",
            content=sql_query.encode("utf-8"),
            headers=headers,
            auth=(self.surreal_user, self.surreal_pass),
        )
        resp.raise_for_status()
        return resp.json()

    # ------------------------------------------------------------------------
    # KATMAN 1: VEKTÖR ARAMASI (qwen3-embedding-8b + SurrealDB Cosine Similarity)
    # ------------------------------------------------------------------------
    def _vector_search(self, query_text: str, top_k: int = 15) -> List[Dict[str, Any]]:
        """
        Gelen sorgunun başına Qwen3 kuralı gereği 'query: ' önekini ekler,
        /v1/embeddings üzerinden 4096 boyutlu vektör alır ve SurrealDB'de
        vector::similarity::cosine(embedding, $query_vector) ile ilk K=15 maddeyi çeker.
        """
        if self.backend == "local":
            return self._vector_search_local(query_text, top_k)
        t0 = time.perf_counter()
        formatted_query = (
            query_text if query_text.startswith("query: ") else f"query: {query_text}"
        )

        emb_resp = self.client.post(
            f"{self.evren_base_url}/embeddings",
            headers=self._evren_headers(),
            json={
                "model": self.model_embedding,
                "input": formatted_query,
            },
        )
        emb_resp.raise_for_status()
        raw_vec = emb_resp.json()["data"][0]["embedding"]
        query_vec = [round(float(x), 6) for x in raw_vec]
        t_emb = time.perf_counter() - t0

        t1 = time.perf_counter()
        surql = f"""
        LET $query_vector = {json.dumps(query_vec)};
        SELECT
            id AS madde_id,
            madde_no,
            madde_basligi,
            bolum,
            tam_metin,
            mevzuat_id AS mevzuat_id,
            mevzuat_id.ad AS mevzuat_adi,
            mevzuat_id.norm_turu AS norm_turu,
            mevzuat_id.norm_seviyesi AS norm_seviyesi,
            vector::similarity::cosine(embedding, $query_vector) AS vektor_skoru
        FROM madde
        WHERE embedding != NONE
        ORDER BY vektor_skoru DESC
        LIMIT {int(top_k)};
        """
        res = self._execute_surql(surql)
        t_db = time.perf_counter() - t1

        self.last_metrics["embedding_latency_ms"] = round(t_emb * 1000, 2)
        self.last_metrics["surreal_vector_latency_ms"] = round(t_db * 1000, 2)

        # İlk ifade LET, ikinci ifade SELECT sonucudur
        rows = res[-1].get("result", []) if res else []
        results: List[Dict[str, Any]] = []
        for r in rows:
            v_score = float(r.get("vektor_skoru") or 0.0)
            results.append(
                {
                    "madde_id": str(r["madde_id"]),
                    "madde_no": r.get("madde_no", ""),
                    "madde_basligi": r.get("madde_basligi", ""),
                    "bolum": r.get("bolum", ""),
                    "tam_metin": r.get("tam_metin", ""),
                    "mevzuat_id": str(r.get("mevzuat_id", "")),
                    "mevzuat_adi": r.get("mevzuat_adi", ""),
                    "norm_turu": r.get("norm_turu", ""),
                    "norm_seviyesi": int(r.get("norm_seviyesi") or 3),
                    "vektor_skoru": round(v_score, 4),
                    "taban_skor": round(v_score, 4),
                    "iliski_tipi": "VEKTOR_BENZERLIGI",
                    "graf_yonu": "ORTUK_VEKTOR",
                    "kaynak_katman": "VEKTOR",
                }
            )
        return results

    # ------------------------------------------------------------------------
    # KATMAN 2: AÇIK GRAF GEZİNMESİ (SurrealQL ->atif_yapar-> ve <-atif_yapar<-)
    # ------------------------------------------------------------------------
    def _graph_traversal(self, target_madde_id: str) -> List[Dict[str, Any]]:
        """
        Hedef maddenin kendisini, dışarı çıkan üst norm dayanaklarını (->atif_yapar->)
        ve içeri gelen 1. ve 2. derece bağımlı/domino maddelerini (<-atif_yapar<-)
        tek SurrealQL sorgusuyla çeker ve taban alaka puanı (1.0) atar.
        """
        if self.backend == "local":
            return self._graph_traversal_local(target_madde_id)
        t0 = time.perf_counter()
        surql = f"""
        SELECT
            id AS madde_id,
            madde_no,
            madde_basligi,
            bolum,
            tam_metin,
            mevzuat_id AS mevzuat_id,
            mevzuat_id.ad AS mevzuat_adi,
            mevzuat_id.norm_turu AS norm_turu,
            mevzuat_id.norm_seviyesi AS norm_seviyesi,
            ->atif_yapar.{{
                iliski_tipi,
                atif_metni,
                hedef: out.{{
                    madde_id: id,
                    madde_no,
                    madde_basligi,
                    bolum,
                    tam_metin,
                    mevzuat_id,
                    mevzuat_adi: mevzuat_id.ad,
                    norm_turu: mevzuat_id.norm_turu,
                    norm_seviyesi: mevzuat_id.norm_seviyesi
                }}
            }} AS cikan_oklar,
            <-atif_yapar.{{
                iliski_tipi,
                atif_metni,
                kaynak: in.{{
                    madde_id: id,
                    madde_no,
                    madde_basligi,
                    bolum,
                    tam_metin,
                    mevzuat_id,
                    mevzuat_adi: mevzuat_id.ad,
                    norm_turu: mevzuat_id.norm_turu,
                    norm_seviyesi: mevzuat_id.norm_seviyesi,
                    alt_gelenler: <-atif_yapar.{{
                        iliski_tipi,
                        atif_metni,
                        kaynak2: in.{{
                            madde_id: id,
                            madde_no,
                            madde_basligi,
                            bolum,
                            tam_metin,
                            mevzuat_id,
                            mevzuat_adi: mevzuat_id.ad,
                            norm_turu: mevzuat_id.norm_turu,
                            norm_seviyesi: mevzuat_id.norm_seviyesi
                        }}
                    }}
                }}
            }} AS gelen_oklar
        FROM {target_madde_id};
        """
        res = self._execute_surql(surql)
        t_graph = time.perf_counter() - t0
        self.last_metrics["surreal_graph_latency_ms"] = round(
            self.last_metrics.get("surreal_graph_latency_ms", 0.0) + t_graph * 1000, 2
        )

        rows = res[0].get("result", []) if res else []
        if not rows:
            return []

        root = rows[0]
        graph_nodes: List[Dict[str, Any]] = []

        # 1) Merkez (Hedef) Maddenin Kendisi
        graph_nodes.append(
            {
                "madde_id": str(root["madde_id"]),
                "madde_no": root.get("madde_no", ""),
                "madde_basligi": root.get("madde_basligi", ""),
                "bolum": root.get("bolum", ""),
                "tam_metin": root.get("tam_metin", ""),
                "mevzuat_id": str(root.get("mevzuat_id", "")),
                "mevzuat_adi": root.get("mevzuat_adi", ""),
                "norm_turu": root.get("norm_turu", ""),
                "norm_seviyesi": int(root.get("norm_seviyesi") or 3),
                "vektor_skoru": 1.0,
                "taban_skor": 1.0,
                "iliski_tipi": "MERKEZ_HEDEF_MADDE",
                "graf_yonu": "MERKEZ",
                "kaynak_katman": "GRAF",
            }
        )

        # 2) Dışarı Çıkan Oklar (->atif_yapar-> : Üst Norm Dayanakları / Hedefler)
        for edge in root.get("cikan_oklar", []):
            h = edge.get("hedef") or {}
            if not h.get("madde_id"):
                continue
            graph_nodes.append(
                {
                    "madde_id": str(h["madde_id"]),
                    "madde_no": h.get("madde_no", ""),
                    "madde_basligi": h.get("madde_basligi", ""),
                    "bolum": h.get("bolum", ""),
                    "tam_metin": h.get("tam_metin", ""),
                    "mevzuat_id": str(h.get("mevzuat_id", "")),
                    "mevzuat_adi": h.get("mevzuat_adi", ""),
                    "norm_turu": h.get("norm_turu", ""),
                    "norm_seviyesi": int(h.get("norm_seviyesi") or 1),
                    "vektor_skoru": 0.0,
                    "taban_skor": 1.0,
                    "iliski_tipi": edge.get("iliski_tipi", "DAYANAK_ALIR"),
                    "graf_yonu": "CIKAN_OK_UST_NORM",
                    "atif_metni": edge.get("atif_metni", ""),
                    "kaynak_katman": "GRAF",
                }
            )

        # 3) İçeri Gelen Oklar (<-atif_yapar<- : 1. ve 2. Derece Domino Komşuları)
        for edge in root.get("gelen_oklar", []):
            k = edge.get("kaynak") or {}
            if not k.get("madde_id"):
                continue
            graph_nodes.append(
                {
                    "madde_id": str(k["madde_id"]),
                    "madde_no": k.get("madde_no", ""),
                    "madde_basligi": k.get("madde_basligi", ""),
                    "bolum": k.get("bolum", ""),
                    "tam_metin": k.get("tam_metin", ""),
                    "mevzuat_id": str(k.get("mevzuat_id", "")),
                    "mevzuat_adi": k.get("mevzuat_adi", ""),
                    "norm_turu": k.get("norm_turu", ""),
                    "norm_seviyesi": int(k.get("norm_seviyesi") or 4),
                    "vektor_skoru": 0.0,
                    "taban_skor": 1.0,
                    "iliski_tipi": edge.get("iliski_tipi", "DAYANAK_ALIR"),
                    "graf_yonu": "GELEN_OK_DOMINO_1",
                    "atif_metni": edge.get("atif_metni", ""),
                    "kaynak_katman": "GRAF",
                }
            )

            # 2. Derece Domino Komşuları
            for edge2 in k.get("alt_gelenler", []):
                k2 = edge2.get("kaynak2") or {}
                if not k2.get("madde_id"):
                    continue
                graph_nodes.append(
                    {
                        "madde_id": str(k2["madde_id"]),
                        "madde_no": k2.get("madde_no", ""),
                        "madde_basligi": k2.get("madde_basligi", ""),
                        "bolum": k2.get("bolum", ""),
                        "tam_metin": k2.get("tam_metin", ""),
                        "mevzuat_id": str(k2.get("mevzuat_id", "")),
                        "mevzuat_adi": k2.get("mevzuat_adi", ""),
                        "norm_turu": k2.get("norm_turu", ""),
                        "norm_seviyesi": int(k2.get("norm_seviyesi") or 4),
                        "vektor_skoru": 0.0,
                        "taban_skor": 0.9,
                        "iliski_tipi": edge2.get("iliski_tipi", "DAYANAK_ALIR"),
                        "graf_yonu": "GELEN_OK_DOMINO_2",
                        "atif_metni": edge2.get("atif_metni", ""),
                        "kaynak_katman": "GRAF",
                    }
                )

        return graph_nodes

    # ------------------------------------------------------------------------
    # KATMAN 3: FÜZYON VE TEKİLLEŞTİRME (_fuse_candidates)
    # ------------------------------------------------------------------------
    def _fuse_candidates(
        self,
        graph_results: List[Dict[str, Any]],
        vector_results: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """
        Graf sonuçlarını ve vektör adaylarını madde_id anahtarına göre tekilleştirir.
        Hem grafta hem vektör aramasında gelen maddelerin graf etiketini (iliski_tipi)
        ve yüksek taban skorunu (1.0) korur.
        """
        fused_map: Dict[str, Dict[str, Any]] = {}

        # Önce graf düğümlerini yerleştir (yüksek öncelikli)
        for g_item in graph_results:
            m_id = g_item["madde_id"]
            if m_id not in fused_map:
                fused_map[m_id] = dict(g_item)
            else:
                # Merkez düğüm etiketi varsa koru
                if g_item.get("iliski_tipi") == "MERKEZ_HEDEF_MADDE":
                    fused_map[m_id] = dict(g_item)

        # Ardından vektör sonuçlarını birleştir
        for v_item in vector_results:
            m_id = v_item["madde_id"]
            if m_id in fused_map:
                existing = fused_map[m_id]
                existing["vektor_skoru"] = v_item["vektor_skoru"]
                existing["kaynak_katman"] = "GRAF+VEKTOR"
                existing["taban_skor"] = max(
                    float(existing.get("taban_skor", 1.0)), float(v_item["vektor_skoru"])
                )
            else:
                fused_map[m_id] = dict(v_item)

        return list(fused_map.values())

    # ------------------------------------------------------------------------
    # KATMAN 4: CROSS-ENCODER YENİDEN SIRALAMA (_rerank -> qwen3-reranker-8b)
    # ------------------------------------------------------------------------
    def _rerank(
        self,
        query_text: str,
        candidates: List[Dict[str, Any]],
        top_n: int = 5,
    ) -> List[Dict[str, Any]]:
        """
        Tekilleştirilen aday havuzunu Evren API /v1/rerank uç noktasına
        qwen3-reranker-8b modeliyle gönderir; reranker ilgililik skorunu
        ve yapısal graf önceliğini birleştirerek Top-N maddeyi döndürür.
        """
        if not candidates:
            return []

        # Reranker (qwen3-reranker-8b) soru+madde çifti başına en fazla 4096 token kabul eder.
        # 2547'nin 10-20 bin karakterlik maddeleri bu sınırı aşıp tüm isteği 400 ile düşürüyordu;
        # uzun maddelerden yalnızca soruyla ilgili cümleler gönderilir.
        doc_texts: List[str] = []
        for c in candidates:
            doc_str = (
                f"[{c.get('mevzuat_adi', '')} | {c.get('bolum', '')}] "
                f"{c.get('madde_no', '')} - {c.get('madde_basligi', '')}: "
                f"{relevant_excerpt(c.get('tam_metin', ''), query_text, RERANK_DOC_CHAR_LIMIT)}"
            )
            doc_texts.append(doc_str)

        t0 = time.perf_counter()
        payload = {
            "model": self.model_reranker,
            "query": query_text,
            "documents": doc_texts,
        }
        resp = self.client.post(
            f"{self.evren_base_url}/rerank",
            headers=self._evren_headers(),
            json=payload,
        )
        resp.raise_for_status()
        rerank_json = resp.json()
        t_rerank = time.perf_counter() - t0
        self.last_metrics["rerank_latency_ms"] = round(t_rerank * 1000, 2)

        # /v1/rerank yanıtındaki results veya data dizisini ayrıştır
        raw_results = rerank_json.get("results") or rerank_json.get("data") or []
        score_by_index: Dict[int, float] = {}
        for item in raw_results:
            idx = int(item.get("index", 0))
            score = float(
                item.get("relevance_score")
                if item.get("relevance_score") is not None
                else item.get("score", 0.0)
            )
            score_by_index[idx] = score

        enriched: List[Dict[str, Any]] = []
        for idx, cand in enumerate(candidates):
            r_score = score_by_index.get(idx, 0.0)
            item = dict(cand)
            item["rerank_skoru"] = round(r_score, 4)

            # Yapısal graf bağlantısı olan düğümlerde (özellikle üst norm dayanakları ve domino komşuları)
            # reranker skoru ile graf taban skorunu hibrit olarak harmanla
            if item.get("kaynak_katman", "").startswith("GRAF"):
                if item.get("iliski_tipi") == "MERKEZ_HEDEF_MADDE":
                    graf_bonus = 0.25
                elif item.get("iliski_tipi") == "TOHUM_MADDE_GRAF_MERKEZI":
                    graf_bonus = 0.14
                else:
                    graf_bonus = 0.14
                item["hibrit_skor"] = round(r_score + graf_bonus, 4)
            else:
                item["hibrit_skor"] = round(r_score, 4)

            enriched.append(item)

        # Sıralama: hibrit_skor (veya doğrudan rerank_skoru) azalan sırada
        enriched.sort(key=lambda x: (x["hibrit_skor"], x["rerank_skoru"]), reverse=True)

        # Serbest metin (target_madde_id=None) sorgularında tek bir mevzuatın (örn. sadece yönergenin)
        # tüm Top-N penceresini domine etmesini önlemek için anlamlı rerank eşiği (rerank_skoru >= 0.10)
        # üzerindeki farklı mevzuat adaylarına öncelik ver
        if not self.last_metrics.get("target_madde_id") and len(enriched) > top_n:
            first_pass: List[Dict[str, Any]] = []
            second_pass: List[Dict[str, Any]] = []
            overflow: List[Dict[str, Any]] = []
            mevzuat_counts: Dict[str, int] = {}
            for item in enriched:
                mev_id = item.get("mevzuat_id", "")
                cnt = mevzuat_counts.get(mev_id, 0)
                if cnt == 0 and item["rerank_skoru"] >= 0.10:
                    first_pass.append(item)
                    mevzuat_counts[mev_id] = 1
                elif cnt < 2 and item["rerank_skoru"] >= 0.10:
                    second_pass.append(item)
                    mevzuat_counts[mev_id] = cnt + 1
                else:
                    overflow.append(item)
            return (first_pass + second_pass + overflow)[:top_n]

        return enriched[:top_n]

    # ------------------------------------------------------------------------
    # ANA ARAMA FONKSİYONU (retrieve)
    # ------------------------------------------------------------------------
    def retrieve(
        self,
        query_text: str,
        target_madde_id: Optional[str] = None,
        top_n: int = 5,
        vector_top_k: int = 15,
    ) -> List[Dict[str, Any]]:
        """
        Hibrit Arama Boru Hattı:
          - Eğer target_madde_id verilmişse: O maddenin graf gezinmesini (_graph_traversal)
            ve sorgunun vektör aramasını (_vector_search) çalıştırıp birleştirir, ardından rerank eder.
          - Eğer sadece query_text verilmişse: Vektör aramasını çalıştırır, en yüksek skorlu
            ilk 3 maddenin graf komşularını da havuza katar ve tüm havuzu rerank eder.
        """
        self.last_metrics = {
            "query_text": query_text,
            "target_madde_id": target_madde_id,
            "surreal_graph_latency_ms": 0.0,
        }
        t_total_start = time.perf_counter()

        vector_results = self._vector_search(query_text, top_k=vector_top_k)
        graph_results: List[Dict[str, Any]] = []

        if target_madde_id:
            graph_results = self._graph_traversal(target_madde_id)
        elif vector_results:
            # Serbest metin aramasında çoklu-mevzuat köprülerini yakalamak için
            # farklı mevzuatlara ait en yüksek skorlu tohum maddelerin graf komşularını havuza dahil et
            seed_ids: List[str] = []
            seen_mevzuat: set[str] = set()
            for v in vector_results:
                m_id = v["madde_id"]
                mev_id = v.get("mevzuat_id", "")
                if len(seed_ids) < 2 or (mev_id not in seen_mevzuat and len(seed_ids) < 5):
                    seed_ids.append(m_id)
                    seen_mevzuat.add(mev_id)
            for s_id in seed_ids:
                neighbors = self._graph_traversal(s_id)
                for n in neighbors:
                    # Serbest aramada tohum maddenin kendisini 'MERKEZ' yerine graf-destekli aday olarak işaretle
                    if n["iliski_tipi"] == "MERKEZ_HEDEF_MADDE":
                        n["iliski_tipi"] = "TOHUM_MADDE_GRAF_MERKEZI"
                    graph_results.append(n)

        fused_candidates = self._fuse_candidates(graph_results, vector_results)
        self.last_metrics["vector_candidate_count"] = len(vector_results)
        self.last_metrics["graph_candidate_count"] = len(graph_results)
        self.last_metrics["fused_unique_candidate_count"] = len(fused_candidates)

        top_results = self._rerank(query_text, fused_candidates, top_n=top_n)
        self.last_metrics["total_latency_ms"] = round(
            (time.perf_counter() - t_total_start) * 1000, 2
        )
        return top_results
