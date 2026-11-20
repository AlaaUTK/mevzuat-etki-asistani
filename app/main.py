"""
Mevzuat Copilot v2.0 — FastAPI Tabanlı Durum Bilgili (Stateful) Mevzuat IDE Sunucusu
(app/main.py).

Streamlit tamamen kaldırılmıştır. Bu sunucu:
  - Yan yana PDF mizanpajlı karşılaştırma görünümünü (VS Code Split-Diff),
  - Versiyon yığınını (`v0 -> v1 -> v2...`) ve 0 ms geri alma (Undo/Redo) işlemlerini,
  - Kırmızı Duvar (`BLOKLAYICI_KIRMIZI_DUVAR`) taslak koruma ve Ajan 3 müzakereci tavsiyelerini,
  - Domino Etkisi kuyruğunu ve etkilenen alt maddelere zincirleme geçişi,
  - Canlı `vis-network` bilgi grafını ve `.docx` cetvel indirme uç noktalarını
sayfa yenilenmesi olmadan (Zero-Reload SPA) sunar.
"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.components.graph_view import (
    build_full_corpus_graph_data,
    build_legislation_graph_data,
)
from app.components.pdf_diff_viewer import serialize_comparison_view_for_api
from src.agents.stateful_orchestrator import StatefulMevzuatOrchestrator

STATIC_DIR = Path(__file__).resolve().parent / "static"
OUTPUTS_DIR = PROJECT_ROOT / "data" / "processed" / "exports"
SAVED_SESSIONS_DIR = PROJECT_ROOT / "data" / "processed" / "saved_sessions"
SAVED_SESSIONS_DIR.mkdir(parents=True, exist_ok=True)


class TurnRequest(BaseModel):
    message: str
    selected_quote: Optional[str] = None


class ManualEditRequest(BaseModel):
    new_text: str
    note: Optional[str] = ""


class VersionSelectRequest(BaseModel):
    version_index: int


class OpenArticleRequest(BaseModel):
    madde_id: str


class ArticleDecisionRequest(BaseModel):
    decision: str  # "ONAYLANDI" | "ONAYLANMADI"


class SelectDocumentRequest(BaseModel):
    mevzuat_id: Optional[str] = None


class TransitionalApproveRequest(BaseModel):
    mevzuat_id: str
    gecici_madde_no: str
    gecici_madde_text: str
    rationale: Optional[str] = ""


class SaveWorkspaceRequest(BaseModel):
    name: str


class WorkspaceIdRequest(BaseModel):
    workspace_id: str


class IDEStateStore:
    """
    Tekil (Singleton) Oturum Yöneticisi:
    Hem `StatefulMevzuatOrchestrator` örneğini hem de arayüzdeki sohbet ve denetim
    kayıtlarını (audit_logs) thread-safe olarak tutar.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.orchestrator = StatefulMevzuatOrchestrator()
        self.chat_history: List[Dict[str, Any]] = []
        self.audit_logs: List[Dict[str, Any]] = []
        self.last_turn_result: Optional[Dict[str, Any]] = None
        self.pending_adaptation_madde_id: Optional[str] = None
        self.adapting_cascade_ids: set[str] = set()
        self.full_graph_data: Dict[str, Any] = build_full_corpus_graph_data(
            self.orchestrator.session.doc_loader
        )

    def list_saved_workspaces(self) -> List[Dict[str, Any]]:
        SAVED_SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
        items: List[Dict[str, Any]] = []
        for fpath in sorted(
            SAVED_SESSIONS_DIR.glob("*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        ):
            try:
                raw = json.loads(fpath.read_text(encoding="utf-8"))
                items.append(
                    {
                        "workspace_id": fpath.stem,
                        "name": raw.get("name", fpath.stem),
                        "saved_at": raw.get("saved_at", ""),
                        "primary_label": raw.get("primary_label", ""),
                        "decision_count": len((raw.get("snapshot") or {}).get("package_decisions", {})),
                    }
                )
            except Exception:
                continue
        return items

    def save_workspace(self, name: str) -> Dict[str, Any]:
        SAVED_SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
        clean_name = name.strip() or f"Çalışma {datetime.now().strftime('%d.%m %H:%M')}"
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", clean_name.lower()).strip("_") or "calisma"
        workspace_id = f"{slug}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        session = self.orchestrator.session
        p_id = session.primary_madde_id or session.active_madde_id
        p_doc = session.doc_loader.get_article(p_id) if p_id else None
        primary_label = (
            f"{p_doc.get('mevzuat_adi', '')} — {p_doc.get('madde_no', '')}".strip(" —")
            if p_doc
            else "Henüz madde seçilmedi"
        )
        payload = {
            "workspace_id": workspace_id,
            "name": clean_name,
            "saved_at": datetime.now().strftime("%d.%m.%Y %H:%M"),
            "primary_label": primary_label,
            "snapshot": session.export_session_snapshot(),
            "chat_history": self.chat_history,
            "audit_logs": self.audit_logs,
            "last_turn_result": self._serialize_turn_result(self.last_turn_result),
        }
        (SAVED_SESSIONS_DIR / f"{workspace_id}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        return {"workspace_id": workspace_id, "name": clean_name}

    def load_workspace(self, workspace_id: str) -> Dict[str, Any]:
        safe_id = Path(workspace_id).name
        fpath = SAVED_SESSIONS_DIR / f"{safe_id}.json"
        if not fpath.exists():
            raise FileNotFoundError(f"Kayıtlı çalışma bulunamadı: {safe_id}")
        raw = json.loads(fpath.read_text(encoding="utf-8"))
        self.orchestrator.session.load_session_snapshot(raw.get("snapshot") or {})
        self.chat_history = list(raw.get("chat_history") or [])
        self.audit_logs = list(raw.get("audit_logs") or [])
        self.pending_adaptation_madde_id = None
        self.adapting_cascade_ids.clear()
        self.last_turn_result = {
            "turn_action": "WORKSPACE_LOADED",
            "status_message": f"'{raw.get('name', safe_id)}' çalışması tüm versiyon geçmişi ve kararlarıyla geri yüklendi.",
            "comparison_view": self.orchestrator.session.get_active_comparison_view()
            if self.orchestrator.session.active_madde_id
            else None,
            "docx_path": self.orchestrator.session.consolidated_docx_path,
            "metrics": {"total_turn_latency_ms": 0.0},
        }
        return {"workspace_id": safe_id, "name": raw.get("name", safe_id)}

    def delete_workspace(self, workspace_id: str) -> None:
        safe_id = Path(workspace_id).name
        fpath = SAVED_SESSIONS_DIR / f"{safe_id}.json"
        if fpath.exists():
            fpath.unlink()

    def reset(self) -> None:
        with self.lock:
            self.orchestrator.session.reset_session()
            self.chat_history.clear()
            self.last_turn_result = None
            self.pending_adaptation_madde_id = None
            self.adapting_cascade_ids.clear()

    def clear_logs(self) -> None:
        with self.lock:
            self.audit_logs.clear()

    def build_client_state(self) -> Dict[str, Any]:
        session = self.orchestrator.session
        active_id = session.active_madde_id
        comp_raw = session.get_active_comparison_view() if active_id else None
        comp_serialized = serialize_comparison_view_for_api(comp_raw) if comp_raw else None

        versions_list: List[Dict[str, Any]] = []
        active_ver_idx = 0
        if active_id and active_id in session.version_stacks:
            active_ver_idx = session.active_version_index.get(active_id, 0)
            approved_ver = session.approved_articles.get(active_id)
            for idx, v in enumerate(session.version_stacks[active_id]):
                versions_list.append(
                    {
                        "index": idx,
                        "version_no": v.version_no,
                        "version_label": v.version_label,
                        "user_instruction": v.user_instruction,
                        "rationale": v.rationale,
                        "is_approved": bool(
                            approved_ver and approved_ver.version_no == v.version_no
                        ),
                        "is_active": idx == active_ver_idx,
                        "created_at": getattr(v, "timestamp", ""),
                    }
                )

        cached = (
            (session.get_cached_context(active_id) if active_id else None)
            or (
                session.get_cached_context(session.primary_madde_id)
                if session.primary_madde_id
                else None
            )
        )
        impact_data = (cached or {}).get("impact_analysis") or {}
        context_articles = (cached or {}).get("context_articles") or []

        target_article = (
            (comp_raw or {}).get("document_bundle", {}).get("target_article")
            if comp_raw
            else None
        )
        graph_data = (
            build_legislation_graph_data(
                target_madde=target_article or {},
                context_articles=context_articles,
                impact_data=impact_data,
            )
            if active_id
            else self.full_graph_data
        )

        consolidated_filename = None
        if session.consolidated_docx_path:
            cp = Path(session.consolidated_docx_path)
            if cp.exists():
                consolidated_filename = cp.name

        selected_doc_id = session.selected_mevzuat_id
        selected_doc_view = (
            session.doc_loader.get_full_document(selected_doc_id)
            if (selected_doc_id and not active_id)
            else None
        )

        primary_article_info = None
        if session.primary_madde_id:
            p_doc = session.doc_loader.get_article(session.primary_madde_id) or {}
            primary_article_info = {
                "madde_id": session.primary_madde_id,
                "mevzuat_adi": p_doc.get("mevzuat_adi", ""),
                "madde_no": p_doc.get("madde_no", ""),
                "madde_basligi": p_doc.get("madde_basligi", ""),
            }

        cascade_queue_serialized = []
        active_is_unadapted_cascade = False
        for item in session.cascade_queue:
            d = item.model_dump(mode="json")
            has_draft = len(session.version_stacks.get(item.madde_id, [])) > 1
            d["has_draft"] = has_draft
            d["is_adapting"] = item.madde_id in self.adapting_cascade_ids
            if item.madde_id == active_id and session.primary_approved and not has_draft:
                active_is_unadapted_cascade = True
            cascade_queue_serialized.append(d)

        effective_needs_adaptation = (
            self.pending_adaptation_madde_id
            or (active_id if active_is_unadapted_cascade else None)
        )

        return {
            "has_active_article": bool(active_id),
            "active_madde_id": active_id,
            "primary_madde_id": session.primary_madde_id,
            "primary_article_info": primary_article_info,
            "primary_approved": session.primary_approved,
            "all_cascade_completed": session.is_all_cascade_completed(),
            "needs_llm_adaptation_for": effective_needs_adaptation,
            "available_documents": session.doc_loader.list_all_documents(),
            "selected_mevzuat_id": selected_doc_id,
            "preselected_madde_id": session.preselected_madde_id,
            "selected_document_view": selected_doc_view,
            "full_check_report": session.full_check_report,
            "active_version_index": active_ver_idx,
            "versions": versions_list,
            "comparison_view": comp_serialized,
            "impact_analysis": impact_data,
            "context_articles": context_articles,
            "graph_data": graph_data,
            "full_graph_data": self.full_graph_data,
            "saved_workspaces": self.list_saved_workspaces(),
            "cascade_queue": cascade_queue_serialized,
            "cascade_active_pos": session.cascade_active_pos,
            "package_decisions": session.package_decisions,
            "last_turn": self._serialize_turn_result(self.last_turn_result),
            "docx_filename": consolidated_filename,
            "modified_document_exports": session.modified_document_exports,
            "chat_history": self.chat_history,
            "audit_logs": self.audit_logs,
        }

    def _serialize_turn_result(self, res: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not res:
            return None
        return {
            "turn_action": res.get("turn_action"),
            "turn_classification": res.get("turn_classification"),
            "status_message": res.get("status_message"),
            "conflict_report": res.get("conflict_report"),
            "advisor_response": res.get("advisor_response"),
            "draft_output": res.get("draft_output"),
            "cascade_item": res.get("cascade_item"),
            "docx_path": res.get("docx_path"),
            "docx_filename": Path(res["docx_path"]).name if res.get("docx_path") else None,
            "metrics": res.get("metrics"),
        }

    def record_turn(self, user_text: str, res: Dict[str, Any]) -> None:
        now_str = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
        short_time = datetime.now().strftime("%H:%M:%S")

        self.chat_history.append(
            {
                "role": "user",
                "content": user_text,
                "timestamp": short_time,
            }
        )

        turn_action = res.get("turn_action", "INFO_RESPONSE")
        conflict = res.get("conflict_report") or {}
        advisor = res.get("advisor_response") or {}
        draft = res.get("draft_output") or {}
        impact = res.get("impact_analysis") or {}
        comp = res.get("comparison_view") or {}
        curr_ver = comp.get("current_version")
        ver_label = curr_ver.version_label if hasattr(curr_ver, "version_label") else "v0"

        self.chat_history.append(
            {
                "role": "assistant",
                "turn_action": turn_action,
                "status_message": res.get("status_message", ""),
                "active_madde_id": comp.get("madde_id"),
                "version_label": ver_label,
                "conflict_report": conflict,
                "advisor_response": advisor,
                "draft_output": draft,
                "impact_score": impact.get("impact_score", 0),
                "risk_level": impact.get("risk_level", "DUSUK"),
                "docx_filename": Path(res["docx_path"]).name if res.get("docx_path") else None,
                "metrics": res.get("metrics") or {},
                "timestamp": short_time,
            }
        )

        # Denetim Kayıtlarına (Log) Ekle
        doc_bundle = comp.get("document_bundle") or {}
        total_ms = float((res.get("metrics") or {}).get("total_turn_latency_ms", 0.0))
        self.audit_logs.insert(
            0,
            {
                "id": len(self.audit_logs) + 1,
                "timestamp": now_str,
                "user_query": user_text,
                "turn_action": turn_action,
                "target_madde_id": comp.get("madde_id") or "-",
                "target_mevzuat": doc_bundle.get("mevzuat_adi") or "-",
                "version_label": ver_label,
                "conflict_level": conflict.get("conflict_level") or "UYUMLU",
                "ihlal_edilen_ust_norm": conflict.get("ihlal_edilen_ust_norm_id") or "Yok",
                "gerekce": conflict.get("gerekce") or draft.get("degisiklik_gerekcesi") or res.get("status_message"),
                "advisor_response": advisor,
                "draft_output": draft,
                "impact_score": impact.get("impact_score", 0),
                "risk_level": impact.get("risk_level", "DUSUK"),
                "docx_filename": Path(res["docx_path"]).name if res.get("docx_path") else None,
                "total_sec": round(total_ms / 1000.0, 2),
                "metrics": res.get("metrics") or {},
            },
        )


store = IDEStateStore()

app = FastAPI(
    title="Mevzuat Copilot v2.0 — Split-Diff Mevzuat IDE",
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/", response_class=HTMLResponse)
def serve_ide_index() -> HTMLResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="index.html bulunamadı.")
    return HTMLResponse(content=index_path.read_text(encoding="utf-8"))


@app.get("/api/state")
def get_state() -> Dict[str, Any]:
    with store.lock:
        return store.build_client_state()


@app.post("/api/prepare_turn")
def post_prepare_turn(req: TurnRequest) -> Dict[str, Any]:
    msg = (req.message or "").strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Boş mesaj gönderilemez.")
    with store.lock:
        prep = store.orchestrator.prepare_turn_target(msg)
        session = store.orchestrator.session
        if not prep.get("is_fast_undo"):
            target_id = prep.get("target_madde_id")
            store.pending_adaptation_madde_id = target_id
            art = session.doc_loader.get_article(target_id) if target_id else {}
            store.last_turn_result = {
                "turn_action": "TARGET_LOCATED_EDITING",
                "status_message": (
                    f"Hedef madde tespit edildi: {art.get('mevzuat_adi', '')} — {art.get('madde_no', '')} "
                    f"({art.get('madde_basligi', '')}). Düzenleme yapılıyor, lütfen bekleyiniz..."
                ),
                "comparison_view": session.get_active_comparison_view(),
                "docx_path": session.consolidated_docx_path,
                "metrics": {"total_turn_latency_ms": 0.0},
            }
        else:
            store.pending_adaptation_madde_id = None
        return store.build_client_state()


@app.post("/api/preselect_article")
def post_preselect_article(req: OpenArticleRequest) -> Dict[str, Any]:
    with store.lock:
        session = store.orchestrator.session
        store.pending_adaptation_madde_id = None
        art = session.preselect_article(req.madde_id)
        if art is None:
            store.last_turn_result = {
                "turn_action": "ARTICLE_DESELECTED",
                "status_message": (
                    "Madde seçimi kaldırıldı. Seçili mevzuat belgesi genelinde arama yapabilir veya doğrudan komut girebilirsiniz."
                ),
                "comparison_view": None,
                "docx_path": session.consolidated_docx_path,
                "metrics": {"total_turn_latency_ms": 0.0},
            }
        else:
            store.last_turn_result = {
                "turn_action": "ARTICLE_PRESELECTED",
                "status_message": (
                    f"{art.get('madde_no', '')} ({art.get('madde_basligi', '')}) seçildi. "
                    f"Bu madde üzerinde yapmak istediğiniz düzenlemeyi aşağıdaki komut alanından yazabilirsiniz (Seçimi kaldırmak için maddeye tekrar tıklayabilirsiniz)."
                ),
                "comparison_view": None,
                "docx_path": session.consolidated_docx_path,
                "metrics": {"total_turn_latency_ms": 0.0},
            }
        return store.build_client_state()


@app.post("/api/turn")
def post_turn(req: TurnRequest) -> Dict[str, Any]:
    msg = (req.message or "").strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Boş mesaj gönderilemez.")
    quote = (req.selected_quote or "").strip() or None
    with store.lock:
        store.pending_adaptation_madde_id = None
        res = store.orchestrator.process_turn(msg, selected_quote=quote)
        store.last_turn_result = res
        logged_msg = f"[Seçili Alıntı: \"{quote[:80]}\"] {msg}" if quote else msg
        store.record_turn(logged_msg, res)
        return store.build_client_state()


@app.post("/api/manual_edit")
def post_manual_edit(req: ManualEditRequest) -> Dict[str, Any]:
    new_txt = (req.new_text or "").strip()
    if not new_txt:
        raise HTTPException(status_code=400, detail="Madde metni boş olamaz.")
    with store.lock:
        store.pending_adaptation_madde_id = None
        res = store.orchestrator.apply_manual_edit(new_txt, req.note or "")
        store.last_turn_result = res
        if res.get("turn_action") != "MANUAL_EDIT_NO_CHANGE":
            log_label = f"[Manuel Metin Düzenlemesi] {req.note.strip()}" if (req.note and req.note.strip()) else "[Manuel Metin Düzenlemesi] Sağ panel üzerinden metin elle düzenlendi."
            store.record_turn(log_label, res)
        return store.build_client_state()


@app.post("/api/undo")
def post_undo() -> Dict[str, Any]:
    with store.lock:
        res = store.orchestrator.undo_step()
        store.last_turn_result = res
        store.record_turn("[Toolbar Aksiyonu] Bir önceki versiyona geri dön (Undo)", res)
        return store.build_client_state()


@app.post("/api/redo")
def post_redo() -> Dict[str, Any]:
    with store.lock:
        res = store.orchestrator.redo_step()
        store.last_turn_result = res
        store.record_turn("[Toolbar Aksiyonu] Bir sonraki versiyona ilerle (Redo)", res)
        return store.build_client_state()


@app.post("/api/select_version")
def post_select_version(req: VersionSelectRequest) -> Dict[str, Any]:
    with store.lock:
        session = store.orchestrator.session
        active_id = session.active_madde_id
        if not active_id or active_id not in session.version_stacks:
            raise HTTPException(status_code=400, detail="Açık madde bulunmuyor.")
        stack = session.version_stacks[active_id]
        if req.version_index < 0 or req.version_index >= len(stack):
            raise HTTPException(status_code=400, detail="Geçersiz versiyon indeksi.")
        session.active_version_index[active_id] = req.version_index
        chosen = stack[req.version_index]
        store.last_turn_result = {
            "turn_action": "VERSION_SELECTED",
            "status_message": f"Aktif görünüm '{chosen.version_label}' versiyonuna geçirildi.",
            "comparison_view": session.get_active_comparison_view(),
            "metrics": {"total_turn_latency_ms": 0.0},
        }
        return store.build_client_state()


@app.post("/api/domino_next")
def post_domino_next() -> Dict[str, Any]:
    with store.lock:
        msg = "Tamam bu düzenlemeyi beğendim, etkilenen maddeleri de bu düzenlemeye göre düzelt."
        res = store.orchestrator.process_turn(msg)
        store.last_turn_result = res
        store.record_turn(msg, res)
        return store.build_client_state()


@app.post("/api/decision")
def post_decision(req: ArticleDecisionRequest) -> Dict[str, Any]:
    with store.lock:
        session = store.orchestrator.session
        active_before = session.active_madde_id
        dec_res = session.record_article_decision(req.decision)
        store.pending_adaptation_madde_id = dec_res.get("needs_llm_adaptation_for")
        comp_after = (
            session.get_active_comparison_view() if session.active_madde_id else None
        )
        cached = (
            (session.get_cached_context(session.active_madde_id) if session.active_madde_id else None)
            or (session.get_cached_context(active_before) if active_before else None)
            or (session.get_cached_context(session.primary_madde_id) if session.primary_madde_id else None)
            or {}
        )
        res_bundle = {
            "turn_action": dec_res["action"],
            "status_message": dec_res["message"],
            "comparison_view": comp_after or {},
            "impact_analysis": (cached or {}).get("impact_analysis") or {},
            "conflict_report": None,
            "advisor_response": None,
            "draft_output": None,
            "docx_path": dec_res.get("consolidated_docx_path"),
            "metrics": {"total_turn_latency_ms": 0.0},
        }
        store.last_turn_result = res_bundle
        label_tr = (
            "Düzenlemeyi Onayla"
            if req.decision == "ONAYLANDI"
            else "Orijinal Halini Koru (Onaylama)"
        )
        store.record_turn(
            f"[Karar: {label_tr}] ({active_before})",
            res_bundle,
        )
        return store.build_client_state()


@app.post("/api/open_article")
def post_open_article(req: OpenArticleRequest) -> Dict[str, Any]:
    with store.lock:
        madde_id = req.madde_id.strip()
        session = store.orchestrator.session
        doc_info = session.doc_loader.get_article(madde_id) or {}
        clean_label = (
            f"{doc_info.get('mevzuat_adi', '')} — {doc_info.get('madde_no', '')}".strip(" —")
            or madde_id
        )
        is_cascade_item = any(
            q.madde_id == madde_id for q in session.cascade_queue
        )
        if session.primary_approved and is_cascade_item and madde_id != session.primary_madde_id:
            for idx, q_item in enumerate(session.cascade_queue):
                if q_item.madde_id == madde_id:
                    session.cascade_active_pos = idx
                    if q_item.status in ("BEKLIYOR", "ONAYLANMADI"):
                        q_item.status = "DUZENLENIYOR"
                        session.package_decisions.pop(madde_id, None)
                    break
            session.open_article(madde_id, neighbor_count=2)
            stack = session.version_stacks.get(madde_id, [])
            if len(stack) > 1 and session.active_version_index.get(madde_id, 0) == 0:
                session.active_version_index[madde_id] = len(stack) - 1
            has_adapted_draft = len(stack) > 1
            store.pending_adaptation_madde_id = None if has_adapted_draft else madde_id
            store.last_turn_result = {
                "turn_action": "CASCADE_ARTICLE_OPENING" if not has_adapted_draft else "CASCADE_ARTICLE_READY",
                "status_message": (
                    f"{clean_label} açıldı. Üst norm değişikliğine göre uyumlaştırma taslağı hazırlanıyor..."
                    if not has_adapted_draft
                    else f"{clean_label} karşılaştırma ekranında açıldı."
                ),
                "comparison_view": session.get_active_comparison_view(),
                "docx_path": session.consolidated_docx_path,
                "metrics": {"total_turn_latency_ms": 0.0},
            }
        else:
            store.pending_adaptation_madde_id = None
            if madde_id in session.version_stacks:
                session.open_article(madde_id, neighbor_count=2)
            else:
                store.orchestrator._ensure_article_and_context_loaded(
                    target_madde_id=madde_id,
                    search_query=madde_id,
                    top_n=5,
                )
            store.last_turn_result = {
                "turn_action": "ARTICLE_OPENED",
                "status_message": f"{clean_label} karşılaştırma ekranında açıldı.",
                "comparison_view": session.get_active_comparison_view(),
                "docx_path": session.consolidated_docx_path,
                "metrics": {"total_turn_latency_ms": 0.0},
            }
        return store.build_client_state()


@app.post("/api/adapt_cascade_article")
def post_adapt_cascade_article(req: OpenArticleRequest) -> Dict[str, Any]:
    madde_id = req.madde_id.strip()
    t_start = time.perf_counter()
    with store.lock:
        prep = store.orchestrator.prepare_cascade_adaptation_inputs(
            cascade_target_id=madde_id,
            switch_active=False,
        )
        if prep["already_has_draft"]:
            if store.pending_adaptation_madde_id == madde_id:
                store.pending_adaptation_madde_id = None
            return store.build_client_state()
        store.adapting_cascade_ids.add(madde_id)

    draft_out = None
    try:
        draft_out = store.orchestrator.drafter_agent.draft_incremental(
            user_instruction=prep["cascade_instruction"],
            target_madde=prep["target_art"],
            current_draft_text=prep["orig_text"],
            current_version_label="v0 (Orijinal)",
            previous_edit_history=[],
            context_maddeler=prep["ctx_bundle"]["context_articles"],
            impact_analysis=prep["ctx_bundle"]["impact_analysis"],
        )
    finally:
        with store.lock:
            store.adapting_cascade_ids.discard(madde_id)
            if store.pending_adaptation_madde_id == madde_id:
                store.pending_adaptation_madde_id = None

    with store.lock:
        res = store.orchestrator.finalize_cascade_adaptation(prep, draft_out, t_start)
        store.last_turn_result = res
        t_art = prep.get("target_art") or {}
        t_label = f"{t_art.get('mevzuat_adi', '')} — {t_art.get('madde_no', madde_id)}".strip(" —")
        store.record_turn(f"[Alt Madde İntibak Taslağı Üretildi] {t_label}", res)
        return store.build_client_state()


@app.post("/api/select_document")
def post_select_document(req: SelectDocumentRequest) -> Dict[str, Any]:
    with store.lock:
        session = store.orchestrator.session
        store.pending_adaptation_madde_id = None
        full_doc = session.select_document(req.mevzuat_id)
        if full_doc:
            store.last_turn_result = {
                "turn_action": "DOCUMENT_SELECTED",
                "status_message": (
                    f"'{full_doc['mevzuat_adi']}' ({full_doc['article_count']} madde) tam belge görünümünde açıldı. "
                    f"Aşağıdaki komut alanından değiştirmek istediğiniz maddeyi yazabilirsiniz (Örn: '10. maddeyi değiştirmek istiyorum, şunu ekle')."
                ),
                "comparison_view": None,
                "docx_path": session.consolidated_docx_path,
                "metrics": {"total_turn_latency_ms": 0.0},
            }
        else:
            store.last_turn_result = {
                "turn_action": "DOCUMENT_SELECTION_CLEARED",
                "status_message": "Belge filtresi kaldırıldı; genel mevzuat arama moduna geçildi.",
                "comparison_view": None,
                "docx_path": session.consolidated_docx_path,
                "metrics": {"total_turn_latency_ms": 0.0},
            }
        return store.build_client_state()


@app.post("/api/full_legislation_check")
def post_full_legislation_check() -> Dict[str, Any]:
    with store.lock:
        report = store.orchestrator.run_full_legislation_check()
        session = store.orchestrator.session
        status_txt = (
            f"Bütün Mevzuat Kontrolü Tamamlandı: {report['total_documents_scanned']} mevzuat belgesi "
            f"({report['total_articles_scanned']} madde, {report['total_graph_edges_scanned']} hiyerarşik bağlantı) tarandı. "
            f"Kabul edilen {report['approved_changes_count']} değişiklik tüm mevzuatla karşılaştırıldı."
        )
        res_bundle = {
            "turn_action": "FULL_LEGISLATION_CHECK_COMPLETED",
            "status_message": status_txt,
            "comparison_view": session.get_active_comparison_view() if session.active_madde_id else {},
            "docx_path": session.consolidated_docx_path,
            "metrics": {"total_turn_latency_ms": report.get("latency_ms", 0.0)},
        }
        store.last_turn_result = res_bundle
        store.record_turn("[Bütün Mevzuat Kontrolü ve Karşılaştırması]", res_bundle)
        return store.build_client_state()


@app.post("/api/approve_transitional_article")
def post_approve_transitional_article(req: TransitionalApproveRequest) -> Dict[str, Any]:
    with store.lock:
        session = store.orchestrator.session
        gm_res = session.approve_transitional_article(
            mevzuat_id=req.mevzuat_id,
            gecici_madde_no=req.gecici_madde_no,
            gecici_madde_text=req.gecici_madde_text,
            rationale=req.rationale or "",
        )
        report = store.orchestrator.run_full_legislation_check()
        res_bundle = {
            "turn_action": "TRANSITIONAL_ARTICLE_APPROVED",
            "status_message": gm_res["message"],
            "comparison_view": session.get_active_comparison_view() if session.active_madde_id else {},
            "docx_path": gm_res.get("consolidated_docx_path"),
            "metrics": {"total_turn_latency_ms": report.get("latency_ms", 0.0)},
        }
        store.last_turn_result = res_bundle
        store.record_turn(
            f"[Geçici Madde (İntibak Hükmü) Onaylandı] {req.gecici_madde_no}",
            res_bundle,
        )
        return store.build_client_state()


@app.post("/api/reset")
def post_reset() -> Dict[str, Any]:
    store.reset()
    with store.lock:
        return store.build_client_state()


@app.post("/api/clear_logs")
def post_clear_logs() -> Dict[str, Any]:
    store.clear_logs()
    with store.lock:
        return store.build_client_state()


@app.post("/api/workspaces/save")
def post_save_workspace(req: SaveWorkspaceRequest) -> Dict[str, Any]:
    with store.lock:
        saved = store.save_workspace(req.name)
        state = store.build_client_state()
        state["saved_workspace_info"] = saved
        return state


@app.post("/api/workspaces/load")
def post_load_workspace(req: WorkspaceIdRequest) -> Dict[str, Any]:
    with store.lock:
        try:
            store.load_workspace(req.workspace_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return store.build_client_state()


@app.post("/api/workspaces/delete")
def post_delete_workspace(req: WorkspaceIdRequest) -> Dict[str, Any]:
    with store.lock:
        store.delete_workspace(req.workspace_id)
        return store.build_client_state()


@app.get("/api/download_docx/{filename}")
def download_docx(filename: str) -> FileResponse:
    safe_name = Path(filename).name
    file_path = OUTPUTS_DIR / safe_name
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Word dosyası bulunamadı.")
    return FileResponse(
        path=str(file_path),
        filename=safe_name,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


@app.get("/api/download_pdf/{filename}")
def download_pdf(filename: str) -> FileResponse:
    safe_name = Path(filename).name
    file_path = OUTPUTS_DIR / safe_name
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="PDF dosyası bulunamadı.")
    return FileResponse(
        path=str(file_path),
        filename=safe_name,
        media_type="application/pdf",
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8501, reload=True)
