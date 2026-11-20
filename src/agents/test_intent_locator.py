"""
Faz 5 (Salı - Görev 4): Niyet Analizi ve Madde Konumlandırıcı Ajan (IntentLocatorAgent)
Entegrasyon ve Doğrulama Betiği.

Test Senaryoları:
  - Senaryo 1 (Doğrudan Madde Değişikliği Talebi):
    Girdi: "Lisans yönetmeliğinin 35. maddesine göre azami süresi dolan öğrencilere verilen iki ek sınav hakkını üçe çıkarmak istiyoruz."
  - Senaryo 2 (Örtük / Genel Bilgi ve Danışma Talebi):
    Girdi: "Bir öğrenci sağlık raporu sunduğunda devamsızlık ve sınav hakları nasıl etkilenir?"
  - Senaryo 3 (Yeni Madde Ekleme Talebi):
    Girdi: "Öğrenci sağlık yönergesine psikolojik destek ve SRM sevk süreçleriyle ilgili yeni bir geçici hüküm ekleyelim."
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

from src.agents.intent_locator_agent import IntentLocatorAgent


def print_test_report(scenario_no: int, title: str, output: Dict[str, Any]) -> None:
    intent = output["intent"]
    intent_dict = output["intent_dict"]
    articles = output["context_articles"]
    metrics = output["metrics"]
    rb = metrics["retriever_breakdown"]
    diag = metrics["llm_diagnostics"]

    print("\n" + "=" * 96)
    print(f"SENARYO {scenario_no}: {title}")
    print("=" * 96)
    print(f"  • Kullanıcı Girdisi : \"{output['user_text']}\"")
    print("-" * 96)
    print("  [A] AJAN 1 (IntentLocatorAgent - gemma-4-31b) YAPISAL PYDANTIC / JSON ÇIKTISI:")
    print(json.dumps(intent_dict, ensure_ascii=False, indent=4))
    print("-" * 96)
    print("  [B] ÖZET ALAN KONTROLÜ:")
    print(f"      - intent_type      : {intent.intent_type.value}")
    print(f"      - target_mevzuat   : {intent.target_mevzuat}")
    print(f"      - target_madde_no  : {intent.target_madde_no}")
    print(f"      - target_madde_id  : {intent.target_madde_id}")
    print(f"      - degisiklik_ozeti : {intent.degisiklik_ozeti}")
    print(f"      - arama_sorgusu    : {intent.arama_sorgusu}")
    print(f"      - confidence_score : {intent.confidence_score}")
    print("-" * 96)
    print("  [C] GECİKME (LATENCY) DAĞILIMI VE TANI NOTLARI:")
    print(
        f"      - LLM Niyet Analizi (gemma-4-31b) : {metrics['llm_analysis_latency_ms']} ms "
        f"(Deneme Sayısı: {diag.get('attempts_used', 1)}, Markdown Temizleme: {diag.get('had_markdown_fences')})"
    )
    print(
        f"      - HybridRetriever Toplam Süre     : {metrics['retriever_total_latency_ms']} ms "
        f"[Embedding={rb['embedding_latency_ms']} ms | "
        f"SurrealDB Vektör={rb['surreal_vector_latency_ms']} ms | "
        f"SurrealDB Graf={rb['surreal_graph_latency_ms']} ms | "
        f"Qwen3 Reranker={rb['rerank_latency_ms']} ms]"
    )
    print(f"      - UÇTAN UCA TOPLAM SÜRE           : {metrics['end_to_end_latency_ms']} ms")
    if diag.get("cleaning_notes") or diag.get("id_reconciliation_notes"):
        print(
            f"      - Tanı / Temizleme Notları        : "
            f"{diag.get('cleaning_notes', []) + diag.get('id_reconciliation_notes', [])}"
        )
    print("-" * 96)
    print(f"  [D] TETİKLENEN HYBRID RETRIEVER TOP-{len(articles)} BAĞLAM PAKETİ:")
    for idx, art in enumerate(articles, start=1):
        print(
            f"      [{idx}] {art['madde_id']} ({art['madde_no']} - {art['madde_basligi']}) | "
            f"{art['mevzuat_adi']} [Seviye {art['norm_seviyesi']}]\n"
            f"          Rerank={art['rerank_skoru']:.4f} | Hibrit={art['hibrit_skor']:.4f} | "
            f"İlişki={art['iliski_tipi']} ({art['kaynak_katman']})"
        )
    print("=" * 96)


def run_intent_locator_tests() -> None:
    print("#" * 96)
    print("FAZ 5 (KISIM 1) — NİYET ANALİZİ VE MADDE KONUMLANDIRICI AJAN DOĞRULAMA TESTLERİ")
    print("#" * 96)

    scenarios = [
        (
            1,
            "DOĞRUDAN MADDE DEĞİŞİKLİĞİ TALEBİ",
            "Lisans yönetmeliğinin 35. maddesine göre azami süresi dolan öğrencilere verilen iki ek sınav hakkını üçe çıkarmak istiyoruz.",
        ),
        (
            2,
            "ÖRTÜK / GENEL BİLGİ VE DANIŞMA TALEBİ",
            "Bir öğrenci sağlık raporu sunduğunda devamsızlık ve sınav hakları nasıl etkilenir?",
        ),
        (
            3,
            "YENİ MADDE / GEÇİCİ HÜKÜM EKLEME TALEBİ",
            "Öğrenci sağlık yönergesine psikolojik destek ve SRM sevk süreçleriyle ilgili yeni bir geçici hüküm ekleyelim.",
        ),
    ]

    with IntentLocatorAgent() as agent:
        for sc_no, title, text in scenarios:
            res = agent.locate_and_retrieve(user_text=text, top_n=5)
            print_test_report(sc_no, title, res)


if __name__ == "__main__":
    run_intent_locator_tests()
