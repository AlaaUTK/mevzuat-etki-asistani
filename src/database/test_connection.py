"""
Adım 5: SurrealDB Python Bağlantı, Şema ve Okuma/Yazma (CRUD + RELATE) Test Scripti.
.env dosyasındaki bağlantı bilgilerini kullanarak SurrealDB'ye bağlanır,
sahte bir mevzuat, madde (768 boyutlu örnek vektör ve fıkra ağacı ile) ve
yönlü graf ilişkisi (RELATE) ekleyip SELECT sorgusuyla geri okur.
"""

import json
import os
from pathlib import Path

import httpx
from dotenv import load_dotenv

# Proje kök dizinindeki .env dosyasını yükle
PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")

SURREALDB_URL = os.getenv("SURREALDB_URL", "http://localhost:8000")
SURREALDB_USER = os.getenv("SURREALDB_USER", "root")
SURREALDB_PASS = os.getenv("SURREALDB_PASS", "root")
SURREALDB_NS = os.getenv("SURREALDB_NS", "mevzuat_ns")
SURREALDB_DB = os.getenv("SURREALDB_DB", "mevzuat_db")


def execute_surql(sql_query: str) -> list:
    """SurrealDB HTTP /sql uç noktasına SurrealQL sorgusu gönderir ve JSON yanıtını döner."""
    headers = {
        "Accept": "application/json",
        "surreal-ns": SURREALDB_NS,
        "surreal-db": SURREALDB_DB,
    }
    with httpx.Client(timeout=15.0) as client:
        response = client.post(
            f"{SURREALDB_URL}/sql",
            content=sql_query.encode("utf-8"),
            headers=headers,
            auth=(SURREALDB_USER, SURREALDB_PASS),
        )
        response.raise_for_status()
        return response.json()


def run_connection_test() -> None:
    print("=" * 72)
    print("SURREALDB PYTHON BAĞLANTI VE OKUMA-YAZMA TESTİ BAŞLATILIYOR")
    print("=" * 72)
    print(f"Hedef Sunucu : {SURREALDB_URL}")
    print(f"Namespace/DB : {SURREALDB_NS} / {SURREALDB_DB}\n")

    # 1. Sunucu versiyon ve sağlık kontrolü
    with httpx.Client(timeout=5.0) as client:
        ver_resp = client.get(f"{SURREALDB_URL}/version")
        print(f"[1/5] Sunucu Erişimi Başarılı -> Versiyon: {ver_resp.text.strip()}")

    # 2. Önceki testten kalma kayıt varsa temizle
    cleanup_sql = """
    DELETE atif_yapar WHERE in = madde:test_madde_2 OR out = madde:test_madde_1;
    DELETE madde:test_madde_1, madde:test_madde_2;
    DELETE mevzuat:test_yonetmelik;
    """
    execute_surql(cleanup_sql)

    # 3. Sahte Mevzuat ve Madde Kaydı Ekleme (CREATE / UPSERT)
    dummy_embedding = [0.01] * 768  # 768 boyutlu örnek vektör
    insert_sql = f"""
    CREATE mevzuat:test_yonetmelik CONTENT {{
        ad: "Üniversite Lisans Eğitim-Öğretim ve Sınav Yönetmeliği (TEST)",
        norm_turu: "Yönetmelik",
        norm_seviyesi: 3,
        yururluk_tarihi: "2026-09-01"
    }};

    CREATE madde:test_madde_1 CONTENT {{
        mevzuat_id: mevzuat:test_yonetmelik,
        bolum: "ÜÇÜNCÜ BÖLÜM - Sınavlar ve Değerlendirme",
        madde_no: "Madde 15",
        madde_basligi: "Mazeret Sınavları",
        tam_metin: "(1) Haklı ve geçerli mazereti olan öğrenciler 5 iş günü içinde başvurur.",
        fikralar: [
            {{
                "fikra_no": "1",
                "metin": "Haklı ve geçerli mazereti olan öğrenciler 5 iş günü içinde başvurur.",
                "bentler": []
            }}
        ],
        embedding: {json.dumps(dummy_embedding)}
    }};

    CREATE madde:test_madde_2 CONTENT {{
        mevzuat_id: mevzuat:test_yonetmelik,
        bolum: "DÖRDÜNCÜ BÖLÜM - Çeşitli ve Son Hükümler",
        madde_no: "Madde 22",
        madde_basligi: "Mazeret Başvuru Usulü",
        tam_metin: "(1) Bu Yönetmeliğin 15 inci maddesinde belirtilen süreler içinde dekanlığa başvurulur.",
        fikralar: [
            {{
                "fikra_no": "1",
                "metin": "Bu Yönetmeliğin 15 inci maddesinde belirtilen süreler içinde dekanlığa başvurulur.",
                "bentler": []
            }}
        ],
        embedding: {json.dumps(dummy_embedding)}
    }};

    RELATE madde:test_madde_2->atif_yapar->madde:test_madde_1 CONTENT {{
        iliski_tipi: "SURE_VEYA_SAYI_BAGLAR",
        atif_metni: "Bu Yönetmeliğin 15 inci maddesinde belirtilen süreler içinde dekanlığa başvurulur.",
        fikra_no: "1"
    }};
    """
    insert_res = execute_surql(insert_sql)
    for idx, res in enumerate(insert_res, start=1):
        if res.get("status") != "OK":
            raise RuntimeError(f"Yazma hatası (Sorgu #{idx}): {res}")
    print("[2/5] Sahte Mevzuat, 2 Madde (768-dim vektörlü) ve Graf İlişkisi (RELATE) Eklendi.")

    # 4. Eklenen Kayıtları SELECT ile Geri Okuma
    select_sql = """
    SELECT id, ad, norm_turu, norm_seviyesi, yururluk_tarihi FROM mevzuat:test_yonetmelik;
    SELECT id, mevzuat_id, bolum, madde_no, madde_basligi, tam_metin, array::len(embedding) AS embedding_boyutu FROM madde WHERE mevzuat_id = mevzuat:test_yonetmelik;
    SELECT id, in, out, iliski_tipi, atif_metni, fikra_no, out.madde_no AS hedef_madde_no FROM atif_yapar;
    """
    select_res = execute_surql(select_sql)

    mevzuat_rows = select_res[0].get("result", [])
    madde_rows = select_res[1].get("result", [])
    edge_rows = select_res[2].get("result", [])

    print("\n[3/5] SELECT İle Okunan Mevzuat Kaydı:")
    print(json.dumps(mevzuat_rows, ensure_ascii=False, indent=2))

    print("\n[4/5] SELECT İle Okunan Madde Kayıtları:")
    print(json.dumps(madde_rows, ensure_ascii=False, indent=2))

    print("\n[5/5] SELECT İle Okunan Graf Kenarı (atif_yapar):")
    print(json.dumps(edge_rows, ensure_ascii=False, indent=2))

    # 5. Test sonrası veritabanını temiz bırak
    execute_surql(cleanup_sql)
    print("\n[TEMİZLİK] Test kayıtları silindi, veritabanı yarınki veri yüklemesi için temiz bırakıldı.")
    print("=" * 72)
    print("TÜM BAĞLANTI VE OKUMA/YAZMA TESTLERİ BAŞARIYLA TAMAMLANDI!")
    print("=" * 72)


if __name__ == "__main__":
    run_connection_test()
