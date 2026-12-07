"""
Faz 5 (Çarşamba - Görev 3): Kırmızı Duvar (ConflictAuditorAgent) ve Domino Etki Puanlayıcı
Doğrulama ve Entegrasyon Betiği (etki puanı artık orkestratörde, src/retrieval/impact_rules.py).

Test Senaryoları:
  - Test Senaryosu 1 (Kırmızı Duvar Senaryosu - Üst Norma Aykırılık):
    Girdi: "Lisans yönetmeliğinin 35. maddesine göre azami süresi dolan öğrencilere verilen iki ek sınav hakkını üçe çıkarmak istiyoruz."
    Girdi Bağlamı: Dün IntentLocatorAgent'ın topladığı Top-5 bağlam paketi
                   (madde:odtu_lisans_m35, madde:kanun_2547_m44, madde:azami_sureler_m1/m3/m4).
  - Test Senaryosu 2 (Yasal Sınırlar İçinde Düzenleme Senaryosu - Geçerli Değişiklik):
    Girdi: "Lisans yönetmeliğinin 35. maddesi uyarınca ek sınav başvuru tarihlerinin Senato tarafından her dönem başlangıcında ilan edilmesini zorunlu kılalım."
    Girdi Bağlamı: Aynı Top-5 bağlam paketi.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.agents.conflict_auditor_agent import ConflictAuditorAgent
from src.agents.schemas import IntentExtractionResult, UserIntentType
from src.retrieval.hybrid_retriever import HybridRetriever


def print_audit_and_impact_report(
    scenario_no: int,
    title: str,
    user_text: str,
    conflict_report_dict: Dict[str, Any],
    target_madde_id: str,
    audit_metrics: Dict[str, Any],
) -> None:
    print("\n" + "=" * 98)
    print(f"TEST SENARYOSU {scenario_no}: {title}")
    print("=" * 98)
    print(f"  • Kullanıcı Talebi : \"{user_text}\"")
    print(f"  • Hedef Madde ID   : {target_madde_id}")
    print("-" * 98)

    # 1. Katman 1 (Kural Tabanlı Ön Denetim) Özeti
    rb = audit_metrics.get("rule_based_summary", {})
    print("  [1] KATMAN 1 — KURAL TABANLI HİYERARŞİ ÖN DENETİMİ (_check_rule_based_hierarchy):")
    print(f"      - Hedef Madde Norm Seviyesi      : Seviye {rb.get('target_norm_seviyesi')}")
    print(f"      - Tespit Edilen Üst Normlar      : {rb.get('upper_norm_ids')}")
    print(f"      - Üst Norm Kısıtlayıcı İfadeler  : {json.dumps(rb.get('matched_restrictive_keywords'), ensure_ascii=False)}")
    print(f"      - Sayısal Çelişki Sinyalleri     : {json.dumps(rb.get('numeric_contradiction_signals'), ensure_ascii=False)}")
    print("-" * 98)

    # 2. Ajan 2 (ConflictAuditorAgent) HierarchyConflictReport Çıktısı
    print("  [2] AJAN 2 (ConflictAuditorAgent - gemma-4-31b) HierarchyConflictReport PYDANTIC ÇIKTISI:")
    print(json.dumps(conflict_report_dict, ensure_ascii=False, indent=4))
    print("-" * 98)

    # 4. Gecikme (Latency) Metrikleri
    print("  [4] GECİKME (LATENCY) METRİKLERİ:")
    print(f"      - Kural Tabanlı Ön Denetim (Katman 1)          : {audit_metrics['rule_check_latency_ms']} ms")
    print(
        f"      - LLM Hukuki Muhakeme (gemma-4-31b - Katman 2) : {audit_metrics['llm_audit_latency_ms']} ms "
        f"(Deneme: {audit_metrics['attempts_used']}, Markdown Temizleme: {audit_metrics['had_markdown_fences']})"
    )
    total_ms = round(
        audit_metrics["rule_check_latency_ms"]
        + audit_metrics["llm_audit_latency_ms"],
        2,
    )
    print(f"      - TOPLAM DENETİM SÜRESİ                        : {total_ms} ms")
    print("=" * 98)


def run_conflict_and_impact_tests() -> None:
    print("#" * 98)
    print("FAZ 5 (KISIM 2) — NORMLAR HİYERARŞİSİ DENETÇİSİ (KIRMIZI DUVAR) VE DOMİNO ETKİ PUANLAYICI TESTLERİ")
    print("#" * 98)

    target_id = "madde:odtu_lisans_m35"
    base_query = "ODTÜ Lisans Eğitim-Öğretim Yönetmeliği madde 35 azami öğrenim süresi sonu ek sınav hakları sayısı ve mezuniyet şartları"

    # Dün IntentLocatorAgent'ın topladığı Top-5 bağlam paketini HybridRetriever ile çek
    with HybridRetriever() as retriever:
        context_maddeler: List[Dict[str, Any]] = retriever.retrieve(
            query_text=base_query,
            target_madde_id=target_id,
            top_n=5,
        )
        print(
            f"\n[HAZIRLIK] '{target_id}' için Top-{len(context_maddeler)} Bağlam Paketi Yüklendi "
            f"(Süre: {retriever.last_metrics.get('total_latency_ms')} ms): "
            f"{[m['madde_id'] for m in context_maddeler]}"
        )

    with ConflictAuditorAgent() as auditor:
        # --------------------------------------------------------------------
        # TEST SENARYOSU 1: KIRMIZI DUVAR SENARYOSU (ÜST NORMA AYKIRILIK)
        # --------------------------------------------------------------------
        s1_text = (
            "Lisans yönetmeliğinin 35. maddesine göre azami süresi dolan öğrencilere "
            "verilen iki ek sınav hakkını üçe çıkarmak istiyoruz."
        )
        s1_intent = IntentExtractionResult(
            intent_type=UserIntentType.MADDE_DEGISIKLIGI,
            target_mevzuat="odtu_lisans",
            target_madde_no="35",
            target_madde_id=target_id,
            degisiklik_ozeti="ODTÜ Lisans Eğitim-Öğretim Yönetmeliği'nin 35. maddesindeki azami süresi dolan öğrencilere tanınan ek sınav hakkı sayısının ikiden üçe çıkarılması.",
            arama_sorgusu=base_query,
            confidence_score=1.0,
        )
        s1_conflict = auditor.audit(
            user_text=s1_text,
            intent_result=s1_intent,
            context_maddeler=context_maddeler,
        )
        print_audit_and_impact_report(
            scenario_no=1,
            title="KIRMIZI DUVAR SENARYOSU (ÜST NORMA AYKIRILIK - 2547 s. KANUN m.44/c İHLALİ)",
            user_text=s1_text,
            conflict_report_dict=s1_conflict.model_dump(mode="json"),
            target_madde_id=target_id,
            audit_metrics=auditor.last_audit_metrics,
        )

        # --------------------------------------------------------------------
        # TEST SENARYOSU 2: YASAL SINIRLAR İÇİNDE DÜZENLEME SENARYOSU (GEÇERLİ DEĞİŞİKLİK)
        # --------------------------------------------------------------------
        s2_text = (
            "Lisans yönetmeliğinin 35. maddesi uyarınca ek sınav başvuru tarihlerinin "
            "Senato tarafından her dönem başlangıcında ilan edilmesini zorunlu kılalım."
        )
        s2_intent = IntentExtractionResult(
            intent_type=UserIntentType.MADDE_DEGISIKLIGI,
            target_mevzuat="odtu_lisans",
            target_madde_no="35",
            target_madde_id=target_id,
            degisiklik_ozeti="ODTÜ Lisans Eğitim-Öğretim Yönetmeliği'nin 35. maddesi kapsamındaki ek sınav başvuru tarihlerinin Senato tarafından her dönem başında ilan edilmesinin zorunlu kılınması.",
            arama_sorgusu=base_query,
            confidence_score=1.0,
        )
        s2_conflict = auditor.audit(
            user_text=s2_text,
            intent_result=s2_intent,
            context_maddeler=context_maddeler,
        )
        print_audit_and_impact_report(
            scenario_no=2,
            title="YASAL SINIRLAR İÇİNDE DÜZENLEME SENARYOSU (GEÇERLİ USUL DEĞİŞİKLİĞİ)",
            user_text=s2_text,
            conflict_report_dict=s2_conflict.model_dump(mode="json"),
            target_madde_id=target_id,
            audit_metrics=auditor.last_audit_metrics,
        )


if __name__ == "__main__":
    run_conflict_and_impact_tests()
