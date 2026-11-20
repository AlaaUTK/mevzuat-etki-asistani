"""
Adım 2 & Adım 4: SurrealDB Şema Güncelleyici, Bağlam Zenginleştirilmiş Vektör Üretici (qwen3-embedding-8b)
ve Toplu Veri/Graf Yükleme Motoru (Batch DB Loader & Embedder).

İşleyiş:
  1. SurrealDB üzerindeki 'schema.surql' şemasını ve 4096 boyutlu HNSW indeksini günceller.
  2. Mevzuat üst düğümlerini (Seviye 1: 2547 Kanun, Seviye 2: YÖK Yönetmeliği, Seviye 3: ODTÜ Yönetmeliği,
     Seviye 4: Yönerge ve Senato Esasları) 'mevzuat' tablosuna yükler.
  3. 102 pilot madde (+ 7 adet 2547 sayılı Kanun üst norm maddesi) için 'qwen3-embedding-8b' modeliyle
     "passage: [{mevzuat_adi}] [{bolum}] {madde_no} - {madde_basligi}: {tam_metin}"
     formatında 4096 boyutlu embedding üretir ve fıkra/bent ağaçlarıyla 'madde' tablosuna kaydeder.
  4. 'data/processed/citations_graph.json' dosyasındaki atıfları okuyarak SurrealDB üzerinde
     yönlü 'RELATE madde:A->atif_yapar->madde:B' graf kenarlarını oluşturur.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import httpx
from dotenv import load_dotenv

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")

PROCESSED_DATA_DIR = PROJECT_ROOT / "data" / "processed"
SCHEMA_PATH = PROJECT_ROOT / "src" / "database" / "schema.surql"
CITATIONS_PATH = PROCESSED_DATA_DIR / "citations_graph.json"

SURREALDB_URL = os.getenv("SURREALDB_URL", "http://localhost:8000").rstrip("/")
SURREALDB_USER = os.getenv("SURREALDB_USER", "root")
SURREALDB_PASS = os.getenv("SURREALDB_PASS", "root")
SURREALDB_NS = os.getenv("SURREALDB_NS", "mevzuat_ns")
SURREALDB_DB = os.getenv("SURREALDB_DB", "mevzuat_db")

EVREN_BASE_URL = os.getenv("EVREN_BASE_URL", "https://evren-llmapi.ssyz.org.tr/v1").rstrip("/")
EVREN_API_KEY = os.getenv("EVREN_API_KEY", "")
MODEL_EMBEDDING = os.getenv("MODEL_EMBEDDING", "qwen3-embedding-8b")


def execute_surql(sql_query: str) -> List[Dict[str, Any]]:
    """SurrealDB /sql uç noktasına SurrealQL sorgusu gönderir."""
    headers = {
        "Accept": "application/json",
        "surreal-ns": SURREALDB_NS,
        "surreal-db": SURREALDB_DB,
    }
    with httpx.Client(timeout=60.0) as client:
        resp = client.post(
            f"{SURREALDB_URL}/sql",
            content=sql_query.encode("utf-8"),
            headers=headers,
            auth=(SURREALDB_USER, SURREALDB_PASS),
        )
        resp.raise_for_status()
        return resp.json()


def generate_embeddings_batch(texts: List[str], batch_size: int = 16) -> List[List[float]]:
    """
    Evren API üzerindeki qwen3-embedding-8b modelini kullanarak
    metin listesi için toplu (batch) 4096 boyutlu vektör üretir.
    """
    headers = {
        "Authorization": f"Bearer {EVREN_API_KEY}",
        "Content-Type": "application/json",
    }
    all_embeddings: List[List[float]] = []

    with httpx.Client(timeout=90.0) as client:
        for i in range(0, len(texts), batch_size):
            batch = texts[i : i + batch_size]
            payload = {
                "model": MODEL_EMBEDDING,
                "input": batch,
            }
            resp = client.post(
                f"{EVREN_BASE_URL}/embeddings",
                headers=headers,
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()["data"]
            # index sırasına göre sırala
            data_sorted = sorted(data, key=lambda x: x["index"])
            for item in data_sorted:
                all_embeddings.append(item["embedding"])

    return all_embeddings


def build_contextual_passage(
    mevzuat_adi: str, bolum: str, madde_no: str, madde_basligi: str, tam_metin: str
) -> str:
    """
    Adım 4: Bağlam zenginleştirilmiş embedding metni şablonu:
    "passage: [{mevzuat_adi}] [{bolum}] {madde_no} - {madde_basligi}: {tam_metin}"
    """
    return f"passage: [{mevzuat_adi}] [{bolum}] {madde_no} - {madde_basligi}: {tam_metin}"


def ensure_surrealdb_running() -> None:
    """SurrealDB konteyneri çalışmıyorsa otomatik olarak başlatır."""
    try:
        with httpx.Client(timeout=3.0) as client:
            r = client.get(f"{SURREALDB_URL}/version")
            if r.status_code == 200:
                return
    except Exception:
        pass
    print("[0/5] SurrealDB konteyneri (mevzuat_surrealdb) kontrol ediliyor / başlatılıyor...")
    subprocess.run(["docker", "stop", "staj_backend"], capture_output=True)
    subprocess.run(["docker", "start", "mevzuat_surrealdb"], capture_output=True)
    time.sleep(3)


def run_batch_loader() -> None:
    print("=" * 80)
    print("SURREALDB TOPLU VERİ, VEKTÖR (4096-DIM) VE GRAF YÜKLEME MOTORU BAŞLATILDI")
    print("=" * 80)
    ensure_surrealdb_running()

    # 1. Şemayı ve 4096 Boyutlu HNSW İndeksini Uygula + Mevcut Tabloları Sıfırla
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    reset_and_schema_sql = (
        "USE NS mevzuat_ns DB mevzuat_db;\n"
        "DELETE atif_yapar;\n"
        "DELETE madde;\n"
        "DELETE mevzuat;\n"
        + schema_sql
    )
    schema_res = execute_surql(reset_and_schema_sql)
    for r in schema_res:
        if r.get("status") != "OK":
            raise RuntimeError(f"Şema uygulama hatası: {r}")
    print("[1/5] SurrealDB Şeması ve 4096 Boyutlu HNSW Vektör İndeksi (idx_madde_embedding) Güncellendi.")

    # 2. İşlenmiş Tüm Mevzuat JSON Dosyalarını ve Atıf Grafını Oku (15 Belge)
    doc_files = sorted(
        f.name
        for f in PROCESSED_DATA_DIR.glob("*.json")
        if f.name not in ("citations_graph.json", "embeddings_4096_cache.json")
    )
    documents = [
        json.loads((PROCESSED_DATA_DIR / f).read_text(encoding="utf-8")) for f in doc_files
    ]
    citations_data = json.loads(CITATIONS_PATH.read_text(encoding="utf-8"))

    # 3. Mevzuat Üst Kayıtlarını 'mevzuat' Tablosuna Ekle (15 Mevzuat)
    mevzuat_statements: List[str] = ["USE NS mevzuat_ns DB mevzuat_db;"]

    for doc in documents:
        m_id = doc["mevzuat_id"]
        m_content = {
            "ad": doc["ad"],
            "norm_turu": doc["norm_turu"],
            "norm_seviyesi": int(doc["norm_seviyesi"]),
            "yururluk_tarihi": doc.get("yururluk_tarihi"),
        }
        mevzuat_statements.append(
            f"UPSERT {m_id} CONTENT {json.dumps(m_content, ensure_ascii=False)};"
        )

    mev_res = execute_surql("\n".join(mevzuat_statements))
    for r in mev_res:
        if r.get("status") != "OK":
            raise RuntimeError(f"Mevzuat yükleme hatası: {r}")
    print(
        f"[2/5] Mevzuat Düğümleri Yüklendi: Toplam {len(documents)} Mevzuat Belgesi (Seviye 1, 2, 3, 4)."
    )

    # 4. Tüm Maddeleri Hazırla ve qwen3-embedding-8b İle 4096 Boyutlu Vektör Üret
    all_madde_records: List[Dict[str, Any]] = []
    passage_texts: List[str] = []
    seen_madde_ids: set = set()

    for doc in documents:
        mevzuat_id = doc["mevzuat_id"]
        mevzuat_ad = doc["ad"]
        for m in doc["maddeler"]:
            if m["madde_id"] in seen_madde_ids:
                continue
            seen_madde_ids.add(m["madde_id"])
            passage = build_contextual_passage(
                mevzuat_adi=mevzuat_ad,
                bolum=m["bolum"],
                madde_no=m["madde_no"],
                madde_basligi=m["madde_basligi"],
                tam_metin=m["tam_metin"],
            )
            passage_texts.append(passage)
            all_madde_records.append(
                {
                    "madde_id": m["madde_id"],
                    "mevzuat_id": mevzuat_id,
                    "bolum": m["bolum"],
                    "madde_no": m["madde_no"],
                    "madde_basligi": m["madde_basligi"],
                    "tam_metin": m["tam_metin"],
                    "fikralar": m["fikralar"],
                }
            )

    # 4.b) Eğer kanun_2547.json içinde yer almayan sanal üst norm düğümü varsa ekle
    for knode in citations_data.get("ust_norm_2547_dugumleri", []):
        if knode["madde_id"] in seen_madde_ids:
            continue
        seen_madde_ids.add(knode["madde_id"])
        passage = build_contextual_passage(
            mevzuat_adi="2547 Sayılı Yükseköğretim Kanunu",
            bolum=knode["bolum"],
            madde_no=knode["madde_no"],
            madde_basligi=knode["madde_basligi"],
            tam_metin=knode["tam_metin"],
        )
        passage_texts.append(passage)
        all_madde_records.append(
            {
                "madde_id": knode["madde_id"],
                "mevzuat_id": knode["mevzuat_id"],
                "bolum": knode["bolum"],
                "madde_no": knode["madde_no"],
                "madde_basligi": knode["madde_basligi"],
                "tam_metin": knode["tam_metin"],
                "fikralar": knode["fikralar"],
            }
        )

    embeddings_cache_path = PROCESSED_DATA_DIR / "embeddings_4096_cache.json"
    if embeddings_cache_path.exists():
        cached = json.loads(embeddings_cache_path.read_text(encoding="utf-8"))
        if len(cached) == len(all_madde_records):
            print(
                f"[3/5] Önbellekten ({embeddings_cache_path.name}) {len(cached)} Adet 4096 Boyutlu Vektör Yüklendi."
            )
            embeddings = cached
        else:
            embeddings = []
    else:
        embeddings = []

    if not embeddings:
        print(
            f"[3/5] {len(all_madde_records)} Madde (102 Pilot + {len(all_madde_records)-102} Üst Kanun) "
            f"İçin '{MODEL_EMBEDDING}' İle 4096 Boyutlu Vektörler Üretiliyor..."
        )
        raw_embeddings = generate_embeddings_batch(passage_texts, batch_size=16)
        embeddings = [[round(float(x), 6) for x in vec] for vec in raw_embeddings]
        embeddings_cache_path.write_text(json.dumps(embeddings), encoding="utf-8")
        print(
            f"  • Vektör Üretimi Tamamlandı -> Toplam Vektör: {len(embeddings)}, "
            f"Boyut: {len(embeddings[0]) if embeddings else 0}"
        )

    # Maddeleri SurrealDB HTTP payload sınırını (413 Payload Too Large) aşmamak için 3'erli gruplar halinde yaz
    madde_chunk_size = 3
    for i in range(0, len(all_madde_records), madde_chunk_size):
        chunk_records = all_madde_records[i : i + madde_chunk_size]
        chunk_embs = embeddings[i : i + madde_chunk_size]
        stmts = ["USE NS mevzuat_ns DB mevzuat_db;"]
        for rec, emb in zip(chunk_records, chunk_embs):
            m_id = rec["madde_id"]
            mev_id = rec["mevzuat_id"]
            emb_rounded = [round(float(x), 6) for x in emb]
            stmts.append(
                f"UPSERT {m_id} CONTENT {{"
                f"mevzuat_id: {mev_id}, "
                f"bolum: {json.dumps(rec['bolum'], ensure_ascii=False)}, "
                f"madde_no: {json.dumps(rec['madde_no'], ensure_ascii=False)}, "
                f"madde_basligi: {json.dumps(rec['madde_basligi'], ensure_ascii=False)}, "
                f"tam_metin: {json.dumps(rec['tam_metin'], ensure_ascii=False)}, "
                f"fikralar: {json.dumps(rec['fikralar'], ensure_ascii=False)}, "
                f"embedding: {json.dumps(emb_rounded)}"
                f"}};"
            )
        res_list = execute_surql("\n".join(stmts))
        for r in res_list:
            if r.get("status") != "OK":
                raise RuntimeError(f"Madde yazma hatası: {r}")

    print(f"[4/5] Tüm Maddeler ({len(all_madde_records)} Düğüm) SurrealDB 'madde' Tablosuna Yazıldı.")

    # 5. Graf Kenarlarını (RELATE madde:A->atif_yapar->madde:B) Oluştur
    edges = citations_data.get("edges", [])
    relate_stmts = ["USE NS mevzuat_ns DB mevzuat_db;"]
    for edge in edges:
        src = edge["kaynak_madde_id"]
        dst = edge["hedef_madde_id"]
        rel_type = edge["iliski_tipi"]
        atif_metni = json.dumps(edge["atif_metni"], ensure_ascii=False)
        fikra_no = json.dumps(str(edge.get("fikra_no", "1")), ensure_ascii=False)
        relate_stmts.append(
            f"RELATE {src}->atif_yapar->{dst} SET "
            f"iliski_tipi = '{rel_type}', "
            f"atif_metni = {atif_metni}, "
            f"fikra_no = {fikra_no};"
        )

    rel_res = execute_surql("\n".join(relate_stmts))
    for r in rel_res:
        if r.get("status") != "OK":
            raise RuntimeError(f"RELATE hatası: {r}")

    # Doğrulama sayımı
    verify_res = execute_surql(
        "SELECT count() FROM mevzuat GROUP ALL; "
        "SELECT count() FROM madde GROUP ALL; "
        "SELECT count() FROM atif_yapar GROUP ALL;"
    )
    mev_cnt = verify_res[0]["result"][0]["count"]
    mad_cnt = verify_res[1]["result"][0]["count"]
    rel_cnt = verify_res[2]["result"][0]["count"]

    print(f"[5/5] Graf İlişkileri (RELATE) Yüklendi -> Toplam {rel_cnt} Yönlü 'atif_yapar' Kenarı.")
    print("-" * 80)
    print(
        f"SURREALDB ÖZETİ => Mevzuat Sayısı: {mev_cnt} | Madde Sayısı: {mad_cnt} | Graf Kenarı: {rel_cnt}"
    )
    print("=" * 80)


if __name__ == "__main__":
    run_batch_loader()
