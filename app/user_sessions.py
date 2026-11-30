"""
Mevzuat Copilot — Çok Kullanıcılı Çalışma Alanı Yöneticisi (app/user_sessions.py).

Eski sürümde tüm uygulama tek bir global `IDEStateStore` nesnesi üzerinden çalışıyordu;
aynı anda iki kişi kullandığında birbirinin taslağını görüyor ve eziyordu.
Bu modülde:
  - Her kullanıcının kendi `UserWorkspace` nesnesi vardır: kendi orkestratörü, versiyon yığını,
    sohbet/işlem kayıtları, kilidi ve `data/users/<kullanıcı_id>/` altında kendi klasörü.
  - Büyük ve salt-okunur bileşenler (mevzuat külliyatı yükleyicisi, hibrit arama motoru,
    etki puanlayıcı, tam külliyat grafı) tüm kullanıcılar arasında bir kez yüklenip paylaşılır.
  - Kilit kullanıcı başınadır; bir kullanıcının uzun LLM çağrısı diğer kullanıcıları bekletmez.
  - Taslak sistemi: en az bir değişiklik üretilmiş (3. aşamayı tamamlamış) her çalışma,
    her işlemden sonra `drafts/<taslak_id>.json` dosyasına otomatik yazılır. Sunucu açılışında
    ve her girişte masa BOŞ başlar; kullanıcı yarım kalan taslaklardan birine devam eder ya da
    yeni bir değişiklik başlatır. Henüz değişiklik üretilmemiş çalışmalar taslak olarak saklanmaz.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import logging
from pathlib import Path
import re
import threading
import unicodedata
from typing import Any, Dict, List, Optional

from app.components.graph_view import (
    build_full_corpus_graph_data,
    build_legislation_graph_data,
)
from app.components.pdf_diff_viewer import serialize_comparison_view_for_api
from src.agents.chat_agent import MevzuatChatAgent
from src.agents.llm_client import EvrenLLMClient
from src.agents.session_state import DraftSessionManager
from src.agents.stateful_orchestrator import StatefulMevzuatOrchestrator
from src.ingestion.document_context_loader import DocumentContextLoader, corpus_document_index
from src.retrieval.hybrid_retriever import HybridRetriever
from src.retrieval.impact_scorer import ImpactScorer

logger = logging.getLogger("mevzuat.workspace")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
USERS_DATA_DIR = PROJECT_ROOT / "data" / "users"
# Tek kullanıcılı eski sürümün kayıtlı çalışmaları (çok kullanıcılı sisteme bir kez taşınır)
LEGACY_SAVED_DIR = PROJECT_ROOT / "data" / "processed" / "saved_sessions"
# Ekranda gösterilen ve bellekte tutulan en fazla işlem kaydı (dosyada tamamı durur)
MAX_LOGS_IN_MEMORY = 500

_TR_ASCII = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


def slugify_tr(text: str, fallback: str = "calisma") -> str:
    """Türkçe karakterleri ASCII karşılıklarına çevirerek dosya adı için güvenli kısa ad üretir."""
    ascii_text = unicodedata.normalize("NFKD", text.translate(_TR_ASCII)).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", ascii_text.lower()).strip("_")
    return slug[:60] or fallback


class UserWorkspace:
    """Tek bir kullanıcıya ait tüm oturum durumu ve işlemleri."""

    def __init__(
        self,
        user: Dict[str, Any],
        doc_loader: DocumentContextLoader,
        retriever: HybridRetriever,
        impact_scorer: ImpactScorer,
        full_graph_data: Dict[str, Any],
        doc_index: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> None:
        self.user = user
        self.lock = threading.Lock()
        # Sohbet dosyaları için ayrı kilit: uzun sohbet cevabı beklenirken masa kilitlenmesin
        self.chat_lock = threading.Lock()
        self.base_dir = USERS_DATA_DIR / str(user["id"])
        self.exports_dir = self.base_dir / "exports"
        self.saved_dir = self.base_dir / "saved_sessions"
        self.drafts_dir = self.base_dir / "drafts"
        self.chats_dir = self.base_dir / "chats"
        self.legacy_autosave_path = self.base_dir / "autosave.json"
        # İşlem geçmişi kullanıcıya aittir ve diskte tutulur (sunucu yeniden başlasa da silinmez).
        # Her satır bir JSON kaydıdır; yeni kayıt dosyanın sonuna eklenir.
        self.logs_path = self.base_dir / "islem_gecmisi.jsonl"
        # T6: "Geçmişi temizle" kayıtları silmez; bu kimliğe kadar olan kayıtlar yalnızca ekrandan gizlenir
        self.logs_hidden_path = self.base_dir / "islem_gecmisi_gizleme.json"
        # İşlem kaydı ekleme kilidi: masa (ws.lock) dışında çalışan sohbet de kayıt yazar
        self.log_lock = threading.Lock()
        self._next_log_id = 1
        self._logs_hidden_up_to = 0
        # T3: cevabı beklenen sohbetler; aynı sohbete ikinci mesaj, ilki bitmeden kabul edilmez
        self.chats_in_progress: set[str] = set()
        # T1: yeni giriş masa meşgulken geldiyse, masa ilk boşaldığında sıfırlanır
        self.fresh_pending = False
        for d in (self.exports_dir, self.saved_dir, self.drafts_dir, self.chats_dir):
            d.mkdir(parents=True, exist_ok=True)

        session = DraftSessionManager(doc_loader=doc_loader, exports_dir=self.exports_dir)
        # LLM istemcisi kullanıcı başına ayrıdır (gecikme metrikleri kullanıcılar arasında karışmasın)
        self.orchestrator = StatefulMevzuatOrchestrator(
            session_manager=session,
            llm_client=EvrenLLMClient(),
            retriever=retriever,
            impact_scorer=impact_scorer,
        )
        self.full_graph_data = full_graph_data
        self.chat_agent = MevzuatChatAgent(retriever=retriever, llm_client=EvrenLLMClient(), doc_index=doc_index)
        # Not: chat_history masanın komut geçmişidir; Mevzuat Sohbeti konuşmaları chats/ klasöründe tutulur
        self.chat_history: List[Dict[str, Any]] = []
        self.audit_logs: List[Dict[str, Any]] = []
        self.last_turn_result: Optional[Dict[str, Any]] = None
        self.pending_adaptation_madde_id: Optional[str] = None
        self.adapting_cascade_ids: set[str] = set()
        # H15: masadaki oturum her değiştiğinde (taslağa devam, kayıt yükleme, sıfırlama) artar.
        # Kilit dışında süren LLM çağrısının sonucu, bu sayı değiştiyse yeni oturuma yazılmaz.
        self.session_epoch: int = 0
        # Açık çalışmanın yazıldığı taslak (eşik geçilene kadar None) ve çalışmanın kaynağı
        self.current_draft_id: Optional[str] = None
        self.draft_origin: str = "Masadan"
        # Masadaki çalışma kayıtlı mı? Kaydedildiği / yüklendiği andaki içeriğin parmak izi tutulur;
        # içerik değişmedikçe "Çalışmayı kaydet" düğmesi pasif kalır ve "Çalışma kayıtlı" yazar.
        self.saved_fingerprint: Optional[str] = None
        self.saved_workspace_name: Optional[str] = None
        self.audit_logs = self._load_logs()
        self._migrate_legacy_autosave()

    # ------------------------------------------------------------------
    # İşlem geçmişi (kalıcı, kullanıcıya özel)
    # ------------------------------------------------------------------
    def _load_logs(self) -> List[Dict[str, Any]]:
        """
        Diskteki işlem geçmişini yükler; en yeni kayıt en başta olacak şekilde döndürür.
        Ekrandan gizlenmiş kayıtlar (T6) dosyada kalır ama listeye alınmaz. Kayıt kimlik sayacı
        dosyadaki TÜM kayıtlardan hesaplanır; böylece gizlemeden sonra kimlikler baştan başlamaz.
        """
        self._logs_hidden_up_to = 0
        if self.logs_hidden_path.exists():
            try:
                self._logs_hidden_up_to = int(
                    json.loads(self.logs_hidden_path.read_text(encoding="utf-8")).get("hidden_up_to_id", 0)
                )
            except (OSError, ValueError, json.JSONDecodeError):
                logger.warning("Geçmiş gizleme dosyası okunamadı (kullanıcı %s)", self.user.get("id"))
        if not self.logs_path.exists():
            self._next_log_id = max(1, self._logs_hidden_up_to + 1)
            return []
        logs: List[Dict[str, Any]] = []
        try:
            for line in self.logs_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    logs.append(json.loads(line))
                except json.JSONDecodeError:
                    logger.warning("İşlem geçmişinde bozuk satır atlandı (kullanıcı %s)", self.user.get("id"))
        except OSError:
            logger.exception("İşlem geçmişi okunamadı (kullanıcı %s)", self.user.get("id"))
        max_id = max((int(log.get("id", 0) or 0) for log in logs), default=0)
        self._next_log_id = max(max_id, self._logs_hidden_up_to) + 1
        logs = [log for log in logs if int(log.get("id", 0) or 0) > self._logs_hidden_up_to]
        logs.reverse()
        return logs[:MAX_LOGS_IN_MEMORY]

    def add_log(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        """Kayda kimlik verir, bellekteki listeye ve kalıcı dosyaya ekler (iş parçacığı güvenli)."""
        with self.log_lock:
            entry = {"id": self._next_log_id, **entry}
            self._next_log_id += 1
            self.audit_logs.insert(0, entry)
            del self.audit_logs[MAX_LOGS_IN_MEMORY:]
            self._append_logs([entry])  # kalıcı geçmiş: sunucu yeniden başlasa da kaybolmaz
        return entry

    def _append_logs(self, entries: List[Dict[str, Any]]) -> None:
        """Kayıtları dosyanın sonuna ekler (eskiden yeniye sırayla)."""
        if not entries:
            return
        try:
            with self.logs_path.open("a", encoding="utf-8") as fh:
                for entry in entries:
                    fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        except OSError:  # Kayıt yazılamasa da kullanıcının işlemi kesilmemeli
            logger.exception("İşlem geçmişi yazılamadı (kullanıcı %s)", self.user.get("id"))

    def import_legacy_saved_workspaces(self) -> int:
        """
        Tek kullanıcılı eski sürümde `data/processed/saved_sessions/` altına kaydedilmiş çalışmaları
        bu kullanıcının kayıt klasörüne KOPYALAR (asıllar yerinde kalır) ve içlerindeki işlem
        kayıtlarını kalıcı geçmişe ekler. Bir kez yapılır; işaret dosyası tekrarını önler.
        """
        marker = self.base_dir / ".eski_kayitlar_tasindi"
        if marker.exists() or not LEGACY_SAVED_DIR.exists():
            return 0
        copied = 0
        imported_logs: List[Dict[str, Any]] = []
        for src in sorted(LEGACY_SAVED_DIR.glob("*.json")):
            dst = self.saved_dir / src.name
            try:
                raw = json.loads(src.read_text(encoding="utf-8"))
            except Exception:
                logger.warning("Eski kayıt okunamadı, atlandı: %s", src.name)
                continue
            if not dst.exists():
                dst.write_text(json.dumps(raw, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
                copied += 1
            imported_logs.extend(reversed(list(raw.get("audit_logs") or [])))  # dosyada eskiden yeniye
        if imported_logs:
            for entry in imported_logs:
                entry = dict(entry)
                entry.pop("id", None)
                entry.setdefault("kaynak", "Eski sürümden aktarıldı")
                self.add_log(entry)
            self.audit_logs = self._load_logs()
        try:
            marker.write_text(datetime.now().isoformat(), encoding="utf-8")
        except OSError:
            pass
        logger.info("Eski kayıtlar aktarıldı (kullanıcı %s): %d çalışma, %d işlem kaydı",
                    self.user.get("id"), copied, len(imported_logs))
        return copied

    @property
    def session(self) -> DraftSessionManager:
        return self.orchestrator.session

    # ------------------------------------------------------------------
    # Taslaklar (en az bir değişiklik üretilmiş çalışmaların otomatik kaydı)
    # ------------------------------------------------------------------
    def _payload(self) -> Dict[str, Any]:
        return {
            "snapshot": self.session.export_session_snapshot(),
            "chat_history": self.chat_history,
            "last_turn_result": self.serialize_turn_result(self.last_turn_result),
            # kayıtlı bir çalışmanın taslağına devam edilince "kayıtlı" bilgisi korunsun
            "saved_fingerprint": self.saved_fingerprint,
            "saved_workspace_name": self.saved_workspace_name,
        }

    def work_stage(self) -> int:
        """
        Açık çalışmanın taslak açısından aşaması:
          0 → henüz değişiklik üretilmedi (taslak olarak saklanmaz),
          4 → en az bir değişiklik üretildi (3. aşama tamamlandı), 5 → ana madde onaylandı,
          6 → bağlı maddeler dahil tüm kararlar verildi.
        """
        session = self.session
        if session.is_all_cascade_completed():
            return 6
        if session.primary_approved:
            return 5
        if any(len(stack) > 1 for stack in session.version_stacks.values()) or session.package_decisions:
            return 4
        return 0

    def _primary_label(self) -> str:
        p_id = self.session.primary_madde_id or self.session.active_madde_id
        p_doc = self.session.doc_loader.get_article(p_id) if p_id else None
        if not p_doc:
            return "Henüz madde seçilmedi"
        return f"{p_doc.get('mevzuat_adi', '')} — {p_doc.get('madde_no', '')}".strip(" —")

    def _draft_path(self, draft_id: str) -> Path:
        return self.drafts_dir / f"{Path(draft_id or '').name}.json"

    def autosave(self) -> None:
        """Her değişiklikten sonra çağrılır; çalışma taslak eşiğini geçtiyse taslak dosyasını günceller."""
        try:
            stage = self.work_stage()
            if stage == 0:
                return
            now = datetime.now()
            if not self.current_draft_id:
                self.current_draft_id = f"taslak_{now.strftime('%Y%m%d_%H%M%S_%f')}"
            path = self._draft_path(self.current_draft_id)
            created_at = now.strftime("%d.%m.%Y %H:%M")
            if path.exists():
                try:
                    created_at = json.loads(path.read_text(encoding="utf-8")).get("created_at", created_at)
                except Exception:
                    pass
            approved = sum(
                1 for d in self.session.package_decisions.values() if (d or {}).get("decision") == "ONAYLANDI"
            )
            payload = {
                "draft_id": self.current_draft_id,
                "name": self._primary_label(),
                "origin": self.draft_origin,
                "created_at": created_at,
                "updated_at": now.strftime("%d.%m.%Y %H:%M"),
                "stage": stage,
                "completed": stage == 6,
                "approved_count": approved,
                **self._payload(),
            }
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8")
            tmp.replace(path)
        except Exception:  # Otomatik kayıt başarısız olsa da kullanıcının işlemi kesilmemeli
            logger.exception("Taslak yazılamadı (kullanıcı %s)", self.user.get("id"))

    def _migrate_legacy_autosave(self) -> None:
        """Eski sürümün tek `autosave.json` dosyası varsa, eşiği geçiyorsa bir kez taslağa dönüştürülür."""
        if not self.legacy_autosave_path.exists():
            return
        try:
            raw = json.loads(self.legacy_autosave_path.read_text(encoding="utf-8"))
            self.session.load_session_snapshot(raw.get("snapshot") or {})
            self.chat_history = list(raw.get("chat_history") or [])
            self.autosave()
        except Exception:
            logger.exception("Eski otomatik kayıt taslağa dönüştürülemedi (kullanıcı %s)", self.user.get("id"))
        finally:
            self.reset()
            try:
                self.legacy_autosave_path.unlink()
            except OSError:
                pass

    def list_drafts(self, include_completed: bool = False) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for fpath in sorted(self.drafts_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                raw = json.loads(fpath.read_text(encoding="utf-8"))
            except Exception:
                logger.warning("Bozuk taslak dosyası atlandı: %s", fpath.name)
                continue
            if raw.get("completed") and not include_completed:
                continue
            items.append(
                {
                    "draft_id": fpath.stem,
                    "name": raw.get("name", fpath.stem),
                    "origin": raw.get("origin", "Masadan"),
                    "created_at": raw.get("created_at", ""),
                    "updated_at": raw.get("updated_at", ""),
                    "stage": int(raw.get("stage", 4)),
                    "completed": bool(raw.get("completed")),
                    "approved_count": int(raw.get("approved_count", 0)),
                    "is_current": fpath.stem == self.current_draft_id,
                }
            )
        return items

    def resume_draft(self, draft_id: str) -> Dict[str, Any]:
        fpath = self._draft_path(draft_id)
        if not fpath.exists():
            raise FileNotFoundError("Taslak bulunamadı.")
        raw = json.loads(fpath.read_text(encoding="utf-8"))
        self.autosave()  # açık çalışma varsa son hali kendi taslağına yazılsın
        self.session.load_session_snapshot(raw.get("snapshot") or {})
        self.chat_history = list(raw.get("chat_history") or [])
        # İşlem geçmişi kullanıcıya aittir; çalışma değişince değiştirilmez (kalıcı dosyadan gelir)
        self.pending_adaptation_madde_id = None
        self.adapting_cascade_ids.clear()
        self.session_epoch += 1
        self.current_draft_id = fpath.stem
        self.draft_origin = raw.get("origin", "Masadan")
        self.saved_fingerprint = raw.get("saved_fingerprint")
        self.saved_workspace_name = raw.get("saved_workspace_name")
        self.last_turn_result = {
            "turn_action": "DRAFT_RESUMED",
            "status_message": f"'{raw.get('name', fpath.stem)}' taslağına kaldığınız yerden devam ediyorsunuz.",
            "comparison_view": self.session.get_active_comparison_view() if self.session.active_madde_id else None,
            "docx_path": self.session.consolidated_docx_path,
            "metrics": {"total_turn_latency_ms": 0.0},
        }
        return {"draft_id": fpath.stem, "name": raw.get("name", fpath.stem)}

    def delete_draft(self, draft_id: str) -> None:
        fpath = self._draft_path(draft_id)
        if fpath.exists():
            fpath.unlink()
        if fpath.stem == self.current_draft_id:
            # Açık çalışmanın taslağı silindiyse masa da temizlenir
            self.reset()

    def start_fresh(self) -> None:
        """Girişte çağrılır: açık çalışma taslağına yazılır ve masa boş açılır."""
        self.autosave()
        self.reset()

    # ------------------------------------------------------------------
    # Kayıtlı çalışmalar (kullanıcıya özel klasör)
    # ------------------------------------------------------------------
    def list_saved_workspaces(self) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for fpath in sorted(self.saved_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                raw = json.loads(fpath.read_text(encoding="utf-8"))
                decisions = (raw.get("snapshot") or {}).get("package_decisions", {}) or {}
                items.append(
                    {
                        "workspace_id": fpath.stem,
                        "name": raw.get("name", fpath.stem),
                        "saved_at": raw.get("saved_at", ""),
                        "primary_label": raw.get("primary_label", ""),
                        "decision_count": len(decisions),
                        "approved_count": sum(
                            1 for d in decisions.values() if (d or {}).get("decision") == "ONAYLANDI"
                        ),
                    }
                )
            except Exception:
                logger.warning("Bozuk kayıtlı çalışma dosyası atlandı: %s", fpath.name)
        return items

    def save_workspace(self, name: str) -> Dict[str, Any]:
        clean_name = (name or "").strip()[:120] or f"Çalışma {datetime.now().strftime('%d.%m %H:%M')}"
        workspace_id = f"{slugify_tr(clean_name)}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        primary_label = self._primary_label()
        payload = {
            "workspace_id": workspace_id,
            "name": clean_name,
            "saved_at": datetime.now().strftime("%d.%m.%Y %H:%M"),
            "primary_label": primary_label,
            **self._payload(),
        }
        (self.saved_dir / f"{workspace_id}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )
        self._mark_saved(clean_name)
        return {"workspace_id": workspace_id, "name": clean_name}

    def _saved_path(self, workspace_id: str) -> Path:
        safe_id = Path(workspace_id or "").name
        return self.saved_dir / f"{safe_id}.json"

    def load_workspace(self, workspace_id: str) -> Dict[str, Any]:
        fpath = self._saved_path(workspace_id)
        if not fpath.exists():
            raise FileNotFoundError("Kayıtlı çalışma bulunamadı.")
        raw = json.loads(fpath.read_text(encoding="utf-8"))
        self.autosave()  # açık çalışma varsa son hali kendi taslağına yazılsın
        self.session.load_session_snapshot(raw.get("snapshot") or {})
        self.chat_history = list(raw.get("chat_history") or [])
        # İşlem geçmişi kullanıcıya aittir; çalışma değişince değiştirilmez (kalıcı dosyadan gelir)
        self.pending_adaptation_madde_id = None
        self.adapting_cascade_ids.clear()
        self.session_epoch += 1
        # Kayıtlı çalışmanın çalışma kopyası; aynı kayıt tekrar yüklenirse aynı taslak güncellenir
        self.current_draft_id = f"kayit_{fpath.stem}"[:120]
        self.draft_origin = "Kayıtlı çalışmadan"
        self._mark_saved(raw.get("name", fpath.stem))
        self.last_turn_result = {
            "turn_action": "WORKSPACE_LOADED",
            "status_message": f"'{raw.get('name', fpath.stem)}' çalışması tüm versiyon geçmişi ve kararlarıyla geri yüklendi.",
            "comparison_view": self.session.get_active_comparison_view() if self.session.active_madde_id else None,
            "docx_path": self.session.consolidated_docx_path,
            "metrics": {"total_turn_latency_ms": 0.0},
        }
        return {"workspace_id": fpath.stem, "name": raw.get("name", fpath.stem)}

    def delete_workspace(self, workspace_id: str) -> None:
        fpath = self._saved_path(workspace_id)
        if fpath.exists():
            fpath.unlink()

    # ------------------------------------------------------------------
    # Mevzuat Sohbeti konuşmaları (kullanıcıya özel chats/ klasörü)
    # ------------------------------------------------------------------
    def _chat_path(self, conversation_id: str) -> Path:
        return self.chats_dir / f"{Path(conversation_id or '').name}.json"

    def new_conversation(self, first_message: str) -> Dict[str, Any]:
        now = datetime.now()
        title = re.sub(r"\s+", " ", first_message).strip()
        return {
            "conversation_id": f"sohbet_{now.strftime('%Y%m%d_%H%M%S_%f')}",
            "title": (title[:70] + "…") if len(title) > 70 else (title or "Yeni sohbet"),
            "created_at": now.strftime("%d.%m.%Y %H:%M"),
            "updated_at": now.strftime("%d.%m.%Y %H:%M"),
            "messages": [],
        }

    def list_conversations(self) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        with self.chat_lock:
            files = sorted(self.chats_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            for fpath in files:
                try:
                    raw = json.loads(fpath.read_text(encoding="utf-8"))
                except Exception:
                    logger.warning("Bozuk sohbet dosyası atlandı: %s", fpath.name)
                    continue
                items.append(
                    {
                        "conversation_id": fpath.stem,
                        "title": raw.get("title", fpath.stem),
                        "updated_at": raw.get("updated_at", ""),
                        "message_count": len(raw.get("messages") or []),
                    }
                )
        return items

    def get_conversation(self, conversation_id: str) -> Optional[Dict[str, Any]]:
        fpath = self._chat_path(conversation_id)
        with self.chat_lock:
            if not fpath.exists():
                return None
            return json.loads(fpath.read_text(encoding="utf-8"))

    def save_conversation(self, conv: Dict[str, Any]) -> None:
        conv["updated_at"] = datetime.now().strftime("%d.%m.%Y %H:%M")
        fpath = self._chat_path(conv["conversation_id"])
        with self.chat_lock:
            tmp = fpath.with_suffix(".tmp")
            tmp.write_text(json.dumps(conv, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
            tmp.replace(fpath)

    def delete_conversation(self, conversation_id: str) -> None:
        fpath = self._chat_path(conversation_id)
        with self.chat_lock:
            if fpath.exists():
                fpath.unlink()

    # ------------------------------------------------------------------
    # Oturum sıfırlama ve kayıtlar
    # ------------------------------------------------------------------
    def _work_fingerprint(self) -> str:
        """Çalışmanın kaydedilen içeriğinin özeti (önbellek, kontrol raporu ve dosya etiketi hariç)."""
        # Yalnızca içerik: düzenlenmiş sürümler, seçili sürüm, kararlar ve kuyruk. Hangi maddenin açık
        # olduğu, göz atılan maddelerin boş (yalnız v0) yığınları ve kontrol raporu gezinmedir, sayılmaz.
        snap = self.session.export_session_snapshot()
        stacks = {k: v for k, v in (snap.get("version_stacks") or {}).items() if len(v) > 1}
        for stack in stacks.values():
            for ver in stack:
                ver.pop("timestamp", None)
        content = {
            "primary_madde_id": snap.get("primary_madde_id"),
            "primary_approved": snap.get("primary_approved"),
            "version_stacks": stacks,
            "active_version_index": {
                k: v for k, v in (snap.get("active_version_index") or {}).items() if k in stacks
            },
            "approved_articles": snap.get("approved_articles"),
            "package_decisions": snap.get("package_decisions"),
            "cascade_queue": [
                {**item, "status": "BEKLIYOR" if item.get("status") == "DUZENLENIYOR" else item.get("status")}
                for item in (snap.get("cascade_queue") or [])
            ],
        }
        raw = json.dumps(content, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _mark_saved(self, name: str) -> None:
        self.saved_fingerprint = self._work_fingerprint()
        self.saved_workspace_name = name

    def _mark_unsaved(self) -> None:
        self.saved_fingerprint = None
        self.saved_workspace_name = None

    def is_work_saved(self) -> bool:
        return self.saved_fingerprint is not None and self.saved_fingerprint == self._work_fingerprint()

    def reset(self) -> None:
        """Masayı boşaltır. Eşiği geçmiş çalışma zaten taslaklarda durduğu için silinmez."""
        self.session.reset_session()
        self.chat_history.clear()
        self.last_turn_result = None
        self.pending_adaptation_madde_id = None
        self.adapting_cascade_ids.clear()
        self.session_epoch += 1
        self.current_draft_id = None
        self.draft_origin = "Masadan"
        self._mark_unsaved()

    def clear_logs(self) -> None:
        """
        T6: İşlem geçmişi denetim izidir, silinmez. Kayıtlar dosyada kalır; yalnızca o ana kadarki
        kayıtlar ekrandan gizlenir. Gizleme işleminin kendisi de geçmişe yazılır.
        """
        marker = self.add_log(
            {
                "timestamp": datetime.now().strftime("%d.%m.%Y %H:%M:%S"),
                "user_email": self.user.get("email"),
                "user_query": "[Geçmiş ekrandan gizlendi]",
                "turn_action": "LOGS_HIDDEN",
                "target_madde_id": "-",
                "target_mevzuat": "-",
                "gerekce": "Kullanıcı işlem geçmişini ekrandan temizledi; kayıtlar dosyada saklanmaya devam ediyor.",
            }
        )
        with self.log_lock:
            self._logs_hidden_up_to = int(marker["id"])
            try:
                self.logs_hidden_path.write_text(
                    json.dumps(
                        {"hidden_up_to_id": self._logs_hidden_up_to, "hidden_at": datetime.now().isoformat(timespec="seconds")}
                    ),
                    encoding="utf-8",
                )
            except OSError:
                logger.exception("Geçmiş gizleme bilgisi yazılamadı (kullanıcı %s)", self.user.get("id"))
            self.audit_logs.clear()

    def record_chat(self, question: str, reply: Dict[str, Any], conversation_id: str) -> None:
        """T5: Mevzuat Sohbeti soruları da kullanıcının işlem geçmişine yazılır."""
        sources = reply.get("kaynaklar") or []
        self.add_log(
            {
                "timestamp": datetime.now().strftime("%d.%m.%Y %H:%M:%S"),
                "user_email": self.user.get("email"),
                "user_query": f"[Sohbet] {question[:500]}",
                "turn_action": f"CHAT_{reply.get('niyet') or 'CEVAP'}",
                "target_madde_id": "-",
                "target_mevzuat": "-",
                "version_label": "-",
                "conflict_level": "UYUMLU",
                "ihlal_edilen_ust_norm": "Yok",
                "gerekce": (reply.get("content") or "")[:300],
                "impact_score": 0,
                "risk_level": "DUSUK",
                "docx_filename": None,
                "total_sec": round(float((reply.get("metrics") or {}).get("total_ms", 0.0)) / 1000.0, 2),
                "conversation_id": conversation_id,
                "source_count": len(sources),
            }
        )

    # ------------------------------------------------------------------
    # T3: sohbet mesajlarının güvenli eklenmesi
    # ------------------------------------------------------------------
    def begin_chat(self, conversation_id: str) -> bool:
        """Sohbet için cevap üretimi başlatır; aynı sohbette süren bir cevap varsa False döner."""
        with self.chat_lock:
            if conversation_id in self.chats_in_progress:
                return False
            self.chats_in_progress.add(conversation_id)
            return True

    def end_chat(self, conversation_id: str) -> None:
        with self.chat_lock:
            self.chats_in_progress.discard(conversation_id)

    def append_chat_messages(self, base_conv: Dict[str, Any], new_messages: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Mesajları sohbetin DİSKTEKİ son haline ekleyip kaydeder (okuma-ekleme-yazma tek kilit altında).
        Eskiden cevap beklenirken okunan eski kopya kaydediliyordu; arada eklenen mesajlar kayboluyordu.
        """
        fpath = self._chat_path(base_conv["conversation_id"])
        with self.chat_lock:
            conv = base_conv
            if fpath.exists():
                try:
                    conv = json.loads(fpath.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    logger.warning("Sohbet dosyası okunamadı, bellekteki kopya kullanılıyor: %s", fpath.name)
            conv.setdefault("messages", []).extend(new_messages)
            conv["updated_at"] = datetime.now().strftime("%d.%m.%Y %H:%M")
            tmp = fpath.with_suffix(".tmp")
            tmp.write_text(json.dumps(conv, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
            tmp.replace(fpath)
        return conv

    def update_chat_message(self, conversation_id: str, message_index: int, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Sohbetin diskteki son halinde tek bir mesajın alanlarını günceller (ör. öneri durumu)."""
        fpath = self._chat_path(conversation_id)
        with self.chat_lock:
            if not fpath.exists():
                return None
            conv = json.loads(fpath.read_text(encoding="utf-8"))
            msgs = conv.get("messages") or []
            if 0 <= message_index < len(msgs):
                target = msgs[message_index].get("proposal")
                if isinstance(target, dict):
                    target.update(fields)
            conv["updated_at"] = datetime.now().strftime("%d.%m.%Y %H:%M")
            tmp = fpath.with_suffix(".tmp")
            tmp.write_text(json.dumps(conv, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
            tmp.replace(fpath)
        return conv

    @staticmethod
    def serialize_turn_result(res: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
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
        turn_action = res.get("turn_action", "INFO_RESPONSE")
        conflict = res.get("conflict_report") or {}
        advisor = res.get("advisor_response") or {}
        draft = res.get("draft_output") or {}
        impact = res.get("impact_analysis") or {}
        comp = res.get("comparison_view") or {}
        curr_ver = comp.get("current_version")
        ver_label = curr_ver.version_label if hasattr(curr_ver, "version_label") else "v0"
        docx_name = Path(res["docx_path"]).name if res.get("docx_path") else None

        self.chat_history.append({"role": "user", "content": user_text, "timestamp": short_time})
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
                "docx_filename": docx_name,
                "metrics": res.get("metrics") or {},
                "timestamp": short_time,
            }
        )
        doc_bundle = comp.get("document_bundle") or {}
        total_ms = float((res.get("metrics") or {}).get("total_turn_latency_ms", 0.0))
        log_entry = {
                "timestamp": now_str,
                "user_email": self.user.get("email"),
                "user_query": user_text,
                "turn_action": turn_action,
                "target_madde_id": comp.get("madde_id") or "-",
                "target_mevzuat": doc_bundle.get("mevzuat_adi") or "-",
                "version_label": ver_label,
                "conflict_level": conflict.get("conflict_level") or "UYUMLU",
                "ihlal_edilen_ust_norm": conflict.get("ihlal_edilen_ust_norm_id") or "Yok",
                "gerekce": conflict.get("gerekce") or draft.get("degisiklik_gerekcesi") or res.get("status_message"),
                "impact_score": impact.get("impact_score", 0),
                "risk_level": impact.get("risk_level", "DUSUK"),
                "docx_filename": docx_name,
                "total_sec": round(total_ms / 1000.0, 2),
        }
        self.add_log(log_entry)

    # ------------------------------------------------------------------
    # Ön yüze gönderilen durum paketi
    # ------------------------------------------------------------------
    def build_client_state(self) -> Dict[str, Any]:
        session = self.session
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
                        "conflict_level": v.conflict_level,
                        "is_approved": bool(approved_ver and approved_ver.version_no == v.version_no),
                        "is_active": idx == active_ver_idx,
                        "created_at": getattr(v, "timestamp", ""),
                    }
                )

        cached = (session.get_cached_context(active_id) if active_id else None) or (
            session.get_cached_context(session.primary_madde_id) if session.primary_madde_id else None
        )
        impact_data = (cached or {}).get("impact_analysis") or {}
        context_articles = (cached or {}).get("context_articles") or []
        target_article = (comp_raw or {}).get("document_bundle", {}).get("target_article") if comp_raw else None
        focus_graph = (
            build_legislation_graph_data(
                target_madde=target_article or {},
                context_articles=context_articles,
                impact_data=impact_data,
            )
            if active_id
            else None
        )

        consolidated_filename = None
        if session.consolidated_docx_path:
            cp = Path(session.consolidated_docx_path)
            if cp.exists():
                consolidated_filename = cp.name

        selected_doc_id = session.selected_mevzuat_id
        selected_doc_view = (
            session.doc_loader.get_full_document(selected_doc_id) if (selected_doc_id and not active_id) else None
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

        preselected_info = None
        if session.preselected_madde_id:
            pre = session.doc_loader.get_article(session.preselected_madde_id) or {}
            preselected_info = {
                "madde_id": session.preselected_madde_id,
                "madde_no": pre.get("madde_no", ""),
                "madde_basligi": pre.get("madde_basligi", ""),
                "tam_metin": pre.get("tam_metin", ""),
            }

        cascade_queue_serialized = []
        active_is_unadapted_cascade = False
        for item in session.cascade_queue:
            d = item.model_dump(mode="json")
            has_draft = len(session.version_stacks.get(item.madde_id, [])) > 1
            d["has_draft"] = has_draft
            d["is_adapting"] = item.madde_id in self.adapting_cascade_ids
            decided = item.status in ("ONAYLANDI", "ONAYLANMADI")
            if item.madde_id == active_id and session.primary_approved and not has_draft and not decided:
                active_is_unadapted_cascade = True
            cascade_queue_serialized.append(d)

        effective_needs_adaptation = self.pending_adaptation_madde_id or (
            active_id if active_is_unadapted_cascade else None
        )

        return {
            "user": self.user,
            "has_active_article": bool(active_id),
            "active_madde_id": active_id,
            "primary_madde_id": session.primary_madde_id,
            "primary_article_info": primary_article_info,
            "primary_approved": session.primary_approved,
            "all_cascade_completed": session.is_all_cascade_completed(),
            "needs_llm_adaptation_for": effective_needs_adaptation,
            "selected_mevzuat_id": selected_doc_id,
            "preselected_madde_id": session.preselected_madde_id,
            "preselected_article": preselected_info,
            "selected_document_view": selected_doc_view,
            "full_check_report": session.full_check_report,
            "work_saved": self.is_work_saved(),
            "saved_workspace_name": self.saved_workspace_name if self.is_work_saved() else None,
            "active_version_index": active_ver_idx,
            "versions": versions_list,
            "comparison_view": comp_serialized,
            "impact_analysis": impact_data,
            "context_articles": context_articles,
            "focus_graph_data": focus_graph,
            "saved_workspaces": self.list_saved_workspaces(),
            "drafts": self.list_drafts(),
            "current_draft_id": self.current_draft_id,
            "work_stage": self.work_stage(),
            "cascade_queue": cascade_queue_serialized,
            "cascade_active_pos": session.cascade_active_pos,
            "package_decisions": session.package_decisions,
            "last_turn": self.serialize_turn_result(self.last_turn_result),
            "docx_filename": consolidated_filename,
            "modified_document_exports": session.modified_document_exports,
            "comparison_pdf_filename": (
                Path(session.comparison_pdf_path).name
                if session.comparison_pdf_path and Path(session.comparison_pdf_path).exists()
                else None
            ),
            "chat_history": self.chat_history[-60:],
            "audit_logs": self.audit_logs[:200],
        }


class WorkspaceRegistry:
    """Paylaşılan ağır bileşenleri bir kez yükler ve kullanıcı başına çalışma alanlarını yönetir."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._workspaces: Dict[int, UserWorkspace] = {}
        self.doc_loader = DocumentContextLoader()
        self.retriever = HybridRetriever()
        self.impact_scorer = ImpactScorer()
        self.full_graph_data = build_full_corpus_graph_data(self.doc_loader)
        self.doc_index = corpus_document_index()
        self.edge_count = len(
            StatefulMevzuatOrchestrator._load_local_graph_edges()  # noqa: SLF001 - salt okunur yardımcı
        )

    def get(self, user: Dict[str, Any]) -> UserWorkspace:
        uid = int(user["id"])
        with self._lock:
            ws = self._workspaces.get(uid)
            if ws is None:
                ws = UserWorkspace(
                    user=user,
                    doc_loader=self.doc_loader,
                    retriever=self.retriever,
                    impact_scorer=self.impact_scorer,
                    full_graph_data=self.full_graph_data,
                    doc_index=self.doc_index,
                )
                self._workspaces[uid] = ws
                if user.get("role") == "yonetici":
                    # Tek kullanıcılı eski sürümün kayıtlı çalışmaları yönetici hesabına bir kez aktarılır
                    try:
                        ws.import_legacy_saved_workspaces()
                    except Exception:
                        logger.exception("Eski kayıtlı çalışmalar aktarılamadı")
            else:
                ws.user = user
            return ws

    def corpus_info(self) -> Dict[str, Any]:
        docs = self.doc_loader.list_all_documents()
        return {
            "documents": docs,
            "document_count": len(docs),
            "article_count": sum(d["article_count"] for d in docs),
            "edge_count": self.edge_count,
        }
