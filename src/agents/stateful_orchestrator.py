"""
2. Yol Haritası — Faz 2 (Perşembe Görev 2):
Durum Bilgili (Stateful), Versiyon Hafızalı ve Çok Turlu Ana Orkestratör
(src/agents/stateful_orchestrator.py).

Yönetilen Diyalog Akışları (`process_turn`):
  1. `YENI_MADDE_AC_VE_DUZENLE` : Hedef maddeyi ve yarı şeffaf komşu maddeleri yükler,
     SurrealDB + Reranker + Domino Etki bağlamını önbelleğe alır, Kırmızı Duvar denetiminden
     geçerse `v1` taslağını üretir.
  2. `AKTIF_TASLAGI_REVIZE_ET`  : Önbellekteki bağlamı kullanarak (veritabanına tekrar gitmeden)
     son aktif taslak (`v_n`) üzerine yeni düzenlemeyi uygular (`v_{n+1}`). Eğer ara adımda
     üst norm ihlali (`BLOKLAYICI_KIRMIZI_DUVAR`) tespit edilirse mevcut `v_n` taslağını bozmadan
     korur ve alt konsol için uyarı + Ajan 3 tavsiyesi döndürür.
  3. `GERI_AL_UNDO`             : LLM çağrısı beklemeden hafızadaki bir önceki versiyona (`v_{n-1}`)
     anında geri döner.
  4. `DOMINO_ETKILENENLERE_GEC` : Ana maddedeki son taslağı onaylar, karşılaştırma ekranını
     etkilenen alt maddeye geçirir ve onaylanan üst maddeye uyumlu intibak taslağını (`v1`) üretir.
  5. `BILGI_VE_ETKI_SORUSU`     : Taslağı değiştirmeden etki ve hiyerarşi bilgisini döndürür.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
import time
from typing import Any, Dict, List, Optional

from src.agents.cascade_triage_agent import CascadeTriageAgent, quantities
from src.agents.conflict_auditor_agent import ConflictAuditorAgent
from src.agents.final_check import run_final_review
from src.agents.intent_locator_agent import IntentLocatorAgent
from src.agents.interactive_advisor_agent import InteractiveAdvisorAgent
from src.agents.legal_drafter_agent import LegalDrafterAgent
from src.agents.llm_client import EvrenLLMClient
from src.agents.schemas import ConflictLevel, SessionTurnIntentType
from src.agents.session_state import DraftSessionManager
from src.ingestion.document_context_loader import is_locked_article
from src.retrieval.hybrid_retriever import HybridRetriever
from src.retrieval.impact_scorer import ImpactScorer
from src.utils.diff_engine import generate_split_diff_html, get_diff_statistics
from src.utils.docx_exporter import (
    export_comparison_table,
    export_full_modified_document_docx,
)
from src.utils.pdf_exporter import export_comparison_pdf, export_document_pdf

logger = logging.getLogger(__name__)


def short_doc_name(name: str) -> str:
    """Rapor etiketlerinde kurum adını kısaltır ("Orta Doğu Teknik Üniversitesi X" → "ODTÜ X")."""
    return re.sub(r"^Orta Doğu Teknik Üniversitesi\s+", "ODTÜ ", (name or "").strip())


def _quantities(text: str) -> set:
    """Metindeki "15 gün", "iki yarıyıl" gibi süre/sayı ifadelerini normalize küme olarak döndürür."""
    return quantities(text)


def _changed_quantities(old_text: str, new_text: str) -> tuple:
    old_q, new_q = _quantities(old_text), _quantities(new_text)
    return old_q - new_q, new_q - old_q


class StatefulMevzuatOrchestrator:
    """
    VS Code Split-Diff + PDF Mizanpaj Önizlemeli Mevzuat Editörünün
    çok turlu ve hafızalı arka plan orkestratörü.
    """

    def __init__(
        self,
        session_manager: Optional[DraftSessionManager] = None,
        llm_client: Optional[EvrenLLMClient] = None,
        retriever: Optional[HybridRetriever] = None,
        impact_scorer: Optional[ImpactScorer] = None,
    ) -> None:
        self._owns_llm = llm_client is None
        self._owns_retriever = retriever is None
        self._owns_impact = impact_scorer is None

        self.session = session_manager or DraftSessionManager()
        self.llm_client = llm_client or EvrenLLMClient()
        self.retriever = retriever or HybridRetriever()
        self.impact_scorer = impact_scorer or ImpactScorer()

        self.intent_agent = IntentLocatorAgent(
            llm_client=self.llm_client, retriever=self.retriever
        )
        self.conflict_auditor = ConflictAuditorAgent(llm_client=self.llm_client)
        self.advisor_agent = InteractiveAdvisorAgent(llm_client=self.llm_client)
        self.drafter_agent = LegalDrafterAgent(llm_client=self.llm_client)
        self.triage_agent = CascadeTriageAgent(llm_client=self.llm_client)
        self.local_graph_edges: List[Dict[str, Any]] = self._load_local_graph_edges()
        self._prepared_turn_cache: Optional[tuple[str, Any, float]] = None

    @staticmethod
    def _load_local_graph_edges() -> List[Dict[str, Any]]:
        cpath = Path(__file__).resolve().parents[2] / "data" / "processed" / "citations_graph.json"
        if not cpath.exists():
            return []
        try:
            return json.loads(cpath.read_text(encoding="utf-8")).get("edges", [])
        except Exception:
            return []

    def _build_selected_doc_summary(self, mevzuat_id: Optional[str]) -> Optional[str]:
        if not mevzuat_id:
            return None
        doc = self.session.doc_loader.get_full_document(mevzuat_id)
        if not doc:
            return None
        lines = []
        for m in doc.get("maddeler", []):
            lines.append(
                f"    * {m['madde_id']} ({m['madde_no']} - {m.get('madde_basligi', '')})"
            )
        return "\n".join(lines)

    def _build_fast_local_context(
        self,
        target_madde_id: str,
        search_query: str = "",
    ) -> List[Dict[str, Any]]:
        """
        Hedef madde kimliği (`target_madde_id`) bilindiğinde uzak Embedding/Reranker API'sini
        beklemeden (<10 ms) bellek içi `DocumentContextLoader` ve `citations_graph.json`
        üzerinden üst normları, hedef maddeyi ve bağımlı alt normları toplar.
        """
        context_list: List[Dict[str, Any]] = []
        seen_ids: set = set()

        def _add_article(m_id: str, src_type: str, rel_type: str = "") -> None:
            if not m_id or m_id in seen_ids:
                return
            art = self.session.doc_loader.get_article(m_id)
            if not art:
                return
            seen_ids.add(m_id)
            art_copy = dict(art)
            art_copy["source_type"] = src_type
            art_copy["iliski_tipi"] = rel_type
            art_copy["rerank_score"] = 1.0 if src_type == "target_self" else 0.92
            context_list.append(art_copy)

        # 1. Hedef maddenin kendisi
        _add_article(target_madde_id, "target_self")

        # 2. Doğrudan ve 2. derece üst normlar (target -> üst norm -> en üst norm)
        direct_uppers: List[tuple[str, str]] = []
        for e in self.local_graph_edges:
            if e.get("kaynak_madde_id") == target_madde_id:
                direct_uppers.append((e["hedef_madde_id"], e.get("iliski_tipi", "DAYANAK_ALIR")))

        for up_id, rel in direct_uppers:
            _add_article(up_id, "graph_upper_norm", rel)
            for e2 in self.local_graph_edges:
                # 2. derecede yalnızca daha üst belgeye giden atıflar izlenir; üst normun kendi
                # içindeki madde atıfları (örn. 2547 m.44 -> m.36) bağlamı gereksiz şişirir.
                if e2.get("kaynak_madde_id") == up_id and e2.get("yon", "ust_norma") != "belge_ici":
                    _add_article(
                        e2["hedef_madde_id"],
                        "graph_upper_norm",
                        e2.get("iliski_tipi", "DAYANAK_ALIR"),
                    )

        # 3. Doğrudan bağımlı alt normlar (alt norm -> target)
        for e in self.local_graph_edges:
            if e.get("hedef_madde_id") == target_madde_id:
                _add_article(
                    e["kaynak_madde_id"],
                    "graph_dependent",
                    e.get("iliski_tipi", "DAYANAK_ALIR"),
                )

        # 4. Konu bazlı emredici üst norm güvencesi (Kanun 2547 & YÖK Yönetmeliği)
        low_q = f"{target_madde_id} {search_query}".lower()
        if any(k in low_q for k in ("ek sınav", "azami", "odtu_lisans_m35", "odtu_lisans_m6", "azami_sureler")):
            _add_article("madde:kanun_2547_m44", "graph_upper_norm", "DAYANAK_ALIR")
        if any(k in low_q for k in ("çift ana dal", "çift anadal", "cift_anadal", "odtu_lisans_m10")):
            _add_article("madde:yok_gecis_m16", "graph_upper_norm", "DAYANAK_ALIR")
            _add_article("madde:yok_gecis_m17", "graph_upper_norm", "SURE_VEYA_SAYI_BAGLAR")
        if any(k in low_q for k in ("yan dal", "yandal", "odtu_yandal", "odtu_lisans_m11")):
            _add_article("madde:yok_gecis_m18", "graph_upper_norm", "DAYANAK_ALIR")
            _add_article("madde:yok_gecis_m19", "graph_upper_norm", "SURE_VEYA_SAYI_BAGLAR")
        if any(k in low_q for k in ("yatay geçiş", "yatay_gecis", "ders_sayimi", "odtu_lisans_m15")):
            _add_article("madde:yok_gecis_m5", "graph_upper_norm", "DAYANAK_ALIR")
            _add_article("madde:yok_gecis_em1", "graph_upper_norm", "DAYANAK_ALIR")
        if any(k in low_q for k in ("hazırlık", "temel_ingilizce", "yabancı dil")):
            _add_article("madde:kanun_2547_m49", "graph_upper_norm", "SURE_VEYA_SAYI_BAGLAR")
            _add_article("madde:kanun_2547_m44", "graph_upper_norm", "DAYANAK_ALIR")
        if any(k in low_q for k in ("disiplin", "kopya", "cevrimici_sinav", "odtu_lisans_m37", "odtu_lisansustu_m48")):
            _add_article("madde:kanun_2547_m54", "graph_upper_norm", "DAYANAK_ALIR")
        if any(k in low_q for k in ("lisansustu", "lisansüstü", "doktora", "yüksek lisans", "tez", "yeterlik", "bilimsel hazırlık")):
            _add_article("madde:yok_lisansustu_m6", "graph_upper_norm", "SURE_VEYA_SAYI_BAGLAR")
            _add_article("madde:yok_lisansustu_m7", "graph_upper_norm", "SURE_VEYA_SAYI_BAGLAR")
            _add_article("madde:yok_lisansustu_m15", "graph_upper_norm", "SURE_VEYA_SAYI_BAGLAR")
            _add_article("madde:yok_lisansustu_m17", "graph_upper_norm", "SURE_VEYA_SAYI_BAGLAR")
            _add_article("madde:yok_lisansustu_m19", "graph_upper_norm", "SURE_VEYA_SAYI_BAGLAR")
            _add_article("madde:yok_lisansustu_m30", "graph_upper_norm", "SURE_VEYA_SAYI_BAGLAR")
        if any(k in low_q for k in ("sağlık", "rapor", "saglik_raporlari", "odtu_lisans_m42", "odtu_lisansustu_m50")):
            _add_article("madde:kanun_2547_m47", "graph_upper_norm", "DAYANAK_ALIR")
            _add_article("madde:odtu_lisans_m42", "graph_upper_norm", "DAYANAK_ALIR")

        return context_list

    def close(self) -> None:
        if self._owns_impact:
            self.impact_scorer.close()
        if self._owns_retriever:
            self.retriever.close()
        if self._owns_llm:
            self.llm_client.close()

    def __enter__(self) -> "StatefulMevzuatOrchestrator":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def _get_recent_instructions(self, madde_id: Optional[str]) -> List[str]:
        if not madde_id or madde_id not in self.session.version_stacks:
            return []
        curr_idx = self.session.active_version_index.get(madde_id, 0)
        stack = self.session.version_stacks[madde_id][: curr_idx + 1]
        return [
            f"{v.version_label}: {v.user_instruction}"
            for v in stack
            if v.version_no > 0
        ]

    def _valid_target(self, madde_id: Optional[str]) -> Optional[str]:
        """H6/H11: Yalnızca külliyatta gerçekten bulunan bir madde kimliğini hedef kabul eder."""
        if madde_id and self.session.doc_loader.get_article(madde_id):
            return madde_id
        return None

    def _target_needed_response(
        self,
        user_message: str,
        turn_cls: Any,
        t_start: float,
        intent_latency_ms: float,
    ) -> Dict[str, Any]:
        """
        H6: Komutun hangi maddeye ait olduğu belirlenemediğinde hiçbir madde açılmaz;
        kullanıcıya hangi maddeyi kastettiği sorulur ve arama ile bulunan aday maddeler önerilir.
        """
        candidates: List[Dict[str, Any]] = []
        try:
            hits = self.retriever.retrieve(
                query_text=turn_cls.kullanici_talimati_ozeti or user_message, top_n=5
            )
        except Exception:  # arama servisi erişilemezse soru yine de sorulur
            hits = []
        for h in hits:
            m_id = h.get("madde_id")
            art = self.session.doc_loader.get_article(m_id) if m_id else None
            if not art or any(c["madde_id"] == m_id for c in candidates):
                continue
            candidates.append(
                {
                    "madde_id": m_id,
                    "mevzuat_adi": art.get("mevzuat_adi", ""),
                    "madde_no": art.get("madde_no", ""),
                    "madde_basligi": art.get("madde_basligi", ""),
                    "degistirilemez": is_locked_article(m_id),
                }
            )
            if len(candidates) >= 3:
                break

        msg = (
            "Komutunuzun hangi maddeye uygulanacağını belirleyemedim, bu yüzden hiçbir madde değiştirilmedi. "
            "Lütfen belgeyi ve madde numarasını yazın (örn. \"ODTÜ Lisans Yönetmeliği madde 35\") "
            "ya da Kütüphane'den maddeyi seçip komutu tekrar gönderin."
        )
        if candidates:
            msg += " Kastettiğiniz madde şunlardan biri olabilir: " + "; ".join(
                f"{c['mevzuat_adi']} — {c['madde_no']} ({c['madde_basligi']})" for c in candidates
            ) + "."
        total_ms = round((time.perf_counter() - t_start) * 1000, 2)
        return {
            "turn_action": "TARGET_NEEDED",
            "turn_classification": turn_cls.model_dump(mode="json"),
            "status_message": msg,
            "target_candidates": candidates,
            "comparison_view": (
                self.session.get_active_comparison_view() if self.session.active_madde_id else None
            ),
            "impact_analysis": {},
            "conflict_report": None,
            "advisor_response": None,
            "draft_output": None,
            "docx_path": self.session.consolidated_docx_path,
            "metrics": {
                "intent_llm_latency_ms": intent_latency_ms,
                "total_turn_latency_ms": total_ms,
            },
        }

    def audit_cascade_draft(self, prep: Dict[str, Any], draft_out: Optional[Any]) -> Optional[Any]:
        """
        H2: Domino (intibak) taslağını kaydetmeden önce üst norm denetiminden geçirir.
        Bağlam: alt maddenin kendi üst normları (graf) + onaylanan üst maddenin YENİ metni.
        Denetim servisi hata verirse None döner; taslak "denetlenmedi" olarak işaretlenir.
        """
        if draft_out is None:
            return None
        cascade_target_id = prep["cascade_target_id"]
        # Zincirdeki değişmiş maddelerin ESKİ metinleri denetim bağlamından çıkarılır (yenileri ctx_bundle'da)
        replaced = set(prep.get("chain") or [prep["parent_id"]])
        context = [
            c
            for c in self._build_fast_local_context(target_madde_id=cascade_target_id)
            if c.get("madde_id") not in replaced
        ] + list(prep["ctx_bundle"].get("context_articles") or [])
        try:
            return self.conflict_auditor.audit_proposed_text(
                target_madde_id=cascade_target_id,
                target_mevzuat=None,
                previous_text=prep["orig_text"],
                proposed_text=draft_out.onerilen_metin,
                context_maddeler=context,
                user_instruction=prep["cascade_instruction"],
            )
        except Exception:
            return None

    @staticmethod
    def _cascade_audit_note(report: Optional[Any]) -> str:
        if report is None:
            return "Uyarı: taslak üst norm denetiminden geçirilemedi; onaylamadan önce elle kontrol edin."
        level = report.conflict_level.value
        if level == ConflictLevel.BLOKLAYICI_KIRMIZI_DUVAR.value:
            return (
                f"DİKKAT: Üretilen uyum taslağı üst norm ({report.ihlal_edilen_ust_norm_id}) ile çelişiyor "
                "(Kırmızı Duvar); bu hâliyle onaylanamaz. Metni düzeltin veya orijinal hâlini koruyun."
            )
        if level == ConflictLevel.UYARI_DUZENLEME_GEREKLI.value:
            return f"Üst norm denetimi uyarı verdi: {report.gerekce}"
        return "Taslak üst norm denetiminden geçti."

    @staticmethod
    def _uyum_durumu(dec: Dict[str, Any], ust_madde_id: Optional[str] = None) -> Dict[str, str]:
        """
        H5: Bir değişikliğin üst norm uyum durumu artık sabit "UYUMLU" değil, o metnin gerçekten
        geçtiği Kırmızı Duvar denetiminin sonucudur. Orijinal metni korunan maddeler değişmediği
        için uyumlu kabul edilir; hiç denetlenmemiş metinler açıkça "denetlenmedi" diye gösterilir.
        """
        if dec.get("decision") not in ("ONAYLANDI", "TASLAK_ACIK"):
            return {"kod": "UYUMLU", "etiket": "Değişiklik yok (yürürlükteki metin korundu)"}
        level = dec.get("conflict_level") or "YOK"
        violated = dec.get("ihlal_edilen_ust_norm_id")
        if level == "BLOKLAYICI_KIRMIZI_DUVAR":
            if ust_madde_id and violated and violated != ust_madde_id:
                return {"kod": "IHLAL_BASKA_NORM", "etiket": f"Bu üst normla ilgili ihlal yok; ihlal: {violated}"}
            return {"kod": "IHLAL", "etiket": "İHLAL (Kırmızı Duvar denetimi aykırılık buldu)"}
        if not dec.get("audited"):
            return {"kod": "DENETLENMEDI", "etiket": "DENETLENMEDİ (bu metin üst norm denetiminden geçmedi)"}
        if level == "UYARI_DUZENLEME_GEREKLI":
            return {"kod": "UYARI", "etiket": "UYARI (denetim düzenleme önerdi)"}
        return {"kod": "UYUMLU", "etiket": "UYUMLU (üst norm denetiminden geçti)"}

    def undo_step(self) -> Dict[str, Any]:
        """Toolbar veya sohbet üzerinden doğrudan bir önceki versiyona (Undo) döner."""
        t_start = time.perf_counter()
        undo_res = self.session.undo()
        comp_view = self.session.get_active_comparison_view()
        cached = self.session.get_cached_context() or {}
        total_ms = round((time.perf_counter() - t_start) * 1000, 2)
        return {
            "turn_action": "UNDO_RESTORED",
            "turn_classification": {
                "turn_intent": SessionTurnIntentType.GERI_AL_UNDO.value,
                "target_madde_id": self.session.active_madde_id,
                "kullanici_talimati_ozeti": "Bir önceki versiyona geri dönüldü (Undo).",
                "requires_db_retrieval": False,
                "confidence": 1.0,
            },
            "status_message": undo_res["message"],
            "comparison_view": comp_view,
            "impact_analysis": cached.get("impact_analysis") or {},
            "conflict_report": None,
            "advisor_response": None,
            "draft_output": None,
            "docx_path": None,
            "metrics": {
                "intent_llm_latency_ms": 0.0,
                "draft_or_undo_latency_ms": 0.0,
                "total_turn_latency_ms": total_ms,
            },
        }

    def _calculate_fast_local_impact(
        self,
        target_madde_id: str,
        change_description: str = "",
    ) -> Dict[str, Any]:
        """
        Hafızadaki yerel `local_graph_edges` (91 kenar) ve `doc_loader` (390 madde) üzerinden
        uzak SurrealDB HTTP çağrısı beklemeden (<0.2 ms) 1. ve 2. derece Domino Etki
        Puanını ve etkilenen alt maddeleri birebir aynı ağırlık kurallarıyla hesaplar.
        """
        weights = {
            "SURE_VEYA_SAYI_BAGLAR": 25,
            "DAYANAK_ALIR": 15,
            "USUL_BELIRLER": 10,
            "ISTISNA_GETIRIR": 10,
        }
        is_proc = ImpactScorer._is_procedural_change(change_description)

        deg1_items: List[Dict[str, Any]] = []
        deg1_ids: set[str] = set()
        raw_score = 0.0
        rev_list: List[str] = []

        for e in self.local_graph_edges:
            if e.get("hedef_madde_id") == target_madde_id:
                src_id = e["kaynak_madde_id"]
                if src_id == target_madde_id or src_id in deg1_ids:
                    continue
                deg1_ids.add(src_id)
                rel = e.get("iliski_tipi", "DAYANAK_ALIR")
                art = self.session.doc_loader.get_article(src_id) or {}
                w = 10 if (is_proc and rel == "SURE_VEYA_SAYI_BAGLAR") else weights.get(rel, 10)
                raw_score += w * 1.0
                item = {
                    "madde_id": src_id,
                    "madde_no": art.get("madde_no", ""),
                    "madde_basligi": art.get("madde_basligi", ""),
                    "mevzuat_adi": art.get("mevzuat_adi", ""),
                    "norm_seviyesi": art.get("norm_seviyesi", 4),
                    "norm_turu": art.get("norm_turu", ""),
                    "iliski_tipi": rel,
                    "aciklama": e.get("aciklama", ""),
                    "degree": 1,
                    "katki_puani": float(w),
                }
                deg1_items.append(item)
                rev_list.append(
                    f"[1. Derece - {rel}] {item['mevzuat_adi']} | {item['madde_no']} - {item['madde_basligi']} ({src_id})"
                )

        deg2_items: List[Dict[str, Any]] = []
        deg2_ids: set[str] = set()
        for e in self.local_graph_edges:
            if e.get("hedef_madde_id") in deg1_ids:
                src_id = e["kaynak_madde_id"]
                if src_id == target_madde_id or src_id in deg1_ids or src_id in deg2_ids:
                    continue
                deg2_ids.add(src_id)
                rel = e.get("iliski_tipi", "DAYANAK_ALIR")
                art = self.session.doc_loader.get_article(src_id) or {}
                w = (10 if (is_proc and rel == "SURE_VEYA_SAYI_BAGLAR") else weights.get(rel, 10)) * 0.5
                raw_score += w
                item = {
                    "madde_id": src_id,
                    "madde_no": art.get("madde_no", ""),
                    "madde_basligi": art.get("madde_basligi", ""),
                    "mevzuat_adi": art.get("mevzuat_adi", ""),
                    "norm_seviyesi": art.get("norm_seviyesi", 4),
                    "norm_turu": art.get("norm_turu", ""),
                    "iliski_tipi": rel,
                    "aciklama": e.get("aciklama", ""),
                    "degree": 2,
                    "katki_puani": float(w),
                }
                deg2_items.append(item)
                rev_list.append(
                    f"[2. Derece - {rel}] {item['mevzuat_adi']} | {item['madde_no']} - {item['madde_basligi']} ({src_id})"
                )

        final_score = int(round(min(raw_score, 100.0)))
        lvl = ImpactScorer._classify_impact_level(final_score).value
        return {
            "target_madde_id": target_madde_id,
            "impact_score": final_score,
            "impact_level": lvl,
            "risk_level": lvl,
            "is_procedural_change": is_proc,
            "direct_dependents": deg1_items,
            "indirect_dependents": deg2_items,
            "total_affected_count": len(deg1_items) + len(deg2_items),
            "revision_required_list": rev_list,
        }

    def _ensure_article_and_context_loaded(
        self,
        target_madde_id: str,
        search_query: str,
        top_n: int = 5,
    ) -> Dict[str, Any]:
        """
        Madde henüz açılmamışsa veya önbellekte bağlamı yoksa yerel graf bağlamını (<1 ms)
        ve yerel ImpactScorer'ı (<0.2 ms) çalıştırıp `self.session` içine kaydeder.
        """
        if self.session.active_madde_id != target_madde_id:
            self.session.open_article(target_madde_id, neighbor_count=2)

        cached = self.session.get_cached_context(target_madde_id)
        if cached is not None:
            return cached

        # Hedef madde biliniyorsa uzak Embedding/Reranker API'sini beklemeden (<1 ms) yerel graf bağlamını kur
        context_articles = self._build_fast_local_context(
            target_madde_id=target_madde_id,
            search_query=search_query,
        )
        if len(context_articles) <= 1:
            context_articles = self.retriever.retrieve(
                query_text=search_query,
                target_madde_id=target_madde_id,
                top_n=top_n,
            )

        impact_data = self._calculate_fast_local_impact(
            target_madde_id=target_madde_id,
            change_description=search_query,
        )
        self.session.cache_retrieval_context(
            madde_id=target_madde_id,
            context_articles=context_articles,
            impact_analysis=impact_data,
        )
        return {
            "context_articles": context_articles,
            "impact_analysis": impact_data,
        }

    def prepare_turn_target(self, user_message: str) -> Dict[str, Any]:
        """
        Kullanıcı bir komut gönderdiğinde LLM düzenlemesine başlamadan ÖNCE:
          1. Eğer kullanıcı tekli belge önizlemesinde bir maddeye tıklamışsa (`preselected_madde_id`)
             veya komutta madde/belge belirtmişse hedef maddeyi tespit eder,
          2. Hedef maddeyi (`v0`) yan yana karşılaştırma ekranında açar,
          3. Böylece ön yüzde sol pencerede orijinal belge (`v0`), sağ pencerede ise
             yarı şeffaf yeşil 'ODAK MADDE — DÜZENLEME YAPILIYOR' kutusu anında görünür.
        """
        active_id = self.session.active_madde_id
        preselected_id = self.session.preselected_madde_id
        selected_doc_id = self.session.selected_mevzuat_id

        # Eğer tekli belge önizlemesinde bir maddeye tıklanmışsa (`preselected_id`) onu aktif kabul et
        effective_active_id = active_id or preselected_id
        active_ver_label = (
            self.session.get_current_version(effective_active_id).version_label
            if (effective_active_id and effective_active_id in self.session.version_stacks)
            else "v0 (Orijinal)"
        )
        recent_history = self._get_recent_instructions(effective_active_id)
        selected_doc_summary = (
            self._build_selected_doc_summary(selected_doc_id)
            if not effective_active_id and selected_doc_id
            else None
        )

        turn_cls = self.intent_agent.classify_turn(
            user_text=user_message,
            active_madde_id=effective_active_id,
            active_version_label=active_ver_label,
            recent_instructions=recent_history,
            selected_mevzuat_id=selected_doc_id,
            selected_doc_articles_summary=selected_doc_summary,
        )
        intent_latency_ms = round(
            float(self.intent_agent.last_diagnostics.get("llm_latency_ms", 0.0)), 2
        )
        self._prepared_turn_cache = (user_message.strip(), turn_cls, intent_latency_ms)

        is_fast_undo = turn_cls.turn_intent == SessionTurnIntentType.GERI_AL_UNDO
        # H6: Hedef bulunamazsa artık varsayılan bir maddeye (eskiden ODTÜ Lisans m.35) düşülmez;
        # process_turn kullanıcıya "hangi madde?" diye sorar ve aday maddeleri önerir.
        target_id = self._valid_target(turn_cls.target_madde_id) or effective_active_id

        if not is_fast_undo and target_id:
            if self.session.active_madde_id != target_id:
                self.session.open_article(target_id, neighbor_count=2)

        return {
            "target_madde_id": self.session.active_madde_id or target_id,
            "turn_intent": turn_cls.turn_intent.value,
            "is_fast_undo": is_fast_undo,
        }

    def process_turn(
        self,
        user_message: str,
        top_n: int = 5,
        selected_quote: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Kullanıcının gönderdiği yeni mesajı mevcut oturum hafızasıyla birlikte işler ve
        hem yan yana PDF karşılaştırma ekranının verisini (`comparison_view`) hem de
        alt bilgi/uyarı konsolunun verisini (`console_info`) döndürür.
        """
        t_start = time.perf_counter()

        active_id = self.session.active_madde_id or self.session.preselected_madde_id
        selected_doc_id = self.session.selected_mevzuat_id
        active_ver_label = (
            self.session.get_current_version(active_id).version_label
            if (active_id and active_id in self.session.version_stacks)
            else "v0 (Orijinal)"
        )
        recent_history = self._get_recent_instructions(active_id)

        # Eğer `prepare_turn_target` az önce bu mesaj için çalıştıysa tekrar sınıflandırma yapma
        if self._prepared_turn_cache and self._prepared_turn_cache[0] == user_message.strip():
            _, turn_cls, intent_latency_ms = self._prepared_turn_cache
            self._prepared_turn_cache = None
        else:
            selected_doc_summary = (
                self._build_selected_doc_summary(selected_doc_id)
                if not active_id and selected_doc_id
                else None
            )
            turn_cls = self.intent_agent.classify_turn(
                user_text=user_message,
                active_madde_id=active_id,
                active_version_label=active_ver_label,
                recent_instructions=recent_history,
                selected_mevzuat_id=selected_doc_id,
                selected_doc_articles_summary=selected_doc_summary,
            )
            intent_latency_ms = round(
                float(self.intent_agent.last_diagnostics.get("llm_latency_ms", 0.0)), 2
            )

        # ---------------------------------------------------------------------
        # DURUM 1: GERİ ALMA (UNDO) — "Beğenmedim, bir önceki haline getir" veya "2 düzenleme öncesine git"
        # ---------------------------------------------------------------------
        if turn_cls.turn_intent == SessionTurnIntentType.GERI_AL_UNDO:
            undo_steps = getattr(turn_cls, "undo_steps", 1) or 1
            undo_res = self.session.undo(steps=undo_steps)
            comp_view = self.session.get_active_comparison_view()
            cached = self.session.get_cached_context() or {}
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            return {
                "turn_action": "UNDO_RESTORED",
                "turn_classification": turn_cls.model_dump(mode="json"),
                "status_message": undo_res["message"],
                "comparison_view": comp_view,
                "impact_analysis": cached.get("impact_analysis") or {},
                "conflict_report": None,
                "advisor_response": None,
                "draft_output": None,
                "docx_path": self.session.consolidated_docx_path,
                "metrics": {
                    "intent_llm_latency_ms": intent_latency_ms,
                    "draft_or_undo_latency_ms": 0.0,
                    "total_turn_latency_ms": total_ms,
                },
            }

        # ---------------------------------------------------------------------
        # DURUM 2: DOMİNO GEÇİŞİ — "Bu düzenlemeyi beğendim, etkilenen maddeleri de düzelt"
        # ---------------------------------------------------------------------
        if turn_cls.turn_intent == SessionTurnIntentType.DOMINO_ETKILENENLERE_GEC:
            parent_id = self.session.primary_madde_id or self.session.active_madde_id
            parent_ver = self.session.get_current_version(parent_id) if parent_id else None
            parent_doc = (
                self.session.doc_loader.get_article(parent_id) if parent_id else {}
            )

            # Kuyruk henüz başlamamışsa ana maddeyi onayla (birleşik docx'e yaz) ve kuyruğu başlat
            if not self.session.cascade_queue or self.session.cascade_active_pos < 0:
                if self.session.active_madde_id == parent_id:
                    self.session.record_article_decision("ONAYLANDI")
                next_cascade = self.session.approve_current_and_start_cascade()
            else:
                curr_pos = self.session.cascade_active_pos
                curr_item = (
                    self.session.cascade_queue[curr_pos]
                    if 0 <= curr_pos < len(self.session.cascade_queue)
                    else None
                )
                curr_stack = (
                    self.session.version_stacks.get(curr_item.madde_id, [])
                    if curr_item
                    else []
                )
                # Eğer mevcut kuyruk öğesinde henüz v1 üretilmemişse (örn. önceki deneme yarıda kaldıysa) onu tamamla
                if curr_item and len(curr_stack) <= 1:
                    next_cascade = curr_item
                    self.session.open_article(curr_item.madde_id, neighbor_count=2)
                else:
                    next_cascade = self.session.advance_cascade_queue()

            if not next_cascade:
                comp_view = self.session.get_active_comparison_view()
                total_ms = round((time.perf_counter() - t_start) * 1000, 2)
                return {
                    "turn_action": "CASCADE_COMPLETED",
                    "turn_classification": turn_cls.model_dump(mode="json"),
                    "status_message": "Etkilenen tüm alt maddelerin düzenlemesi tamamlandı ve onaylandı.",
                    "comparison_view": comp_view,
                    "impact_analysis": {},
                    "conflict_report": None,
                    "advisor_response": None,
                    "draft_output": None,
                    "docx_path": None,
                    "metrics": {"total_turn_latency_ms": total_ms},
                }

            # Yeni açılan etkilenen alt madde için gereksiz uzak vektör/reranker araması yapmadan
            # doğrudan onaylanan üst madde bağlamıyla hızlı intibak taslağı (v1) üret
            cascade_target_id = next_cascade.madde_id
            if self.session.active_madde_id != cascade_target_id:
                self.session.open_article(cascade_target_id, neighbor_count=2)

            cascade_instruction = (
                f"Üst norm konumundaki {parent_doc.get('mevzuat_adi', '')} {parent_doc.get('madde_no', '')} "
                f"hükmünde yapılan şu değişikliğe uyum (intibak) sağlayacak şekilde bu maddeyi güncelle:\n"
                f"Onaylanan Üst Madde Yeni Metni: \"{parent_ver.draft_text if parent_ver else ''}\""
            )

            parent_context_list = []
            if parent_doc:
                parent_ctx = dict(parent_doc)
                if parent_ver:
                    parent_ctx["tam_metin"] = parent_ver.draft_text
                parent_context_list.append(parent_ctx)

            cached_cascade = self.session.get_cached_context(cascade_target_id)
            if cached_cascade is None:
                impact_data = self._calculate_fast_local_impact(
                    target_madde_id=cascade_target_id,
                    change_description=cascade_instruction,
                )
                self.session.cache_retrieval_context(
                    madde_id=cascade_target_id,
                    context_articles=parent_context_list,
                    impact_analysis=impact_data,
                )
                ctx_bundle = {
                    "context_articles": parent_context_list,
                    "impact_analysis": impact_data,
                }
            else:
                ctx_bundle = cached_cascade

            cascade_comp = self.session.get_active_comparison_view()
            cascade_target_art = dict(cascade_comp["document_bundle"]["target_article"])
            cascade_target_art["mevzuat_adi"] = cascade_comp["document_bundle"]["mevzuat_adi"]
            orig_cascade_text = cascade_comp["original_version"].draft_text

            draft_out = self.drafter_agent.draft_incremental(
                user_instruction=cascade_instruction,
                target_madde=cascade_target_art,
                current_draft_text=orig_cascade_text,
                current_version_label="v0 (Orijinal)",
                previous_edit_history=[],
                context_maddeler=ctx_bundle["context_articles"],
                impact_analysis=ctx_bundle["impact_analysis"],
            )
            # H2: intibak taslağı da üst norm denetiminden geçer
            cascade_report = self.audit_cascade_draft(
                {
                    "cascade_target_id": cascade_target_id,
                    "parent_id": parent_id,
                    "orig_text": orig_cascade_text,
                    "cascade_instruction": cascade_instruction,
                    "ctx_bundle": ctx_bundle,
                },
                draft_out,
            )
            self.session.apply_edit(
                user_instruction=f"[Domino İntibak - {parent_id}] Üst madde değişikliğine uyumlaştırıldı.",
                new_draft_text=draft_out.onerilen_metin,
                rationale=draft_out.degisiklik_gerekcesi,
                conflict_report=cascade_report,
            )
            updated_comp = self.session.get_active_comparison_view()
            docx_path = self.session.consolidated_docx_path
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            return {
                "turn_action": "CASCADE_TRANSITIONED",
                "turn_classification": turn_cls.model_dump(mode="json"),
                "status_message": (
                    f"Ana madde ({parent_id}) onaylandı. Karşılaştırma ekranı etkilenen alt maddeye "
                    f"({cascade_target_id} — {next_cascade.mevzuat_adi} {next_cascade.madde_no}) geçirildi "
                    f"ve uyum taslağı (v1) oluşturuldu. "
                    + self._cascade_audit_note(cascade_report)
                ),
                "cascade_item": next_cascade.model_dump(mode="json"),
                "comparison_view": updated_comp,
                "impact_analysis": ctx_bundle["impact_analysis"],
                "conflict_report": cascade_report.model_dump(mode="json") if cascade_report else None,
                "advisor_response": None,
                "draft_output": draft_out.model_dump(mode="json"),
                "docx_path": docx_path,
                "metrics": {
                    "intent_llm_latency_ms": intent_latency_ms,
                    "drafter_llm_latency_ms": self.drafter_agent.last_drafter_metrics.get(
                        "llm_latency_ms", 0.0
                    ),
                    "total_turn_latency_ms": total_ms,
                },
            }

        # ---------------------------------------------------------------------
        # DURUM 3: YENİ MADDE AÇMA VEYA AKTİF TASLAĞI REVİZE ETME
        # ---------------------------------------------------------------------
        target_id = self._valid_target(turn_cls.target_madde_id) or active_id
        if not target_id:
            return self._target_needed_response(
                user_message=user_message,
                turn_cls=turn_cls,
                t_start=t_start,
                intent_latency_ms=intent_latency_ms,
            )
        ctx_bundle = self._ensure_article_and_context_loaded(
            target_madde_id=target_id,
            search_query=turn_cls.kullanici_talimati_ozeti or user_message,
            top_n=top_n,
        )
        context_articles = ctx_bundle["context_articles"]
        impact_data = ctx_bundle["impact_analysis"]

        # "Bu düzenlemeyi geri al ve onun yerine şunu ekle": yeni talimat v_{n-1} üzerine uygulanır.
        # H4: Geri alma artık denetimden ÖNCE yapılmıyor. Taban sürüm (v_{n-1}) yalnızca okunur;
        # yeni metin denetimden geçerse geri alma + yeni sürüm birlikte uygulanır. Kırmızı Duvar
        # durumunda kullanıcının son düzenlemesi (v_n) ekranda olduğu gibi kalır.
        replace_base_idx: Optional[int] = None
        active_idx = self.session.active_version_index.get(target_id, 0)
        if getattr(turn_cls, "undo_and_replace", False) and active_idx > 0:
            replace_base_idx = active_idx - 1
            stack_now = self.session.version_stacks[target_id]
            recent_history = [
                f"{v.version_label}: {v.user_instruction}"
                for v in stack_now[: replace_base_idx + 1]
                if v.version_no > 0
            ]
        reverted_before_replace = replace_base_idx is not None
        shown_ver = self.session.get_current_version(target_id)
        curr_ver = (
            self.session.version_stacks[target_id][replace_base_idx]
            if reverted_before_replace
            else shown_ver
        )
        comp_before = self.session.get_active_comparison_view()
        target_art_dict = dict(comp_before["document_bundle"]["target_article"])
        target_art_dict["mevzuat_adi"] = comp_before["document_bundle"]["mevzuat_adi"]

        # Bilgi sorusu ise taslağı değiştirmeden mevcut görünüm ve etki bilgisini döndür
        if turn_cls.turn_intent == SessionTurnIntentType.BILGI_VE_ETKI_SORUSU:
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            return {
                "turn_action": "INFO_RESPONSE",
                "turn_classification": turn_cls.model_dump(mode="json"),
                "status_message": "Mevzuat etki ve bağlam bilgisi aşağıda sunulmuştur.",
                "comparison_view": comp_before,
                "impact_analysis": impact_data,
                "conflict_report": None,
                "advisor_response": None,
                "draft_output": None,
                "docx_path": None,
                "metrics": {"total_turn_latency_ms": total_ms},
            }

        # Değiştirilemez Üst Norm Koruması: Kanun, Cumhurbaşkanlığı ve YÖK düzenlemeleri (norm seviyesi 1-2)
        if is_locked_article(target_id):
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            return {
                "turn_action": "RED_WALL_BLOCKED",
                "turn_classification": turn_cls.model_dump(mode="json"),
                "status_message": (
                    f"UYARI (DEĞİŞTİRİLEMEZ ÜST NORM): '{target_art_dict.get('mevzuat_adi', target_id)}' "
                    f"Kanun / Cumhurbaşkanlığı / YÖK düzenlemesi niteliğinde bir üst norm olduğu için Üniversite Senatosu tarafından değiştirilemez!"
                ),
                "comparison_view": comp_before,
                "impact_analysis": impact_data,
                "conflict_report": {
                    "is_conflict": True,
                    "conflict_level": ConflictLevel.BLOKLAYICI_KIRMIZI_DUVAR.value,
                    "ihlal_edilen_ust_norm_id": target_id,
                    "gerekce": (
                        "2547 Sayılı Yükseköğretim Kanunu, 2547 m.54 Disiplin Hükümleri ve YÖK Çerçeve Yönetmelikleri "
                        "üniversite yetkisinin üstündeki bağlayıcı üst normlardır; bu belgeler doğrudan değiştirilemez."
                    ),
                },
                "advisor_response": {
                    "onerilen_alternatifler": [
                        "Üst norm yerine buna bağlı olan ODTÜ Lisans veya ODTÜ Lisansüstü Yönetmeliği maddesi üzerinde uyumlu bir düzenleme yapabilirsiniz."
                    ]
                },
                "draft_output": None,
                "docx_path": None,
                "metrics": {"total_turn_latency_ms": total_ms},
            }

        # Hiyerarşi ve Kırmızı Duvar Denetimi (Ajan 2) + Taslak Yazımı (Ajan 4)
        # H3: Denetim artık kullanıcının TALİMATINI değil, LLM'in ÜRETTİĞİ METNİ denetler.
        #     Masum bir talimattan aykırı bir metin çıkarsa (halüsinasyon) metin kaydedilmez.
        # H16: Paralel çalışan ve Kırmızı Duvar'da boşa giden taslak çağrısı kaldırıldı. Talimat
        #     açıkça bilinen bir sınır ihlali içeriyorsa (örn. "ek sınavı üçe çıkar") önce yalnızca
        #     talimat denetlenir ve taslak hiç yazdırılmaz; diğer durumlarda taslak -> metin denetimi.
        audit_instruction = (
            f"[Seçili Referans Metin: \"{selected_quote.strip()}\"] {user_message}"
            if (selected_quote and selected_quote.strip())
            else user_message
        )
        low_msg = user_message.lower()
        likely_redwall_signal = any(
            kw in low_msg
            for kw in ("üçe çıkar", "3'e çıkar", "üç ek sınav", "dörde çıkar", "4'e çıkar", "bire indir")
        )

        draft_out = None
        conflict_report = None
        blocked_stage = None  # "TALIMAT" | "URETILEN_METIN"
        if likely_redwall_signal:
            pre_report = self.conflict_auditor.audit_turn(
                user_instruction=audit_instruction,
                target_madde_id=target_id,
                target_mevzuat=turn_cls.target_mevzuat,
                current_draft_text=curr_ver.draft_text,
                context_maddeler=context_articles,
                degisiklik_ozeti=turn_cls.kullanici_talimati_ozeti,
            )
            if pre_report.conflict_level == ConflictLevel.BLOKLAYICI_KIRMIZI_DUVAR:
                conflict_report = pre_report
                blocked_stage = "TALIMAT"

        if blocked_stage is None:
            draft_out = self.drafter_agent.draft_incremental(
                user_instruction=user_message,
                target_madde=target_art_dict,
                current_draft_text=curr_ver.draft_text,
                current_version_label=curr_ver.version_label,
                previous_edit_history=recent_history,
                context_maddeler=context_articles,
                impact_analysis=impact_data,
                selected_quote=selected_quote,
            )
            conflict_report = self.conflict_auditor.audit_proposed_text(
                target_madde_id=target_id,
                target_mevzuat=turn_cls.target_mevzuat,
                previous_text=curr_ver.draft_text,
                proposed_text=draft_out.onerilen_metin,
                context_maddeler=context_articles,
                user_instruction=audit_instruction,
            )
            if conflict_report.conflict_level == ConflictLevel.BLOKLAYICI_KIRMIZI_DUVAR:
                blocked_stage = "URETILEN_METIN"

        # Kırmızı Duvar İhlali Varsa: Sağdaki aktif taslağı BOZMA, uyarı ve tavsiye döndür!
        if blocked_stage is not None:
            advisor_resp = self.advisor_agent.advise(
                user_text=audit_instruction,
                conflict_report=conflict_report,
                context_maddeler=context_articles,
            )
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            if blocked_stage == "TALIMAT":
                red_msg = (
                    f"UYARI (KIRMIZI DUVAR): İstediğiniz değişiklik üst norm olan "
                    f"`{conflict_report.ihlal_edilen_ust_norm_id}` ile çeliştiği için uygulanamaz! "
                    f"Mevcut geçerli taslağınız ({shown_ver.version_label}) bozulmadan korundu."
                )
            else:
                red_msg = (
                    f"UYARI (KIRMIZI DUVAR): Talimatınıza göre üretilen metin üst norm olan "
                    f"`{conflict_report.ihlal_edilen_ust_norm_id}` ile çeliştiği için kaydedilmedi. "
                    f"Mevcut geçerli taslağınız ({shown_ver.version_label}) bozulmadan korundu."
                )
            return {
                "turn_action": "RED_WALL_BLOCKED",
                "turn_classification": turn_cls.model_dump(mode="json"),
                "status_message": red_msg,
                "blocked_stage": blocked_stage,
                "rejected_proposed_text": draft_out.onerilen_metin if draft_out is not None else None,
                "comparison_view": comp_before,
                "impact_analysis": impact_data,
                "conflict_report": conflict_report.model_dump(mode="json"),
                "advisor_response": advisor_resp.model_dump(mode="json"),
                "draft_output": None,
                "docx_path": None,
                "metrics": {
                    "intent_llm_latency_ms": intent_latency_ms,
                    "auditor_llm_latency_ms": self.conflict_auditor.last_audit_metrics.get(
                        "llm_audit_latency_ms", 0.0
                    ),
                    "total_turn_latency_ms": total_ms,
                },
            }

        recorded_instruction = (
            f"[Seçili Alıntı: \"{selected_quote.strip()[:90]}\"] {user_message}"
            if (selected_quote and selected_quote.strip())
            else user_message
        )
        if reverted_before_replace:
            # H4: geri alma yalnızca yeni metin denetimden geçtikten sonra uygulanır
            self.session.active_version_index[target_id] = replace_base_idx
        new_ver = self.session.apply_edit(
            user_instruction=recorded_instruction,
            new_draft_text=draft_out.onerilen_metin,
            rationale=draft_out.degisiklik_gerekcesi,
            conflict_report=conflict_report,
        )
        comp_after = self.session.get_active_comparison_view()
        total_ms = round((time.perf_counter() - t_start) * 1000, 2)

        if reverted_before_replace:
            status_msg = (
                f"Önceki düzenleme ({shown_ver.version_label}) geri alındı ve yerine yeni talimatınız "
                f"{curr_ver.version_label} üzerine uygulandı ({new_ver.version_label})."
            )
        else:
            status_msg = (
                f"Düzenleme başarıyla uygulandı ({curr_ver.version_label} -> {new_ver.version_label})."
            )

        return {
            "turn_action": "DRAFT_UPDATED",
            "turn_classification": turn_cls.model_dump(mode="json"),
            "status_message": status_msg,
            "comparison_view": comp_after,
            "impact_analysis": impact_data,
            "conflict_report": conflict_report.model_dump(mode="json"),
            "advisor_response": None,
            "draft_output": draft_out.model_dump(mode="json"),
            "docx_path": self.session.consolidated_docx_path,
            "metrics": {
                "intent_llm_latency_ms": intent_latency_ms,
                "auditor_llm_latency_ms": self.conflict_auditor.last_audit_metrics.get(
                    "llm_audit_latency_ms", 0.0
                ),
                "drafter_llm_latency_ms": self.drafter_agent.last_drafter_metrics.get(
                    "llm_latency_ms", 0.0
                ),
                "total_turn_latency_ms": total_ms,
            },
        }

    def apply_manual_edit(self, new_draft_text: str, user_note: str = "") -> Dict[str, Any]:
        """
        Sağ panel üzerinde klavyeyle doğrudan (manuel) yapılan metin düzenlemesini:
          1. Önce Ajan 2 (`ConflictAuditorAgent`) ile üst normlara (Kanun / YÖK Yönetmeliği / Yönetmelik)
             uygunluk açısından denetler,
          2. Kırmızı Duvar ihlali varsa mevcut taslağı koruyup uyarı ve Ajan 3 alternatiflerini döndürür,
          3. Uygunsa doğrudan yeni bir versiyon (`v_{n+1}`) olarak kaydeder ve fark görünümünü günceller.
        """
        t_start = time.perf_counter()
        target_id = self.session.active_madde_id
        if not target_id:
            raise ValueError("Manuel düzenleme yapılacak açık bir madde bulunmuyor.")

        cleaned_new = (new_draft_text or "").strip()
        if not cleaned_new:
            raise ValueError("Madde metni boş bırakılamaz.")

        curr_ver = self.session.get_current_version(target_id)
        comp_before = self.session.get_active_comparison_view()

        if cleaned_new == curr_ver.draft_text.strip():
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            return {
                "turn_action": "MANUAL_EDIT_NO_CHANGE",
                "status_message": "Metinde herhangi bir değişiklik yapılmadı.",
                "comparison_view": comp_before,
                "impact_analysis": (self.session.get_cached_context(target_id) or {}).get("impact_analysis") or {},
                "conflict_report": None,
                "advisor_response": None,
                "draft_output": None,
                "docx_path": self.session.consolidated_docx_path,
                "metrics": {"total_turn_latency_ms": total_ms},
            }

        ctx_bundle = self._ensure_article_and_context_loaded(
            target_madde_id=target_id,
            search_query=cleaned_new[:300],
            top_n=5,
        )
        context_articles = ctx_bundle["context_articles"]
        impact_data = ctx_bundle["impact_analysis"]

        mev_code = None
        if ":" in target_id and "_m" in target_id:
            mev_code = target_id.split(":", 1)[1].rsplit("_m", 1)[0]

        manual_instruction_desc = (
            f"Kullanıcı madde metnini manuel olarak şu şekilde düzenledi:\n\"{cleaned_new}\""
        )
        conflict_report = self.conflict_auditor.audit_turn(
            user_instruction=manual_instruction_desc,
            target_madde_id=target_id,
            target_mevzuat=mev_code,
            current_draft_text=curr_ver.draft_text,
            context_maddeler=context_articles,
            degisiklik_ozeti=user_note or "Manuel satır içi metin düzenlemesi.",
        )

        if conflict_report.conflict_level == ConflictLevel.BLOKLAYICI_KIRMIZI_DUVAR:
            advisor_resp = self.advisor_agent.advise(
                user_text=manual_instruction_desc,
                conflict_report=conflict_report,
                context_maddeler=context_articles,
            )
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            return {
                "turn_action": "RED_WALL_BLOCKED",
                "status_message": (
                    f"UYARI (KIRMIZI DUVAR): Manuel olarak yaptığınız değişiklik üst norm olan "
                    f"`{conflict_report.ihlal_edilen_ust_norm_id}` ile çeliştiği için kaydedilmedi! "
                    f"Mevcut geçerli taslağınız ({curr_ver.version_label}) korundu."
                ),
                "comparison_view": comp_before,
                "impact_analysis": impact_data,
                "conflict_report": conflict_report.model_dump(mode="json"),
                "advisor_response": advisor_resp.model_dump(mode="json"),
                "draft_output": None,
                "docx_path": self.session.consolidated_docx_path,
                "metrics": {"total_turn_latency_ms": total_ms},
            }

        note_label = f"[Manuel Düzenleme] {user_note.strip()}" if user_note.strip() else "[Manuel Düzenleme] Sağ panel üzerinden metin elle düzenlendi."
        new_ver = self.session.apply_edit(
            user_instruction=note_label,
            new_draft_text=cleaned_new,
            rationale="Kullanıcı tarafından sağ panel üzerinde manuel olarak düzenlendi ve üst norm denetiminden geçti.",
            conflict_report=conflict_report,
        )
        comp_after = self.session.get_active_comparison_view()
        total_ms = round((time.perf_counter() - t_start) * 1000, 2)
        return {
            "turn_action": "DRAFT_UPDATED",
            "status_message": (
                f"Manuel düzenlemeniz üst norm denetiminden geçti ve yeni versiyon olarak kaydedildi "
                f"({curr_ver.version_label} -> {new_ver.version_label})."
            ),
            "comparison_view": comp_after,
            "impact_analysis": impact_data,
            "conflict_report": conflict_report.model_dump(mode="json"),
            "advisor_response": None,
            "draft_output": {
                "orijinal_metin": comp_after["original_version"].draft_text,
                "onerilen_metin": cleaned_new,
                "degisiklik_gerekcesi": "Manuel satır içi düzenleme.",
                "etkilenen_alt_maddeler": [],
            },
            "docx_path": self.session.consolidated_docx_path,
            "metrics": {"total_turn_latency_ms": total_ms},
        }

    def prepare_cascade_adaptation_inputs(
        self,
        cascade_target_id: str,
        switch_active: bool = False,
    ) -> Dict[str, Any]:
        """
        Alt madde intibak taslağı için gerekli bağlamı (<5 ms) hazırlar.
        `switch_active=False` olduğunda kullanıcının o an baktığı ekranı (`active_madde_id`) değiştirmez.
        """
        # H6: varsayılan madde yok; ana madde bilinmeden intibak taslağı üretilemez
        primary_id = self.session.primary_madde_id
        if not primary_id:
            raise ValueError("Uyum taslağı için önce bir ana madde düzenlenip onaylanmalıdır.")
        # Çok seviyeli domino: madde, kuyrukta bağlı olduğu (zincirdeki bir üst) maddeye uyumlanır.
        # 2. seviyedeki bir madde için bu, ana madde değil onaylanmış 1. seviye maddedir.
        chain = [
            c for c in self.session.chain_to_primary(cascade_target_id)
            if c in self.session.approved_articles
        ] or [primary_id]
        parent_id = chain[0]
        parent_ver = self._approved_or_current(parent_id)
        parent_doc = self.session.doc_loader.get_article(parent_id) or {}

        for idx, q_item in enumerate(self.session.cascade_queue):
            if q_item.madde_id == cascade_target_id:
                if switch_active:
                    self.session.cascade_active_pos = idx
                if q_item.status == "BEKLIYOR":
                    q_item.status = "DUZENLENIYOR"
                break

        self.session.ensure_article_stack_initialized(cascade_target_id)
        if switch_active:
            self.session.open_article(cascade_target_id, neighbor_count=2)

        cascade_instruction = (
            f"Üst norm konumundaki {parent_doc.get('mevzuat_adi', '')} {parent_doc.get('madde_no', '')} "
            f"hükmünde yapılan şu değişikliğe uyum (intibak) sağlayacak şekilde bu maddeyi güncelle:\n"
            f"Onaylanan Üst Madde Yeni Metni: \"{parent_ver.draft_text if parent_ver else ''}\""
        )
        if len(chain) > 1:
            labels = []
            for c in reversed(chain):
                c_doc = self.session.doc_loader.get_article(c) or {}
                labels.append(f"{c_doc.get('mevzuat_adi', '')} {c_doc.get('madde_no', '')}".strip())
            cascade_instruction += (
                "\nDeğişiklik zinciri: " + " → ".join(labels) + " → bu madde. "
                "Zincirdeki maddelerin onaylanan yeni metinleri bağlamda verilmiştir; bu maddeyi "
                "doğrudan bağlı olduğu üst maddenin yeni metniyle tutarlı hâle getir."
            )

        # Zincirdeki her değişmiş maddenin (ana madde dahil) YENİ metni bağlama girer
        parent_context_list = []
        for c in chain:
            c_doc = self.session.doc_loader.get_article(c) or {}
            if not c_doc:
                continue
            c_ctx = dict(c_doc)
            c_ver = self._approved_or_current(c)
            if c_ver:
                c_ctx["tam_metin"] = c_ver.draft_text
            parent_context_list.append(c_ctx)

        cached_cascade = self.session.get_cached_context(cascade_target_id)
        if cached_cascade is None:
            direct_deps = []
            for e in self.local_graph_edges:
                if e.get("hedef_madde_id") == cascade_target_id:
                    dep_art = self.session.doc_loader.get_article(e["kaynak_madde_id"]) or {}
                    direct_deps.append(
                        {
                            "madde_id": e["kaynak_madde_id"],
                            "mevzuat_adi": dep_art.get("mevzuat_adi", ""),
                            "madde_no": dep_art.get("madde_no", ""),
                            "iliski_tipi": e.get("iliski_tipi", "DAYANAK_ALIR"),
                        }
                    )
            impact_data = {
                "target_madde_id": cascade_target_id,
                "impact_score": min(100, 25 + 20 * len(direct_deps)),
                "risk_level": "ORTA" if direct_deps else "DUSUK",
                "direct_dependents": direct_deps,
            }
            self.session.cache_retrieval_context(
                madde_id=cascade_target_id,
                context_articles=parent_context_list,
                impact_analysis=impact_data,
            )
            ctx_bundle = {
                "context_articles": parent_context_list,
                "impact_analysis": impact_data,
            }
        else:
            ctx_bundle = cached_cascade

        stack = self.session.version_stacks.get(cascade_target_id, [])
        doc_bundle = self.session.doc_loader.get_article_with_neighbors(
            madde_id=cascade_target_id, neighbor_count=2
        ) or {}
        target_art = dict(doc_bundle.get("target_article") or {})
        target_art["mevzuat_adi"] = doc_bundle.get("mevzuat_adi", "")
        orig_text = stack[0].draft_text if stack else str(target_art.get("tam_metin") or "")

        # Önbellekteki bağlam eski olabilir: zincirdeki maddelerin eski metinleri yerine yenileri konur
        chain_ids = {c.get("madde_id") for c in parent_context_list}
        ctx_bundle = dict(ctx_bundle)
        ctx_bundle["context_articles"] = parent_context_list + [
            c for c in (ctx_bundle.get("context_articles") or []) if c.get("madde_id") not in chain_ids
        ]

        return {
            "cascade_target_id": cascade_target_id,
            "parent_id": parent_id,
            "chain": chain,
            "already_has_draft": len(stack) > 1,
            "cascade_instruction": cascade_instruction,
            "target_art": target_art,
            "orig_text": orig_text,
            "ctx_bundle": ctx_bundle,
        }

    def _approved_or_current(self, madde_id: str) -> Optional[Any]:
        return self.session.approved_articles.get(madde_id) or (
            self.session.get_current_version(madde_id) if madde_id in self.session.version_stacks else None
        )

    # ---- Hızlı ön eleme (triage) ----

    def prepare_triage_inputs(self) -> Dict[str, Any]:
        """
        Kuyrukta henüz ön elemeden geçmemiş, taslağı ve kararı olmayan bağlı maddeleri ve
        bağlı oldukları değişen maddelerin eski/yeni metinlerini toplar (kilit altında, LLM'siz).
        """
        s = self.session
        items: List[Dict[str, str]] = []
        parents: Dict[str, Dict[str, str]] = {}
        for q in s.cascade_queue:
            if q.triage is not None or q.status in ("ONAYLANDI", "ONAYLANMADI"):
                continue
            if len(s.version_stacks.get(q.madde_id, [])) > 1 or q.madde_id in s.package_decisions:
                continue
            art = s.doc_loader.get_article(q.madde_id) or {}
            parent_id = q.parent_madde_id if q.parent_madde_id in s.approved_articles else s.primary_madde_id
            if not parent_id:
                continue
            if parent_id not in parents:
                p_doc = s.doc_loader.get_article(parent_id) or {}
                p_ver = self._approved_or_current(parent_id)
                old = (
                    s.get_original_version(parent_id).draft_text
                    if parent_id in s.version_stacks
                    else str(p_doc.get("tam_metin") or "")
                )
                parents[parent_id] = {
                    "etiket": f"{p_doc.get('mevzuat_adi', '')} {p_doc.get('madde_no', '')}".strip(),
                    "eski": old,
                    "yeni": p_ver.draft_text if p_ver else old,
                }
            items.append(
                {
                    "madde_id": q.madde_id,
                    "parent_id": parent_id,
                    "etiket": f"{art.get('mevzuat_adi', q.mevzuat_adi)} {art.get('madde_no', q.madde_no)}".strip(),
                    "iliski_tipi": q.iliski_tipi,
                    "metin": str(art.get("tam_metin") or ""),
                }
            )
        return {"items": items, "parents": parents}

    def run_triage(self, prep: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """Ön eleme LLM çağrısı (kilit dışında). Hata olursa bütün maddeler "gerekli" sayılır."""
        items = prep.get("items") or []
        if not items:
            return {}
        try:
            return self.triage_agent.triage(prep["parents"], items)
        except Exception:
            logging.getLogger(__name__).exception("Domino ön elemesi yapılamadı; tüm maddeler taslağa gidiyor")
            return {
                it["madde_id"]: {
                    "gerekli": True,
                    "gerekce": "Ön değerlendirme yapılamadı; uyum taslağı hazırlanıyor.",
                    "kaynak": "hata",
                }
                for it in items
            }

    def finalize_cascade_adaptation(
        self,
        prep: Dict[str, Any],
        draft_out: Optional[Any],
        t_start: float,
        conflict_report: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """
        Üretilen alt madde intibak taslağını (`v1`) kaydeder; kullanıcının o an baktığı
        aktif maddeyi (`active_madde_id`) bozmaz.
        """
        cascade_target_id = prep["cascade_target_id"]
        parent_id = prep["parent_id"]
        ctx_bundle = prep["ctx_bundle"]
        draft_out_dict = None

        if draft_out is not None and len(self.session.version_stacks.get(cascade_target_id, [])) <= 1:
            self.session.apply_edit_for_article(
                madde_id=cascade_target_id,
                user_instruction=f"[Domino İntibak - {parent_id}] Üst madde değişikliğine uyumlaştırıldı.",
                new_draft_text=draft_out.onerilen_metin,
                rationale=draft_out.degisiklik_gerekcesi,
                conflict_report=conflict_report,
            )
            draft_out_dict = draft_out.model_dump(mode="json")

        for q_item in self.session.cascade_queue:
            if q_item.madde_id == cascade_target_id and q_item.status == "BEKLIYOR":
                q_item.status = "DUZENLENIYOR"

        updated_comp = (
            self.session.get_active_comparison_view()
            if self.session.active_madde_id
            else {}
        )
        t_art = prep.get("target_art") or {}
        t_label = f"{t_art.get('mevzuat_adi', '')} — {t_art.get('madde_no', cascade_target_id)}".strip(" —")
        total_ms = round((time.perf_counter() - t_start) * 1000, 2)
        return {
            "turn_action": "CASCADE_TRANSITIONED",
            "status_message": (
                f"Etkilenen alt madde ({t_label}) için onaylanan üst maddeye göre "
                f"intibak taslağı hazırlandı. "
                + (self._cascade_audit_note(conflict_report) if draft_out is not None else "")
            ).strip(),
            "comparison_view": updated_comp,
            "impact_analysis": ctx_bundle["impact_analysis"],
            "conflict_report": conflict_report.model_dump(mode="json") if conflict_report else None,
            "advisor_response": None,
            "draft_output": draft_out_dict,
            "docx_path": self.session.consolidated_docx_path,
            "metrics": {"total_turn_latency_ms": total_ms},
        }

    def open_and_adapt_cascade_article(
        self,
        cascade_target_id: str,
        switch_active: bool = False,
    ) -> Dict[str, Any]:
        """
        Alt madde için henüz v1 uyumlaştırma (intibak) taslağı üretilmemişse,
        onaylanan ana madde metnine göre v1 taslağını üretir.
        """
        t_start = time.perf_counter()
        prep = self.prepare_cascade_adaptation_inputs(
            cascade_target_id=cascade_target_id,
            switch_active=switch_active,
        )
        draft_out = None
        if not prep["already_has_draft"]:
            draft_out = self.drafter_agent.draft_incremental(
                user_instruction=prep["cascade_instruction"],
                target_madde=prep["target_art"],
                current_draft_text=prep["orig_text"],
                current_version_label="v0 (Orijinal)",
                previous_edit_history=[],
                context_maddeler=prep["ctx_bundle"]["context_articles"],
                impact_analysis=prep["ctx_bundle"]["impact_analysis"],
            )
        report = self.audit_cascade_draft(prep, draft_out)
        return self.finalize_cascade_adaptation(prep, draft_out, t_start, conflict_report=report)

    def _run_final_review(
        self, approved_items: List[Dict[str, Any]], upper_norm_relations: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Son kontrolün yeni denetimleri (src/agents/final_check.py). Hata olursa kontrolü durdurmaz."""
        changed = []
        for it in approved_items:
            if it["madde_id"].endswith("_intibak_gm") or (it["final_text"] or "").strip() == (it["original_text"] or "").strip():
                continue
            art = self.session.doc_loader.get_article(it["madde_id"]) or {}
            changed.append({
                "madde_id": it["madde_id"],
                "mevzuat_id": art.get("mevzuat_id", ""),
                "etiket": f"{short_doc_name(it['mevzuat_adi'])} {it['madde_no']}".strip(),
                "madde_no": it["madde_no"],
                "karar": it["decision"],
                "original_text": it["original_text"],
                "final_text": it["final_text"],
            })
        uppers: Dict[str, List[Dict[str, Any]]] = {}
        for u in upper_norm_relations:
            uppers.setdefault(u["kaynak_madde_id"], []).append({
                "etiket": f"{short_doc_name(u.get('ust_mevzuat_adi', ''))} {u.get('ust_madde_no', '')}".strip(),
                "metin": u.get("ust_tam_metin", ""),
            })
        if not changed:
            return {"bozuk_atiflar": [], "ilgili_maddeler": [], "madde_degerlendirmeleri": [], "tutarlilik_bulgulari": [],
                    "genel_degerlendirme": "", "llm_durumu": "YAPILMADI", "aday_sayisi": 0, "sorun_sayisi": 0, "sure_sn": 0.0}
        try:
            return run_final_review(
                changed, uppers, self.session.doc_loader, self.local_graph_edges,
                retriever=self.retriever, llm_client=self.llm_client,
            )
        except Exception as exc:  # noqa: BLE001 - yeni denetim eski raporu bozmasın
            logger.exception("Son kontrol denetimleri çalıştırılamadı: %s", exc)
            return {"bozuk_atiflar": [], "ilgili_maddeler": [], "madde_degerlendirmeleri": [], "tutarlilik_bulgulari": [],
                    "genel_degerlendirme": "", "llm_durumu": "HATA", "aday_sayisi": 0, "sorun_sayisi": 0, "sure_sn": 0.0}

    def run_full_legislation_check(self) -> Dict[str, Any]:
        """
        Kabul edilen tüm değişiklikleri (`package_decisions` + varsa açık taslak)
        15 mevzuat belgesinden (390 madde, 91 graf kenarı) oluşan tüm mevzuat ağıyla
        bütüncül olarak karşılaştırır ve genel mevzuat uyumluluk raporu üretir.
        """
        t_start = time.perf_counter()
        decisions_map: Dict[str, Dict[str, Any]] = dict(self.session.package_decisions)

        # Henüz onaylanmamış ama üzerinde değişiklik yapılmış aktif madde varsa onu da rapora dahil et
        active_id = self.session.active_madde_id
        if active_id and active_id not in decisions_map and active_id in self.session.version_stacks:
            stack = self.session.version_stacks[active_id]
            curr_idx = self.session.active_version_index.get(active_id, 0)
            if curr_idx > 0 and len(stack) > 1:
                doc_info = self.session.doc_loader.get_article(active_id) or {}
                decisions_map[active_id] = {
                    "madde_id": active_id,
                    "mevzuat_adi": doc_info.get("mevzuat_adi", ""),
                    "madde_no": doc_info.get("madde_no", ""),
                    "madde_basligi": doc_info.get("madde_basligi", ""),
                    "is_primary": active_id == self.session.primary_madde_id,
                    "iliski_tipi": "ANA_HEDEF_MADDE",
                    "decision": "TASLAK_ACIK",
                    "original_text": stack[0].draft_text,
                    "proposed_text": stack[curr_idx].draft_text,
                    "rationale": stack[curr_idx].rationale,
                    "conflict_level": stack[curr_idx].conflict_level,
                    "audit_gerekce": stack[curr_idx].audit_gerekce,
                    "ihlal_edilen_ust_norm_id": stack[curr_idx].ihlal_edilen_ust_norm_id,
                    "audited": stack[curr_idx].audited,
                }

        comparison_items: List[Dict[str, Any]] = []
        upper_norm_relations: List[Dict[str, Any]] = []
        cross_check_warnings: List[Dict[str, Any]] = []

        # H7: Onaylanmamış açık taslak artık "kabul edilen değişiklik" sayılmaz; ayrı sayılır.
        approved_count = 0
        open_draft_count = 0
        rejected_count = 0
        audit_problem_items: List[str] = []  # H5: ihlal/uyarı/denetlenmemiş değişiklikler

        for m_id, dec in decisions_map.items():
            decision_status = dec.get("decision", "ONAYLANDI")
            if decision_status == "ONAYLANDI":
                approved_count += 1
            elif decision_status == "TASLAK_ACIK":
                open_draft_count += 1
            else:
                rejected_count += 1
            item_uyum = self._uyum_durumu(dec)
            if decision_status in ("ONAYLANDI", "TASLAK_ACIK") and item_uyum["kod"] != "UYUMLU":
                audit_problem_items.append(
                    f"{dec.get('mevzuat_adi', '')} {dec.get('madde_no', '')}: {item_uyum['etiket']}"
                )

            orig_txt = dec.get("original_text", "")
            final_txt = (
                dec.get("proposed_text", "")
                if decision_status in ("ONAYLANDI", "TASLAK_ACIK")
                else orig_txt
            )
            split_diff = generate_split_diff_html(orig_txt, final_txt)
            diff_stats = get_diff_statistics(orig_txt, final_txt)
            doc_info = self.session.doc_loader.get_article(m_id) or {}

            # Bu maddenin dayandığı üst normları bul
            uppers_for_item: List[Dict[str, Any]] = []
            for e in self.local_graph_edges:
                if e.get("kaynak_madde_id") == m_id:
                    up_id = e["hedef_madde_id"]
                    up_art = self.session.doc_loader.get_article(up_id) or {}
                    up_entry = {
                        "ust_madde_id": up_id,
                        "ust_mevzuat_adi": up_art.get("mevzuat_adi", ""),
                        "ust_madde_no": up_art.get("madde_no", ""),
                        "ust_madde_basligi": up_art.get("madde_basligi", ""),
                        "ust_tam_metin": up_art.get("tam_metin", ""),
                        "ust_norm_seviyesi": up_art.get("norm_seviyesi", 1),
                        "iliski_tipi": e.get("iliski_tipi", "DAYANAK_ALIR"),
                        "uyum_durumu": self._uyum_durumu(dec, up_id)["etiket"],
                        "uyum_kodu": self._uyum_durumu(dec, up_id)["kod"],
                    }
                    uppers_for_item.append(up_entry)
                    upper_norm_relations.append(
                        {
                            "kaynak_madde_id": m_id,
                            "kaynak_etiket": f"{dec.get('mevzuat_adi', '')} — {dec.get('madde_no', '')}",
                            **up_entry,
                        }
                    )

            # Bu maddeye bağlı alt maddelerin durumunu kontrol et
            dependents_for_item: List[Dict[str, Any]] = []
            for e in self.local_graph_edges:
                if e.get("hedef_madde_id") == m_id:
                    dep_id = e["kaynak_madde_id"]
                    dep_art = self.session.doc_loader.get_article(dep_id) or {}
                    dep_orig_txt = dep_art.get("tam_metin", "")
                    dep_dec = decisions_map.get(dep_id)
                    if dep_dec and dep_dec.get("decision") == "ONAYLANDI":
                        dep_status = "UYUMLAŞTIRILDI VE ONAYLANDI"
                        dep_ok = True
                        dep_curr_txt = dep_dec.get("proposed_text", dep_orig_txt)
                    elif dep_dec and dep_dec.get("decision") == "ONAYLANMADI":
                        dep_status = "ORİJİNAL METİN KORUNDU (ONAYLANMADI)"
                        dep_ok = False
                        dep_curr_txt = dep_orig_txt
                        if decision_status in ("ONAYLANDI", "TASLAK_ACIK"):
                            cross_check_warnings.append(
                                {
                                    "ust_madde_id": m_id,
                                    "ust_etiket": f"{dec.get('mevzuat_adi', '')} — {dec.get('madde_no', '')}",
                                    "ust_right_diff_html": split_diff["right_html"],
                                    "alt_madde_id": dep_id,
                                    "alt_mevzuat_adi": dep_art.get("mevzuat_adi", ""),
                                    "alt_madde_no": dep_art.get("madde_no", ""),
                                    "alt_madde_basligi": dep_art.get("madde_basligi", ""),
                                    "alt_mevcut_metin": dep_orig_txt,
                                    "uyari_tipi": "ONAYLANMAYAN_ALT_MADDE",
                                    # Ön elemede "değişiklik gerekmiyor" denip otomatik korunduysa gerekçesiyle gösterilir
                                    "otomatik": bool(dep_dec.get("otomatik")),
                                    "gerekce": dep_dec.get("rationale", "") if dep_dec.get("otomatik") else "",
                                    "aciklama": (
                                        f"Üst norm konumundaki '{dec.get('mevzuat_adi', '')} {dec.get('madde_no', '')}' maddesinde "
                                        f"değişiklik kabul edildi ancak ona bağlı '{dep_art.get('mevzuat_adi', '')} {dep_art.get('madde_no', '')}' "
                                        f"maddesinde orijinal metin korundu. İki metin arasında uygulama farkı oluşmaması için kontrol edilmesi önerilir."
                                    ),
                                }
                            )
                    else:
                        dep_status = "HENÜZ İNCELENMEDİ (BEKLİYOR)"
                        dep_ok = False
                        dep_curr_txt = dep_orig_txt
                        if decision_status in ("ONAYLANDI", "TASLAK_ACIK"):
                            cross_check_warnings.append(
                                {
                                    "ust_madde_id": m_id,
                                    "ust_etiket": f"{dec.get('mevzuat_adi', '')} — {dec.get('madde_no', '')}",
                                    "ust_right_diff_html": split_diff["right_html"],
                                    "alt_madde_id": dep_id,
                                    "alt_mevzuat_adi": dep_art.get("mevzuat_adi", ""),
                                    "alt_madde_no": dep_art.get("madde_no", ""),
                                    "alt_madde_basligi": dep_art.get("madde_basligi", ""),
                                    "alt_mevcut_metin": dep_orig_txt,
                                    "uyari_tipi": "BEKLEYEN_ALT_MADDE",
                                    "aciklama": (
                                        f"'{dec.get('mevzuat_adi', '')} {dec.get('madde_no', '')}' maddesine bağlı olan "
                                        f"'{dep_art.get('mevzuat_adi', '')} {dep_art.get('madde_no', '')}' maddesi henüz bu değişikliğe göre uyarlanmadı."
                                    ),
                                }
                            )
                    dependents_for_item.append(
                        {
                            "alt_madde_id": dep_id,
                            "alt_mevzuat_adi": dep_art.get("mevzuat_adi", ""),
                            "alt_madde_no": dep_art.get("madde_no", ""),
                            "alt_madde_basligi": dep_art.get("madde_basligi", ""),
                            "alt_mevcut_metin": dep_curr_txt,
                            "iliski_tipi": e.get("iliski_tipi", "DAYANAK_ALIR"),
                            "durum": dep_status,
                            "is_harmonized": dep_ok,
                        }
                    )

            comparison_items.append(
                {
                    "madde_id": m_id,
                    "mevzuat_adi": dec.get("mevzuat_adi") or doc_info.get("mevzuat_adi", ""),
                    "norm_turu": doc_info.get("norm_turu", "Mevzuat"),
                    "norm_seviyesi": doc_info.get("norm_seviyesi", 3),
                    "madde_no": dec.get("madde_no") or doc_info.get("madde_no", ""),
                    "madde_basligi": dec.get("madde_basligi") or doc_info.get("madde_basligi", ""),
                    "is_primary": bool(dec.get("is_primary")),
                    "decision": decision_status,
                    "rationale": dec.get("rationale", ""),
                    "original_text": orig_txt,
                    "final_text": final_txt,
                    "left_diff_html": split_diff["left_html"],
                    "right_diff_html": split_diff["right_html"],
                    "added_words": diff_stats["added_words"],
                    "removed_words": diff_stats["removed_words"],
                    "upper_norms": uppers_for_item,
                    "dependents": dependents_for_item,
                    "uyum_durumu": self._uyum_durumu(dec)["etiket"],
                    "uyum_kodu": self._uyum_durumu(dec)["kod"],
                    "denetim_gerekcesi": dec.get("audit_gerekce", ""),
                }
            )

        # 2. Kabul Edilen Değişikliklerin Kendi Arasındaki Tutarlılık Analizi
        approved_items = [
            it for it in comparison_items if it["decision"] in ("ONAYLANDI", "TASLAK_ACIK")
        ]
        consistency_notes: List[str] = []
        consistency_status = "TUTARLI"
        if len(approved_items) >= 2:
            primary_item = next((it for it in approved_items if it["is_primary"]), approved_items[0])
            p_low = primary_item["final_text"].lower()
            sub_items = [it for it in approved_items if it["madde_id"] != primary_item["madde_id"]]

            # Elektronik ortam vs yazılı dilekçe kontrolü
            if "elektronik ortam" in p_low:
                for s_it in sub_items:
                    if "yazılı dilekçe" in s_it["final_text"].lower() and "elektronik" not in s_it["final_text"].lower():
                        consistency_status = "TERIM_FARKLILIGI_UYARISI"
                        consistency_notes.append(
                            f"Ana maddede ({primary_item['mevzuat_adi']} {primary_item['madde_no']}) 'elektronik ortam' usulü kabul edilmişken, "
                            f"alt maddede ({s_it['mevzuat_adi']} {s_it['madde_no']}) yalnızca 'yazılı dilekçe' ifadesi yer almaktadır."
                        )
            elif "yazılı dilekçe" in p_low:
                for s_it in sub_items:
                    if "elektronik ortam" in s_it["final_text"].lower() and "yazılı" not in s_it["final_text"].lower():
                        consistency_status = "TERIM_FARKLILIGI_UYARISI"
                        consistency_notes.append(
                            f"Ana maddede ({primary_item['mevzuat_adi']} {primary_item['madde_no']}) 'yazılı dilekçe' usulü kabul edilmişken, "
                            f"alt maddede ({s_it['mevzuat_adi']} {s_it['madde_no']}) 'elektronik ortam' ifadesi yer almaktadır."
                        )

            # H5: Ana maddede değiştirilen süre/sayı ifadeleri (örn. "15 gün" -> "30 gün") alt maddelerde
            # eski değeriyle kalmışsa uyar. Bu, "elektronik ortam / yazılı dilekçe" dışındaki ilk genel kontrol.
            removed_vals, added_vals = _changed_quantities(
                primary_item["original_text"], primary_item["final_text"]
            )
            if removed_vals and added_vals:
                for s_it in sub_items:
                    stale = sorted(v for v in removed_vals if v in _quantities(s_it["final_text"]))
                    if stale:
                        consistency_status = "TERIM_FARKLILIGI_UYARISI"
                        consistency_notes.append(
                            f"Ana maddede ({primary_item['mevzuat_adi']} {primary_item['madde_no']}) "
                            f"{', '.join(sorted(removed_vals))} ifadesi {', '.join(sorted(added_vals))} olarak değiştirildi; "
                            f"alt maddede ({s_it['mevzuat_adi']} {s_it['madde_no']}) hâlâ {', '.join(stale)} geçiyor."
                        )

        if not consistency_notes:
            if len(approved_items) >= 2:
                consistency_notes.append(
                    f"Kabul edilen {len(approved_items)} madde değişikliği arasında otomatik kontrollerde "
                    "(süre/sayı ifadeleri ve başvuru usulü terimleri) bir farklılık bulunmadı. "
                    "Bu kontrol hukuki incelemenin yerini tutmaz."
                )
            elif len(approved_items) == 1:
                one = approved_items[0]
                consistency_notes.append(
                    f"'{one['mevzuat_adi']} — {one['madde_no']}' değişikliği için üst norm denetimi sonucu: "
                    f"{one['uyum_durumu']}."
                )

        # 2b. Gerçek son kontrol (04.12): bozuk fıkra/bent atıfları (kural), atıfı olmayan ilgili maddeler
        # (anlamsal arama) ve değişen maddelerin SON metinlerinin LLM ile birlikte denetimi.
        final_review = self._run_final_review(approved_items, upper_norm_relations)
        for v in final_review.get("madde_degerlendirmeleri", []):
            if v["kod"] != "UYUMLU":
                label = "üst norma aykırılık şüphesi" if v["kod"] == "IHLAL" else "son kontrol uyarısı"
                audit_problem_items.append(f"{v['etiket']}: {label} ({v['gerekce']})")

        # 3. Otomatik Geçici Madde (İntibak Hükmü) Önerisi Hazırla
        primary_id = self.session.primary_madde_id or (
            comparison_items[0]["madde_id"] if comparison_items else None
        )
        if not primary_id:
            raise ValueError("Kontrol edilecek bir değişiklik yok. Önce masada bir madde düzenleyin.")
        primary_art_info = self.session.doc_loader.get_article(primary_id) or {}
        primary_mev_id = primary_art_info.get("mevzuat_id") or "mevzuat:odtu_lisans_yonetmeligi"
        primary_full_doc = self.session.doc_loader.get_full_document(primary_mev_id) or {}
        primary_mev_adi = primary_full_doc.get("mevzuat_adi") or primary_art_info.get("mevzuat_adi") or "İlgili Yönetmelik"
        primary_madde_no = primary_art_info.get("madde_no") or "İlgili Madde"

        existing_gm_count = sum(
            1
            for m in (primary_full_doc.get("maddeler") or [])
            if "geçici madde" in str(m.get("madde_no", "")).lower()
        )
        next_gm_no = f"Geçici Madde {existing_gm_count + 1}"
        gm_decision_key = f"madde:{primary_mev_id.split(':')[-1]}_intibak_gm"
        existing_gm_dec = self.session.package_decisions.get(gm_decision_key)

        default_gm_text = (
            f"(1) Bu {primary_art_info.get('norm_turu', 'Mevzuat')}in {primary_madde_no} hükmünde yapılan "
            f"değişikliklerin yürürlüğe girdiği tarihten önce ilgili programa kayıtlı olan öğrenciler hakkında, "
            f"öğrencinin lehine olan hükümler saklı kalmak kaydıyla bu değişiklik hükümleri uygulanır.\n"
            f"(2) Değişikliğin yürürlüğe girdiği eğitim-öğretim yarıyılında başlatılmış olan başvuru, sınav ve "
            f"değerlendirme süreçleri, öğrencilerin kazanılmış hakları korunacak şekilde ilgili yönetim kurulu "
            f"kararıyla sonuçlandırılır."
        )
        default_gm_rationale = (
            f"{primary_mev_adi} — {primary_madde_no} kapsamında yapılan düzenlemenin mevcut kayıtlı "
            f"öğrencilerde hak kaybına yol açmaması ve geçiş sürecinin hukuki güvenlik ilkesine uygun "
            f"yürütülmesi amacıyla intibak hükmü olarak hazırlanmıştır."
        )
        transitional_proposal = {
            "madde_id": gm_decision_key,
            "mevzuat_id": primary_mev_id,
            "mevzuat_adi": primary_mev_adi,
            "gecici_madde_no": existing_gm_dec["madde_no"] if existing_gm_dec else next_gm_no,
            "proposed_text": existing_gm_dec["proposed_text"] if existing_gm_dec else default_gm_text,
            "rationale": existing_gm_dec["rationale"] if existing_gm_dec else default_gm_rationale,
            "is_approved": bool(existing_gm_dec and existing_gm_dec.get("decision") == "ONAYLANDI"),
        }

        # 4. Değişikliklerin İşlendiği Tam Belge Son Hali Önizlemesi (Belge Bazlı)
        modified_mevzuat_ids: List[str] = []
        for m_id in decisions_map:
            if m_id.endswith("_intibak_gm"):
                continue
            art_info = self.session.doc_loader.get_article(m_id)
            mev_id = art_info.get("mevzuat_id") if art_info else None
            if mev_id and mev_id not in modified_mevzuat_ids:
                modified_mevzuat_ids.append(mev_id)

        modified_documents_preview: List[Dict[str, Any]] = []
        for mev_id in modified_mevzuat_ids:
            full_doc = self.session.doc_loader.get_full_document(mev_id)
            if not full_doc:
                continue
            merged_articles: List[Dict[str, Any]] = []
            modified_count_in_doc = 0
            for orig_art in full_doc.get("maddeler", []):
                art_id = orig_art["madde_id"]
                dec = decisions_map.get(art_id)
                if dec and dec.get("decision") in ("ONAYLANDI", "TASLAK_ACIK"):
                    modified_count_in_doc += 1
                    s_diff = generate_split_diff_html(dec["original_text"], dec["proposed_text"])
                    d_stats = get_diff_statistics(dec["original_text"], dec["proposed_text"])
                    merged_articles.append(
                        {
                            "madde_id": art_id,
                            "bolum": orig_art.get("bolum", ""),
                            "madde_no": orig_art.get("madde_no", ""),
                            "madde_basligi": orig_art.get("madde_basligi", ""),
                            "original_text": orig_art.get("tam_metin", ""),
                            "tam_metin": dec["proposed_text"],
                            "rendered_html": s_diff["right_html"],
                            "is_modified": True,
                            "rationale": dec.get("rationale", ""),
                            "decision": dec.get("decision"),
                            "is_new_transitional": False,
                            "added_words": d_stats["added_words"],
                            "removed_words": d_stats["removed_words"],
                        }
                    )
                else:
                    merged_articles.append(
                        {
                            "madde_id": art_id,
                            "bolum": orig_art.get("bolum", ""),
                            "madde_no": orig_art.get("madde_no", ""),
                            "madde_basligi": orig_art.get("madde_basligi", ""),
                            "original_text": orig_art.get("tam_metin", ""),
                            "tam_metin": orig_art.get("tam_metin", ""),
                            "rendered_html": "",
                            "is_modified": False,
                            "is_new_transitional": False,
                            "added_words": 0,
                            "removed_words": 0,
                        }
                    )

            # Eğer bu belge için onaylanmış bir Geçici Madde (İntibak Hükmü) varsa belgenin sonuna ekle
            doc_gm_key = f"madde:{mev_id.split(':')[-1]}_intibak_gm"
            if doc_gm_key in decisions_map and decisions_map[doc_gm_key].get("decision") == "ONAYLANDI":
                gm_dec = decisions_map[doc_gm_key]
                modified_count_in_doc += 1
                merged_articles.append(
                    {
                        "madde_id": doc_gm_key,
                        "bolum": "GEÇİŞ VE İNTİBAK HÜKÜMLERİ",
                        "madde_no": gm_dec.get("madde_no", "Geçici Madde"),
                        "madde_basligi": gm_dec.get("madde_basligi", "İntibak ve Geçiş Hükmü"),
                        "original_text": "",
                        "tam_metin": gm_dec.get("proposed_text", ""),
                        "rendered_html": "",
                        "is_modified": True,
                        "is_new_transitional": True,
                        "is_transitional": True,
                        "added_words": len((gm_dec.get("proposed_text") or "").split()),
                        "removed_words": 0,
                        "rationale": gm_dec.get("rationale", ""),
                        "decision": gm_dec.get("decision"),
                    }
                )

            doc_preview_entry = {
                "mevzuat_id": mev_id,
                "mevzuat_adi": full_doc["mevzuat_adi"],
                "norm_turu": full_doc["norm_turu"],
                "norm_seviyesi": full_doc["norm_seviyesi"],
                "total_articles": len(merged_articles),
                "modified_articles_count": modified_count_in_doc,
                "modified_count": modified_count_in_doc,
                "maddeler": merged_articles,
                "articles": merged_articles,
            }
            doc_slug = mev_id.split(":")[-1]
            full_docx_path = export_full_modified_document_docx(
                doc_preview_entry,
                output_filename=self.session.export_filename(
                    f"kontrol_tam_belge_{doc_slug}", ".docx"
                ),
                output_dir=self.session.exports_dir,
            )
            updated_pdf_path = self.session._safe_pdf(
                export_document_pdf,
                doc_preview_entry,
                output_filename=self.session.export_filename(f"kontrol_guncel_metin_{doc_slug}", ".pdf"),
                output_dir=self.session.exports_dir,
            )
            doc_preview_entry["full_docx_filename"] = (
                Path(full_docx_path).name if full_docx_path else None
            )
            doc_preview_entry["updated_pdf_filename"] = (
                Path(updated_pdf_path).name if updated_pdf_path else None
            )
            modified_documents_preview.append(doc_preview_entry)

        total_docs_in_db = len(self.session.doc_loader.documents_by_id)
        total_articles_in_db = len(self.session.doc_loader.article_index_map)
        overall_status = (
            "TAM_UYUMLU"
            if (
                not cross_check_warnings and consistency_status == "TUTARLI" and not audit_problem_items
                and not final_review.get("sorun_sayisi")
            )
            else "INCELEME_ONERILEN_MADDELER_VAR"
        )

        # 5. Resmi Senato Sunum Özeti ve Genel Gerekçe (Sekme 4)
        unique_uppers: List[str] = []
        for u in upper_norm_relations:
            u_label = f"{u.get('ust_mevzuat_adi', '')} — {u.get('ust_madde_no', '')}".strip(" —")
            if u_label and u_label not in unique_uppers:
                unique_uppers.append(u_label)
        if not unique_uppers:
            unique_uppers.append("2547 Sayılı Yükseköğretim Kanunu (m.14 ve ilgili hükümler)")

        senate_articles_summary = []
        for item in comparison_items:
            senate_articles_summary.append(
                {
                    "mevzuat_adi": item["mevzuat_adi"],
                    "madde_no": item["madde_no"],
                    "madde_basligi": item["madde_basligi"],
                    "decision": item["decision"],
                    "rationale": item.get("rationale") or "Hizmet ve mevzuat uyumu gereği düzenlenmiştir.",
                }
            )

        mod_doc_names = [d["mevzuat_adi"] for d in modified_documents_preview]
        gm_approved = bool(transitional_proposal and transitional_proposal.get("is_approved"))
        gm_note = (
            f"Ayrıca mevcut kayıtlı öğrencilerin kazanılmış haklarının korunması amacıyla "
            f"{transitional_proposal['mevzuat_adi']} bünyesine '{transitional_proposal['gecici_madde_no']}' "
            f"(İntibak Hükmü) eklenmiştir."
            if gm_approved
            else "Geçiş dönemine ilişkin intibak hükmü komisyon değerlendirmesine sunulmuştur."
        )

        senate_summary = {
            "baslik": "T.C. ORTA DOĞU TEKNİK ÜNİVERSİTESİ SENATOSUNA SUNULAN MEVZUAT DEĞİŞİKLİK TASLAĞI VE GENEL GEREKÇE",
            "tarih": time.strftime("%d.%m.%Y"),
            "konu": (
                f"{', '.join(mod_doc_names) if mod_doc_names else 'İlgili Üniversite Mevzuatı'} "
                f"kapsamında hazırlanan {approved_count} maddelik değişiklik ve alt norm intibak paketi"
                + (f" (ayrıca {open_draft_count} madde onaylanmamış taslak hâlindedir)" if open_draft_count else "")
                + "."
            ),
            "dayanak_ust_normlar": unique_uppers,
            "degisen_belgeler": [
                {
                    "mevzuat_adi": d["mevzuat_adi"],
                    "norm_turu": d["norm_turu"],
                    "modified_count": d["modified_count"],
                }
                for d in modified_documents_preview
            ],
            "genel_gerekce": (
                f"Üniversitemiz eğitim-öğretim ve idari süreçlerinin güncellenmesi ihtiyacı doğrultusunda; "
                f"{', '.join(mod_doc_names) if mod_doc_names else 'ilgili mevzuat'} üzerinde toplam "
                f"{approved_count} madde değişikliği kabul edilmiş, {rejected_count} alt maddede ise mevcut "
                f"yürürlükteki metnin korunması kararlaştırılmıştır. "
                + (
                    f"{open_draft_count} madde üzerindeki taslak henüz onaylanmamış olup bu pakete dahil değildir. "
                    if open_draft_count
                    else ""
                )
                + (
                    # H5: "aşan husus bulunmamaktadır" beyanı yalnızca her metin gerçekten denetlenip
                    # uyumlu bulunduysa yazılır; aksi hâlde sorunlu maddeler açıkça belirtilir.
                    f"Değişiklik metinleri {'; '.join(unique_uppers)} hükümlerine uygunluk açısından "
                    f"otomatik üst norm denetiminden geçirilmiş ve emredici sınırları aşan bir husus tespit edilmemiştir. "
                    if not audit_problem_items
                    else "Otomatik üst norm denetiminde şu maddeler için inceleme gerekmektedir: "
                    + "; ".join(audit_problem_items)
                    + ". "
                )
                + gm_note
            ),
            "madde_kararlari": senate_articles_summary,
            "uyumluluk_durumu": overall_status,
            "gecici_madde_eklendi": gm_approved,
        }

        total_ms = round((time.perf_counter() - t_start) * 1000, 2)

        report = {
            "overall_status": overall_status,
            "total_documents_scanned": total_docs_in_db,
            "total_articles_scanned": total_articles_in_db,
            "total_graph_edges_scanned": len(self.local_graph_edges),
            "total_processed_articles": len(comparison_items),
            "approved_changes_count": approved_count,
            "open_draft_count": open_draft_count,
            "rejected_changes_count": rejected_count,
            "audit_problem_items": audit_problem_items,
            "internal_consistency_status": consistency_status,
            "internal_consistency_notes": consistency_notes,
            "comparison_items": comparison_items,
            "upper_norm_relations": upper_norm_relations,
            "cross_check_warnings": cross_check_warnings,
            "final_review": final_review,
            "transitional_article_proposal": transitional_proposal,
            "modified_documents_preview": modified_documents_preview,
            "senate_summary": senate_summary,
            "latency_ms": total_ms,
        }
        cetvel_path = (
            self.session._safe_pdf(
                export_comparison_pdf,
                modified_documents_preview,
                output_filename=self.session.export_filename("kontrol_karsilastirma_cetveli", ".pdf"),
                output_dir=self.session.exports_dir,
            )
            if modified_documents_preview
            else None
        )
        report["comparison_pdf_filename"] = Path(cetvel_path).name if cetvel_path else None
        self.session.full_check_report = report
        return report
