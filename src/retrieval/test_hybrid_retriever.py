"""
Faz 4 (Pazartesi - Görev 3): HybridRetriever Doğrulama ve Entegrasyon Test Betiği.

Test Senaryoları:
  - Test Senaryosu 1 (Serbest Metin Anlamsal + Graf Genişletmeli Arama):
    Sorgu: "Öğrenci sağlık raporu aldığında azami öğrenim süresi işler mi?"
  - Test Senaryosu 2 (Hedef Madde Destekli Graf + Vektör Hibrit Arama):
    Hedef Madde: madde:odtu_lisans_m35
    Sorgu: "Azami süre sonunda ek sınav hakları ve ilişiğin kesilmesi"
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.retrieval.hybrid_retriever import HybridRetriever


def print_scenario_results(
    scenario_title: str,
    results: List[Dict[str, Any]],
    metrics: Dict[str, Any],
) -> None:
    print("\n" + "=" * 92)
    print(scenario_title)
    print("=" * 92)
    print(f"  • Sorgu Metni            : \"{metrics.get('query_text')}\"")
    print(f"  • Hedef Madde Parametresi: {metrics.get('target_madde_id') or 'Yok (Serbest Metin Modu)'}")
    print(
        f"  • Aday Havuzu Özeti      : Vektör Adayı={metrics.get('vector_candidate_count')} | "
        f"Graf Adayı={metrics.get('graph_candidate_count')} | "
        f"Tekilleştirilmiş Füzyon Havuzu={metrics.get('fused_unique_candidate_count')}"
    )
    print(
        f"  • Gecikme (Latency)      : Embedding={metrics.get('embedding_latency_ms')} ms | "
        f"SurrealDB Vektör={metrics.get('surreal_vector_latency_ms')} ms | "
        f"SurrealDB Graf={metrics.get('surreal_graph_latency_ms')} ms | "
        f"Qwen3 Reranker={metrics.get('rerank_latency_ms')} ms | "
        f"TOPLAM={metrics.get('total_latency_ms')} ms"
    )
    print("-" * 92)
    print(f"  DÖNEN TOP-{len(results)} BAĞLAM MADDESİ:")
    print("-" * 92)

    for rank, item in enumerate(results, start=1):
        print(
            f"  [{rank}] Madde ID     : {item['madde_id']} ({item['madde_no']} - {item['madde_basligi']})\n"
            f"      Mevzuat Adı  : {item['mevzuat_adi']} [Norm Seviyesi: {item['norm_seviyesi']} - {item['norm_turu']}]\n"
            f"      Skorlar      : Rerank Skoru={item['rerank_skoru']:.4f} | "
            f"Hibrit Skor={item['hibrit_skor']:.4f} | Vektör Skoru={item['vektor_skoru']:.4f}\n"
            f"      İlişki & Yön : İlişki Tipi={item['iliski_tipi']} | "
            f"Kaynak Katman={item['kaynak_katman']} ({item.get('graf_yonu', '')})\n"
            f"      Metin Özeti  : {item['tam_metin'][:210]}..."
        )
        print("-" * 92)


def run_all_tests() -> None:
    print("#" * 92)
    print("FAZ 4 — 3 KATMANLI HİBRİT RETRIEVER VE QWEN3 RERANKER ENTEGRASYON TESTLERİ")
    print("#" * 92)

    with HybridRetriever() as retriever:
        # --------------------------------------------------------------------
        # TEST SENARYOSU 1: Serbest Metin Anlamsal Arama
        # --------------------------------------------------------------------
        q1 = "Öğrenci sağlık raporu aldığında azami öğrenim süresi işler mi?"
        res1 = retriever.retrieve(query_text=q1, target_madde_id=None, top_n=5)
        print_scenario_results(
            "TEST SENARYOSU 1: SERBEST METİN ANLAMSAL + GRAF GENİŞLETMELİ HİBRİT ARAMA",
            res1,
            retriever.last_metrics,
        )

        # --------------------------------------------------------------------
        # TEST SENARYOSU 2: Hedef Madde Destekli Graf + Vektör Hibrit Arama
        # --------------------------------------------------------------------
        q2 = "Azami süre sonunda ek sınav hakları ve ilişiğin kesilmesi"
        target2 = "madde:odtu_lisans_m35"
        res2 = retriever.retrieve(query_text=q2, target_madde_id=target2, top_n=5)
        print_scenario_results(
            "TEST SENARYOSU 2: HEDEF MADDE DESTEKLİ (madde:odtu_lisans_m35) GRAF + VEKTÖR HİBRİT ARAMA",
            res2,
            retriever.last_metrics,
        )


if __name__ == "__main__":
    run_all_tests()
