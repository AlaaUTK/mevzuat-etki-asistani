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

from contextlib import contextmanager
from datetime import datetime
import json
import linecache
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import queue
import os
import sys
import threading
import time
from typing import Any, Dict, List, Optional
import uuid

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# `.env` en başta yüklenir: app.auth içindeki SESSION_TTL_HOURS gibi ayarlar modül yüklenirken okunur
from dotenv import load_dotenv  # noqa: E402

load_dotenv(PROJECT_ROOT / ".env")

from app.auth import (  # noqa: E402
    APP_DATA_DIR,
    REVOKED_BY_ADMIN,
    REVOKED_DEACTIVATED,
    REVOKED_OTHER_LOGIN,
    REVOKED_PASSWORD_CHANGE,
    SESSION_COOKIE_NAME,
    SESSION_TTL_HOURS,
    AuthError,
    AuthStore,
    RateLimitedError,
    registration_allowed,
)
from app.admin import build_admin_overview  # noqa: E402
from src.agents import model_settings  # noqa: E402
from app.projects import ProjectNotFound, short_name  # noqa: E402
from app.user_sessions import UserWorkspace, WorkspaceRegistry  # noqa: E402

_LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"
logging.basicConfig(level=logging.INFO, format=_LOG_FORMAT)
# T5: sunucu günlüğü konsolun yanında dosyaya da yazılır (pencere kapansa da kaybolmaz).
# Dosya 2 MB'ı geçince döndürülür; en fazla 5 eski dosya tutulur.
LOGS_DIR = APP_DATA_DIR / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)
if not any(isinstance(h, RotatingFileHandler) for h in logging.getLogger().handlers):
    _file_handler = RotatingFileHandler(
        LOGS_DIR / "sunucu.log", maxBytes=2 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    _file_handler.setFormatter(logging.Formatter(_LOG_FORMAT))
    _file_handler.setLevel(logging.INFO)
    logging.getLogger().addHandler(_file_handler)
logger = logging.getLogger("mevzuat.api")

# T2: masa kilidi en fazla bu kadar beklenir; uzun bir işlem sürüyorsa istek bekletilmeden
# "işlem sürüyor" yanıtı (409) alır.
LOCK_WAIT_SEC = 1.5


class WorkspaceBusy(Exception):
    """Kullanıcının masasında başka bir işlem sürüyor."""

STATIC_DIR = Path(__file__).resolve().parent / "static"


# ----------------------------------------------------------------------
# İstek modelleri
# ----------------------------------------------------------------------
# T9: Her metin alanının bir üst sınırı vardır; aşırı uzun girdi LLM'e gönderilmeden reddedilir.
MAX_COMMAND_CHARS = 4000
MAX_ARTICLE_CHARS = 50_000


class LoginRequest(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=1024)


class RegisterRequest(BaseModel):
    email: str = Field(max_length=254)
    full_name: str = Field(max_length=200)
    password: str = Field(max_length=1024)


class TurnRequest(BaseModel):
    message: str = Field(max_length=MAX_COMMAND_CHARS)
    selected_quote: Optional[str] = Field(default=None, max_length=5000)


class ManualEditRequest(BaseModel):
    new_text: str = Field(max_length=MAX_ARTICLE_CHARS)
    note: Optional[str] = Field(default="", max_length=1000)


class OpenArticleRequest(BaseModel):
    madde_id: str = Field(max_length=200)


class ArticleDecisionRequest(BaseModel):
    decision: str = Field(max_length=20)  # "ONAYLANDI" | "ONAYLANMADI"


class SelectDocumentRequest(BaseModel):
    mevzuat_id: Optional[str] = Field(default=None, max_length=200)


class TransitionalApproveRequest(BaseModel):
    mevzuat_id: str = Field(max_length=200)
    gecici_madde_no: str = Field(max_length=100)
    gecici_madde_text: str = Field(max_length=MAX_ARTICLE_CHARS)
    rationale: Optional[str] = Field(default="", max_length=5000)


class ProjectIdRequest(BaseModel):
    project_id: str = Field(max_length=20)


class ProjectRenameRequest(BaseModel):
    project_id: str = Field(max_length=20)
    name: str = Field(default="", max_length=500)


class ChatAskRequest(BaseModel):
    message: str = Field(max_length=20_000)  # 4000 sınırı aşağıda Türkçe mesajla denetlenir
    conversation_id: Optional[str] = Field(default=None, max_length=200)


class ChatStartDraftRequest(BaseModel):
    conversation_id: str = Field(max_length=200)
    message_index: int = Field(ge=0, le=100_000)


_FIELD_LABELS = {
    "email": "E-posta", "password": "Şifre", "full_name": "Ad soyad", "message": "Komut / mesaj",
    "selected_quote": "Seçili alıntı", "new_text": "Madde metni", "note": "Not", "name": "Çalışma adı",
    "gecici_madde_text": "Geçici madde metni", "gecici_madde_no": "Geçici madde numarası",
    "rationale": "Gerekçe", "version_index": "Versiyon", "message_index": "Mesaj",
}


# ----------------------------------------------------------------------
# Uygulama, paylaşılan bileşenler ve hata yönetimi
# ----------------------------------------------------------------------
auth_store = AuthStore()
registry = WorkspaceRegistry()

def _env_flag(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "evet", "yes")


# T14: Otomatik API belgeleri (/docs, /redoc, /openapi.json) varsayılan olarak kapalıdır;
# geliştirme sırasında `.env` içinde ENABLE_API_DOCS=true ile açılabilir.
_API_DOCS = _env_flag("ENABLE_API_DOCS")
# T15: HTTPS arkasında çalışırken `.env` içinde COOKIE_SECURE=true yapılmalı (çerez yalnızca HTTPS'te gider)
COOKIE_SECURE = _env_flag("COOKIE_SECURE")
MAX_BODY_BYTES = 2 * 1024 * 1024  # T9: istek gövdesi üst sınırı
MAX_CHATS_PER_USER = 2  # T11: kullanıcı başına aynı anda cevap üretilen en fazla sohbet

app = FastAPI(
    title="Mevzuat Copilot v2.1 — Çok Kullanıcılı Mevzuat Çalışma Alanı",
    version="2.1.0",
    docs_url="/docs" if _API_DOCS else None,
    redoc_url="/redoc" if _API_DOCS else None,
    openapi_url="/openapi.json" if _API_DOCS else None,
)

# T15: Tarayıcı güvenlik başlıkları. Graf kütüphanesi (vis-network) unpkg.com'dan yüklenir;
# arayüz şablonları satır içi stil kullandığı için style-src'de 'unsafe-inline' gereklidir.
_CSP = (
    "default-src 'self'; script-src 'self' https://unpkg.com; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; object-src 'none'; "
    "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)
_SECURITY_HEADERS = {
    "Content-Security-Policy": _CSP,
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


@app.middleware("http")
async def _security_middleware(request: Request, call_next):
    # T9: Çok büyük istek gövdeleri okunmadan reddedilir
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_BODY_BYTES:
        return JSONResponse(status_code=413, content={"detail": "Gönderilen veri çok büyük."})
    response = await call_next(request)
    for key, value in _SECURITY_HEADERS.items():
        response.headers.setdefault(key, value)
    if COOKIE_SECURE:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response
# Not: Arayüz aynı adresten sunulduğu için CORS'a gerek yoktur. Eski sürümdeki
# allow_origins=["*"] ayarı, herhangi bir sitenin yerel API'yi kullanabilmesine yol açıyordu (G2).
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.exception_handler(AuthError)
async def _auth_error_handler(_: Request, exc: AuthError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(WorkspaceBusy)
async def _busy_handler(_: Request, exc: WorkspaceBusy) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={
            "detail": "Önceki işleminiz hâlâ sürüyor (ör. yapay zekâ taslak hazırlıyor). Bitince tekrar deneyin.",
            "busy": True,
        },
    )


@app.exception_handler(RequestValidationError)
async def _validation_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    """T9: Doğrulama hataları kullanıcıya Türkçe ve anlaşılır biçimde döner."""
    msgs = []
    for err in exc.errors()[:3]:
        field = str((err.get("loc") or ["", ""])[-1])
        label = _FIELD_LABELS.get(field, field or "Alan")
        ctx = err.get("ctx") or {}
        if err.get("type") == "string_too_long":
            msgs.append(f"{label} çok uzun (en fazla {ctx.get('max_length')} karakter).")
        elif err.get("type") == "missing":
            msgs.append(f"{label} alanı eksik.")
        else:
            msgs.append(f"{label} alanı geçersiz.")
    return JSONResponse(status_code=422, content={"detail": " ".join(msgs) or "Gönderilen bilgiler geçersiz."})


_PROJECT_CODE_DIRS = (str(PROJECT_ROOT / "app"), str(PROJECT_ROOT / "src"))


def _user_facing_message(exc: Exception) -> Optional[str]:
    """
    T12: Hata mesajı yalnızca BİZİM kodumuzun bilerek fırlattığı bir hataysa kullanıcıya gösterilir.
    Kütüphane / Python iç hataları (ör. "invalid literal for int()", dosya yolları, servis adresleri)
    kullanıcıya gitmez; ayrıntı sunucu günlüğüne yazılır.
    """
    tb = exc.__traceback__
    last = None
    while tb is not None:
        last = tb
        tb = tb.tb_next
    filename = last.tb_frame.f_code.co_filename if last else ""
    if not filename.startswith(_PROJECT_CODE_DIRS):
        return None
    # Kodumuzdaki int("abc") gibi bir çağrı da son çerçeveyi bizim dosyamızda bırakır; bu yüzden
    # hatanın fırlatıldığı satırın gerçekten bir `raise` satırı olması da aranır.
    if not linecache.getline(filename, last.tb_lineno).lstrip().startswith("raise"):
        return None
    msg = str(exc).strip()
    if not msg or "http://" in msg or "https://" in msg or "Traceback" in msg:
        return None
    return msg[:400]


def _internal_error(exc: Exception, status: int = 400) -> JSONResponse:
    logger.warning("İşlem hatası (%s): %s", type(exc).__name__, exc, exc_info=exc)
    return JSONResponse(status_code=status, content={"detail": "İşlem tamamlanamadı. Ayrıntı sunucu günlüğüne yazıldı."})


@app.exception_handler(ValueError)
async def _value_error_handler(_: Request, exc: ValueError) -> JSONResponse:
    msg = _user_facing_message(exc)
    return JSONResponse(status_code=400, content={"detail": msg}) if msg else _internal_error(exc)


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
    safe = _user_facing_message(exc)
    return JSONResponse(status_code=400, content={"detail": safe}) if safe else _internal_error(exc)


@app.exception_handler(Exception)
async def _unexpected_error_handler(_: Request, exc: Exception) -> JSONResponse:
    logger.exception("Beklenmeyen hata")
    return JSONResponse(
        status_code=500,
        content={"detail": "Beklenmeyen bir hata oluştu. Hata kaydı sunucu günlüğüne yazıldı."},
    )


def _client_info(request: Request) -> Dict[str, Optional[str]]:
    return {
        "ip": request.client.host if request.client else None,
        "user_agent": request.headers.get("user-agent"),
    }


_REVOKED_MESSAGES = {
    REVOKED_OTHER_LOGIN: "Hesabınıza başka bir cihaz veya tarayıcıdan giriş yapıldığı için bu oturum kapatıldı.",
    REVOKED_PASSWORD_CHANGE: "Şifreniz değiştirildiği için oturumunuz kapatıldı. Lütfen yeni şifrenizle giriş yapın.",
    REVOKED_DEACTIVATED: "Hesabınız sistem yöneticisi tarafından devre dışı bırakıldı.",
    REVOKED_BY_ADMIN: "Oturumunuz sistem yöneticisi tarafından kapatıldı. Lütfen yeniden giriş yapın.",
}


def current_user(request: Request) -> Dict[str, Any]:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    user = auth_store.get_user_by_token(token)
    if not user:
        reason = auth_store.revoked_reason(token)
        raise HTTPException(
            status_code=401,
            detail=_REVOKED_MESSAGES.get(reason or "", "Oturumunuzun süresi doldu veya giriş yapılmadı."),
        )
    return user


def current_ws(user: Dict[str, Any] = Depends(current_user)) -> UserWorkspace:
    return registry.get(user)


@contextmanager
def ws_locked(ws: UserWorkspace, wait: float = LOCK_WAIT_SEC):
    """
    T2: Masa kilidini en fazla `wait` saniye bekler; alınamazsa WorkspaceBusy (409) fırlatır.
    Eskiden uzun bir LLM işlemi sürerken aynı kullanıcının bütün istekleri (ekran yenileme dahil)
    işlem bitene kadar askıda kalıyordu. Kilit alındığında, bekleyen bir "yeni giriş" sıfırlaması
    varsa (T1) önce o uygulanır.
    """
    if not ws.lock.acquire(timeout=wait):
        raise WorkspaceBusy()
    try:
        if ws.fresh_pending:
            ws.fresh_pending = False
            ws.start_fresh()
        yield
    finally:
        ws.lock.release()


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


_STARTED_AT = time.time()


@app.get("/health")
def health() -> JSONResponse:
    """İzleme sistemleri için sağlık kontrolü (girişsiz). Kullanıcı verisi veya ayar bilgisi döndürmez.

    Veritabanı okunamıyor ya da mevzuat külliyatı yüklenmemişse 503 döner. LLM servisi çağrılmaz;
    böylece kontrol hızlı ve ücretsizdir.
    """
    checks: Dict[str, bool] = {}
    try:
        with auth_store._connect() as conn:
            conn.execute("SELECT 1").fetchone()
        checks["veritabani"] = True
    except Exception:  # noqa: BLE001
        logger.exception("Sağlık kontrolü: veritabanına erişilemedi")
        checks["veritabani"] = False
    checks["kulliyat"] = len(registry.doc_index) > 0
    healthy = all(checks.values())
    return JSONResponse(
        status_code=200 if healthy else 503,
        content={
            "durum": "ok" if healthy else "sorunlu",
            "kontroller": checks,
            "calisma_suresi_sn": int(time.time() - _STARTED_AT),
        },
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/auth/config")
def auth_config() -> Dict[str, Any]:
    return {"registration_allowed": registration_allowed()}


@app.post("/api/auth/register")
def auth_register(req: RegisterRequest, request: Request) -> Dict[str, Any]:
    info = _client_info(request)
    if not registration_allowed():
        auth_store.log_event("KAYIT_REDDEDILDI", email=req.email, detail="kayıt kapalı", **info)
        raise HTTPException(status_code=403, detail="Yeni hesap oluşturma kapalı. Lütfen sistem yöneticisine başvurun.")
    # Sistemdeki ilk hesap otomatik olarak yönetici olur ("auto": karar veritabanı işlemi içinde verilir, T4)
    try:
        auth_store.check_register_limit(info["ip"])  # T7/T8: IP başına kayıt sınırı
        user = auth_store.create_user(req.email, req.full_name, req.password, role="auto")
        auth_store.note_registration(info["ip"])
    except AuthError as exc:
        auth_store.log_event("KAYIT_BASARISIZ", email=req.email, detail=exc.reason or str(exc), **info)
        raise
    auth_store.log_event("KAYIT", email=user["email"], user_id=user["id"], detail=f"rol: {user['role']}", **info)
    logger.info("Yeni kullanıcı kaydı: %s (%s) ip=%s", user["email"], user["role"], info["ip"])
    return {"user": user}


@app.post("/api/auth/login")
def auth_login(req: LoginRequest, request: Request, response: Response) -> Dict[str, Any]:
    info = _client_info(request)
    try:
        user, token, revoked = auth_store.authenticate(req.email, req.password, ip=info["ip"])
    except RateLimitedError as exc:
        auth_store.log_event("GIRIS_ENGELLENDI", email=req.email, detail=exc.reason, **info)
        logger.warning("Giriş engellendi (çok sayıda hatalı deneme): %s ip=%s", req.email, info["ip"])
        raise
    except AuthError as exc:
        auth_store.log_event("GIRIS_BASARISIZ", email=req.email, detail=exc.reason, **info)
        logger.info("Başarısız giriş: %s (%s) ip=%s", req.email, exc.reason, info["ip"])
        raise
    auth_store.log_event("GIRIS", email=user["email"], user_id=user["id"], **info)
    if revoked:
        auth_store.log_event(
            "OTURUM_KAPATILDI",
            email=user["email"],
            user_id=user["id"],
            detail=f"yeni giriş nedeniyle {revoked} eski oturum kapatıldı",
            **info,
        )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_HOURS * 3600,
        httponly=True,  # JavaScript çereze erişemez
        secure=COOKIE_SECURE,  # T15: HTTPS'te yalnızca şifreli bağlantıda gönderilir
        samesite="strict",  # Başka sitelerden gelen isteklerde çerez gönderilmez (CSRF koruması)
        path="/",
    )
    # Her girişte masa boş açılır; açık proje kendi klasöründe kayıtlı olarak bekler.
    # Eski oturumun uzun bir işlemi sürüyorsa giriş bekletilmez: sıfırlama, masa boşalınca yapılır.
    ws = registry.get(user)
    if ws.lock.acquire(timeout=LOCK_WAIT_SEC):
        try:
            ws.fresh_pending = False
            ws.start_fresh()
        finally:
            ws.lock.release()
    else:
        ws.fresh_pending = True
    logger.info("Giriş: %s ip=%s (kapatılan eski oturum: %d)", user["email"], info["ip"], revoked)
    return {"user": user}


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response) -> Dict[str, Any]:
    user = auth_store.logout(request.cookies.get(SESSION_COOKIE_NAME))
    if user:
        auth_store.log_event("CIKIS", email=user["email"], user_id=user["id"], **_client_info(request))
        logger.info("Çıkış: %s", user["email"])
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


# ----------------------------------------------------------------------
# Yönetici paneli (salt okunur) ve Model Ayarları sayfası (yalnızca yönetici rolü)
# ----------------------------------------------------------------------
def admin_user(user: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
    if user.get("role") != "yonetici":
        raise HTTPException(status_code=403, detail="Bu sayfa yalnızca yöneticilere açıktır.")
    return user


@app.get("/api/admin/overview")
def get_admin_overview(_: Dict[str, Any] = Depends(admin_user)) -> Dict[str, Any]:
    return build_admin_overview(auth_store, registry.corpus_info())


class ModelSettingRequest(BaseModel):
    key: str = Field(..., max_length=60)
    value: Any = None  # None: panel ayarını kaldır (varsayılana dön)


def _model_settings_payload() -> Dict[str, Any]:
    return {"groups": model_settings.describe()}


@app.get("/api/admin/model_settings")
def get_model_settings(_: Dict[str, Any] = Depends(admin_user)) -> Dict[str, Any]:
    return _model_settings_payload()


@app.post("/api/admin/model_settings")
def post_model_setting(req: ModelSettingRequest, user: Dict[str, Any] = Depends(admin_user)) -> Dict[str, Any]:
    """Bir ayarı değiştirir (kalıcı; bir sonraki istekten itibaren bütün kullanıcılar için geçerli)."""
    try:
        model_settings.set_value(req.key, req.value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    logger.info("Model ayarı: %s=%r (%s)", req.key, req.value, user.get("email"))
    return _model_settings_payload()


@app.post("/api/admin/model_settings/reset")
def post_model_settings_reset(user: Dict[str, Any] = Depends(admin_user)) -> Dict[str, Any]:
    model_settings.reset_all()
    logger.info("Model ayarları varsayılana döndürüldü (%s)", user.get("email"))
    return _model_settings_payload()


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
    with ws_locked(ws):
        return ws.build_client_state()


@app.post("/api/prepare_turn")
def post_prepare_turn(req: TurnRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    msg = (req.message or "").strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Boş komut gönderilemez.")
    with ws_locked(ws):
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
    with ws_locked(ws):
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
    with ws_locked(ws):
        ws.pending_adaptation_madde_id = None
        res = ws.orchestrator.process_turn(msg, selected_quote=quote)
        # "Etkilenen maddeleri de düzelt" komutu ana maddeyi onayladıysa ilk bağlı maddenin taslağı istenir
        ws.pending_adaptation_madde_id = res.get("needs_llm_adaptation_for")
        ws.last_turn_result = res
        logged_msg = f"[Seçili Alıntı: \"{quote[:80]}\"] {msg}" if quote else msg
        ws.record_turn(logged_msg, res)
        return _finish(ws)


@app.post("/api/manual_edit")
def post_manual_edit(req: ManualEditRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    new_txt = (req.new_text or "").strip()
    if not new_txt:
        raise HTTPException(status_code=400, detail="Madde metni boş olamaz.")
    with ws_locked(ws):
        ws.pending_adaptation_madde_id = None
        res = ws.orchestrator.apply_manual_edit(new_txt, req.note or "")
        ws.last_turn_result = res
        if res.get("turn_action") != "MANUAL_EDIT_NO_CHANGE":
            note = (req.note or "").strip()
            ws.record_turn(f"[Manuel Düzenleme] {note or 'Taslak metin elle düzenlendi.'}", res)
        return _finish(ws)


@app.post("/api/undo")
def post_undo(ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws_locked(ws):
        res = ws.orchestrator.undo_step()
        ws.last_turn_result = res
        ws.record_turn("[Geri Al] Bir önceki versiyona dönüldü", res)
        return _finish(ws)


@app.post("/api/decision")
def post_decision(req: ArticleDecisionRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    if req.decision not in ("ONAYLANDI", "ONAYLANMADI"):
        raise HTTPException(status_code=400, detail="Geçersiz karar.")
    with ws_locked(ws):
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
        ws.last_turn_result = res_bundle
        label_tr = "Düzenlemeyi Onayla" if req.decision == "ONAYLANDI" else "Orijinal Halini Koru"
        ws.record_turn(f"[Karar: {label_tr}] ({active_before})", res_bundle)
        return _finish(ws)


@app.post("/api/open_article")
def post_open_article(req: OpenArticleRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws_locked(ws):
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
            is_suggestion = q_item.status == "ONERI"  # eş madde önerisi: kullanıcı "evet" demeden taslak yazılmaz
            session.open_article(madde_id, neighbor_count=2)
            stack = session.version_stacks.get(madde_id, [])
            if not decided and len(stack) > 1 and session.active_version_index.get(madde_id, 0) == 0:
                session.active_version_index[madde_id] = len(stack) - 1
            has_adapted_draft = len(stack) > 1
            ws.pending_adaptation_madde_id = None if (has_adapted_draft or decided or is_suggestion) else madde_id
            ws.last_turn_result = _simple_result(
                ws,
                "CASCADE_ARTICLE_READY" if (has_adapted_draft or is_suggestion) else "CASCADE_ARTICLE_OPENING",
                f"{clean_label} açıldı."
                if (has_adapted_draft or is_suggestion)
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
    with ws_locked(ws):
        if madde_id in ws.session.package_decisions:
            return ws.build_client_state()  # karar verilmiş maddeye öneri üretilmez
        q_item = ws.session._queue_item(madde_id)  # noqa: SLF001
        if q_item is not None and q_item.status == "ONERI":
            return ws.build_client_state()  # eş madde önerisi: kullanıcı "evet" demeden taslak yazılmaz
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


@app.post("/api/triage_cascade")
def post_triage_cascade(ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    """
    Hızlı ön eleme: bekleyen bütün bağlı maddeler için TEK, kısa bir LLM çağrısıyla
    "değişiklik gerekiyor mu?" kararı alınır. Gerekmeyenlerin orijinal metni otomatik korunur;
    gerekenler için istemci tam uyum taslağını (/api/adapt_cascade_article) ister.
    """
    with ws_locked(ws):
        if ws.triage_running or not ws.session.primary_approved:
            return ws.build_client_state()
        prep = ws.orchestrator.prepare_triage_inputs()
        if not prep["items"]:
            return ws.build_client_state()
        ws.triage_running = True
        epoch = ws.session_epoch

    t_start = time.perf_counter()
    try:
        results = ws.orchestrator.run_triage(prep)  # uzun çağrı kilit dışında
    finally:
        with ws.lock:
            ws.triage_running = False

    with ws.lock:
        if ws.session_epoch != epoch:
            return ws.build_client_state()  # H15: bu sırada başka bir proje açıldı
        applied = ws.session.apply_triage_results(results)
        n_keep, n_need = len(applied["auto_kept"]), len(applied["needed"])
        labels = {it["madde_id"]: short_name(it["etiket"]) for it in prep["items"]}
        parts = []
        if n_need:
            parts.append(f"{n_need} maddede değişiklik gerekiyor; uyum taslakları hazırlanıyor")
        if n_keep:
            parts.append(
                f"{n_keep} maddede değişiklik gerekmiyor, orijinal metin korundu ("
                + ", ".join(labels.get(m, m) for m in applied["auto_kept"])
                + ")"
            )
        if parts:
            ms = round((time.perf_counter() - t_start) * 1000)
            ws.last_turn_result = _simple_result(ws, "CASCADE_TRIAGED", "Ön değerlendirme: " + "; ".join(parts) + ".")
            ws.last_turn_result["metrics"] = {"total_turn_latency_ms": ms}
            ws.record_turn(f"[Domino Ön Eleme] {n_need} gerekli, {n_keep} gereksiz", ws.last_turn_result)
        return _finish(ws)


@app.post("/api/peer_search")
def post_peer_search(ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    """
    Eş madde taraması: ana madde onaylandıktan sonra, ona atıf yapmayan ama aynı değişikliği alması
    gerekebilecek maddeler aranır (aday toplama + tek LLM elemesi). Taslak yazılmaz; öneriler
    kullanıcıya "bunu da değiştirmek ister misiniz?" diye sorulur.
    """
    with ws_locked(ws):
        if ws.peer_search_running:
            return ws.build_client_state()
        prep = ws.orchestrator.prepare_peer_search()
        if prep is None:
            return ws.build_client_state()
        ws.peer_search_running = True
        epoch = ws.session_epoch

    try:
        result = ws.orchestrator.run_peer_search(prep)  # uzun çağrı kilit dışında
    finally:
        with ws.lock:
            ws.peer_search_running = False

    with ws.lock:
        if ws.session_epoch != epoch:
            return ws.build_client_state()  # H15: bu sırada başka bir proje açıldı
        added = ws.session.add_peer_suggestions(result["suggestions"])
        if added:
            labels = ", ".join(short_name(f"{i.mevzuat_adi} {i.madde_no}") for i in added)
            msg = (
                f"Aynı değişikliğin uygulanması gerekebilecek {len(added)} madde bulundu ({labels}). "
                "Her biri için değiştirmek isteyip istemediğinizi seçin."
            )
        else:
            msg = "Aynı değişikliği alması gereken başka madde bulunmadı; bağlı maddelere geçildi."
        ws.last_turn_result = _simple_result(ws, "PEER_SEARCHED", msg)
        ws.last_turn_result["metrics"] = {"total_turn_latency_ms": result["elapsed_ms"]}
        ws.record_turn(f"[Eş Madde Taraması] {len(result['candidates'])} aday, {len(added)} öneri", ws.last_turn_result)
        return _finish(ws)


class PeerDecisionRequest(BaseModel):
    madde_id: str = Field(..., max_length=200)
    accept: bool


@app.post("/api/peer_decision")
def post_peer_decision(req: PeerDecisionRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    """Eş madde önerisine cevap: evet → taslak hazırlanır; hayır → madde değişmeden kalır."""
    with ws_locked(ws):
        try:
            res = ws.session.decide_peer(req.madde_id.strip(), req.accept)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        item = res["item"]
        label = short_name(f"{item.mevzuat_adi} — {item.madde_no}")
        ws.pending_adaptation_madde_id = res["needs_adaptation_for"]
        if req.accept:
            msg = f"{label}: ana maddeyle aynı değişikliği uygulayan taslak hazırlanıyor..."
        else:
            msg = f"{label} değiştirilmeyecek; yürürlükteki metni korundu."
            if res["phase_finished"]:
                msg += " Eş maddelerin hepsine karar verildi; onaylanan maddelerin bağlı maddeleri listelendi."
        ws.last_turn_result = _simple_result(ws, "PEER_ACCEPTED" if req.accept else "PEER_DECLINED", msg)
        ws.record_turn(f"[Eş Madde {'Kabul' if req.accept else 'Red'}] {label}", ws.last_turn_result)
        return _finish(ws)


@app.post("/api/cascade_force_adapt")
def post_cascade_force_adapt(req: OpenArticleRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    """Ön elemede "değişiklik gerekmiyor" denip orijinali korunan madde için yine de uyum taslağı istenir."""
    with ws_locked(ws):
        madde_id = req.madde_id.strip()
        item = ws.session.reopen_auto_kept(madde_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Madde bağlı maddeler listesinde yok.")
        ws.pending_adaptation_madde_id = madde_id
        ws.last_turn_result = _simple_result(
            ws,
            "CASCADE_ARTICLE_OPENING",
            f"{item.mevzuat_adi} — {item.madde_no} için uyum taslağı hazırlanıyor...",
        )
        return _finish(ws)


# ----------------------------------------------------------------------
# Etkileşimli son kontrol (08.12.2026)
# ----------------------------------------------------------------------
class ReviewEditRequest(BaseModel):
    madde_id: str = Field(..., max_length=200)
    gerekce: str = Field(default="", max_length=2000)
    kaynak: str = Field(default="", max_length=40)
    # "Yeni taslak iste" kutusuna yazılan yorum: mevcut düzeltme taslağının üzerine uygulanır
    talimat: str = Field(default="", max_length=2000)


class ReviewDecisionRequest(BaseModel):
    accept: bool


class ReviewNoteRequest(BaseModel):
    anahtar: str = Field(..., max_length=400)
    aciklama: str = Field(default="", max_length=3000)
    etiket: str = Field(default="", max_length=400)
    madde_id: str = Field(default="", max_length=200)
    kaynak: str = Field(default="", max_length=40)
    remove: bool = False


class ReviewBatchItem(BaseModel):
    madde_id: str = Field(..., max_length=200)
    gerekce: str = Field(default="", max_length=2000)
    etiket: str = Field(default="", max_length=400)
    kaynak: str = Field(default="ilgili", max_length=40)


class ReviewBatchRequest(BaseModel):
    items: List[ReviewBatchItem] = Field(default_factory=list, max_length=20)


class ReviewKeepRequest(BaseModel):
    madde_id: str = Field(..., max_length=200)
    etiket: str = Field(default="", max_length=400)
    gerekce: str = Field(default="", max_length=2000)
    undo: bool = False


@app.post("/api/review_edit")
def post_review_edit(req: ReviewEditRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    """
    Son kontrolde "Maddeyi düzenle" / "Değiştir": proje onay aşamasına döner, yalnızca bu madde LLM'e
    yeniden gönderilir. Taslak gelince kullanıcı onaylar (ikinci değişiklik kaydedilir) ya da reddeder
    (ilk değişiklik / yürürlükteki metin kalır).
    """
    madde_id = req.madde_id.strip()
    t_start = time.perf_counter()
    # Toplu düzenlemede bu maddenin taslağı arka planda yazılıyorsa (kilidi tutmadan) bitmesi beklenir
    deadline = time.time() + REVIEW_PREFETCH_WAIT_SEC
    while madde_id in ws.review_prefetching and time.time() < deadline:
        time.sleep(0.3)
    with ws_locked(ws):
        session = ws.session
        if not (session.review_edit and session.review_edit.get("madde_id") == madde_id):
            session.start_review_edit(madde_id, req.gerekce, req.kaynak)
            cached = session.review_prefetch.pop(madde_id, None)
            if cached and not (req.talimat or "").strip() and cached.get("base_text", "").strip() == session.get_current_version(madde_id).draft_text.strip():
                # Arka planda önceden yazılmış taslak: LLM'i beklemeden açılır
                prep = ws.orchestrator.prepare_review_edit_inputs()
                draft_out, report = ws.orchestrator.review_from_cache(cached)
                res = ws.orchestrator.finalize_review_draft(prep, draft_out, report)
                res["status_message"] = res["status_message"].replace(
                    "yeni taslak hazırlandı.", "taslak arka planda hazırlanmıştı.", 1
                )
                res["metrics"] = {"total_turn_latency_ms": round((time.perf_counter() - t_start) * 1000)}
                ws.pending_adaptation_madde_id = None
                ws.last_turn_result = res
                t_art = prep.get("target_art") or {}
                ws.record_turn(f"[Son Kontrol Düzeltmesi (hazır)] {t_art.get('mevzuat_adi', '')} {t_art.get('madde_no', '')}", res)
                return _finish(ws)
        prep = ws.orchestrator.prepare_review_edit_inputs(user_note=req.talimat)
        ws.pending_adaptation_madde_id = None
        ws.review_drafting = True
        epoch = ws.session_epoch

    try:
        draft_out, report = ws.orchestrator.run_review_draft(prep)  # uzun çağrı kilit dışında
    except Exception:
        with ws.lock:
            ws.review_drafting = False
            if ws.session_epoch == epoch and session.review_edit and not session.review_edit.get("draft_ready"):
                # Taslak yazılamadı: düzeltme açılmadan önceki duruma dönülür ("Kalsın" sayılmaz)
                session.finish_review_edit(False, remember_keep=False)
                ws.autosave()
        raise
    with ws.lock:
        ws.review_drafting = False
        if ws.session_epoch != epoch or not session.review_edit:
            return ws.build_client_state()  # H15: bu sırada başka bir proje açıldı
        res = ws.orchestrator.finalize_review_draft(prep, draft_out, report)
        res["metrics"] = {"total_turn_latency_ms": round((time.perf_counter() - t_start) * 1000)}
        ws.last_turn_result = res
        t_art = prep.get("target_art") or {}
        ws.record_turn(f"[Son Kontrol Düzeltmesi] {t_art.get('mevzuat_adi', '')} {t_art.get('madde_no', '')}", res)
        return _finish(ws)


REVIEW_PREFETCH_WAIT_SEC = 300


@app.post("/api/review_prefetch")
def post_review_prefetch(ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    """
    Toplu düzenleme: kullanıcı ekrandaki maddeye karar verirken sıradaki maddenin düzeltme taslağı arka
    planda önceden yazılır (her çağrıda bir madde). Madde açılınca taslak beklemeden gösterilir. Önceden
    yazım oturumu değiştirmez; madde açılırken metni değişmişse taslak atılır ve yeniden yazılır.
    """
    with ws_locked(ws):
        s = ws.session
        active = (s.review_edit or {}).get("madde_id")
        # Açık düzeltme yokken sıranın ilk maddesini ön plan (review_edit) açar; arka plan bir sonrakine geçer
        candidates = s.review_queue if s.review_edit else s.review_queue[1:]
        target = next(
            (q for q in candidates
             if q["madde_id"] not in s.review_prefetch and q["madde_id"] not in ws.review_prefetching
             and q["madde_id"] != active),
            None,
        )
        if target is None:
            return ws.build_client_state()
        prep = ws.orchestrator.prepare_review_edit_inputs(target=target)
        mid = target["madde_id"]
        ws.review_prefetching.add(mid)
        epoch = ws.session_epoch

    try:
        draft_out, report = ws.orchestrator.run_review_draft(prep)  # uzun çağrı kilit dışında
    except Exception:
        with ws.lock:
            ws.review_prefetching.discard(mid)
        raise
    with ws.lock:
        ws.review_prefetching.discard(mid)
        if ws.session_epoch == epoch and any(q["madde_id"] == mid for q in ws.session.review_queue):
            ws.session.review_prefetch[mid] = ws.orchestrator.review_cache_entry(prep, draft_out, report)
            ws.autosave()
        return ws.build_client_state()


@app.post("/api/review_decision")
def post_review_decision(req: ReviewDecisionRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    """Son kontrol düzeltmesinin sonucu: onay → ikinci değişiklik kaydedilir; ret → önceki hâli kalır."""
    with ws_locked(ws):
        if ws.review_drafting:
            raise HTTPException(status_code=409, detail="Düzeltme taslağı hâlâ hazırlanıyor; biraz bekleyin.")
        res = ws.session.finish_review_edit(req.accept)
        art = ws.session.doc_loader.get_article(res["madde_id"]) or {}
        label = short_name(f"{art.get('mevzuat_adi', '')} — {art.get('madde_no', '')}")
        if req.accept:
            msg = f"{label}: son kontrol düzeltmesi onaylandı ve pakete yazıldı."
            kids = res["added_children"]
            if kids:
                msg += (
                    f" Bu maddeye bağlı {len(kids)} madde listeye eklendi: "
                    + ", ".join(short_name(f"{c.mevzuat_adi} {c.madde_no}") for c in kids)
                    + "."
                )
            elif ws.session.full_check_stale:
                msg += " Düzenlemeleri bitirince 'Son kontrolü yenile' ile raporu güncelleyin."
        else:
            msg = f"{label}: düzeltme taslağı onaylanmadı; maddenin önceki hâli korundu."
        ws.last_turn_result = _simple_result(ws, "REVIEW_ACCEPTED" if req.accept else "REVIEW_REJECTED", msg, with_view=False)
        ws.record_turn(f"[Son Kontrol Düzeltmesi {'Onay' if req.accept else 'Ret'}] {label}", ws.last_turn_result)
        return _finish(ws)


@app.post("/api/review_note")
def post_review_note(req: ReviewNoteRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    """"Değişiklik paketine ekle": bulgu, maddeyi değiştirmeden Word çıktısına not olarak düşer (ya da çıkarılır)."""
    with ws_locked(ws):
        if req.remove:
            ws.session.remove_review_note(req.anahtar)
            msg = "Not değişiklik paketinden çıkarıldı."
        else:
            added = ws.session.add_review_note(req.model_dump())
            msg = "Bulgu değişiklik paketine not olarak eklendi; Word çıktısında yer alacak." if added else "Bu bulgu zaten pakette."
        ws.last_turn_result = _simple_result(ws, "REVIEW_NOTE", msg, with_view=False)
        return _finish(ws)


@app.post("/api/review_batch")
def post_review_batch(req: ReviewBatchRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    """
    "Tümünü düzenle": maddeler sıraya alınır (boş liste sırayı iptal eder). Maddeler istemci tarafından
    /api/review_edit ile sırayla açılır; her biri için kullanıcı ayrı karar verir.
    """
    with ws_locked(ws):
        queued = ws.session.set_review_queue([it.model_dump() for it in req.items])
        if req.items and not queued:
            raise HTTPException(status_code=400, detail="Düzenlenecek madde kalmadı (hepsi değiştirilemez ya da 'Kalsın' denmiş).")
        msg = (
            f"{len(queued)} madde sırayla yeniden yazılacak; her biri için ayrı karar vereceksiniz."
            if queued else "Toplu düzenleme iptal edildi; kalan maddeler değiştirilmedi."
        )
        ws.last_turn_result = _simple_result(ws, "REVIEW_BATCH", msg, with_view=False)
        return _finish(ws)


@app.post("/api/review_keep")
def post_review_keep(req: ReviewKeepRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    """Son kontrolde gösterilen madde için "Kalsın": madde değişmez, sonraki kontrollerde tekrar önerilmez."""
    with ws_locked(ws):
        if req.undo:
            ws.session.unkeep_review_article(req.madde_id.strip())
            msg = "'Kalsın' kararı geri alındı."
        else:
            ws.session.keep_review_article(req.madde_id.strip(), req.etiket, req.gerekce)
            msg = f"{req.etiket or req.madde_id}: değiştirilmeyecek, yürürlükteki metni kalacak."
        ws.last_turn_result = _simple_result(ws, "REVIEW_KEPT", msg, with_view=False)
        return _finish(ws)


@app.post("/api/select_document")
def post_select_document(req: SelectDocumentRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws_locked(ws):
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
    with ws_locked(ws):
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
    # T10: geçici madde yalnızca var olan, değiştirilebilir bir belgeye ve onaylanmış bir değişiklik
    # paketine eklenebilir; eskiden olmayan belge için, açık çalışma bile yokken onay veriliyordu.
    if not (req.gecici_madde_text or "").strip():
        raise HTTPException(status_code=400, detail="Geçici madde metni boş olamaz.")
    if not registry.doc_loader.get_full_document(req.mevzuat_id):
        raise HTTPException(status_code=404, detail="Mevzuat belgesi bulunamadı.")
    doc_info = registry.doc_index.get(req.mevzuat_id) or {}
    if doc_info.get("degistirilemez"):
        raise HTTPException(status_code=400, detail="Bu belge üst norm olduğu için değiştirilemez; geçici madde eklenemez.")
    with ws_locked(ws):
        approved_changes = [
            d for d in ws.session.package_decisions.values()
            if (d or {}).get("decision") == "ONAYLANDI" and (d or {}).get("iliski_tipi") != "GECICI_MADDE_INTIBAK"
        ]
        if not ws.session.primary_approved or not approved_changes:
            raise HTTPException(
                status_code=400, detail="Geçici madde eklemek için önce masada bir değişikliği onaylamanız gerekir."
            )
        gm_res = ws.session.approve_transitional_article(
            mevzuat_id=req.mevzuat_id,
            gecici_madde_no=req.gecici_madde_no,
            gecici_madde_text=req.gecici_madde_text,
            rationale=req.rationale or "",
        )
        # Son kontroldeki LLM incelemesi geçici maddeyi kapsamadığı için önceki sonucu yeniden kullanılır
        report = ws.orchestrator.run_full_legislation_check(reuse_final_review=True)
        res_bundle = _simple_result(ws, "TRANSITIONAL_ARTICLE_APPROVED", gm_res["message"])
        res_bundle["docx_path"] = gm_res.get("consolidated_docx_path")
        res_bundle["metrics"] = {"total_turn_latency_ms": report.get("latency_ms", 0.0)}
        ws.last_turn_result = res_bundle
        ws.record_turn(f"[Geçici Madde Onaylandı] {req.gecici_madde_no}", res_bundle)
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
    # Cevabı hâlâ hazırlanıyorsa (ör. sayfa yenilendi) istemci "cevap hazırlanıyor" gösterir
    conv["pending"] = conversation_id in ws.chats_in_progress
    return {"conversation": conv}


@app.delete("/api/chat/conversations/{conversation_id}")
def delete_chat_conversation(conversation_id: str, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    if conversation_id in ws.chats_in_progress:
        raise HTTPException(status_code=409, detail="Bu sohbette cevap hazırlanıyor; cevap gelince silebilirsiniz.")
    ws.delete_conversation(conversation_id)
    return {"conversations": ws.list_conversations()}


def _begin_chat(req: ChatAskRequest, ws: UserWorkspace) -> tuple:
    """
    Mesajı doğrular, sohbeti bulur/oluşturur ve sohbeti "cevap bekleniyor" olarak işaretler (T3).
    Soru, cevap beklenmeden hemen sohbete (yeni sohbetse yeni dosyaya) yazılır; böylece kullanıcı
    cevap hazırlanırken başka sohbetlere geçse de soru kendi sohbetinde kalır.
    Dönüş: (mesaj, cevap için geçmiş, kaydedilmiş sohbet, bekleyen soru kimliği)
    """
    msg = (req.message or "").strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Boş mesaj gönderilemez.")
    if len(msg) > 4000:
        raise HTTPException(status_code=400, detail="Mesaj çok uzun (en fazla 4000 karakter).")
    conv = ws.get_conversation(req.conversation_id) if req.conversation_id else None
    if conv is None:
        conv = ws.new_conversation(msg)
    if len(ws.chats_in_progress) >= MAX_CHATS_PER_USER:
        raise HTTPException(
            status_code=429,
            detail=f"Aynı anda en fazla {MAX_CHATS_PER_USER} soruya cevap üretilebilir. Lütfen cevapların bitmesini bekleyin.",
        )
    if not ws.begin_chat(conv["conversation_id"]):
        raise HTTPException(
            status_code=409,
            detail="Bu sohbette önceki sorunuzun cevabı henüz tamamlanmadı. Cevap gelince tekrar yazın.",
        )
    history = list(conv.get("messages") or [])
    pending_id = uuid.uuid4().hex
    try:
        saved = ws.append_chat_messages(
            conv,
            [{"role": "user", "content": msg, "timestamp": datetime.now().isoformat(timespec="seconds"), "pending_id": pending_id}],
        )
    except Exception:
        ws.end_chat(conv["conversation_id"])
        raise
    return msg, history, saved, pending_id


def _finish_chat(ws: UserWorkspace, conv: Dict[str, Any], msg: str, reply: Dict[str, Any], pending_id: str) -> Dict[str, Any]:
    """Cevabı sohbetin diskteki son haline ekler (sorunun bekleme işareti kalkar), işlem geçmişine yazar (T3, T5)."""
    saved = ws.finish_pending_question(conv["conversation_id"], pending_id, reply)
    ws.record_chat(msg, reply, saved["conversation_id"])
    return saved


@app.post("/api/chat/ask")
def post_chat_ask(req: ChatAskRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    msg, history, conv, pending_id = _begin_chat(req, ws)
    try:
        # Uzun LLM çağrısı masa kilidi (ws.lock) dışında yapılır; sohbet beklerken masa kullanılabilir
        reply = ws.chat_agent.answer(history, msg)
        saved = _finish_chat(ws, conv, msg, reply, pending_id)
    except Exception:
        ws.drop_pending_question(conv["conversation_id"], pending_id)
        raise
    finally:
        ws.end_chat(conv["conversation_id"])
    return {"conversation": saved, "conversations": ws.list_conversations()}


def _sse(event: str, data: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


@app.post("/api/chat/ask_stream")
def post_chat_ask_stream(req: ChatAskRequest, ws: UserWorkspace = Depends(current_ws)) -> StreamingResponse:
    """
    /api/chat/ask'in akışlı (Server-Sent Events) hali. Olaylar:
      started {conversation, conversations} → soru sohbete yazıldı (yeni sohbetin kimliği burada gelir)
      status {stage, text}  → aşama bilgisi (plan / arama / dusunuyor / yaziyor)
      delta  {text}         → cevap metninin yeni gelen parçası
      done   {conversation, conversations} → doğrulanmış nihai mesaj kaydedildi
      error  {detail}
    Cevap, istemci bağlantıyı kopardığında da arka planda tamamlanıp sohbete kaydedilir.
    """
    msg, history, conv, pending_id = _begin_chat(req, ws)
    events: "queue.Queue[Optional[tuple]]" = queue.Queue()
    events.put(("started", {"conversation": conv, "conversations": ws.list_conversations()}))

    def worker() -> None:
        try:
            reply = ws.chat_agent.answer(
                history, msg, emit=lambda kind, data: events.put((kind, data))
            )
            saved = _finish_chat(ws, conv, msg, reply, pending_id)
            # Liste "bekliyor" işareti kalkmış hâliyle gönderilsin diye sohbet önce serbest bırakılır
            ws.end_chat(conv["conversation_id"])
            events.put(("done", {"conversation": saved, "conversations": ws.list_conversations()}))
        except Exception as exc:  # noqa: BLE001
            logger.exception("Sohbet cevabı üretilemedi")
            ws.drop_pending_question(conv["conversation_id"], pending_id)
            # T12: iç hata ayrıntısı (servis adresi vb.) kullanıcıya gönderilmez, günlüğe yazılır
            events.put(("error", {"detail": "Cevap üretilemedi. Yapay zekâ servisi şu an yanıt vermiyor olabilir; biraz sonra tekrar deneyin."}))
        finally:
            ws.end_chat(conv["conversation_id"])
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
    """Sohbetteki değişiklik önerisini yeni kimlikli bir projede dener."""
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
    with ws_locked(ws):
        previous_project_id = ws.current_project_id
        # Her deneme yeni kimlikli bir projedir; açık proje kendi klasöründe saklı kalır
        project = ws.new_project(
            origin=f"Sohbetten: {conv.get('title', '')[:50]}", conversation_id=req.conversation_id
        )
        try:
            ws.session.select_document(proposal.get("mevzuat_id") or None)
            ws.orchestrator._ensure_article_and_context_loaded(  # noqa: SLF001
                target_madde_id=madde_id, search_query=talimat, top_n=5
            )
            res = ws.orchestrator.process_turn(talimat)
        except Exception:
            # İlk taslak yazılamadıysa (ör. LLM geçersiz yanıt) boş proje bırakılmaz; önceki proje geri gelir
            ws.discard_new_project(project["project_id"], previous_project_id)
            raise
        ws.last_turn_result = res
        ws.record_turn(f"[Sohbetten] {talimat}", res)
        state = _finish(ws)
    # T3: öneri durumu, sohbetin diskteki SON haline yazılır (masa çalışırken eklenen mesajlar korunur)
    updated = ws.update_chat_message(
        req.conversation_id,
        req.message_index,
        {
            "status": "MASADA_ACILDI",
            "project_id": project["project_id"],
            "masa_sonucu": res.get("turn_action"),  # ör. DRAFT_UPDATED veya RED_WALL_BLOCKED
        },
    )
    return {"state": state, "conversation": updated or conv}


# ----------------------------------------------------------------------
# Projeler (her proje kalıcı bir kimlik taşır: P-0001, P-0002, …)
# ----------------------------------------------------------------------
@app.post("/api/projects/new")
def post_project_new(ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    """
    Yeni bir proje başlatır; açık proje kendi klasöründe saklı kalır. Kimlik, ilk iş yapıldığında
    (belge veya madde seçilince) verilir; böylece açılıp bırakılan boş projeler birikmez.
    """
    with ws_locked(ws):
        ws.new_project(origin="Yeni proje", lazy=True)
        return _finish(ws)


@app.post("/api/projects/start_article")
def post_project_start_article(req: OpenArticleRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    """
    Kütüphane veya graftan "Bu maddede değişiklik yap": yeni proje + belgeyi aç + maddeyi seç tek
    istekte yapılır (eskiden üç ayrı istekti; her biri durumu ve proje listesini baştan gönderiyordu).
    """
    madde_id = req.madde_id.strip()
    art = registry.doc_loader.get_article(madde_id)
    if not art:
        raise HTTPException(status_code=404, detail="Madde bulunamadı.")
    with ws_locked(ws):
        ws.new_project(origin="Kütüphaneden", lazy=True)
        ws.session.select_document(art.get("mevzuat_id"))
        ws.session.preselect_article(madde_id)
        ws.last_turn_result = _simple_result(
            ws,
            "ARTICLE_PRESELECTED",
            f"{art.get('madde_no', '')} ({art.get('madde_basligi', '')}) seçildi. "
            "Yapmak istediğiniz değişikliği aşağıdaki alana yazın.",
            with_view=False,
        )
        return _finish(ws)


@app.post("/api/projects/open")
def post_project_open(req: ProjectIdRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws_locked(ws):
        try:
            ws.open_project(req.project_id)
        except ProjectNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return _finish(ws)


@app.post("/api/projects/delete")
def post_project_delete(req: ProjectIdRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    with ws_locked(ws):
        try:
            ws.delete_project(req.project_id)
        except ProjectNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return ws.build_client_state()


@app.post("/api/projects/rename")
def post_project_rename(req: ProjectRenameRequest, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    """Projeye ad verir. Boş ad gönderilirse proje otomatik ada (belge — madde) döner."""
    with ws_locked(ws):
        try:
            ws.rename_project(req.project_id, req.name)
        except ProjectNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return ws.build_client_state()


@app.get("/api/projects/{project_id}/status")
def get_project_status(project_id: str, ws: UserWorkspace = Depends(current_ws)) -> Dict[str, Any]:
    """Sohbetteki "Projeye git" bağlantısı için: proje var mı, silindi mi?"""
    return ws.projects.status(project_id)


# Çıktılar indirme anında üretildiği için (birkaç saniye) kilit daha uzun beklenir
DOWNLOAD_LOCK_WAIT_SEC = 60.0


def _user_file(ws: UserWorkspace, filename: str) -> Path:
    with ws_locked(ws, wait=DOWNLOAD_LOCK_WAIT_SEC):
        file_path = ws.resolve_export(filename)
    if file_path is None:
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
