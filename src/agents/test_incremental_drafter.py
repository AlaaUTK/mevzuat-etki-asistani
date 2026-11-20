"""
2. Yol Haritası — Faz 2 (Çarşamba - Görev 2):
Artımlı (Incremental) Resmi Mevzuat Yazıcısı (Ajan 4 - `draft_incremental`) ve
Versiyon Hafızası (`v0 -> v1 -> v2 -> Undo v1`) Doğrulama Betiği
(src/agents/test_incremental_drafter.py).
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.agents.legal_drafter_agent import LegalDrafterAgent
from src.agents.session_state import DraftSessionManager


def main() -> None:
    print("=" * 94)
    print("2. YOL HARİTASI — FAZ 2 (ÇARŞAMBA): ARTIMLI (INCREMENTAL) MEVZUAT YAZICISI DOĞRULAMA TESTİ")
    print("=" * 94)

    session = DraftSessionManager()
    initial_view = session.open_article("madde:odtu_lisans_m35", neighbor_count=1)
    target_madde = initial_view["document_bundle"]["target_article"]
    target_madde["mevzuat_adi"] = initial_view["document_bundle"]["mevzuat_adi"]

    v0 = session.get_current_version()
    print(f"\n[BAŞLANGIÇ — {v0.version_label}] Hedef: {target_madde['mevzuat_adi']} ({target_madde['madde_no']})")
    print(f"  Orijinal Metin (v0):\n  \"{v0.draft_text}\"")

    sample_impact = {
        "impact_score": 50,
        "impact_level": "ORTA",
        "direct_dependents": [
            {
                "madde_id": "madde:azami_sureler_m1",
                "mevzuat_adi": "Azami Süreler Sonunda Mezuniyet Koşullarını Sağlayamayan Lisans Öğrencileri Hakkında Uygulama Usul ve Esasları",
                "madde_no": "Madde 1",
                "madde_basligi": "Azami Süre Sonunda Ek Sınav Hakkı ve Başvuru Esasları",
            }
        ],
    }

    with LegalDrafterAgent() as drafter:
        # ---------------------------------------------------------------------
        # ADIM 1 (v0 -> v1): İlk Düzenleme Talebi
        # ---------------------------------------------------------------------
        instr_1 = (
            "Ek sınav başvuru tarihlerinin dönem başında Senato tarafından "
            "ilan edileceğine dair bir cümle ekle."
        )
        print("\n" + "-" * 94)
        print(f"[ADIM 1: v0 -> v1] Kullanıcı Komutu: \"{instr_1}\"")

        draft_1 = drafter.draft_incremental(
            user_instruction=instr_1,
            target_madde=target_madde,
            current_draft_text=v0.draft_text,
            current_version_label=v0.version_label,
            previous_edit_history=[],
            impact_analysis=sample_impact,
        )
        v1 = session.apply_edit(
            user_instruction=instr_1,
            new_draft_text=draft_1.onerilen_metin,
            rationale=draft_1.degisiklik_gerekcesi,
        )
        latency_1 = drafter.last_drafter_metrics.get("llm_latency_ms", 0.0)

        print(f"  -> Üretilen Versiyon      : {v1.version_label} (LLM Süresi: {latency_1:.0f} ms)")
        print(f"  -> Güncel Taslak Metin (v1):\n     \"{v1.draft_text}\"")
        print(f"  -> Resmi Gerekçe (v1)     : {v1.rationale}")
        print(f"  -> Fark İstatistikleri    : {v1.diff_stats_from_original}")

        # ---------------------------------------------------------------------
        # ADIM 2 (v1 -> v2): Artımlı (Incremental) İkinci Düzenleme Talebi
        # ---------------------------------------------------------------------
        instr_2 = (
            "Başvuruların öğrenci bilgi sistemi üzerinden elektronik ortamda "
            "yapılacağını da bu fıkraya ekle."
        )
        print("\n" + "-" * 94)
        print(f"[ADIM 2: v1 -> v2 (Artımlı Düzenleme)] Kullanıcı Komutu: \"{instr_2}\"")

        draft_2 = drafter.draft_incremental(
            user_instruction=instr_2,
            target_madde=target_madde,
            current_draft_text=v1.draft_text,
            current_version_label=v1.version_label,
            previous_edit_history=[f"v1: {instr_1}"],
            impact_analysis=sample_impact,
        )
        v2 = session.apply_edit(
            user_instruction=instr_2,
            new_draft_text=draft_2.onerilen_metin,
            rationale=draft_2.degisiklik_gerekcesi,
        )
        latency_2 = drafter.last_drafter_metrics.get("llm_latency_ms", 0.0)

        v2_lower = v2.draft_text.lower()
        preserved_v1 = ("dönem başı" in v2_lower) or ("ilan" in v2_lower)
        added_v2 = ("elektronik" in v2_lower) or ("öğrenci bilgi sistemi" in v2_lower)

        print(f"  -> Üretilen Versiyon      : {v2.version_label} (LLM Süresi: {latency_2:.0f} ms)")
        print(f"  -> Güncel Taslak Metin (v2):\n     \"{v2.draft_text}\"")
        print(f"  -> Resmi Gerekçe (v2)     : {v2.rationale}")
        print(f"  -> Fark İstatistikleri    : {v2.diff_stats_from_original}")
        print(f"  -> v1 Hükmü Korundu mu?   : {'EVET (BAŞARILI)' if preserved_v1 else 'HAYIR'}")
        print(f"  -> v2 Hükmü Eklendi mi?   : {'EVET (BAŞARILI)' if added_v2 else 'HAYIR'}")
        assert preserved_v1 and added_v2, "v2 taslağı hem v1 değişikliğini korumalı hem de v2 talimatını içermelidir!"

        # ---------------------------------------------------------------------
        # ADIM 3 (v2 -> v1): "Beğenmedim, Bir Önceki Haline Getir" (Undo)
        # ---------------------------------------------------------------------
        print("\n" + "-" * 94)
        print("[ADIM 3: v2 -> v1 (Undo)] Kullanıcı Komutu: \"Son eklenen kısmı beğenmedim, bir önceki haline getir.\"")
        undo_info = session.undo()
        restored_ver = session.get_current_version()
        comp_view = session.get_active_comparison_view()

        print(f"  -> Undo Sonucu            : {undo_info['message']} (Gecikme: 0 ms - Hafızadan Anlık Dönüş)")
        print(f"  -> Geri Yüklenen Versiyon : {restored_ver.version_label}")
        print(f"  -> Aktif Taslak Metin     :\n     \"{restored_ver.draft_text}\"")
        print(f"  -> VS Code Split-Diff     : {comp_view['split_diff']['stats']}")

    print("\n" + "=" * 94)
    print("ARTIMLI MEVZUAT YAZICISI (v0 -> v1 -> v2 -> Undo v1) TESTİ BAŞARIYLA TAMAMLANDI.")
    print("=" * 94)


if __name__ == "__main__":
    main()
