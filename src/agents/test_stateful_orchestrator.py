"""
2. Yol Haritası — Faz 2 (Perşembe Görev 3):
Durum Bilgili (Stateful) ve Çok Turlu Orkestratör Doğrulama Betiği
(src/agents/test_stateful_orchestrator.py).

Test Edilen 4 Turlu Canlı Senaryo:
  - TUR 1: Madde 35'i aç ve dönem başında başvuru ilanı ekle -> `v1` oluşur (`DRAFT_UPDATED`).
  - TUR 2: Öğrenci bilgi sistemi üzerinden elektronik başvuru ekle -> `v1` üzerine işlenir, `v2` oluşur (`DRAFT_UPDATED`).
  - TUR 3: "Bu elektronik ortam kısmını beğenmedim, bir önceki haline getir" -> Hafızadan `v1`'e geri döner (`UNDO_RESTORED`).
  - TUR 4: "Ayrıca verilen iki ek sınav hakkını üçe çıkaralım" -> `BLOKLAYICI_KIRMIZI_DUVAR` devreye girer (`RED_WALL_BLOCKED`),
    sağdaki geçerli `v1` taslağı BOZULMADAN korunur ve alt konsol için uyarı + Ajan 3 tavsiyeleri döner.
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.agents.stateful_orchestrator import StatefulMevzuatOrchestrator


def main() -> None:
    print("=" * 96)
    print("2. YOL HARİTASI — FAZ 2 (PERŞEMBE): HAFIZALI ORKESTRATÖR (STATEFUL ORCHESTRATOR) 4 TURLU TEST")
    print("=" * 96)

    with StatefulMevzuatOrchestrator() as orchestrator:
        # ---------------------------------------------------------------------
        # TUR 1: Yeni Madde Açma ve İlk Düzenleme (v0 -> v1)
        # ---------------------------------------------------------------------
        msg_1 = (
            "Lisans yönetmeliğinin 35. maddesine ek sınav başvuru tarihlerinin "
            "dönem başında ilan edileceğine dair bir cümle eklemek istiyoruz."
        )
        print(f"\n[TUR 1] Kullanıcı: \"{msg_1}\"")
        res_1 = orchestrator.process_turn(msg_1)
        cv_1 = res_1["comparison_view"]
        ver_1 = cv_1["current_version"]

        print(f"  -> Aksiyon (`turn_action`) : {res_1['turn_action']}")
        print(f"  -> Sistem Durum Mesajı     : {res_1['status_message']}")
        print(f"  -> Aktif Madde & Versiyon  : {cv_1['madde_id']} | {ver_1.version_label}")
        print(f"  -> Güncel Taslak (v1)      : \"{ver_1.draft_text}\"")
        print(f"  -> Domino Etki Skoru       : {res_1['impact_analysis'].get('impact_score')}/100 ({res_1['impact_analysis'].get('risk_level')})")
        assert res_1["turn_action"] == "DRAFT_UPDATED" and ver_1.version_label == "v1"

        # ---------------------------------------------------------------------
        # TUR 2: Aktif Taslak Üzerine Artımlı Düzenleme (v1 -> v2)
        # ---------------------------------------------------------------------
        msg_2 = "Başvuruların öğrenci bilgi sistemi üzerinden elektronik ortamda yapılacağını da bu fıkraya ekle."
        print("\n" + "-" * 96)
        print(f"[TUR 2] Kullanıcı: \"{msg_2}\"")
        res_2 = orchestrator.process_turn(msg_2)
        cv_2 = res_2["comparison_view"]
        ver_2 = cv_2["current_version"]

        print(f"  -> Aksiyon (`turn_action`) : {res_2['turn_action']}")
        print(f"  -> Sistem Durum Mesajı     : {res_2['status_message']}")
        print(f"  -> Aktif Madde & Versiyon  : {cv_2['madde_id']} | {ver_2.version_label}")
        print(f"  -> Güncel Taslak (v2)      : \"{ver_2.draft_text}\"")
        assert res_2["turn_action"] == "DRAFT_UPDATED" and ver_2.version_label == "v2"

        # ---------------------------------------------------------------------
        # TUR 3: Beğenmedim Bir Önceki Haline Getir (v2 -> v1 Undo)
        # ---------------------------------------------------------------------
        msg_3 = "Bu elektronik ortam kısmını beğenmedim, bir önceki düzenlediğimiz hale getir."
        print("\n" + "-" * 96)
        print(f"[TUR 3] Kullanıcı: \"{msg_3}\"")
        res_3 = orchestrator.process_turn(msg_3)
        cv_3 = res_3["comparison_view"]
        ver_3 = cv_3["current_version"]

        print(f"  -> Aksiyon (`turn_action`) : {res_3['turn_action']}")
        print(f"  -> Sistem Durum Mesajı     : {res_3['status_message']}")
        print(f"  -> Geri Yüklenen Versiyon  : {ver_3.version_label}")
        print(f"  -> Korunan Taslak Metin    : \"{ver_3.draft_text}\"")
        assert res_3["turn_action"] == "UNDO_RESTORED" and ver_3.version_label == "v1"

        # ---------------------------------------------------------------------
        # TUR 4: Ara Adımda Üst Norm İhlali Denemesi (Kırmızı Duvar & Taslak Koruma)
        # ---------------------------------------------------------------------
        msg_4 = "Ayrıca azami süresi dolan öğrencilere verilen iki ek sınav hakkını üçe çıkaralım."
        print("\n" + "-" * 96)
        print(f"[TUR 4] Kullanıcı: \"{msg_4}\"")
        res_4 = orchestrator.process_turn(msg_4)
        cv_4 = res_4["comparison_view"]
        ver_4 = cv_4["current_version"]
        conflict_4 = res_4["conflict_report"] or {}
        advisor_4 = res_4["advisor_response"] or {}

        print(f"  -> Aksiyon (`turn_action`) : {res_4['turn_action']}")
        print(f"  -> Alt Konsol Uyarı Mesajı : {res_4['status_message']}")
        print(f"  -> İhlal Edilen Üst Norm   : {conflict_4.get('ihlal_edilen_ust_norm_id')}")
        print(f"  -> Sağdaki Taslak Bozuldu mu?: HAYIR — Aktif Versiyon Hala '{ver_4.version_label}'")
        print(f"  -> Korunan Geçerli Taslak  : \"{ver_4.draft_text}\"")
        print(f"  -> Ajan 3 Engel Özeti      : {advisor_4.get('durum_ozeti')}")
        assert res_4["turn_action"] == "RED_WALL_BLOCKED" and ver_4.version_label == "v1"

    print("\n" + "=" * 96)
    print("HAFIZALI ORKESTRATÖR 4 TURLU DİYALOG VE KIRMIZI DUVAR KORUMA TESTİ BAŞARIYLA TAMAMLANDI.")
    print("=" * 96)


if __name__ == "__main__":
    main()
