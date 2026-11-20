"""
2. Yol Haritası — Faz 2 (Salı - Görev 3):
Çok Turlu (Multi-Turn) ve Oturum Hafızalı Niyet Çözümleyici (Ajan 1) Doğrulama Betiği
(src/agents/test_multiturn_intent.py).

Senaryo Akışı:
  - TUR 1 (Oturum Boş -> Yeni Madde Açma):
    "Lisans yönetmeliğinin 35. maddesine ek sınav başvuru tarihlerinin dönem başında ilan edileceğine dair bir cümle eklemek istiyoruz."
    Beklenen: `YENI_MADDE_AC_VE_DUZENLE` | `target_madde_id="madde:odtu_lisans_m35"` | `requires_db_retrieval=True`

  - TUR 2 (Aktif Madde: madde:odtu_lisans_m35, v1 -> Taslak Üzerinde Devam Eden Düzenleme):
    "Başvuruların öğrenci bilgi sistemi üzerinden elektronik ortamda alınacağını da bu fıkraya ekle."
    Beklenen: `AKTIF_TASLAGI_REVIZE_ET` | `target_madde_id="madde:odtu_lisans_m35"` | `requires_db_retrieval=False`

  - TUR 3 (Aktif Madde: madde:odtu_lisans_m35, v2 -> Beğenmeyip Bir Önceki Haline Dönme / Undo):
    "Bu elektronik ortam kısmını beğenmedim, bir önceki düzenlediğimiz hale getir."
    Beklenen: `GERI_AL_UNDO` | `target_madde_id="madde:odtu_lisans_m35"` | `requires_db_retrieval=False`

  - TUR 4 (Aktif Madde: madde:odtu_lisans_m35, v1 -> Onaylayıp Etkilenen Alt Maddelere Geçme / Domino):
    "Tamam bu düzenlemeyi beğendim, şimdi etkilenen diğer maddeleri de bu düzenlemeye göre düzelt."
    Beklenen: `DOMINO_ETKILENENLERE_GEC` | `target_madde_id="madde:odtu_lisans_m35"` | `requires_db_retrieval=False`
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.agents.intent_locator_agent import IntentLocatorAgent
from src.agents.schemas import SessionTurnIntentType


def main() -> None:
    print("=" * 92)
    print("2. YOL HARİTASI — FAZ 2 (SALI): ÇOK TURLU (MULTI-TURN) NİYET ÇÖZÜMLEYİCİ DOĞRULAMA TESTİ")
    print("=" * 92)

    turns = [
        {
            "turn_no": 1,
            "title": "TUR 1 — İlk Sorgu: Yeni Madde Seçimi ve Düzenleme Başlatma",
            "active_madde_id": None,
            "active_version_label": "v0 (Orijinal)",
            "recent_instructions": [],
            "user_text": (
                "Lisans yönetmeliğinin 35. maddesine ek sınav başvuru tarihlerinin "
                "dönem başında ilan edileceğine dair bir cümle eklemek istiyoruz."
            ),
            "expected_intent": SessionTurnIntentType.YENI_MADDE_AC_VE_DUZENLE,
        },
        {
            "turn_no": 2,
            "title": "TUR 2 — Ara Düzenleme: Aktif Taslağın (v1) Üzerine Yeni Hüküm Ekleme",
            "active_madde_id": "madde:odtu_lisans_m35",
            "active_version_label": "v1",
            "recent_instructions": [
                "v1: Ek sınav başvuru tarihlerinin dönem başında ilan edileceği eklendi."
            ],
            "user_text": (
                "Başvuruların öğrenci bilgi sistemi üzerinden elektronik ortamda "
                "alınacağını da bu fıkraya ekle."
            ),
            "expected_intent": SessionTurnIntentType.AKTIF_TASLAGI_REVIZE_ET,
        },
        {
            "turn_no": 3,
            "title": "TUR 3 — Geri Alma (Undo): Son Değişikliği Beğenmeyip Önceki Versiyona (v1) Dönme",
            "active_madde_id": "madde:odtu_lisans_m35",
            "active_version_label": "v2",
            "recent_instructions": [
                "v1: Ek sınav başvuru tarihlerinin dönem başında ilan edileceği eklendi.",
                "v2: Başvuruların öğrenci bilgi sistemi üzerinden elektronik ortamda alınacağı eklendi.",
            ],
            "user_text": "Bu elektronik ortam kısmını beğenmedim, bir önceki düzenlediğimiz hale getir.",
            "expected_intent": SessionTurnIntentType.GERI_AL_UNDO,
        },
        {
            "turn_no": 4,
            "title": "TUR 4 — Domino Geçişi: Düzenlemeyi Onaylayıp Etkilenen Alt Maddelere Geçme",
            "active_madde_id": "madde:odtu_lisans_m35",
            "active_version_label": "v1",
            "recent_instructions": [
                "v1: Ek sınav başvuru tarihlerinin dönem başında ilan edileceği eklendi."
            ],
            "user_text": (
                "Tamam bu düzenlemeyi beğendim, şimdi etkilenen diğer maddeleri de "
                "bu düzenlemeye göre düzelt."
            ),
            "expected_intent": SessionTurnIntentType.DOMINO_ETKILENENLERE_GEC,
        },
    ]

    with IntentLocatorAgent() as agent:
        for t in turns:
            print(f"\n[{t['title']}]")
            print(f"  Oturum Durumu      : aktif_madde={t['active_madde_id']} | versiyon={t['active_version_label']}")
            print(f"  Kullanıcı Mesajı   : \"{t['user_text']}\"")

            res = agent.classify_turn(
                user_text=t["user_text"],
                active_madde_id=t["active_madde_id"],
                active_version_label=t["active_version_label"],
                recent_instructions=t["recent_instructions"],
            )
            latency_ms = agent.last_diagnostics.get("llm_latency_ms", 0.0)
            passed = res.turn_intent == t["expected_intent"]

            print(f"  -> Tespit Edilen Niyet (`turn_intent`)     : {res.turn_intent.value}")
            print(f"  -> Çözümlenen Hedef Madde (`target_id`)    : {res.target_madde_id}")
            print(f"  -> Yeni DB Araması Gerekli mi?             : {res.requires_db_retrieval}")
            print(f"  -> Teknik Talimat Özeti                    : {res.kullanici_talimati_ozeti}")
            print(f"  -> Güven Skoru / LLM Süresi                : {res.confidence_score:.2f} | {latency_ms:.0f} ms")
            print(f"  -> Doğrulama Durumu                        : {'BAŞARILI' if passed else 'BAŞARISIZ'}")
            assert passed, f"Beklenen {t['expected_intent']}, gelen {res.turn_intent}"

    print("\n" + "=" * 92)
    print("TÜM ÇOK TURLU DİYALOG NİYET TESTLERİ (4 / 4) BAŞARIYLA DOĞRULANDI.")
    print("=" * 92)


if __name__ == "__main__":
    main()
