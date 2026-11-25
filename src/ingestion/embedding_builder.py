"""
Madde embedding'lerini üretir ve saklar.

Her madde için Evren API üzerindeki embedding modeliyle (varsayılan: qwen3-embedding-8b,
4096 boyut) bir vektör üretilir. Vektörler **madde kimliğine bağlı** saklanır:

    data/processed/embeddings_index.json   -> model, boyut, [madde_id, metin özeti (sha1)]
    data/processed/embeddings.npy          -> float32 matris, satırlar index sırasıyla, L2 normlu

Artımlı çalışır: metni değişmeyen maddelerin vektörü yeniden hesaplanmaz; yalnızca yeni
veya değişen maddeler için API çağrılır. Böylece belge eklemek/güncellemek ucuzdur ve bir
maddenin vektörü asla başka bir maddeye kaymaz (eski önbellek sıra numarasına göre
eşleştiriyordu).

Belge metni olarak "[Belge kısa adı] Madde no - Başlık" + madde metni kullanılır. Qwen3
embedding modelleri belgeler için önek istemez; sorgular için "Instruct: ...\\nQuery: ..."
biçimi kullanılır (bkz. `format_query`).

Çalıştırma:  python -m src.ingestion.embedding_builder
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
import numpy as np
from dotenv import load_dotenv

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")

PROCESSED_DATA_DIR = PROJECT_ROOT / "data" / "processed"
INDEX_FILENAME = "embeddings_index.json"
MATRIX_FILENAME = "embeddings.npy"
NON_DOCUMENT_FILES = {"citations_graph.json", INDEX_FILENAME, "embeddings_4096_cache.json"}

EVREN_BASE_URL = os.getenv("EVREN_BASE_URL", "https://evren-llmapi.ssyz.org.tr/v1").rstrip("/")
EVREN_API_KEY = os.getenv("EVREN_API_KEY", "")
MODEL_EMBEDDING = os.getenv("MODEL_EMBEDDING", "qwen3-embedding-8b")

# Çok uzun maddelerde (2547 m.53 ~26 bin karakter) embedding'in konuya odaklı kalması için
MAX_PASSAGE_CHARS = 6000
QUERY_INSTRUCTION = (
    "Verilen değişiklik talebi veya soruyla ilgili Türk yükseköğretim mevzuatı maddelerini bul"
)


def build_passage(doc: Dict[str, Any], madde: Dict[str, Any]) -> str:
    kisa = doc.get("kisa_ad") or doc.get("ad", "")
    head = f"[{kisa}] {madde.get('madde_no', '')} - {madde.get('madde_basligi', '')}".strip()
    body = (madde.get("tam_metin") or "")[:MAX_PASSAGE_CHARS]
    return f"{head}\n{body}"


def format_query(query_text: str) -> str:
    return f"Instruct: {QUERY_INSTRUCTION}\nQuery: {query_text}"


def _sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def embed_texts(
    texts: List[str],
    batch_size: int = 16,
    client: Optional[httpx.Client] = None,
    max_retries: int = 3,
) -> np.ndarray:
    """Metinleri embedding'e çevirir; L2 normlu float32 matris döndürür."""
    if not EVREN_API_KEY:
        raise RuntimeError("EVREN_API_KEY tanımlı değil; embedding üretilemez.")
    own = client is None
    client = client or httpx.Client(timeout=120.0)
    headers = {"Authorization": f"Bearer {EVREN_API_KEY}", "Content-Type": "application/json"}
    vectors: List[List[float]] = []
    try:
        for i in range(0, len(texts), batch_size):
            batch = texts[i : i + batch_size]
            for attempt in range(1, max_retries + 1):
                try:
                    resp = client.post(
                        f"{EVREN_BASE_URL}/embeddings",
                        headers=headers,
                        json={"model": MODEL_EMBEDDING, "input": batch},
                    )
                    resp.raise_for_status()
                    data = sorted(resp.json()["data"], key=lambda x: x["index"])
                    if len(data) != len(batch):
                        raise RuntimeError(f"Beklenen {len(batch)} vektör, gelen {len(data)}")
                    vectors.extend(item["embedding"] for item in data)
                    break
                except (httpx.HTTPError, RuntimeError, KeyError) as exc:
                    if attempt == max_retries:
                        raise
                    print(f"  [UYARI] Embedding isteği başarısız ({exc}); {attempt}. yeniden deneme...")
                    time.sleep(2 * attempt)
    finally:
        if own:
            client.close()
    mat = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return mat / norms


def load_embeddings(processed_dir: Path = PROCESSED_DATA_DIR) -> Tuple[List[str], Optional[np.ndarray], Dict[str, Any]]:
    """(madde_id listesi, matris, index üst verisi) döndürür; dosya yoksa ([], None, {})."""
    idx_path = processed_dir / INDEX_FILENAME
    mat_path = processed_dir / MATRIX_FILENAME
    if not idx_path.exists() or not mat_path.exists():
        return [], None, {}
    meta = json.loads(idx_path.read_text(encoding="utf-8"))
    matrix = np.load(mat_path)
    ids = [item["madde_id"] for item in meta.get("items", [])]
    if matrix.shape[0] != len(ids):
        raise RuntimeError(
            f"Embedding dosyaları tutarsız: index {len(ids)} madde, matris {matrix.shape[0]} satır."
        )
    return ids, matrix, meta


def load_documents(processed_dir: Path = PROCESSED_DATA_DIR) -> List[Dict[str, Any]]:
    docs = []
    for f in sorted(processed_dir.glob("*.json")):
        if f.name in NON_DOCUMENT_FILES:
            continue
        data = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "maddeler" in data:
            docs.append(data)
    return docs


def build_embeddings(processed_dir: Path = PROCESSED_DATA_DIR, force: bool = False) -> Dict[str, Any]:
    documents = load_documents(processed_dir)
    records: List[Tuple[str, str, str]] = []  # (madde_id, sha1, passage)
    for doc in documents:
        for m in doc["maddeler"]:
            passage = build_passage(doc, m)
            records.append((m["madde_id"], _sha1(f"{MODEL_EMBEDDING}|{passage}"), passage))

    old_ids, old_matrix, old_meta = ([], None, {}) if force else load_embeddings(processed_dir)
    reusable: Dict[str, np.ndarray] = {}
    if old_matrix is not None and old_meta.get("model") == MODEL_EMBEDDING:
        old_sha = {item["madde_id"]: item["sha1"] for item in old_meta.get("items", [])}
        for row, mid in enumerate(old_ids):
            reusable[f"{mid}|{old_sha[mid]}"] = old_matrix[row]

    todo = [(i, r) for i, r in enumerate(records) if f"{r[0]}|{r[1]}" not in reusable]
    print(f"[EMBEDDING] {len(records)} madde; {len(records) - len(todo)} hazır, {len(todo)} yeni/değişen.")

    new_vectors: Dict[int, np.ndarray] = {}
    if todo:
        t0 = time.time()
        mat = embed_texts([r[2] for _, r in todo])
        for (i, _), vec in zip(todo, mat):
            new_vectors[i] = vec
        print(f"  {len(todo)} vektör üretildi ({time.time() - t0:.1f} sn).")

    rows: List[np.ndarray] = []
    for i, (mid, sha, _) in enumerate(records):
        rows.append(new_vectors[i] if i in new_vectors else reusable[f"{mid}|{sha}"])
    matrix = np.vstack(rows).astype(np.float32) if rows else np.zeros((0, 0), dtype=np.float32)

    meta = {
        "model": MODEL_EMBEDDING,
        "boyut": int(matrix.shape[1]) if matrix.size else 0,
        "normalize": "l2",
        "pasaj_bicimi": "[kisa_ad] madde_no - madde_basligi\\ntam_metin[:6000]",
        "sorgu_bicimi": "Instruct: <talimat>\\nQuery: <sorgu>",
        "olusturma_zamani": datetime.now().isoformat(timespec="seconds"),
        "madde_sayisi": len(records),
        "items": [{"madde_id": mid, "sha1": sha} for mid, sha, _ in records],
    }
    np.save(processed_dir / MATRIX_FILENAME, matrix)
    (processed_dir / INDEX_FILENAME).write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")

    legacy = processed_dir / "embeddings_4096_cache.json"
    if legacy.exists():
        legacy.unlink()
        print("  Eski sıra-tabanlı önbellek (embeddings_4096_cache.json) silindi.")
    print(f"[EMBEDDING] Kaydedildi: {matrix.shape[0]} x {meta['boyut']}  ->  {MATRIX_FILENAME}")
    return meta


if __name__ == "__main__":
    build_embeddings(force="--force" in sys.argv)
