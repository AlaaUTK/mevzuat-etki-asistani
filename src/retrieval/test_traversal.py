"""
Adım 5: İlk Domino Etkisi ve Graf Gezinme (Graph Traversal) Test Betiği.

SurrealDB üzerinde tek bir SurrealQL sorgusuyla:
  - Merkez Madde (Örn: madde:odtu_lisans_m35 [Azami Süreler] ve madde:odtu_lisans_m42 [Sağlık İşleri])
  - Çıkan Oklar (->atif_yapar->): Maddenin dayandığı üst normlar (Kanun / YÖK Yönetmeliği) ve iç referanslar
  - Gelen Oklar (<-atif_yapar<-): Bu maddeye bağlı alt Senato Esasları, Yönergeler ve diğer maddeler (Domino Etkisi)
sorgulanır ve konsola raporlanır.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

import httpx
from dotenv import load_dotenv

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")

SURREALDB_URL = os.getenv("SURREALDB_URL", "http://localhost:8000").rstrip("/")
SURREALDB_USER = os.getenv("SURREALDB_USER", "root")
SURREALDB_PASS = os.getenv("SURREALDB_PASS", "root")
SURREALDB_NS = os.getenv("SURREALDB_NS", "mevzuat_ns")
SURREALDB_DB = os.getenv("SURREALDB_DB", "mevzuat_db")


def execute_surql(sql_query: str) -> List[Dict[str, Any]]:
    headers = {
        "Accept": "application/json",
        "surreal-ns": SURREALDB_NS,
        "surreal-db": SURREALDB_DB,
    }
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            f"{SURREALDB_URL}/sql",
            content=sql_query.encode("utf-8"),
            headers=headers,
            auth=(SURREALDB_USER, SURREALDB_PASS),
        )
        resp.raise_for_status()
        return resp.json()


def query_domino_traversal(target_madde_id: str) -> Dict[str, Any]:
    """
    Seçilen maddenin kendi bilgilerini, dışarı çıkan oklarını (->atif_yapar->)
    ve içeri gelen oklarını (<-atif_yapar<-) tek SurrealQL sorgusunda getirir.
    """
    surql = f"""
    SELECT
        id,
        madde_no,
        madde_basligi,
        bolum,
        tam_metin,
        mevzuat_id.ad AS mevzuat_adi,
        mevzuat_id.norm_turu AS norm_turu,
        mevzuat_id.norm_seviyesi AS norm_seviyesi,
        array::len(embedding) AS embedding_boyutu,
        ->atif_yapar.{{
            iliski_tipi,
            atif_metni,
            fikra_no,
            hedef_id: out.id,
            hedef_madde_no: out.madde_no,
            hedef_baslik: out.madde_basligi,
            hedef_mevzuat: out.mevzuat_id.ad,
            hedef_norm_seviyesi: out.mevzuat_id.norm_seviyesi
        }} AS cikan_oklar_ust_normlar,
        <-atif_yapar.{{
            iliski_tipi,
            atif_metni,
            fikra_no,
            kaynak_id: in.id,
            kaynak_madde_no: in.madde_no,
            kaynak_baslik: in.madde_basligi,
            kaynak_mevzuat: in.mevzuat_id.ad,
            kaynak_norm_seviyesi: in.mevzuat_id.norm_seviyesi
        }} AS gelen_oklar_domino_etkisi
    FROM {target_madde_id};
    """
    res = execute_surql(surql)
    rows = res[0].get("result", [])
    if not rows:
        raise LookupError(f"Madde bulunamadı: {target_madde_id}")
    return rows[0]


def print_traversal_report(data: Dict[str, Any]) -> None:
    print("\n" + "=" * 84)
    print(
        f"MERKEZ DÜĞÜM : {data['id']} ({data['madde_no']} - {data['madde_basligi']})"
    )
    print(
        f"MEVZUAT      : {data['mevzuat_adi']} [Norm Seviyesi: {data['norm_seviyesi']} - {data['norm_turu']}]"
    )
    print(f"BÖLÜM        : {data['bolum']} | Vektör Boyutu: {data['embedding_boyutu']}")
    print(f"TAM METİN    : {data['tam_metin']}")
    print("-" * 84)

    outgoing = data.get("cikan_oklar_ust_normlar", [])
    print(
        f"\n  [1] ÇIKAN OKLAR (->atif_yapar->) | Dayandığı Üst Normlar & Hedef Maddeler ({len(outgoing)} Adet):"
    )
    if not outgoing:
        print("      (Dışarı çıkan atıf bulunmuyor)")
    for idx, edge in enumerate(outgoing, start=1):
        print(
            f"      {idx}. [{edge['iliski_tipi']}] -> {edge['hedef_id']} "
            f"({edge['hedef_madde_no']} - {edge['hedef_baslik']})"
        )
        print(
            f"         • Hedef Mevzuat : {edge['hedef_mevzuat']} (Seviye {edge['hedef_norm_seviyesi']})"
        )
        print(f"         • Atıf Cümlesi  : \"{edge['atif_metni']}\"")

    incoming = data.get("gelen_oklar_domino_etkisi", [])
    print(
        f"\n  [2] GELEN OKLAR (<-atif_yapar<-) | Domino Etkisi Altındaki Bağlı Maddeler ({len(incoming)} Adet):"
    )
    if not incoming:
        print("      (İçeri gelen atıf bulunmuyor)")
    for idx, edge in enumerate(incoming, start=1):
        print(
            f"      {idx}. [{edge['iliski_tipi']}] <- {edge['kaynak_id']} "
            f"({edge['kaynak_madde_no']} - {edge['kaynak_baslik']})"
        )
        print(
            f"         • Kaynak Mevzuat: {edge['kaynak_mevzuat']} (Seviye {edge['kaynak_norm_seviyesi']})"
        )
        print(f"         • Atıf Cümlesi  : \"{edge['atif_metni']}\"")
    print("=" * 84)


def run_traversal_tests() -> None:
    print("#" * 84)
    print("SURREALDB GRAF GEZİNME (GRAPH TRAVERSAL) VE DOMİNO ETKİSİ TESTİ")
    print("#" * 84)

    for target_id in ["madde:odtu_lisans_m35", "madde:odtu_lisans_m42"]:
        result = query_domino_traversal(target_id)
        print_traversal_report(result)


if __name__ == "__main__":
    run_traversal_tests()
