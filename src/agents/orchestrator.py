"""
Faz 5 (Perşembe - Görev 5): Uçtan Uca Copilot Orkestratörü (MevzuatCopilotOrchestrator).

Tüm 4 uzman ajanı, 3 katmanlı Hibrit Retriever'ı, Domino Etki Puanlayıcıyı,
Kelime Bazlı Görsel Diff Motorunu ve 3 Sütunlu Resmi Word (.docx) Cetveli Üreticisini
tek bir boru hattında (pipeline) ve dallanma mantığında (branching logic) birleştirir.

Boru Hattı Akışı (MevzuatCopilotOrchestrator.run(user_prompt)):
  1. Adım (Ajan 1 - IntentLocatorAgent): Niyeti ve hedef maddeyi çöz, HybridRetriever ile Top-5 bağlamı topla.
  2. Adım (Ajan 2 - ConflictAuditorAgent & ImpactScorer): Kural tabanlı + LLM hiyerarşi denetimi yap, domino skorunu hesapla.
  3. Adım (Dallanma / Branching):
     - Eğer conflict_level == BLOKLAYICI_KIRMIZI_DUVAR ise:
       -> Ajan 3 (InteractiveAdvisorAgent) devreye girer; hukuki alternatifleri üretir.
          Pipeline burada durur ve danışmanlık raporu döner.
     - Eğer conflict_level in [YOK, UYARI_DUZENLEME_GEREKLI] ise:
       -> Ajan 4 (LegalDrafterAgent) resmi mevzuat taslağını (DraftOutput) yazar.
       -> diff_engine.generate_html_diff() kelime bazlı görsel HTML farklarını üretir.
       -> docx_exporter.export_comparison_table() 3 sütunlu resmi Word cetvelini diske kaydeder.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.agents.conflict_auditor_agent import ConflictAuditorAgent
from src.agents.intent_locator_agent import IntentLocatorAgent
from src.agents.interactive_advisor_agent import InteractiveAdvisorAgent
from src.agents.legal_drafter_agent import LegalDrafterAgent
from src.agents.llm_client import EvrenLLMClient
from src.agents.schemas import ConflictLevel
from src.retrieval.hybrid_retriever import HybridRetriever
from src.retrieval.impact_scorer import ImpactScorer
from src.utils.diff_engine import generate_html_diff, get_diff_statistics
from src.utils.docx_exporter import export_comparison_table


class MevzuatCopilotOrchestrator:
    """
    Mevzuat Etki Analizi ve Düzenleme Asistanı'nın tüm ajanlarını, arama/graf motorunu
    ve belge üretim araçlarını yöneten merkezi orkestratör sınıfı.
    """

    def __init__(self, timeout: float = 120.0) -> None:
        self.llm_client = EvrenLLMClient(timeout=timeout)
        self.retriever = HybridRetriever(timeout=timeout)
        self.impact_scorer = ImpactScorer(timeout=timeout)

        self.intent_agent = IntentLocatorAgent(
            llm_client=self.llm_client, retriever=self.retriever
        )
        self.conflict_auditor = ConflictAuditorAgent(llm_client=self.llm_client)
        self.advisor_agent = InteractiveAdvisorAgent(llm_client=self.llm_client)
        self.drafter_agent = LegalDrafterAgent(llm_client=self.llm_client)

    def close(self) -> None:
        self.impact_scorer.close()
        self.retriever.close()
        self.llm_client.close()

    def __enter__(self) -> "MevzuatCopilotOrchestrator":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    @staticmethod
    def _resolve_target_madde_dict(
        target_madde_id: Optional[str],
        context_articles: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        Bağlam maddeleri içinden hedef madde sözlüğünü bulur; eğer hedef madde ID'si
        doğrudan belirtilmemişse en yüksek skorlu ilgili maddeyi seçer.
        """
        if target_madde_id:
            for art in context_articles:
                if art.get("madde_id") == target_madde_id:
                    return art
        if context_articles:
            return context_articles[0]
        return {
            "madde_id": target_madde_id or "madde:belirsiz",
            "madde_no": "Madde 1",
            "madde_basligi": "Genel Hüküm",
            "mevzuat_adi": "İlgili Mevzuat",
            "tam_metin": "",
        }

    def run(
        self,
        user_prompt: str,
        top_n: int = 5,
        docx_output_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Kullanıcı girdisini uçtan uca işler ve dallanma mantığına göre:
          - Kırmızı Duvar durumunda Ajan 3 (InteractiveAdvisorAgent) çıktısını,
          - Onay / Uyarı durumunda Ajan 4 (LegalDrafterAgent) taslağını, HTML Diff'i
            ve üretilen .docx cetvelinin dosya yolunu döndürür.
        """
        t_pipeline_start = time.perf_counter()

        # --------------------------------------------------------------------
        # ADIM 1: Niyet Analizi, Madde Konumlandırma ve Hibrit Bağlam Toplama
        # --------------------------------------------------------------------
        loc_output = self.intent_agent.locate_and_retrieve(
            user_text=user_prompt, top_n=top_n
        )
        intent_result = loc_output["intent"]
        context_articles = loc_output["context_articles"]
        target_madde_dict = self._resolve_target_madde_dict(
            intent_result.target_madde_id, context_articles
        )
        resolved_target_id = str(
            intent_result.target_madde_id or target_madde_dict.get("madde_id") or ""
        )

        # --------------------------------------------------------------------
        # ADIM 2: Domino Etki Puanlayıcı ve Normlar Hiyerarşisi Denetimi (Ajan 2)
        # --------------------------------------------------------------------
        impact_data = self.impact_scorer.calculate_impact(
            target_madde_id=resolved_target_id,
            change_description=user_prompt,
        )
        conflict_report = self.conflict_auditor.audit(
            user_text=user_prompt,
            intent_result=intent_result,
            context_maddeler=context_articles,
        )

        # --------------------------------------------------------------------
        # ADIM 3: Dallanma Mantığı (Branching Logic)
        # --------------------------------------------------------------------
        advisor_response = None
        draft_output = None
        html_diff = None
        diff_stats = None
        docx_path = None
        branch_taken = ""
        stage3_latency_ms = 0.0

        if conflict_report.conflict_level == ConflictLevel.BLOKLAYICI_KIRMIZI_DUVAR:
            branch_taken = "RED_WALL_ADVISOR_BRANCH"
            t_adv = time.perf_counter()
            advisor_response = self.advisor_agent.advise(
                user_text=user_prompt,
                conflict_report=conflict_report,
                context_maddeler=context_articles,
            )
            stage3_latency_ms = round((time.perf_counter() - t_adv) * 1000, 2)
        else:
            branch_taken = "APPROVED_DRAFTER_AND_EXPORT_BRANCH"
            t_drf = time.perf_counter()
            draft_output = self.drafter_agent.draft(
                user_text=user_prompt,
                target_madde=target_madde_dict,
                context_maddeler=context_articles,
                impact_analysis=impact_data,
            )
            html_diff = generate_html_diff(
                old_text=draft_output.orijinal_metin,
                new_text=draft_output.onerilen_metin,
            )
            diff_stats = get_diff_statistics(
                old_text=draft_output.orijinal_metin,
                new_text=draft_output.onerilen_metin,
            )
            docx_path = export_comparison_table(
                draft_output=draft_output,
                target_madde=target_madde_dict,
                impact_data=impact_data,
                output_path=docx_output_path,
            )
            stage3_latency_ms = round((time.perf_counter() - t_drf) * 1000, 2)

        total_pipeline_ms = round((time.perf_counter() - t_pipeline_start) * 1000, 2)

        return {
            "user_prompt": user_prompt,
            "branch_taken": branch_taken,
            "target_madde": target_madde_dict,
            "intent": intent_result,
            "intent_dict": intent_result.model_dump(mode="json"),
            "context_articles": context_articles,
            "impact_analysis": impact_data,
            "conflict_report": conflict_report,
            "conflict_report_dict": conflict_report.model_dump(mode="json"),
            "advisor_response": advisor_response,
            "advisor_response_dict": (
                advisor_response.model_dump(mode="json") if advisor_response else None
            ),
            "draft_output": draft_output,
            "draft_output_dict": (
                draft_output.model_dump(mode="json") if draft_output else None
            ),
            "html_diff": html_diff,
            "diff_stats": diff_stats,
            "docx_path": docx_path,
            "metrics": {
                "intent_llm_latency_ms": loc_output["metrics"]["llm_analysis_latency_ms"],
                "retriever_latency_ms": loc_output["metrics"]["retriever_total_latency_ms"],
                "impact_graph_latency_ms": impact_data.get("graph_latency_ms", 0.0),
                "auditor_llm_latency_ms": self.conflict_auditor.last_audit_metrics.get(
                    "llm_audit_latency_ms", 0.0
                ),
                "stage3_agent_and_tools_latency_ms": stage3_latency_ms,
                "total_pipeline_latency_ms": total_pipeline_ms,
            },
        }
