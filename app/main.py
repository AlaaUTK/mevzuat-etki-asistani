"""
Mevzuat Copilot v2.1 — Çok Kullanıcılı, Girişli FastAPI Sunucusu (app/main.py).

Bu sunucu:
  - `/` adresinde tek sayfalık kurumsal arayüzü (giriş ekranı + çalışma alanı) sunar,
  - `/api/auth/*` uç noktalarıyla kullanıcı kaydı, giriş ve çıkış işlemlerini yönetir,
  - Diğer tüm `/api/*` uç noktalarında giriş yapmış kullanıcının KENDİ çalışma alanını
    (`UserWorkspace`) kullanır; böylece birden fazla kişi aynı anda birbirini etkilemeden çalışır,
  - Word / PDF çıktılarını yalnızca dosyanın sahibi olan kullanıcıya indirir.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
import queue
import sys
import threading
import time
from typing import Any, Dict, Optional

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.auth import (  # noqa: E402
    SESSION_COOKIE_NAME,
    SESSION_TTL_HOURS,
    AuthError,
    AuthStore,
    registration_allowed,
)
from app.user_sessions import UserWorkspace, WorkspaceRegistry  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("mevzuat.api")

STATIC_DIR = Path(__file__).resolve().parent / "static"


# ----------------------------------------------------------------------
# İstek modelleri
# ----------------------------------------------------------------------
class LoginRequest(BaseModel):
    email: str
    password: str


class RegisterRequest(BaseModel):
    email: str
    full_name: str
    password: str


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


class DraftIdRequest(BaseModel):
    draft_id: str


class ChatAskRequest(BaseModel):
    message: str
    conversation_id: Optional[str] = None


class ChatStartDraftRequest(BaseModel):
    conversation_id: str
    message_index: int


# ----------------------------------------------------------------------
# Uygulama, paylaşılan bileşenler ve hata yönetimi
# ----------------------------------------------------------------------
auth_store = AuthStore()
registry = WorkspaceRegistry()

app = FastAPI(title="Mevzuat Copilot v2.1 — Çok Kullanıcılı Mevzuat Çalışma Alanı", version="2.1.0")
# Not: Arayüz aynı adresten sunulduğu için CORS'a gerek yoktur. Eski sürümdeki
# allow_origins=["*"] ayarı, herhangi bir sitenin yerel API'yi kullanabilmesine yol açıyordu (G2).
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.exception_handler(AuthError)
async def _auth_error_handler(_: Request, exc: AuthError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(ValueError)
async def _value_error_handler(_: Request, exc: ValueError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(httpx.HTTPError)
async def _upstream_error_handler(_: Request, exc: httpx.HTTPError) -> JSONResponse:
    logger.warning("Dış servis hatası: %s", exc)
    return JSONResponse(
        status_code=502,
        content={"detail": "Yapay zekâ veya veritabanı servisine ulaşılamadı. Lütfen biraz sonra tekrar deneyin."},
    )


@app.exception_handler(RuntimeError)
async def _runtime_error_handler(_: Request, exc: RuntimeError) -> JSONResponse:
    msg = str(exc)
    if msg.startswith("EvrenLLMClient"):
        logger.warning("LLM yanıtı doğrulanamadı: %s", msg)
        return JSONResponse(
            status_code=502,
            content={"detail": "Yapay zekâ modeli geçerli bir yanıt üretemedi. Komutu biraz daha açık yazıp tekrar deneyin."},
        )
    return JSONResponse(status_code=400, content={"detail": msg})


@app.exception_handler(Exception)
async def _unexpected_error_handler(_: Request, exc: Exception) -> JSONResponse:
    logger.exception("Beklenmeyen hata")
    return JSONResponse(
        status_code=500,
        content={"detail": "Beklenmeyen bir hata oluştu. Hata kaydı sunucu günlüğüne yazıldı."},
    )


def current_user(request: Request) -> Dict[str, Any]:
    user = auth_store.get_user_by_token(request.cookies.get(SESSION_COOKIE_NAME))
    if not user:
        raise HTTPException(status_code=401, detail="Oturumunuzun süresi doldu veya giriş yapılmadı.")
    return user


def current_ws(user: Dict[str, Any] = Depends(current_user)) -> UserWorkspace:
    return registry.get(user)


def _finish(ws: UserWorkspace) -> Dict[str, Any]:
    """Değişiklik yapan her işlemin sonunda: otomatik kaydet ve güncel durumu döndür."""
    ws.autosave()
    return ws.build_client_state()


def _simple_result(ws: UserWorkspace, action: str, message: str, with_view: bool = True) -> Dict[str, Any]:
    session = ws.session
    return {
        "turn_action": action,
        "status_message": message,
        "comparison_view": session.get_active_comparison_view() if (with_view and session.active_madde_id) else None,
        "docx_path": session.consolidated_docx_path,
        "metrics": {"total_turn_latency_ms": 0.0},
    }


# ----------------------------------------------------------------------
# Sayfa ve kimlik doğrulama
# ----------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def serve_index() -> HTMLResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="index.html bulunamadı.")
    return HTMLResponse(content=index_path.read_text(encoding="utf-8"))


@app.get("/api/auth/config")
def auth_config() -> Dict[str, Any]:
    return {"registration_allowed": registration_allowed()}


@app.post("/api/auth/register")
def auth_register(req: RegisterRequest) -> Dict[str, Any]:
    if not registration_allowed():
        raise HTTPException(status_code=403, detail="Yeni hesap oluşturma kapalı. Lütfen sistem yöneticisine başvurun.")
    # Sistemdeki ilk hesap otomatik olarak yönetici olur
    role = "yonetici" if auth_store.user_count() == 0 else "kullanici"
    user = auth_store.create_user(req.email, req.full_name, req.password, role=role)
    logger.info("Yeni kullanıcı kaydı: %s (%s)", user["email"], role)
    return {"user": user}


@app.post("/api/auth/login")
def auth_login(req: LoginRequest, response: Response) -> Dict[str, Any]:
    user, token = auth_store.authenticate(req.email, req.password)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_HOURS * 3600,
        httponly=True,  # JavaScript çereze erişemez
        samesite="strict",  # Başka sitelerden gelen isteklerde çerez gönderilmez (CSRF koruması)
        path="/",
    )
    # Her girişte masa boş açılır; açık çalışma (eşiği geçtiyse) taslaklarda bekler
    ws = registry.get(user)
    with ws.lock:
        ws.start_fresh()
    logger.info("Giriş: %s", user["email"])
    return {"user": user}


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response) -> Dict[str, Any]:
    auth_store.logout(request.cookies.get(SESSION_COOKIE_NAME))
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return {"ok": True}


@app.get("/api/auth/me")
def auth_me(user: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
    return {"user": user}


# ----------------------------------------------------------------------
# Külliyat (tüm kullanıcılar için ortak, salt okunur)
# ----------------------------------------------------------------------
@app.get("/api/corpus")
def get_corpus(_: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
    info = registry.corpus_info()
    info["full_graph_data"] = registry.full_graph_data
    return info


@app.get("/api/library/document")
def get_library_document(mevzuat_id: str, _: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
    doc = registry.doc_loader.get_full_document(mevzuat_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Mevzuat belgesi bulunamadı.")
    return doc


# ----------------------------------------------------------------------
# Kullanıcının çalışma alanı
# ----------------------------------------------------------------------
@app.get("/api/state")
def get_state(ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws.lock:
        return ws.build_client_state()


@app.post("/api/prepare_turn")
def post_prepare_turn(req: TurnRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    msg = (req.message or "").strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Boş komut gönderilemez.")
    with ws.lock:
        prep = ws.orchestrator.prepare_turn_target(msg)
        if not prep.get("is_fast_undo") and not prep.get("target_madde_id"):
            ws.pending_adaptation_madde_id = None
            ws.last_turn_result = _simple_result(
                ws,
                "TARGET_SEARCHING",
                "Komutun hangi maddeye ait olduğu belirlenemedi; aday maddeler aranıyor...",
                with_view=False,
            )
        elif not prep.get("is_fast_undo"):
            target_id = prep.get("target_madde_id")
            ws.pending_adaptation_madde_id = target_id
            art = ws.session.doc_loader.get_article(target_id) if target_id else {}
            art = art or {}
            ws.last_turn_result = _simple_result(
                ws,
                "TARGET_LOCATED_EDITING",
                f"Hedef madde bulundu: {art.get('mevzuat_adi', '')} — {art.get('madde_no', '')} "
                f"({art.get('madde_basligi', '')}). Düzenleme hazırlanıyor...",
            )
        else:
            ws.pending_adaptation_madde_id = None
        return ws.build_client_state()


@app.post("/api/preselect_article")
def post_preselect_article(req: OpenArticleRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws.lock:
        ws.pending_adaptation_madde_id = None
        art = ws.session.preselect_article(req.madde_id)
        if art is None:
            ws.last_turn_result = _simple_result(
                ws, "ARTICLE_DESELECTED", "Madde seçimi kaldırıldı.", with_view=False
            )
        else:
            ws.last_turn_result = _simple_result(
                ws,
                "ARTICLE_PRESELECTED",
                f"{art.get('madde_no', '')} ({art.get('madde_basligi', '')}) seçildi. "
                "Yapmak istediğiniz değişikliği aşağıdaki alana yazın.",
                with_view=False,
            )
        return _finish(ws)


@app.post("/api/turn")
def post_turn(req: TurnRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    msg = (req.message or "").strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Boş komut gönderilemez.")
    quote = (req.selected_quote or "").strip() or None
    with ws.lock:
        ws.pending_adaptation_madde_id = None
        res = ws.orchestrator.process_turn(msg, selected_quote=quote)
        ws.last_turn_result = res
        logged_msg = f"[Seçili Alıntı: \"{quote[:80]}\"] {msg}" if quote else msg
        ws.record_turn(logged_msg, res)
        return _finish(ws)


@app.post("/api/manual_edit")
def post_manual_edit(req: ManualEditRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    new_txt = (req.new_text or "").strip()
    if not new_txt:
        raise HTTPException(status_code=400, detail="Madde metni boş olamaz.")
    with ws.lock:
        ws.pending_adaptation_madde_id = None
        res = ws.orchestrator.apply_manual_edit(new_txt, req.note or "")
        ws.last_turn_result = res
        if res.get("turn_action") != "MANUAL_EDIT_NO_CHANGE":
            note = (req.note or "").strip()
            ws.record_turn(f"[Manuel Düzenleme] {note or 'Taslak metin elle düzenlendi.'}", res)
        return _finish(ws)


@app.post("/api/undo")
def post_undo(ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws.lock:
        res = ws.orchestrator.undo_step()
        ws.last_turn_result = res
        ws.record_turn("[Geri Al] Bir önceki versiyona dönüldü", res)
        return _finish(ws)


@app.post("/api/redo")
def post_redo(ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws.lock:
        res = ws.orchestrator.redo_step()
        ws.last_turn_result = res
        ws.record_turn("[İleri Al] Bir sonraki versiyona geçildi", res)
        return _finish(ws)


@app.post("/api/select_version")
def post_select_version(req: VersionSelectRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws.lock:
        session = ws.session
        active_id = session.active_madde_id
        if not active_id or active_id not in session.version_stacks:
            raise HTTPException(status_code=400, detail="Açık madde bulunmuyor.")
        stack = session.version_stacks[active_id]
        if req.version_index < 0 or req.version_index >= len(stack):
            raise HTTPException(status_code=400, detail="Geçersiz versiyon.")
        session.active_version_index[active_id] = req.version_index
        session.invalidate_full_check()
        chosen = stack[req.version_index]
        ws.last_turn_result = _simple_result(
            ws, "VERSION_SELECTED", f"Görünüm '{chosen.version_label}' versiyonuna geçirildi."
        )
        return _finish(ws)


@app.post("/api/domino_next")
def post_domino_next(ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws.lock:
        msg = "Tamam bu düzenlemeyi beğendim, etkilenen maddeleri de bu düzenlemeye göre düzelt."
        res = ws.orchestrator.process_turn(msg)
        ws.last_turn_result = res
        ws.record_turn(msg, res)
        return _finish(ws)


@app.post("/api/decision")
def post_decision(req: ArticleDecisionRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    if req.decision not in ("ONAYLANDI", "ONAYLANMADI"):
        raise HTTPException(status_code=400, detail="Geçersiz karar.")
    with ws.lock:
        session = ws.session
        active_before = session.active_madde_id
        dec_res = session.record_article_decision(req.decision)
        ws.pending_adaptation_madde_id = dec_res.get("needs_llm_adaptation_for")
        cached = (
            (session.get_cached_context(session.active_madde_id) if session.active_madde_id else None)
            or (session.get_cached_context(active_before) if active_before else None)
            or (session.get_cached_context(session.primary_madde_id) if session.primary_madde_id else None)
            or {}
        )
        res_bundle = {
            "turn_action": dec_res["action"],
            "status_message": dec_res["message"],
            "comparison_view": session.get_active_comparison_view() if session.active_madde_id else {},
            "impact_analysis": cached.get("impact_analysis") or {},
            "conflict_report": None,
            "advisor_response": None,
            "draft_output": None,
            "docx_path": dec_res.get("consolidated_docx_path"),
            "metrics": {"total_turn_latency_ms": 0.0},
        }
        if dec_res["action"] == "PRIMARY_REJECTED_PANEL_CLOSED" and ws.current_draft_id:
            # "Değişiklikten vazgeç": bu çalışmanın taslağı da silinir, masa yeni değişiklik ekranına döner
            draft_path = ws.drafts_dir / f"{ws.current_draft_id}.json"
            if draft_path.exists():
                draft_path.unlink()
            ws.current_draft_id = None
        ws.last_turn_result = res_bundle
        label_tr = "Düzenlemeyi Onayla" if req.decision == "ONAYLANDI" else "Orijinal Halini Koru"
        ws.record_turn(f"[Karar: {label_tr}] ({active_before})", res_bundle)
        return _finish(ws)


@app.post("/api/open_article")
def post_open_article(req: OpenArticleRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws.lock:
        madde_id = req.madde_id.strip()
        session = ws.session
        doc_info = session.doc_loader.get_article(madde_id)
        if not doc_info:
            raise HTTPException(status_code=404, detail="Madde bulunamadı.")
        clean_label = f"{doc_info.get('mevzuat_adi', '')} — {doc_info.get('madde_no', '')}".strip(" —") or madde_id
        is_cascade_item = any(q.madde_id == madde_id for q in session.cascade_queue)
        if session.primary_approved and is_cascade_item and madde_id != session.primary_madde_id:
            for idx, q_item in enumerate(session.cascade_queue):
                if q_item.madde_id == madde_id:
                    session.cascade_active_pos = idx
                    # Karar verilmiş (ONAYLANDI / ONAYLANMADI) madde yeniden açıldığında karar korunur;
                    # eskiden ONAYLANMADI kararı silinip madde tekrar "inceleniyor" durumuna dönüyordu.
                    if q_item.status == "BEKLIYOR":
                        q_item.status = "DUZENLENIYOR"
                    break
            decided = madde_id in session.package_decisions
            session.open_article(madde_id, neighbor_count=2)
            stack = session.version_stacks.get(madde_id, [])
            if not decided and len(stack) > 1 and session.active_version_index.get(madde_id, 0) == 0:
                session.active_version_index[madde_id] = len(stack) - 1
            has_adapted_draft = len(stack) > 1
            ws.pending_adaptation_madde_id = None if (has_adapted_draft or decided) else madde_id
            ws.last_turn_result = _simple_result(
                ws,
                "CASCADE_ARTICLE_READY" if has_adapted_draft else "CASCADE_ARTICLE_OPENING",
                f"{clean_label} açıldı."
                if has_adapted_draft
                else f"{clean_label} açıldı. Üst norm değişikliğine göre uyum taslağı hazırlanıyor...",
            )
        else:
            ws.pending_adaptation_madde_id = None
            if madde_id in session.version_stacks:
                session.open_article(madde_id, neighbor_count=2)
            else:
                ws.orchestrator._ensure_article_and_context_loaded(  # noqa: SLF001
                    target_madde_id=madde_id, search_query=madde_id, top_n=5
                )
            ws.last_turn_result = _simple_result(ws, "ARTICLE_OPENED", f"{clean_label} karşılaştırma ekranında açıldı.")
        return _finish(ws)


@app.post("/api/adapt_cascade_article")
def post_adapt_cascade_article(req: OpenArticleRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    madde_id = req.madde_id.strip()
    t_start = time.perf_counter()
    with ws.lock:
        if madde_id in ws.session.package_decisions:
            return ws.build_client_state()  # karar verilmiş maddeye öneri üretilmez
        prep = ws.orchestrator.prepare_cascade_adaptation_inputs(cascade_target_id=madde_id, switch_active=False)
        if prep["already_has_draft"]:
            if ws.pending_adaptation_madde_id == madde_id:
                ws.pending_adaptation_madde_id = None
            return ws.build_client_state()
        ws.adapting_cascade_ids.add(madde_id)
        epoch = ws.session_epoch

    draft_out = None
    cascade_report = None
    try:
        # Uzun LLM çağrısı kilit dışında yapılır; kullanıcı bu sırada ekranı kullanmaya devam edebilir
        draft_out = ws.orchestrator.drafter_agent.draft_incremental(
            user_instruction=prep["cascade_instruction"],
            target_madde=prep["target_art"],
            current_draft_text=prep["orig_text"],
            current_version_label="v0 (Orijinal)",
            previous_edit_history=[],
            context_maddeler=prep["ctx_bundle"]["context_articles"],
            impact_analysis=prep["ctx_bundle"]["impact_analysis"],
        )
        # H2: intibak taslağı kaydedilmeden önce üst norm denetiminden geçer (bu da kilit dışında)
        cascade_report = ws.orchestrator.audit_cascade_draft(prep, draft_out)
    finally:
        with ws.lock:
            ws.adapting_cascade_ids.discard(madde_id)
            if ws.pending_adaptation_madde_id == madde_id:
                ws.pending_adaptation_madde_id = None

    with ws.lock:
        if ws.session_epoch != epoch:
            # H15: LLM çağrısı sürerken masa sıfırlandı / başka bir çalışma yüklendi:
            # eski oturuma ait taslak yeni oturuma yazılmaz.
            return ws.build_client_state()
        if madde_id in ws.session.package_decisions:
            # Kullanıcı öneri beklenirken bu madde için karar verdi (ör. orijinal metni korudu): sonuç yok sayılır
            return ws.build_client_state()
        res = ws.orchestrator.finalize_cascade_adaptation(
            prep, draft_out, t_start, conflict_report=cascade_report
        )
        ws.last_turn_result = res
        t_art = prep.get("target_art") or {}
        t_label = f"{t_art.get('mevzuat_adi', '')} — {t_art.get('madde_no', madde_id)}".strip(" —")
        ws.record_turn(f"[Alt Madde Uyum Taslağı Üretildi] {t_label}", res)
        return _finish(ws)


@app.post("/api/select_document")
def post_select_document(req: SelectDocumentRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws.lock:
        ws.pending_adaptation_madde_id = None
        full_doc = ws.session.select_document(req.mevzuat_id)
        if full_doc:
            ws.last_turn_result = _simple_result(
                ws,
                "DOCUMENT_SELECTED",
                f"'{full_doc['mevzuat_adi']}' ({full_doc['article_count']} madde) açıldı. "
                "Değiştirmek istediğiniz maddeyi listeden seçin veya komut alanına yazın.",
                with_view=False,
            )
        else:
            ws.last_turn_result = _simple_result(
                ws, "DOCUMENT_SELECTION_CLEARED", "Belge seçimi kaldırıldı.", with_view=False
            )
        return _finish(ws)


@app.post("/api/full_legislation_check")
def post_full_legislation_check(ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws.lock:
        report = ws.orchestrator.run_full_legislation_check()
        res_bundle = _simple_result(
            ws,
            "FULL_LEGISLATION_CHECK_COMPLETED",
            f"Bütün mevzuat kontrolü tamamlandı: {report['total_documents_scanned']} belge, "
            f"{report['total_articles_scanned']} madde ve {report['total_graph_edges_scanned']} bağlantı tarandı; "
            f"{report['approved_changes_count']} değişiklik karşılaştırıldı.",
        )
        res_bundle["metrics"] = {"total_turn_latency_ms": report.get("latency_ms", 0.0)}
        ws.last_turn_result = res_bundle
        ws.record_turn("[Bütün Mevzuat Kontrolü]", res_bundle)
        return _finish(ws)


@app.post("/api/approve_transitional_article")
def post_approve_transitional_article(
    req: TransitionalApproveRequest, ws: UserWorkspace = Depends(current_ws)
) -> Dict[str, Any]:
    with ws.lock:
        gm_res = ws.session.approve_transitional_article(
            mevzuat_id=req.mevzuat_id,
            gecici_madde_no=req.gecici_madde_no,
            gecici_madde_text=req.gecici_madde_text,
            rationale=req.rationale or "",
        )
        report = ws.orchestrator.run_full_legislation_check()
        res_bundle = _simple_result(ws, "TRANSITIONAL_ARTICLE_APPROVED", gm_res["message"])
        res_bundle["docx_path"] = gm_res.get("consolidated_docx_path")
        res_bundle["metrics"] = {"total_turn_latency_ms": report.get("latency_ms", 0.0)}
        ws.last_turn_result = res_bundle
        ws.record_turn(f"[Geçici Madde Onaylandı] {req.gecici_madde_no}", res_bundle)
        return _finish(ws)


@app.post("/api/reset")
def post_reset(ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws.lock:
        ws.reset()
        return _finish(ws)


@app.post("/api/clear_logs")
def post_clear_logs(ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws.lock:
        ws.clear_logs()
        return _finish(ws)


@app.post("/api/workspaces/save")
def post_save_workspace(req: SaveWorkspaceRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws.lock:
        saved = ws.save_workspace(req.name)
        state = _finish(ws)
        state["saved_workspace_info"] = saved
        return state


@app.post("/api/workspaces/load")
def post_load_workspace(req: WorkspaceIdRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws.lock:
        try:
            ws.load_workspace(req.workspace_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return _finish(ws)


# ----------------------------------------------------------------------
# Mevzuat Sohbeti
# ----------------------------------------------------------------------
@app.get("/api/chat/conversations")
def get_chat_conversations(ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    return {"conversations": ws.list_conversations()}


@app.get("/api/chat/conversations/{conversation_id}")
def get_chat_conversation(conversation_id: str, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    conv = ws.get_conversation(conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Sohbet bulunamadı.")
    return {"conversation": conv}


@app.delete("/api/chat/conversations/{conversation_id}")
def delete_chat_conversation(conversation_id: str, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    ws.delete_conversation(conversation_id)
    return {"conversations": ws.list_conversations()}


@app.post("/api/chat/ask")
def post_chat_ask(req: ChatAskRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    msg = (req.message or "").strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Boş mesaj gönderilemez.")
    if len(msg) > 4000:
        raise HTTPException(status_code=400, detail="Mesaj çok uzun (en fazla 4000 karakter).")
    conv = ws.get_conversation(req.conversation_id) if req.conversation_id else None
    if conv is None:
        conv = ws.new_conversation(msg)
    history = conv["messages"]
    # Uzun LLM çağrısı masa kilidi (ws.lock) dışında yapılır; sohbet beklerken masa kullanılabilir
    reply = ws.chat_agent.answer(history, msg)
    history.append({"role": "user", "content": msg, "timestamp": reply.get("timestamp")})
    history.append(reply)
    ws.save_conversation(conv)
    return {"conversation": conv, "conversations": ws.list_conversations()}


def _sse(event: str, data: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


@app.post("/api/chat/ask_stream")
def post_chat_ask_stream(req: ChatAskRequest, ws: UserWorkspace = Depends(current_ws)) -> StreamingResponse:
    """
    /api/chat/ask'in akışlı (Server-Sent Events) hali. Olaylar:
      status {stage, text}  → aşama bilgisi (plan / arama / dusunuyor / yaziyor)
      delta  {text}         → cevap metninin yeni gelen parçası
      done   {conversation, conversations} → doğrulanmış nihai mesaj kaydedildi
      error  {detail}
    Cevap, istemci bağlantıyı kopardığında da arka planda tamamlanıp sohbete kaydedilir.
    """
    msg = (req.message or "").strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Boş mesaj gönderilemez.")
    if len(msg) > 4000:
        raise HTTPException(status_code=400, detail="Mesaj çok uzun (en fazla 4000 karakter).")
    conv = ws.get_conversation(req.conversation_id) if req.conversation_id else None
    if conv is None:
        conv = ws.new_conversation(msg)
    events: "queue.Queue[Optional[tuple]]" = queue.Queue()

    def worker() -> None:
        try:
            history = conv["messages"]
            reply = ws.chat_agent.answer(history, msg, emit=lambda kind, data: events.put((kind, data)))
            history.append({"role": "user", "content": msg, "timestamp": reply.get("timestamp")})
            history.append(reply)
            ws.save_conversation(conv)
            events.put(("done", {"conversation": conv, "conversations": ws.list_conversations()}))
        except Exception as exc:  # noqa: BLE001
            logger.exception("Sohbet cevabı üretilemedi")
            events.put(("error", {"detail": f"Cevap üretilemedi: {str(exc)[:300]}"}))
        finally:
            events.put(None)

    threading.Thread(target=worker, name="chat-stream", daemon=True).start()

    def stream():
        yield _sse("status", {"stage": "basladi", "text": "Mesaj alındı"})
        while True:
            try:
                item = events.get(timeout=15)
            except queue.Empty:
                yield ": canli\n\n"  # bağlantıyı açık tutan SSE yorumu
                continue
            if item is None:
                break
            yield _sse(*item)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/chat/start_draft")
def post_chat_start_draft(req: ChatStartDraftRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    """Sohbetteki değişiklik önerisini Değişiklik Masası'nda yeni bir çalışma olarak başlatır."""
    conv = ws.get_conversation(req.conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Sohbet bulunamadı.")
    msgs = conv.get("messages") or []
    if req.message_index < 0 or req.message_index >= len(msgs):
        raise HTTPException(status_code=400, detail="Geçersiz mesaj.")
    proposal = msgs[req.message_index].get("proposal")
    if not proposal:
        raise HTTPException(status_code=400, detail="Bu mesajda masada denenecek bir değişiklik önerisi yok.")
    madde_id = proposal["madde_id"]
    if not registry.doc_loader.get_article(madde_id):
        raise HTTPException(status_code=404, detail="Önerideki madde külliyatta bulunamadı.")
    talimat = proposal["talimat"]
    with ws.lock:
        ws.reset()  # açık çalışma eşiği geçtiyse zaten taslaklarda saklı
        ws.draft_origin = f"Sohbetten: {conv.get('title', '')[:50]}"
        ws.session.select_document(proposal.get("mevzuat_id") or None)
        ws.orchestrator._ensure_article_and_context_loaded(  # noqa: SLF001
            target_madde_id=madde_id, search_query=talimat, top_n=5
        )
        res = ws.orchestrator.process_turn(talimat)
        ws.last_turn_result = res
        ws.record_turn(f"[Sohbetten] {talimat}", res)
        state = _finish(ws)
    proposal["status"] = "MASADA_ACILDI"
    proposal["draft_id"] = ws.current_draft_id
    proposal["masa_sonucu"] = res.get("turn_action")  # ör. DRAFT_UPDATED veya RED_WALL_BLOCKED
    ws.save_conversation(conv)
    return {"state": state, "conversation": conv}


@app.post("/api/drafts/resume")
def post_resume_draft(req: DraftIdRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws.lock:
        try:
            ws.resume_draft(req.draft_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return _finish(ws)


@app.post("/api/drafts/delete")
def post_delete_draft(req: DraftIdRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws.lock:
        ws.delete_draft(req.draft_id)
        return ws.build_client_state()


@app.post("/api/workspaces/delete")
def post_delete_workspace(req: WorkspaceIdRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws.lock:
        ws.delete_workspace(req.workspace_id)
        return ws.build_client_state()


def _user_file(ws: UserWorkspace, filename: str) -> Path:
    safe_name = Path(filename).name  # dizin gezinmesine (../) karşı koruma
    file_path = ws.exports_dir / safe_name
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Dosya bulunamadı. Lütfen çıktıyı yeniden oluşturun.")
    return file_path


@app.get("/api/download_docx/{filename}")
def download_docx(filename: str, ws: UserWorkspace = Depends(current_ws)) -> FileResponse:
    fp = _user_file(ws, filename)
    return FileResponse(
        path=str(fp),
        filename=fp.name,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


@app.get("/api/download_pdf/{filename}")
def download_pdf(filename: str, ws: UserWorkspace = Depends(current_ws)) -> FileResponse:
    fp = _user_file(ws, filename)
    return FileResponse(path=str(fp), filename=fp.name, media_type="application/pdf")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8501)
