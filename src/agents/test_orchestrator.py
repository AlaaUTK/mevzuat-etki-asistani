"""
Faz 5 (Perşembe - Görev 5): Uçtan Uca Copilot Orkestratörü (MevzuatCopilotOrchestrator)
Doğrulama ve Entegrasyon Test Betiği.

Test Senaryoları:
  - Test 1 (Kırmızı Duvar & Müzakereci Danışman Senaryosu):
    Girdi: "Lisans yönetmeliğinin 35. maddesine göre azami süresi dolan öğrencilere verilen iki ek sınav hakkını üçe çıkarmak istiyoruz."
    Beklenti: Kırmızı Duvara (BLOKLAYICI_KIRMIZI_DUVAR) takılmalı, Ajan 3 (InteractiveAdvisorAgent)
              devreye girip uygulanabilir alternatifler (AdvisorResponse) üretmeli.
  - Test 2 (Onaylanan Düzenleme & Resmi Mevzuat Yazıcısı + Görsel Diff + 3 Sütunlu Word Cetveli):
    Girdi: "Lisans yönetmeliğinin 35. maddesi uyarınca ek sınav başvuru tarihlerinin Senato tarafından her dönem başlangıcında ilan edilmesini zorunlu kılalım."
    Beklenti: Onaylanmalı (YOK), Ajan 4 (LegalDrafterAgent) resmi taslağı (DraftOutput) yazmalı,
              kelime bazlı HTML Diff oluşmalı ve 3 sütunlu resmi .docx cetveli üretilmeli.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.agents.orchestrator import MevzuatCopilotOrchestrator


def print_orchestrator_result(test_no: int, title: str, result: Dict[str, Any]) -> None:
    intent = result["intent_dict"]
    conflict = result["conflict_report_dict"]
    impact = result["impact_analysis"]
    metrics = result["metrics"]

    print("\n" + "=" * 100)
    print(f"TEST {test_no}: {title}")
    print("=" * 100)
    print(f"  • Kullanıcı Girdisi    : \"{result['user_prompt']}\"")
    print(f"  • Seçilen Dallanma Yolu: {result['branch_taken']}")
    print("-" * 100)

    print("  [ADIM 1] AJAN 1 (IntentLocatorAgent) + HİBRİT RETRIEVER ÖZETİ:")
    print(
        f"      - Niyet Türü: {intent['intent_type']} | Hedef Madde ID: {intent['target_madde_id']} | "
        f"Güven: {intent['confidence_score']}"
    )
    print(
        f"      - Toplanan Top-5 Bağlam: {[c['madde_id'] for c in result['context_articles']]}"
    )
    print("-" * 100)

    print("  [ADIM 2] AJAN 2 (ConflictAuditorAgent) & DOMİNO ETKİ PUANLAYICI (ImpactScorer):")
    print(
        f"      - Çelişki Durumu: is_conflict={conflict['is_conflict']} | "
        f"Seviye={conflict['conflict_level']} | İhlal Edilen Üst Norm={conflict['ihlal_edilen_ust_norm_id']}"
    )
    print(f"      - Denetçi Gerekçesi: {conflict['gerekce']}")
    print(
        f"      - Domino Etki Skoru: {impact['impact_score']}/100 ({impact['impact_level']}) | "
        f"Doğrudan Etkilenen Madde Sayısı: {len(impact['direct_dependents'])}"
    )
    print("-" * 100)

    if result["advisor_response_dict"]:
        print("  [ADIM 3 - KIRMIZI DUVAR DALI] AJAN 3 (InteractiveAdvisorAgent) AdvisorResponse ÇIKTISI:")
        print(json.dumps(result["advisor_response_dict"], ensure_ascii=False, indent=4))
    elif result["draft_output_dict"]:
        print("  [ADIM 3 - ONAY VE YAZIM DALI] AJAN 4 (LegalDrafterAgent) DraftOutput ÇIKTISI:")
        print(json.dumps(result["draft_output_dict"], ensure_ascii=False, indent=4))
        print("-" * 100)
        print("  [ADIM 4] KELİME BAZLI GÖRSEL HTML DIFF (diff_engine.generate_html_diff):")
        print(f"      - Kelime İstatistikleri: {result['diff_stats']}")
        print(f"      - Üretilen HTML Diff   :\n{result['html_diff']}")
        print("-" * 100)
        print("  [ADIM 5] 3 SÜTUNLU RESMİ WORD (.DOCX) DEĞİŞİKLİK CETVELİ (docx_exporter):")
        docx_file = Path(result["docx_path"])
        print(f"      - Kaydedilen .docx Yolu: {docx_file}")
        print(f"      - Dosya Boyutu         : {docx_file.stat().st_size if docx_file.exists() else 0} byte")

    print("-" * 100)
    print("  [PERFORMANS / GECİKME (LATENCY) DAĞILIMI]:")
    print(
        f"      - Ajan 1 (LLM)={metrics['intent_llm_latency_ms']} ms | "
        f"Hibrit Retriever={metrics['retriever_latency_ms']} ms | "
        f"Domino Graf={metrics['impact_graph_latency_ms']} ms | "
        f"Ajan 2 (Denetçi LLM)={metrics['auditor_llm_latency_ms']} ms | "
        f"Ajan 3/4 + Araçlar={metrics['stage3_agent_and_tools_latency_ms']} ms\n"
        f"      - UÇTAN UCA BORU HATTI SÜRESİ: {metrics['total_pipeline_latency_ms']} ms"
    )
    print("=" * 100)


def run_orchestrator_tests() -> None:
    print("#" * 100)
    print("FAZ 5 (KISIM 3) — UÇTAN UCA COPILOT ORKESTRATÖRÜ (AJAN 1 -> AJAN 2 -> AJAN 3 / AJAN 4 + DIFF + DOCX)")
    print("#" * 100)

    with MevzuatCopilotOrchestrator() as copilot:
        # --------------------------------------------------------------------
        # TEST 1: KIRMIZI DUVAR & MÜZAKERECİ DANIŞMAN (AJAN 3)
        # --------------------------------------------------------------------
        prompt_1 = (
            "Lisans yönetmeliğinin 35. maddesine göre azami süresi dolan öğrencilere "
            "verilen iki ek sınav hakkını üçe çıkarmak istiyoruz."
        )
        res_1 = copilot.run(user_prompt=prompt_1, top_n=5)
        print_orchestrator_result(
            test_no=1,
            title="EK SINAV HAKKINI 2'DEN 3'E ÇIKARMA TALEBİ (KIRMIZI DUVAR -> AJAN 3 DANIŞMAN)",
            result=res_1,
        )

        # --------------------------------------------------------------------
        # TEST 2: ONAYLANAN DÜZENLEME -> AJAN 4 TASLAK + HTML DIFF + .DOCX CETVELİ
        # --------------------------------------------------------------------
        prompt_2 = (
            "Lisans yönetmeliğinin 35. maddesi uyarınca ek sınav başvuru tarihlerinin "
            "Senato tarafından her dönem başlangıcında ilan edilmesini zorunlu kılalım."
        )
        res_2 = copilot.run(user_prompt=prompt_2, top_n=5)
        print_orchestrator_result(
            test_no=2,
            title="BAŞVURU TARİHLERİNİN DÖNEM BAŞINDA İLANI TALEBİ (ONAY -> AJAN 4 YAZICI + DIFF + DOCX)",
            result=res_2,
        )


if __name__ == "__main__":
    run_orchestrator_tests()
