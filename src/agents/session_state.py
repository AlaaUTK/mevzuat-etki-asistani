"""
2. Yol Haritası — Faz 1 (Adım 1.1, 1.2 ve 1.4):
Oturum Hafızası, Versiyon Yığını (Version Stack), Anlık Geri Alma (Undo) ve
Domino Uyumlaştırma Kuyruğu Yöneticisi (src/agents/session_state.py).
"""

from __future__ import annotations

import copy
import os

import logging

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from src.ingestion.document_context_loader import DocumentContextLoader, is_locked_article
from src.retrieval import citation_graph
from src.utils.diff_engine import generate_split_diff_html, get_diff_statistics
from src.utils.docx_exporter import (
    export_consolidated_package_docx,
    export_full_modified_document_docx,
)
from src.utils.pdf_exporter import export_comparison_pdf, export_document_pdf
from src.utils.export_paths import new_export_tag, tagged_name

DEFAULT_EXPORTS_DIR = Path(__file__).resolve().parents[2] / "data" / "processed" / "exports"


class DraftVersion(BaseModel):
    """Bir madde üzerinde yapılan her bir düzenleme adımının versiyon kaydı (v0, v1, v2...)."""

    version_no: int = Field(..., description="0: Orijinal metin, 1..N: Düzenleme adımları.")
    version_label: str = Field(..., description="Örn: 'v0 (Orijinal)', 'v1', 'v2'")
    madde_id: str = Field(..., description="Düzenlenen maddenin kimliği.")
    user_instruction: str = Field(..., description="Bu versiyonu oluşturan kullanıcı komutu.")
    draft_text: str = Field(..., description="Bu versiyondaki tam madde metni.")
    rationale: str = Field(default="", description="Değişikliğin hukuki/idari gerekçesi.")
    conflict_level: str = Field(default="YOK", description="Hiyerarşi denetim durumu.")
    audit_gerekce: str = Field(default="", description="Bu metni denetleyen Kırmızı Duvar gerekçesi.")
    ihlal_edilen_ust_norm_id: Optional[str] = Field(
        default=None, description="Denetim ihlal bulduysa ihlal edilen üst normun madde kimliği."
    )
    audited: bool = Field(
        default=False, description="Bu metin (talimat değil, metnin kendisi) üst norm denetiminden geçti mi?"
    )
    timestamp: str = Field(default_factory=lambda: datetime.now().strftime("%H:%M:%S"))
    diff_stats_from_original: Dict[str, int] = Field(default_factory=dict)


class CascadeQueueItem(BaseModel):
    """Ana madde onaylandıktan sonra sırayla düzenlenecek etkilenen alt madde kaydı."""

    order: int
    madde_id: str
    mevzuat_adi: str
    madde_no: str
    iliski_tipi: str
    parent_madde_id: str
    # BEKLIYOR | DUZENLENIYOR | ONAYLANDI | ONAYLANMADI | ONERI (eş madde: kullanıcının "değiştirelim mi?" cevabı bekleniyor)
    status: str = Field(default="BEKLIYOR")
    # Çok seviyeli domino: 1 = ana maddeye doğrudan bağlı, 2 = bağlı maddenin bağlı maddesi, ...
    # Eş maddeler (iliski_tipi=ES_MADDE) ana maddeyle aynı seviyededir: depth=0.
    depth: int = Field(default=1)
    # Hızlı ön eleme sonucu: None (henüz bakılmadı) | GEREKLI | GEREKSIZ
    triage: Optional[str] = Field(default=None)
    triage_gerekce: str = Field(default="")
    # True: orijinal metin, ön elemede "değişiklik gerekmiyor" denildiği için otomatik korundu
    otomatik_karar: bool = Field(default=False)


# Domino zincirinde inilecek en fazla seviye. ODTÜ zincirleri en fazla 2-3 seviye; sınır,
# döngülü ya da çok dallı bir atıf ağında kuyruğun kontrolsüz büyümesini önler.
MAX_CASCADE_DEPTH = 3  # üst sınır; geçerli değer Model Ayarları > cascade_max_depth (1-3)


def max_cascade_depth() -> int:
    from src.agents import model_settings  # döngüsel içe aktarmayı önlemek için geç yükleme

    return max(1, min(MAX_CASCADE_DEPTH, int(model_settings.get("cascade_max_depth"))))
DECIDED_STATUSES = ("ONAYLANDI", "ONAYLANMADI")
ES_MADDE = "ES_MADDE"
# 08.12.2026: son kontrolde bulunup kullanıcının "Maddeyi düzenle / Değiştir" dediği, kuyrukta olmayan madde
SON_KONTROL = "SON_KONTROL"
# Eş madde aşaması: YOK (henüz ana madde onaylanmadı) → ARANIYOR (aday taraması sürüyor) →
# SORULUYOR (önerilere karar bekleniyor) → BITTI (bağlı maddeler kuyruğu kuruldu)
PEER_ACTIVE_PHASES = ("ARANIYOR", "SORULUYOR")


def peer_search_enabled() -> bool:
    from src.agents import model_settings  # döngüsel içe aktarmayı önlemek için geç yükleme

    # Domino davranışını sınayan eski testler eş madde aşamasını MEVZUAT_ES_MADDE=0 ile kapatır
    if os.getenv("MEVZUAT_ES_MADDE") == "0":
        return False
    return bool(model_settings.get("es_madde_enabled"))


def _graph_dependents_index() -> Dict[str, List[Dict[str, str]]]:
    """Hedef madde -> ona atıf yapan (bağlı) maddeler dizini (ortak atıf grafından, tekilleştirilmiş)."""
    global _DEPENDENTS_CACHE
    if _DEPENDENTS_CACHE is not None:
        return _DEPENDENTS_CACHE
    index: Dict[str, List[Dict[str, str]]] = {}
    for e in citation_graph.all_edges():
        src, dst = e.get("kaynak_madde_id"), e.get("hedef_madde_id")
        if not src or not dst or src == dst:
            continue
        bucket = index.setdefault(dst, [])
        if all(d["madde_id"] != src for d in bucket):
            bucket.append({"madde_id": src, "iliski_tipi": e.get("iliski_tipi", "DAYANAK_ALIR")})
    _DEPENDENTS_CACHE = index
    return index


_DEPENDENTS_CACHE: Optional[Dict[str, List[Dict[str, str]]]] = None


class DraftSessionManager:
    """
    Çok turlu (multi-turn) mevzuat düzenleme oturumunun tüm hafızasını yönetir:
      1. Aktif madde ve komşu maddeleri (`DocumentContextLoader`)
      2. Madde bazlı versiyon yığını (`v0 -> v1 -> v2...`) ve anlık Geri Al (`undo()`)
      3. Atıf grafı + arama bağlam önbelleği (`cached_contexts`)
      4. Etkilenen maddeler için Domino Düzenleme Kuyruğu (`cascade_queue`)
    """

    def __init__(
        self,
        doc_loader: Optional[DocumentContextLoader] = None,
        exports_dir: Optional[Path] = None,
    ) -> None:
        self.doc_loader = doc_loader or DocumentContextLoader()
        # Çok kullanıcılı modda Word/PDF çıktıları kullanıcıya özel klasöre yazılır
        # (None ise eski davranış: data/processed/exports/)
        self.exports_dir: Optional[Path] = Path(exports_dir) if exports_dir else None
        self.active_madde_id: Optional[str] = None
        self.primary_madde_id: Optional[str] = None
        self.selected_mevzuat_id: Optional[str] = None
        self.preselected_madde_id: Optional[str] = None
        self.full_check_report: Optional[Dict[str, Any]] = None

        # Her madde_id için versiyon listesi [v0, v1, v2, ...] ve aktif indeks
        self.version_stacks: Dict[str, List[DraftVersion]] = {}
        self.active_version_index: Dict[str, int] = {}

        # Madde bazlı bağlam ve etki önbelleği (ara adımlarda tekrar arama yapmamak için)
        self.cached_contexts: Dict[str, Dict[str, Any]] = {}

        # Onaylanan nihai madde taslakları (madde_id -> DraftVersion)
        self.approved_articles: Dict[str, DraftVersion] = {}

        # Birleşik Word (.docx) paket kararları (madde_id -> karar sözlüğü)
        self.package_decisions: Dict[str, Dict[str, Any]] = {}
        self.consolidated_docx_path: Optional[str] = None
        self.modified_document_exports: List[Dict[str, Any]] = []
        # Onaylanan tüm değişikliklerin karşılaştırma cetveli (Mevcut | Önerilen | Gerekçe)
        self.comparison_pdf_path: Optional[str] = None
        self.primary_approved: bool = False

        # Domino uyumlaştırma kuyruğu (etkilenen alt maddeler)
        self.cascade_queue: List[CascadeQueueItem] = []
        self.cascade_active_pos: int = -1
        # Eş madde aşaması (bkz. PEER_ACTIVE_PHASES)
        self.peer_phase: str = "YOK"

        # H19: bu çalışmanın Word/PDF dosya adlarına eklenen etiket (çalışmalar birbirini ezmez)
        self.export_tag: str = new_export_tag()
        # 07.12.2026: Word/PDF çıktıları her kararda değil, ilk indirmede üretilir (ensure_exports).
        # exports_dirty: kararlar değişti, dosyalar henüz güncel değil. export_aliases: dosya Word'de açık
        # olduğu için farklı adla kaydedildiyse beklenen ad -> gerçek ad.
        self.exports_dirty: bool = False
        self.export_aliases: Dict[str, str] = {}
        # 08.12.2026: etkileşimli son kontrol.
        # review_notes: "Değişiklik paketine ekle" ile Word çıktısına not olarak düşen bulgular.
        # review_kept: son kontrolde "Kalsın" denen (ya da düzeltme taslağı reddedilen) maddeler.
        # review_edit: açık son kontrol düzeltmesi (reddedilirse geri dönülecek önceki durumla birlikte).
        self.review_notes: List[Dict[str, Any]] = []
        self.review_kept: Dict[str, Dict[str, Any]] = {}
        self.review_edit: Optional[Dict[str, Any]] = None
        self.full_check_stale: bool = False
        # Toplu düzenleme ("Tümünü düzenle"): sırayla yeniden yazılacak maddeler [{madde_id, gerekce, kaynak, etiket}]
        self.review_queue: List[Dict[str, Any]] = []
        # Sıradaki maddeler için arka planda önceden yazılmış taslaklar (madde_id -> önbellek kaydı)
        self.review_prefetch: Dict[str, Dict[str, Any]] = {}

    def invalidate_full_check(self) -> None:
        """Çalışma değişince eski "Bütün Mevzuat Kontrolü" raporu geçersizdir; kullanıcı kontrolü yeniden yapar."""
        # 08.12.2026: son kontrol düzeltmesi onaylandıktan sonra eski rapor "güncel değil" işaretiyle ekranda
        # kalır (kullanıcı diğer bulgulara devam eder); "Son kontrolü yenile"ye basana kadar silinmez.
        if self.full_check_stale and self.full_check_report is not None:
            return
        self.full_check_report = None
        self.full_check_stale = False

    def export_filename(self, base: str, suffix: str) -> str:
        return tagged_name(base, self.export_tag, suffix)

    def reset_session(self) -> None:
        """Oturum hafızasını sıfırlar."""
        self.active_madde_id = None
        self.primary_madde_id = None
        self.selected_mevzuat_id = None
        self.preselected_madde_id = None
        self.full_check_report = None
        self.version_stacks.clear()
        self.active_version_index.clear()
        self.cached_contexts.clear()
        self.approved_articles.clear()
        self.package_decisions.clear()
        self.consolidated_docx_path = None
        self.modified_document_exports.clear()
        self.comparison_pdf_path = None
        self.primary_approved = False
        self.cascade_queue.clear()
        self.cascade_active_pos = -1
        self.peer_phase = "YOK"
        self.export_tag = new_export_tag()
        self.review_notes = []
        self.review_kept = {}
        self.review_edit = None
        self.full_check_stale = False
        self.review_queue = []
        self.review_prefetch = {}
        self.exports_dirty = False
        self.export_aliases = {}

    def select_document(self, mevzuat_id: Optional[str]) -> Optional[Dict[str, Any]]:
        """
        Sol menüden bir mevzuat belgesi seçildiğinde çağrılır:
        - `selected_mevzuat_id` güncellenir,
        - Henüz bir madde karşılaştırması başlatılmadığı için `active_madde_id` temizlenir
          ve tam ortalı tekli PDF belge önizlemesi döndürülür.
        """
        if not mevzuat_id or not mevzuat_id.strip():
            self.selected_mevzuat_id = None
            self.preselected_madde_id = None
            self.active_madde_id = None
            return None
        clean_id = mevzuat_id.strip()
        full_doc = self.doc_loader.get_full_document(clean_id)
        if not full_doc:
            raise ValueError(f"Mevzuat belgesi bulunamadı: {clean_id}")
        self.selected_mevzuat_id = clean_id
        self.preselected_madde_id = None
        self.active_madde_id = None
        return full_doc

    def preselect_article(self, madde_id: str) -> Optional[Dict[str, Any]]:
        """
        Tam ortalı tekli belge görünümünde kullanıcı bir maddeye tıkladığında
        karşılaştırma ekranına geçmeden sadece ilgili maddeyi seçili (`preselected_madde_id`)
        olarak işaretler. Zaten seçili olan maddeye tekrar tıklanırsa madde seçimini
        kaldırır (`preselected_madde_id = None`) ve belge genelinde seçim moduna döner.
        """
        clean_id = madde_id.strip()
        if self.preselected_madde_id == clean_id:
            self.preselected_madde_id = None
            return None
        art = self.doc_loader.get_article(clean_id)
        if not art:
            raise ValueError(f"Madde bulunamadı: {clean_id}")
        self.preselected_madde_id = clean_id
        self.selected_mevzuat_id = str(art.get("mevzuat_id") or self.selected_mevzuat_id or "") or None
        self.active_madde_id = None
        return art

    def open_article(self, madde_id: str, neighbor_count: int = 2) -> Dict[str, Any]:
        """
        Hedef maddeyi aktif çalışma alanına yükler; eğer daha önce açılmamışsa
        orijinal metni `v0 (Orijinal)` olarak versiyon yığınına kaydeder.
        """
        doc_bundle = self.doc_loader.get_article_with_neighbors(
            madde_id=madde_id, neighbor_count=neighbor_count
        )
        if not doc_bundle:
            raise ValueError(f"Madde bulunamadı: {madde_id}")

        self.active_madde_id = madde_id
        self.preselected_madde_id = None
        self.selected_mevzuat_id = str(doc_bundle.get("mevzuat_id") or self.selected_mevzuat_id or "") or None
        # H12: Bir maddeye yalnızca göz atmak onu "ana madde" yapmaz; ana madde ilk gerçek
        # düzenlemede belirlenir (bkz. apply_edit_for_article).

        target_article = doc_bundle["target_article"]
        original_text = str(target_article.get("tam_metin") or "")

        if madde_id not in self.version_stacks:
            v0 = DraftVersion(
                version_no=0,
                version_label="v0 (Orijinal)",
                madde_id=madde_id,
                user_instruction="Yürürlükteki orijinal mevzuat metni yüklendi.",
                draft_text=original_text,
                rationale="Orijinal yürürlükteki metin.",
                conflict_level="YOK",
                diff_stats_from_original=get_diff_statistics(original_text, original_text),
            )
            self.version_stacks[madde_id] = [v0]
            self.active_version_index[madde_id] = 0

        return self.get_active_comparison_view(neighbor_count=neighbor_count)

    def ensure_article_stack_initialized(self, madde_id: str) -> None:
        """Aktif maddeyi değiştirmeden bir maddenin v0 (orijinal) versiyon yığınını hazırlar."""
        if madde_id in self.version_stacks:
            return
        doc_info = self.doc_loader.get_article(madde_id)
        if not doc_info:
            return
        original_text = str(doc_info.get("tam_metin") or "")
        v0 = DraftVersion(
            version_no=0,
            version_label="v0 (Orijinal)",
            madde_id=madde_id,
            user_instruction="Yürürlükteki orijinal mevzuat metni yüklendi.",
            draft_text=original_text,
            rationale="Orijinal yürürlükteki metin.",
            conflict_level="YOK",
            diff_stats_from_original=get_diff_statistics(original_text, original_text),
        )
        self.version_stacks[madde_id] = [v0]
        self.active_version_index[madde_id] = 0

    def apply_edit_for_article(
        self,
        madde_id: str,
        user_instruction: str,
        new_draft_text: str,
        rationale: str = "",
        conflict_level: str = "YOK",
        conflict_report: Optional[Any] = None,
    ) -> DraftVersion:
        """
        Belirtilen `madde_id` için (aktif ekrandaki maddeyi değiştirmeden arka planda da)
        yeni düzenlemeyi versiyon yığınına (`v1, v2, ...`) ekler.
        """
        self.ensure_article_stack_initialized(madde_id)
        self._claim_primary_on_edit(madde_id)
        self.invalidate_full_check()
        stack = self.version_stacks[madde_id]
        curr_idx = self.active_version_index.get(madde_id, len(stack) - 1)

        if curr_idx < len(stack) - 1:
            stack = stack[: curr_idx + 1]
            self.version_stacks[madde_id] = stack

        original_text = stack[0].draft_text
        next_ver_no = len(stack)
        new_version = DraftVersion(
            version_no=next_ver_no,
            version_label=f"v{next_ver_no}",
            madde_id=madde_id,
            user_instruction=user_instruction,
            draft_text=new_draft_text,
            rationale=rationale,
            conflict_level=(
                conflict_report.conflict_level.value if conflict_report is not None else conflict_level
            ),
            audit_gerekce=str(getattr(conflict_report, "gerekce", "") or ""),
            ihlal_edilen_ust_norm_id=getattr(conflict_report, "ihlal_edilen_ust_norm_id", None),
            audited=conflict_report is not None,
            diff_stats_from_original=get_diff_statistics(original_text, new_draft_text),
        )
        stack.append(new_version)
        self.active_version_index[madde_id] = len(stack) - 1
        if madde_id in self.package_decisions:
            self.package_decisions.pop(madde_id, None)
            for q_item in self.cascade_queue:
                if q_item.madde_id == madde_id:
                    q_item.status = "DUZENLENIYOR"
                    break
        return new_version

    def _claim_primary_on_edit(self, madde_id: str) -> None:
        """
        H12: Ana madde, üzerinde ilk düzenleme yapılan maddedir. Ana madde henüz onaylanmadıysa ve
        üzerinde etkin bir değişiklik kalmadıysa (hiç düzenlenmedi ya da v0'a geri dönüldü), başka bir
        maddede yapılan düzenleme o maddeyi ana madde yapar. Domino kuyruğu başladıktan sonra değişmez.
        """
        if self.primary_approved or self.cascade_queue:
            return
        current = self.primary_madde_id
        if current is None or (
            current != madde_id and self.active_version_index.get(current, 0) == 0
        ):
            self.primary_madde_id = madde_id

    def apply_edit(
        self,
        user_instruction: str,
        new_draft_text: str,
        rationale: str = "",
        conflict_level: str = "YOK",
        conflict_report: Optional[Any] = None,
    ) -> DraftVersion:
        """
        Aktif madde üzerinde yapılan yeni düzenlemeyi versiyon yığınına (`v1, v2, ...`) ekler.
        """
        if not self.active_madde_id:
            raise RuntimeError("Aktif bir madde seçilmeden düzenleme uygulanamaz.")
        return self.apply_edit_for_article(
            madde_id=self.active_madde_id,
            user_instruction=user_instruction,
            new_draft_text=new_draft_text,
            rationale=rationale,
            conflict_level=conflict_level,
            conflict_report=conflict_report,
        )

    def undo(self, steps: int = 1) -> Dict[str, Any]:
        """
        Kullanıcı 'Beğenmedim, bir önceki haline getir' veya '2 düzenleme öncesine git'
        dediğinde aktif versiyonu `steps` adım (`v_{n-steps}`) geri alır.
        """
        if not self.active_madde_id:
            return {"success": False, "message": "Henüz üzerinde çalışılan aktif bir madde yok."}

        m_id = self.active_madde_id
        curr_idx = self.active_version_index.get(m_id, 0)
        if curr_idx <= 0:
            return {
                "success": False,
                "message": "Zaten orijinal metindesiniz (v0), daha geriye gidilemez.",
                "active_version": self.get_current_version(),
            }

        self.invalidate_full_check()
        step_count = max(1, int(steps))
        target_idx = max(0, curr_idx - step_count)
        actual_jumped = curr_idx - target_idx
        self.active_version_index[m_id] = target_idx
        restored = self.get_current_version()

        if actual_jumped > 1:
            msg = f"{actual_jumped} düzenleme adımı geriye gidilerek '{restored.version_label}' versiyonuna dönüldü."
        else:
            msg = f"Bir önceki versiyona ({restored.version_label}) geri dönüldü."

        return {
            "success": True,
            "message": msg,
            "active_version": restored,
            "steps_reverted": actual_jumped,
        }

    def get_current_version(self, madde_id: Optional[str] = None) -> DraftVersion:
        m_id = madde_id or self.active_madde_id
        if not m_id or m_id not in self.version_stacks:
            raise ValueError("İstenen madde için versiyon geçmişi bulunamadı.")
        idx = self.active_version_index[m_id]
        return self.version_stacks[m_id][idx]

    def get_original_version(self, madde_id: Optional[str] = None) -> DraftVersion:
        m_id = madde_id or self.active_madde_id
        if not m_id or m_id not in self.version_stacks:
            raise ValueError("İstenen madde için orijinal versiyon bulunamadı.")
        return self.version_stacks[m_id][0]

    def get_active_comparison_view(self, neighbor_count: int = 2) -> Dict[str, Any]:
        """
        Yan yana (VS Code Split-Diff) PDF önizleme ekranının ihtiyaç duyduğu tüm paketi döndürür:
          - Belge üst bilgisi + Üst/Alt yarı şeffaf komşu maddeler
          - Sol pencere: Orijinal metin (`v0`) + şeffaf kırmızı farklar
          - Sağ pencere: Aktif versiyon (`v_n`) + şeffaf yeşil farklar
          - Versiyon geçmişi özeti
        """
        if not self.active_madde_id:
            raise RuntimeError("Aktif bir madde seçilmedi.")

        m_id = self.active_madde_id
        doc_bundle = self.doc_loader.get_article_with_neighbors(
            madde_id=m_id, neighbor_count=neighbor_count
        )
        orig_ver = self.get_original_version(m_id)
        curr_ver = self.get_current_version(m_id)

        split_diff = generate_split_diff_html(
            old_text=orig_ver.draft_text,
            new_text=curr_ver.draft_text,
        )

        return {
            "document_bundle": doc_bundle,
            "madde_id": m_id,
            "original_version": orig_ver,
            "current_version": curr_ver,
            "total_versions": len(self.version_stacks[m_id]),
            "version_history": [
                {
                    "version_no": v.version_no,
                    "version_label": v.version_label,
                    "instruction": v.user_instruction,
                    "timestamp": v.timestamp,
                    "is_active": (v.version_no == curr_ver.version_no),
                }
                for v in self.version_stacks[m_id]
            ],
            "split_diff": split_diff,
        }

    def cache_retrieval_context(
        self,
        madde_id: str,
        context_articles: List[Dict[str, Any]],
        impact_analysis: Dict[str, Any],
    ) -> None:
        """İlk sorguda kurulan bağlam ve domino etki verisini önbelleğe alır."""
        self.cached_contexts[madde_id] = {
            "context_articles": context_articles,
            "impact_analysis": impact_analysis,
        }

    def get_cached_context(self, madde_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        m_id = madde_id or self.active_madde_id
        if not m_id:
            return None
        return self.cached_contexts.get(m_id)

    def init_cascade_queue_for_primary(self) -> List[CascadeQueueItem]:
        """
        Ana madde onaylandığında, bu maddeden etkilenen 1. derece alt maddeleri
        sol panelde seçilebilir liste (`cascade_queue`) olarak hazırlar.
        """
        parent_id = self.primary_madde_id or self.active_madde_id
        if not parent_id:
            return []

        cached = self.get_cached_context(parent_id) or {}
        impact = cached.get("impact_analysis") or {}
        affected_dependents = impact.get("direct_dependents") or []

        # Yeniden kurulumda var olan kayıtlar (karar, ön eleme sonucu, alt seviyeler) korunur
        existing = {item.madde_id: item for item in self.cascade_queue}
        first_level: List[CascadeQueueItem] = []
        for dep in affected_dependents:
            dep_id = str(dep.get("madde_id") or "")
            if not dep_id or dep_id == parent_id or any(i.madde_id == dep_id for i in first_level):
                continue
            if is_locked_article(dep_id):
                continue  # Kanun / YÖK maddeleri değiştirilemez; uyum kuyruğuna girmez
            first_level.append(
                existing.get(dep_id)
                or CascadeQueueItem(
                    order=0,
                    madde_id=dep_id,
                    mevzuat_adi=str(dep.get("mevzuat_adi") or ""),
                    madde_no=str(dep.get("madde_no") or ""),
                    iliski_tipi=str(dep.get("iliski_tipi") or "DAYANAK_ALIR"),
                    parent_madde_id=parent_id,
                )
            )
        peers = [i for i in self.cascade_queue if i.iliski_tipi == ES_MADDE]
        peer_ids = {i.madde_id for i in peers}
        first_level = [i for i in first_level if i.madde_id not in peer_ids]
        first_ids = {i.madde_id for i in first_level} | peer_ids
        # Eş maddelere ve onların bağlı maddelerine ait kayıtlar korunur
        deeper = [
            i for i in self.cascade_queue
            if i.madde_id not in first_ids and (i.depth > 1 or i.parent_madde_id in peer_ids)
        ]
        # Son kontrolde eklenen maddeler (ve onların bağlı maddeleri) yeniden kurulumda kaybolmaz
        review_items = [i for i in self.cascade_queue if i.iliski_tipi == SON_KONTROL and i.madde_id not in first_ids]
        self.cascade_queue = peers + first_level + review_items
        # Alt seviyeler, ebeveynlerinin hemen arkasına (ağaç sırasıyla) yeniden yerleştirilir
        for item in deeper:
            if any(q.madde_id == item.parent_madde_id for q in self.cascade_queue):
                self._insert_under_parent(item)
        self._renumber_queue()
        return self.cascade_queue

    # ---- Eş maddeler (atıfı olmayan ama aynı değişikliği alması gereken maddeler) ----

    def peer_items(self) -> List[CascadeQueueItem]:
        return [q for q in self.cascade_queue if q.iliski_tipi == ES_MADDE]

    def add_peer_suggestions(self, suggestions: List[Dict[str, Any]]) -> List[CascadeQueueItem]:
        """
        Eş madde önerilerini kuyruğun başına "ONERI" durumunda ekler (taslak yazılmaz; kullanıcı
        "evet" derse yazılır). Öneri yoksa aşama hemen biter ve bağlı maddeler kuyruğu kurulur.
        """
        if self.peer_phase != "ARANIYOR":
            return []
        existing = {q.madde_id for q in self.cascade_queue}
        added: List[CascadeQueueItem] = []
        for sug in suggestions:
            mid = str(sug.get("madde_id") or "")
            if not mid or mid in existing or mid == self.primary_madde_id or is_locked_article(mid):
                continue
            art = self.doc_loader.get_article(mid) or {}
            item = CascadeQueueItem(
                order=0,
                madde_id=mid,
                mevzuat_adi=str(art.get("mevzuat_adi") or sug.get("mevzuat_adi") or ""),
                madde_no=str(art.get("madde_no") or sug.get("madde_no") or ""),
                iliski_tipi=ES_MADDE,
                parent_madde_id=self.primary_madde_id or "",
                status="ONERI",
                depth=0,
                triage="GEREKLI",  # ön elemeye girmez; kararı kullanıcı verir
                triage_gerekce=str(sug.get("gerekce") or ""),
            )
            existing.add(mid)
            added.append(item)
        others = [q for q in self.cascade_queue if q.iliski_tipi != ES_MADDE]
        self.cascade_queue = self.peer_items() + added + others
        self._renumber_queue()
        if added:
            self.peer_phase = "SORULUYOR"
            first = added[0]
            self.cascade_active_pos = self.cascade_queue.index(first)
            self.open_article(first.madde_id, neighbor_count=2)
        else:
            self.finish_peer_phase()
        return added

    def decide_peer(self, madde_id: str, accept: bool) -> Dict[str, Any]:
        """
        Eş madde önerisine kullanıcının cevabı: evet → madde açılır, taslağı yazılacak;
        hayır → madde değişmeden kalır ve sıradaki karar bekleyen madde açılır.
        Dönüş: {item, needs_adaptation_for, phase_finished}
        """
        item = self._queue_item(madde_id)
        if item is None or item.iliski_tipi != ES_MADDE:
            raise ValueError("Bu madde eş madde önerileri arasında yok.")
        if item.status != "ONERI":
            raise ValueError("Bu öneri için zaten karar verildi.")
        self.invalidate_full_check()
        if accept:
            item.status = "DUZENLENIYOR"
            self.cascade_active_pos = self.cascade_queue.index(item)
            self.open_article(madde_id, neighbor_count=2)
            has_draft = len(self.version_stacks.get(madde_id, [])) > 1
            return {"item": item, "needs_adaptation_for": None if has_draft else madde_id, "phase_finished": False}

        self._record_peer_decline(item)
        self.mark_exports_dirty()
        finished = self.maybe_finish_peer_phase()
        needs: Optional[str] = None
        nxt = next((q for q in self.cascade_queue if q.status not in DECIDED_STATUSES), None)
        if nxt is not None:
            if nxt.status != "ONERI":
                nxt.status = "DUZENLENIYOR"
                if len(self.version_stacks.get(nxt.madde_id, [])) <= 1:
                    needs = nxt.madde_id
            self.cascade_active_pos = self.cascade_queue.index(nxt)
            self.open_article(nxt.madde_id, neighbor_count=2)
        return {"item": item, "needs_adaptation_for": needs, "phase_finished": finished}

    def _record_peer_decline(self, item: CascadeQueueItem) -> None:
        doc_info = self.doc_loader.get_article(item.madde_id) or {}
        original = str(doc_info.get("tam_metin") or "")
        if item.madde_id in self.version_stacks:
            original = self.get_original_version(item.madde_id).draft_text
        item.status = "ONAYLANMADI"
        item.otomatik_karar = False
        self.package_decisions[item.madde_id] = {
            "madde_id": item.madde_id,
            "mevzuat_adi": doc_info.get("mevzuat_adi", item.mevzuat_adi),
            "madde_no": doc_info.get("madde_no", item.madde_no),
            "madde_basligi": doc_info.get("madde_basligi", ""),
            "is_primary": False,
            "iliski_tipi": ES_MADDE,
            "decision": "ONAYLANMADI",
            "original_text": original,
            "proposed_text": original,
            "rationale": "Eş madde önerildi; kullanıcı bu maddenin değiştirilmesini istemedi.",
            "conflict_level": "YOK",
            "audit_gerekce": "",
            "ihlal_edilen_ust_norm_id": None,
            "audited": False,
        }

    def maybe_finish_peer_phase(self) -> bool:
        """Bütün eş maddeler karara bağlandıysa aşamayı bitirir (bağlı maddeler kuyruğu kurulur)."""
        if self.peer_phase != "SORULUYOR":
            return False
        if any(q.status not in DECIDED_STATUSES for q in self.peer_items()):
            return False
        self.finish_peer_phase()
        return True

    def finish_peer_phase(self) -> List[CascadeQueueItem]:
        """
        Eş madde aşamasını kapatır ve onaylanan bütün maddelerin (ana madde + değiştirilerek onaylanan
        eş maddeler) bağlı maddelerini tek kuyrukta toplar.
        """
        self.peer_phase = "BITTI"
        self.init_cascade_queue_for_primary()
        added: List[CascadeQueueItem] = []
        for peer in self.peer_items():
            if peer.status == "ONAYLANDI" and self.article_changed(peer.madde_id):
                added.extend(self.extend_cascade_with_dependents(peer.madde_id))
        return self.cascade_queue

    # ---- Çok seviyeli domino yardımcıları ----

    def _renumber_queue(self) -> None:
        for idx, item in enumerate(self.cascade_queue, start=1):
            item.order = idx

    def _queue_item(self, madde_id: str) -> Optional[CascadeQueueItem]:
        return next((q for q in self.cascade_queue if q.madde_id == madde_id), None)

    def _descendant_ids(self, madde_id: str) -> List[str]:
        """Kuyrukta, verilen maddenin altındaki (çocuk, torun...) tüm kayıtların kimlikleri."""
        found: List[str] = []
        frontier = [madde_id]
        while frontier:
            pid = frontier.pop()
            for q in self.cascade_queue:
                if q.parent_madde_id == pid and q.madde_id not in found and q.madde_id != madde_id:
                    found.append(q.madde_id)
                    frontier.append(q.madde_id)
        return found

    def _insert_under_parent(self, item: CascadeQueueItem) -> None:
        """Kaydı, ebeveyninin ve ebeveyninin mevcut alt kayıtlarının hemen arkasına ekler."""
        parent_pos = next(
            (i for i, q in enumerate(self.cascade_queue) if q.madde_id == item.parent_madde_id), None
        )
        if parent_pos is None:
            self.cascade_queue.append(item)
            return
        subtree = set(self._descendant_ids(item.parent_madde_id))
        pos = parent_pos + 1
        while pos < len(self.cascade_queue) and self.cascade_queue[pos].madde_id in subtree:
            pos += 1
        self.cascade_queue.insert(pos, item)

    def extend_cascade_with_dependents(self, madde_id: str) -> List[CascadeQueueItem]:
        """
        Bağlı bir madde DEĞİŞTİRİLEREK onaylandığında, ona bağlı maddeler de (bir alt seviye
        olarak) kuyruğa eklenir. Ziyaret edilmiş maddeler (ana madde, kuyrukta zaten olanlar)
        tekrar eklenmez; değiştirilemez maddeler ve derinlik sınırını aşan seviyeler atlanır.
        """
        parent = self._queue_item(madde_id)
        if parent is None or parent.depth >= max_cascade_depth():
            return []
        visited = {q.madde_id for q in self.cascade_queue}
        if self.primary_madde_id:
            visited.add(self.primary_madde_id)
        added: List[CascadeQueueItem] = []
        for dep in _graph_dependents_index().get(madde_id, []):
            dep_id = dep["madde_id"]
            if dep_id in visited or is_locked_article(dep_id):
                continue
            art = self.doc_loader.get_article(dep_id)
            if not art:
                continue
            visited.add(dep_id)
            item = CascadeQueueItem(
                order=0,
                madde_id=dep_id,
                mevzuat_adi=str(art.get("mevzuat_adi") or ""),
                madde_no=str(art.get("madde_no") or ""),
                iliski_tipi=dep["iliski_tipi"],
                parent_madde_id=madde_id,
                depth=parent.depth + 1,
            )
            self._insert_under_parent(item)
            added.append(item)
        self._renumber_queue()
        return added

    def prune_undecided_descendants(self, madde_id: str) -> List[str]:
        """
        Bir bağlı maddenin orijinal metni korunursa onun üzerinden gelen zincir kopar: altındaki
        henüz karar verilmemiş kayıtlar kuyruktan çıkarılır. Karar verilmiş kayıtlar (kullanıcının
        bilinçli kararı) korunur.
        """
        removed: List[str] = []
        for d_id in self._descendant_ids(madde_id):
            item = self._queue_item(d_id)
            if item is not None and item.status not in DECIDED_STATUSES and d_id not in self.package_decisions:
                removed.append(d_id)
        if removed:
            active_id = (
                self.cascade_queue[self.cascade_active_pos].madde_id
                if 0 <= self.cascade_active_pos < len(self.cascade_queue)
                else None
            )
            self.cascade_queue = [q for q in self.cascade_queue if q.madde_id not in removed]
            self._renumber_queue()
            self.cascade_active_pos = next(
                (i for i, q in enumerate(self.cascade_queue) if q.madde_id == active_id), -1
            )
        return removed

    def article_changed(self, madde_id: str) -> bool:
        """Maddenin aktif sürümü yürürlükteki metinden farklı mı?"""
        if madde_id not in self.version_stacks:
            return False
        return (
            self.get_current_version(madde_id).draft_text.strip()
            != self.get_original_version(madde_id).draft_text.strip()
        )

    def chain_to_primary(self, madde_id: str) -> List[str]:
        """Bağlı maddeden ana maddeye kadar olan ebeveyn zinciri: [ebeveyn, ebeveynin ebeveyni, ..., ana madde]."""
        chain: List[str] = []
        current = self._queue_item(madde_id)
        while current is not None and current.parent_madde_id not in chain:
            chain.append(current.parent_madde_id)
            current = self._queue_item(current.parent_madde_id)
        return chain

    def apply_triage_results(self, results: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        """
        Hızlı ön elemenin sonuçlarını kuyruğa işler. "Değişiklik gerekmiyor" denen ve henüz
        taslağı/kararı olmayan maddelerin orijinal metni otomatik korunur (kullanıcı isterse
        "Yine de uyum taslağı hazırla" ile geri açabilir). Aktif ekrandaki madde otomatik
        karara bağlandıysa sıradaki karar bekleyen madde açılır.
        """
        auto_kept: List[str] = []
        needed: List[str] = []
        for madde_id, res in results.items():
            item = self._queue_item(madde_id)
            if item is None or item.status in DECIDED_STATUSES or item.triage is not None:
                continue
            karar = "GEREKLI" if res.get("gerekli", True) else "GEREKSIZ"
            item.triage = karar
            item.triage_gerekce = str(res.get("gerekce") or "").strip()
            has_draft = len(self.version_stacks.get(madde_id, [])) > 1
            if karar == "GEREKSIZ" and not has_draft and madde_id not in self.package_decisions:
                self._record_auto_keep(item)
                auto_kept.append(madde_id)
            else:
                needed.append(madde_id)

        if auto_kept:
            self.invalidate_full_check()
            for madde_id in auto_kept:
                self.prune_undecided_descendants(madde_id)
            self.mark_exports_dirty()
            # Kullanıcı az önce otomatik korunan maddeye bakıyorsa sıradaki maddeye geçilir
            if self.active_madde_id in auto_kept:
                nxt = next((q for q in self.cascade_queue if q.status not in DECIDED_STATUSES), None)
                if nxt is not None:
                    nxt.status = "DUZENLENIYOR"
                    self.cascade_active_pos = self.cascade_queue.index(nxt)
                    self.open_article(nxt.madde_id, neighbor_count=2)
        return {"auto_kept": auto_kept, "needed": needed}

    def _record_auto_keep(self, item: CascadeQueueItem) -> None:
        doc_info = self.doc_loader.get_article(item.madde_id) or {}
        original = str(doc_info.get("tam_metin") or "")
        if item.madde_id in self.version_stacks:
            original = self.get_original_version(item.madde_id).draft_text
        item.status = "ONAYLANMADI"
        item.otomatik_karar = True
        self.package_decisions[item.madde_id] = {
            "madde_id": item.madde_id,
            "mevzuat_adi": doc_info.get("mevzuat_adi", item.mevzuat_adi),
            "madde_no": doc_info.get("madde_no", item.madde_no),
            "madde_basligi": doc_info.get("madde_basligi", ""),
            "is_primary": False,
            "iliski_tipi": item.iliski_tipi,
            "decision": "ONAYLANMADI",
            "otomatik": True,
            "original_text": original,
            "proposed_text": original,
            "rationale": item.triage_gerekce or "Ön değerlendirmeye göre bu maddede değişiklik gerekmiyor.",
            "conflict_level": "YOK",
            "audit_gerekce": "",
            "ihlal_edilen_ust_norm_id": None,
            "audited": False,
        }

    def reopen_auto_kept(self, madde_id: str) -> Optional[CascadeQueueItem]:
        """"Yine de uyum taslağı hazırla": otomatik korunan maddenin kararı kaldırılır, madde açılır."""
        item = self._queue_item(madde_id)
        if item is None:
            return None
        self.package_decisions.pop(madde_id, None)
        item.status = "DUZENLENIYOR"
        item.otomatik_karar = False
        item.triage = "GEREKLI"
        item.triage_gerekce = "Kullanıcı uyum taslağı istedi."
        self.invalidate_full_check()
        self.cascade_active_pos = self.cascade_queue.index(item)
        self.open_article(madde_id, neighbor_count=2)
        self.mark_exports_dirty()
        return item

    # ------------------------------------------------------------------
    # Etkileşimli son kontrol (08.12.2026)
    # ------------------------------------------------------------------
    def add_review_note(self, note: Dict[str, Any]) -> bool:
        """
        "Değişiklik paketine ekle": son kontrol bulgusu, maddeyi değiştirmeden Word çıktısına not olarak
        düşer. Aynı anahtarlı not ikinci kez eklenmez. Dönüş: not yeni eklendiyse True.
        """
        key = str(note.get("anahtar") or "").strip()
        text = str(note.get("aciklama") or "").strip()
        if not key or not text:
            raise ValueError("Not için bulgu açıklaması gerekli.")
        if not self.package_decisions:
            raise ValueError("Not eklenecek bir değişiklik paketi yok.")
        if any(n["anahtar"] == key for n in self.review_notes):
            return False
        self.review_notes.append(
            {
                "anahtar": key,
                "kaynak": str(note.get("kaynak") or ""),
                "madde_id": str(note.get("madde_id") or ""),
                "etiket": str(note.get("etiket") or "").strip(),
                "aciklama": text,
                "tarih": datetime.now().strftime("%d.%m.%Y %H:%M"),
            }
        )
        self.mark_exports_dirty()
        return True

    def remove_review_note(self, key: str) -> bool:
        before = len(self.review_notes)
        self.review_notes = [n for n in self.review_notes if n["anahtar"] != key]
        if len(self.review_notes) != before:
            self.mark_exports_dirty()
            return True
        return False

    def keep_review_article(self, madde_id: str, etiket: str = "", gerekce: str = "") -> None:
        """Son kontrolde gösterilen madde için "Kalsın": madde değişmez, sonraki kontrollerde tekrar önerilmez."""
        if not self.doc_loader.get_article(madde_id):
            raise ValueError("Madde bulunamadı.")
        self.review_kept[madde_id] = {
            "etiket": etiket,
            "gerekce": gerekce,
            "tarih": datetime.now().strftime("%d.%m.%Y %H:%M"),
        }

    def unkeep_review_article(self, madde_id: str) -> None:
        self.review_kept.pop(madde_id, None)

    def set_review_queue(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        "Tümünü düzenle": maddeler sıraya alınır; her biri sırayla start_review_edit ile açılır ve kullanıcı
        tek tek onaylar ya da reddeder. Değiştirilemez, bulunamayan ve "Kalsın" denen maddeler atlanır.
        Boş liste sırayı iptal eder.
        """
        if items and (self.review_edit is not None or not self.is_all_cascade_completed()):
            raise ValueError("Toplu düzenleme, açık bir düzeltme yokken ve bütün kararlar verildikten sonra başlatılabilir.")
        out: List[Dict[str, Any]] = []
        seen: set = set()
        for it in items:
            mid = str(it.get("madde_id") or "").strip()
            if not mid or mid in seen or mid in self.review_kept or is_locked_article(mid):
                continue
            if not self.doc_loader.get_article(mid):
                continue
            seen.add(mid)
            out.append({
                "madde_id": mid,
                "gerekce": str(it.get("gerekce") or "").strip()[:2000],
                "kaynak": str(it.get("kaynak") or "ilgili"),
                "etiket": str(it.get("etiket") or "").strip(),
            })
        self.review_queue = out
        # Sıradan çıkan maddelerin önceden yazılmış taslakları atılır
        keep = {q["madde_id"] for q in out}
        self.review_prefetch = {k: v for k, v in self.review_prefetch.items() if k in keep}
        return out

    def start_review_edit(self, madde_id: str, gerekce: str, kaynak: str = "") -> Dict[str, Any]:
        """
        "Maddeyi düzenle" / "Değiştir": proje onay aşamasına döner ve yalnızca bu madde yeniden yazılır.
        Önceki durum saklanır; kullanıcı yeni taslağı reddederse ilk değişiklik (ya da hiç değişmemişse
        yürürlükteki metin) olduğu gibi geri gelir.
        """
        if self.review_edit:
            raise ValueError("Önce açık son kontrol düzeltmesini bitirin (onaylayın ya da önceki hâli kalsın deyin).")
        if not self.is_all_cascade_completed():
            raise ValueError("Son kontrol düzeltmesi, bütün maddelere karar verildikten sonra yapılabilir.")
        if is_locked_article(madde_id):
            raise ValueError("Bu madde üst norm (Kanun / YÖK düzenlemesi) olduğu için değiştirilemez.")
        art = self.doc_loader.get_article(madde_id)
        if not art:
            raise ValueError("Madde bulunamadı.")
        item = self._queue_item(madde_id)
        approved = self.approved_articles.get(madde_id)
        # Toplu düzenleme sırasındaysa sıradan çıkar (açılan madde artık "sırada" değil)
        self.review_queue = [q for q in self.review_queue if q.get("madde_id") != madde_id]
        self.review_edit = {
            "madde_id": madde_id,
            "gerekce": (gerekce or "").strip(),
            "kaynak": kaynak,
            "draft_ready": False,
            "had_stack": madde_id in self.version_stacks,
            "stack": [v.model_dump(mode="json") for v in self.version_stacks.get(madde_id, [])],
            "active_index": self.active_version_index.get(madde_id),
            "package_decision": copy.deepcopy(self.package_decisions.get(madde_id)),
            "approved": approved.model_dump(mode="json") if approved else None,
            "queue_item": item.model_dump(mode="json") if item else None,
            "cascade_active_pos": self.cascade_active_pos,
            "active_madde_id": self.active_madde_id,
            "full_check_report": self.full_check_report,
            "full_check_stale": self.full_check_stale,
            "kept": copy.deepcopy(self.review_kept.get(madde_id)),
        }
        if item is None and madde_id != self.primary_madde_id:
            item = CascadeQueueItem(
                order=0,
                madde_id=madde_id,
                mevzuat_adi=str(art.get("mevzuat_adi") or ""),
                madde_no=str(art.get("madde_no") or ""),
                iliski_tipi=SON_KONTROL,
                parent_madde_id=self.primary_madde_id or "",
                status="DUZENLENIYOR",
                depth=1,
                triage="GEREKLI",  # ön elemeye girmez; düzeltme taslağı doğrudan yazılır
                triage_gerekce=self.review_edit["gerekce"],
            )
            self.cascade_queue.append(item)
            self._renumber_queue()
        elif item is not None:
            item.status = "DUZENLENIYOR"
            item.otomatik_karar = False
        self.full_check_report = None
        self.open_article(madde_id, neighbor_count=2)
        stack = self.version_stacks[madde_id]
        # Taslak, kullanıcının son onayladığı metnin üzerine yazılır (orijinali korunan maddede v0)
        if approved is not None:
            self.active_version_index[madde_id] = next(
                (i for i, v in enumerate(stack) if v.version_no == approved.version_no), len(stack) - 1
            )
        self.cascade_active_pos = self.cascade_queue.index(item) if item is not None else self.cascade_active_pos
        return self.review_edit

    def mark_review_draft_ready(self) -> None:
        if self.review_edit:
            self.review_edit["draft_ready"] = True

    def finish_review_edit(self, accept: bool, remember_keep: bool = True) -> Dict[str, Any]:
        """
        Son kontrol düzeltmesini kapatır.
          accept=True  → aktif taslak (ikinci değişiklik) pakete ONAYLANDI olarak yazılır; madde değiştiyse
                         ona bağlı, henüz incelenmemiş maddeler domino listesine eklenir.
          accept=False → madde düzeltme başlamadan önceki hâline döner (ilk değişiklik ya da orijinal metin).
        Dönüş: {madde_id, accepted, added_children}
        """
        snap = self.review_edit
        if not snap:
            raise ValueError("Açık bir son kontrol düzeltmesi yok.")
        mid = snap["madde_id"]
        added: List[CascadeQueueItem] = []
        if accept:
            if mid not in self.version_stacks:
                raise ValueError("Bu madde için henüz düzeltme taslağı yok.")
            curr = self.get_current_version(mid)
            if curr.conflict_level == "BLOKLAYICI_KIRMIZI_DUVAR":
                raise ValueError(
                    "Düzeltme taslağı üst norm denetiminde Kırmızı Duvar'a takıldı; onaylanamaz. "
                    "Metni elle düzeltin ya da önceki hâli kalsın deyin."
                )
            if not self.article_changed(mid) and not snap.get("package_decision"):
                raise ValueError("Taslak yürürlükteki metinle aynı; değişiklik yoksa 'Önceki hâli kalsın'ı seçin.")
            doc_info = self.doc_loader.get_article(mid) or {}
            prev = snap.get("package_decision") or {}
            item = self._queue_item(mid)
            is_primary = mid == self.primary_madde_id
            changed = self.article_changed(mid)
            self.package_decisions[mid] = {
                "madde_id": mid,
                "mevzuat_adi": doc_info.get("mevzuat_adi", ""),
                "madde_no": doc_info.get("madde_no", ""),
                "madde_basligi": doc_info.get("madde_basligi", ""),
                "is_primary": is_primary,
                "iliski_tipi": prev.get("iliski_tipi") or (item.iliski_tipi if item else "ANA_MADDE"),
                "decision": "ONAYLANDI" if changed else "ONAYLANMADI",
                "original_text": self.get_original_version(mid).draft_text,
                "proposed_text": curr.draft_text,
                "rationale": curr.rationale,
                "conflict_level": curr.conflict_level,
                "audit_gerekce": curr.audit_gerekce,
                "ihlal_edilen_ust_norm_id": curr.ihlal_edilen_ust_norm_id,
                "audited": curr.audited,
                "son_kontrol": True,
                "son_kontrol_gerekce": snap.get("gerekce", ""),
            }
            if changed:
                self.approved_articles[mid] = curr
            else:
                self.approved_articles.pop(mid, None)
            if item is not None:
                item.status = "ONAYLANDI" if changed else "ONAYLANMADI"
                item.otomatik_karar = False
                if changed:
                    added = self.extend_cascade_with_dependents(mid)
            self.review_kept.pop(mid, None)
            self.review_edit = None
            # Son kontrol kendiliğinden yeniden yapılmaz: kullanıcı diğer bulgulara devam edebilsin diye eski
            # rapor "güncel değil" işaretiyle kalır; "Son kontrolü yenile" ile yenilenir.
            self.full_check_report = snap.get("full_check_report")
            self.full_check_stale = self.full_check_report is not None
        else:
            if snap.get("had_stack"):
                self.version_stacks[mid] = [DraftVersion(**v) for v in snap.get("stack") or []]
                if snap.get("active_index") is not None:
                    self.active_version_index[mid] = int(snap["active_index"])
            else:
                self.version_stacks.pop(mid, None)
                self.active_version_index.pop(mid, None)
            if snap.get("package_decision") is not None:
                self.package_decisions[mid] = snap["package_decision"]
            else:
                self.package_decisions.pop(mid, None)
            if snap.get("approved") is not None:
                self.approved_articles[mid] = DraftVersion(**snap["approved"])
            else:
                self.approved_articles.pop(mid, None)
            old_item = snap.get("queue_item")
            if old_item is not None:
                restored = CascadeQueueItem(**old_item)
                self.cascade_queue = [restored if q.madde_id == mid else q for q in self.cascade_queue]
            else:
                self.cascade_queue = [q for q in self.cascade_queue if q.madde_id != mid]
            self._renumber_queue()
            self.cascade_active_pos = int(snap.get("cascade_active_pos", -1))
            prev_active = snap.get("active_madde_id")
            if prev_active and prev_active in self.version_stacks:
                self.active_madde_id = prev_active
            self.review_edit = None
            # Metinler değişmediği için önceki son kontrol raporu geçerlidir
            self.full_check_report = snap.get("full_check_report")
            self.full_check_stale = bool(snap.get("full_check_stale")) and self.full_check_report is not None
            if remember_keep:
                art = self.doc_loader.get_article(mid) or {}
                self.review_kept[mid] = snap.get("kept") or {
                    "etiket": f"{art.get('mevzuat_adi', '')} {art.get('madde_no', '')}".strip(),
                    "gerekce": "Son kontrolde hazırlanan düzeltme taslağı reddedildi; önceki hâli korundu.",
                    "tarih": datetime.now().strftime("%d.%m.%Y %H:%M"),
                }
        self.mark_exports_dirty()
        return {"madde_id": mid, "accepted": accept, "added_children": added}

    def record_article_decision(
        self,
        decision: str,  # "ONAYLANDI" | "ONAYLANMADI"
    ) -> Dict[str, Any]:
        """
        Aktif madde (Ana Madde veya Etkilenen Alt Madde) için kullanıcının
        'Düzenlemeyi Onayla' veya 'Orijinal Halini Koru (Onaylama)' kararını işler
        ve birleşik Word (.docx) paketini günceller.
        """
        if not self.active_madde_id:
            raise RuntimeError("Karar verilecek aktif bir madde bulunmuyor.")

        m_id = self.active_madde_id
        if self.review_edit and self.review_edit.get("madde_id") == m_id:
            raise ValueError(
                "Bu madde için son kontrol düzeltmesi açık; 'Düzeltmeyi onayla' ya da 'Önceki hâli kalsın' seçin."
            )
        is_primary = (m_id == self.primary_madde_id) or (self.primary_madde_id is None)
        self.invalidate_full_check()
        if is_primary and self.primary_madde_id is None:
            self.primary_madde_id = m_id
        active_item = self._queue_item(m_id)
        is_peer = active_item is not None and active_item.iliski_tipi == ES_MADDE
        if is_peer and active_item.status == "ONERI":
            raise ValueError("Önce bu maddenin de değiştirilip değiştirilmeyeceğine karar verin.")

        # 07.12.2026: Ana madde için "Değişiklikten vazgeç / orijinal hâlini koru" kaldırıldı. Eskiden bütün
        # oturum sıfırlanıyor, proje kimliği kalırken içi boşalıyordu. Vazgeçmek için taslak geri alınır
        # (Önceki hâline dön) ya da proje Projeler sayfasından silinir.
        if is_primary and decision == "ONAYLANMADI":
            raise ValueError(
                "Ana madde için 'orijinal hâlini koru' seçeneği yok. Değişikliği geri almak için "
                "'Önceki hâline dön'ü kullanın; projeyi tamamen bırakmak için Projeler sayfasından silebilirsiniz."
            )

        doc_info = self.doc_loader.get_article(m_id) or {}
        orig_ver = self.get_original_version(m_id)
        curr_ver = self.get_current_version(m_id)

        # H2: Üst norm denetiminde Kırmızı Duvar'a takılmış bir metin (örn. aykırı bir domino intibak
        # taslağı) pakete onaylanarak giremez. Kullanıcı metni düzeltmeli veya orijinali korumalıdır.
        if decision == "ONAYLANDI" and curr_ver.conflict_level == "BLOKLAYICI_KIRMIZI_DUVAR":
            raise ValueError(
                f"{curr_ver.version_label} üst norm denetiminde Kırmızı Duvar'a takıldı"
                + (f" ({curr_ver.ihlal_edilen_ust_norm_id})" if curr_ver.ihlal_edilen_ust_norm_id else "")
                + "; bu metin onaylanamaz. Metni düzeltin, başka bir versiyonu seçin veya orijinal hâlini koruyun."
            )

        # H1: Pakete yazılan metin, kullanıcının ekranda gördüğü ve onayladığı AKTİF sürümdür.
        # Kullanıcı v3'ten v1'e dönüp onaylarsa pakete v1 girer (yığının son elemanı değil).
        # Yalnızca 'ONAYLANMADI' durumunda, bilgi amaçlı olarak en son önerilen metin saklanır;
        # aktif görünüm ise v0 (Orijinal) haline geri çekilir.
        stack = self.version_stacks.get(m_id, [orig_ver])
        if decision == "ONAYLANDI":
            latest_proposed_ver = curr_ver
        else:
            latest_proposed_ver = stack[-1] if len(stack) > 1 else curr_ver

        iliski_tipi = "ANA_MADDE"
        for q_item in self.cascade_queue:
            if q_item.madde_id == m_id:
                q_item.status = decision
                q_item.otomatik_karar = False  # kullanıcının kendi kararı
                iliski_tipi = q_item.iliski_tipi
                break

        # Çok seviyeli domino: bağlı madde değiştirilerek onaylandıysa ona bağlı maddeler de kuyruğa
        # girer; orijinali korunduysa (ya da metin değişmeden onaylandıysa) zincir burada durur.
        added_children: List[CascadeQueueItem] = []
        # Eş maddelerin bağlı maddeleri, bütün eş maddelere karar verildikten sonra (finish_peer_phase) eklenir
        if not is_primary and not is_peer:
            if decision == "ONAYLANDI" and self.article_changed(m_id):
                added_children = self.extend_cascade_with_dependents(m_id)
            else:
                self.prune_undecided_descendants(m_id)

        if decision == "ONAYLANDI":
            self.approved_articles[m_id] = curr_ver
            if is_primary:
                self.primary_approved = True
                if self.peer_phase == "YOK" and peer_search_enabled():
                    # Önce eş maddeler aranır (istemci /api/peer_search çağırır); bağlı maddeler sonra
                    self.peer_phase = "ARANIYOR"
                else:
                    self.peer_phase = "BITTI"
                    self.init_cascade_queue_for_primary()
        else:
            # Alt madde onaylanmadıysa aktif versiyonu v0 (Orijinal) yap
            self.active_version_index[m_id] = 0

        self.package_decisions[m_id] = {
            "madde_id": m_id,
            "mevzuat_adi": doc_info.get("mevzuat_adi", ""),
            "madde_no": doc_info.get("madde_no", ""),
            "madde_basligi": doc_info.get("madde_basligi", ""),
            "is_primary": is_primary,
            "iliski_tipi": iliski_tipi,
            "decision": decision,
            "original_text": orig_ver.draft_text,
            "proposed_text": latest_proposed_ver.draft_text,
            "rationale": latest_proposed_ver.rationale,
            # H5: pakete giren metnin gerçek denetim sonucu (Bütün Mevzuat Kontrolü bunu kullanır)
            "conflict_level": latest_proposed_ver.conflict_level,
            "audit_gerekce": latest_proposed_ver.audit_gerekce,
            "ihlal_edilen_ust_norm_id": latest_proposed_ver.ihlal_edilen_ust_norm_id,
            "audited": latest_proposed_ver.audited,
        }

        # Word/PDF çıktıları ilk indirmede üretilir (her kararda baştan yazılmaz)
        self.mark_exports_dirty()

        peer_phase_finished = self.maybe_finish_peer_phase() if is_peer else False
        all_done = self.is_all_cascade_completed()
        remaining_count = sum(
            1 for q in self.cascade_queue if q.status not in ("ONAYLANDI", "ONAYLANMADI")
        )

        # Sıradaki bekleyen etkilenen alt madde varsa anında (0 ms) karşılaştırma ekranında aç
        needs_llm_adaptation_for: Optional[str] = None
        next_opened_item: Optional[CascadeQueueItem] = None
        if not all_done and self.cascade_queue:
            for idx, q_item in enumerate(self.cascade_queue):
                if q_item.status == "ONERI":
                    # Sıradaki eş madde önerisi: açılır, "değiştirelim mi?" sorusu sorulur (taslak yazılmaz)
                    self.cascade_active_pos = idx
                    next_opened_item = q_item
                    self.open_article(q_item.madde_id, neighbor_count=2)
                    break
                if q_item.status not in ("ONAYLANDI", "ONAYLANMADI"):
                    q_item.status = "DUZENLENIYOR"
                    self.cascade_active_pos = idx
                    next_opened_item = q_item
                    self.open_article(q_item.madde_id, neighbor_count=2)
                    if len(self.version_stacks.get(q_item.madde_id, [])) <= 1:
                        needs_llm_adaptation_for = q_item.madde_id
                    break

        if is_primary and self.peer_phase == "ARANIYOR":
            msg = (
                f"Ana madde ({m_id}) düzenlemesi onaylandı. Aynı değişikliğin uygulanması gerekebilecek "
                "diğer maddeler aranıyor..."
            )
        elif is_primary:
            if next_opened_item is not None:
                msg = (
                    f"Ana madde ({m_id}) düzenlemesi onaylandı ve birleşik değişiklik belgesine (.docx) kaydedildi. "
                    f"Etkilenen ilk alt madde ({next_opened_item.madde_id} — {next_opened_item.mevzuat_adi} {next_opened_item.madde_no}) "
                    f"ekrana getirildi."
                )
            else:
                msg = (
                    f"Ana madde ({m_id}) düzenlemesi onaylandı ve değişiklik belgesine (.docx) kaydedildi."
                )
        else:
            if decision == "ONAYLANDI":
                msg = (
                    f"Etkilenen alt madde ({m_id}) düzenlemesi ONAYLANDI ve birleşik Word (.docx) belgesine eklendi."
                )
            else:
                msg = (
                    f"Etkilenen alt madde ({m_id}) için değişiklik önerisi ONAYLANMADI (orijinal hali korundu) "
                    f"ve bu durum birleşik Word (.docx) belgesine işlendi."
                )
            if is_peer and peer_phase_finished:
                msg += " Eş maddelerin hepsine karar verildi; onaylanan maddelerin bağlı maddeleri listelendi."
            if added_children:
                msg += (
                    f" Bu maddeye bağlı {len(added_children)} madde daha listeye eklendi: "
                    + ", ".join(f"{c.mevzuat_adi} {c.madde_no}" for c in added_children)
                    + "."
                )
            if next_opened_item is not None:
                msg += (
                    f" Sıradaki etkilenen madde ({next_opened_item.madde_id} — {next_opened_item.madde_no}) ekrana getirildi."
                )

        return {
            "action": "ALL_COMPLETED" if all_done else ("PRIMARY_APPROVED" if is_primary else f"SUB_{decision}"),
            "is_primary": is_primary,
            "decision": decision,
            "all_completed": all_done,
            "remaining_count": remaining_count,
            "needs_llm_adaptation_for": needs_llm_adaptation_for,
            "consolidated_docx_path": self.consolidated_docx_path,
            "message": msg,
        }

    # ------------------------------------------------------------------
    # Word / PDF çıktıları (ilk indirmede üretilir)
    # ------------------------------------------------------------------
    def _output_dir(self) -> Path:
        return self.exports_dir or DEFAULT_EXPORTS_DIR

    def _modified_doc_counts(self) -> List[tuple]:
        """Üzerinde ONAYLANAN değişiklik bulunan belgeler: [(mevzuat_id, değişen madde sayısı)], belge sırasıyla."""
        counts: Dict[str, int] = {}
        for m_id, dec in self.package_decisions.items():
            if m_id.endswith("_intibak_gm") or dec.get("decision") != "ONAYLANDI":
                continue
            art_info = self.doc_loader.get_article(m_id)
            mev_id = art_info.get("mevzuat_id") if art_info else None
            if mev_id:
                counts[mev_id] = counts.get(mev_id, 0) + 1
        for mev_id in counts:
            gm = self.package_decisions.get(f"madde:{mev_id.split(':')[-1]}_intibak_gm")
            if gm and gm.get("decision") == "ONAYLANDI":
                counts[mev_id] += 1
        return list(counts.items())

    def _expected_exports(self) -> Dict[str, Any]:
        """Dosyaları yazmadan, kararların üreteceği çıktıların adlarını hesaplar."""
        out = self._output_dir()
        docs = []
        for mev_id, count in self._modified_doc_counts():
            full_doc = self.doc_loader.get_full_document(mev_id)
            if not full_doc:
                continue
            slug = mev_id.split(":")[-1]
            docs.append(
                {
                    "mevzuat_id": mev_id,
                    "mevzuat_adi": full_doc["mevzuat_adi"],
                    "modified_count": count,
                    "full_docx_filename": self.export_filename(f"guncellenmis_tam_belge_{slug}", ".docx"),
                    "updated_pdf_filename": self.export_filename(f"guncel_metin_{slug}", ".pdf"),
                }
            )
        return {
            "docx": str(out / self.export_filename("degisiklik_paketi", ".docx")) if self.package_decisions else None,
            "docs": docs,
            "cetvel": str(out / self.export_filename("karsilastirma_cetveli", ".pdf")) if docs else None,
        }

    def mark_exports_dirty(self) -> None:
        """Kararlar değişti: çıktı adları hemen güncellenir, dosyalar ilk indirmede (ensure_exports) yazılır."""
        exp = self._expected_exports()
        self.consolidated_docx_path = exp["docx"]
        self.modified_document_exports = exp["docs"]
        self.comparison_pdf_path = exp["cetvel"]
        self.export_aliases = {}
        self.exports_dirty = bool(self.package_decisions)

    def _expected_files_exist(self) -> bool:
        out = self._output_dir()
        names = [Path(p).name for p in (self.consolidated_docx_path, self.comparison_pdf_path) if p]
        for d in self.modified_document_exports:
            names += [n for n in (d.get("full_docx_filename"), d.get("updated_pdf_filename")) if n]
        return all((out / n).exists() for n in names)

    def ensure_exports(self) -> None:
        """Çıktılar güncel değilse şimdi üretir (indirme anında çağrılır)."""
        if self.exports_dirty:
            self._rebuild_consolidated_docx()

    def resolve_export_name(self, filename: str) -> str:
        """Beklenen dosya adı, kilitli dosya yüzünden farklı adla kaydedildiyse gerçek adı döndürür."""
        return self.export_aliases.get(filename, filename)

    def _note_alias(self, expected_name: Optional[str], actual_path: Optional[str]) -> None:
        if expected_name and actual_path and Path(actual_path).name != expected_name:
            self.export_aliases[expected_name] = Path(actual_path).name

    def _rebuild_consolidated_docx(self) -> Optional[str]:
        expected = self._expected_exports()
        self.export_aliases = {}
        ordered_items: List[Dict[str, Any]] = []
        seen_keys: set = set()
        if self.primary_madde_id and self.primary_madde_id in self.package_decisions:
            ordered_items.append(self.package_decisions[self.primary_madde_id])
            seen_keys.add(self.primary_madde_id)
        for q_item in self.cascade_queue:
            if q_item.madde_id in self.package_decisions and q_item.madde_id not in seen_keys:
                ordered_items.append(self.package_decisions[q_item.madde_id])
                seen_keys.add(q_item.madde_id)
        for k, v in self.package_decisions.items():
            if k not in seen_keys:
                ordered_items.append(v)
                seen_keys.add(k)
        if ordered_items:
            self.consolidated_docx_path = export_consolidated_package_docx(
                ordered_items,
                notes=self.review_notes,
                output_filename=self.export_filename("degisiklik_paketi", ".docx"),
                output_dir=self.exports_dir,
            )
            self._note_alias(Path(expected["docx"]).name if expected["docx"] else None, self.consolidated_docx_path)
        else:
            self.consolidated_docx_path = None

        # Üzerinde değişiklik ONAYLANAN her mevzuat belgesi için hem Tam Belge Word (.docx)
        # hem de Orijinal Tasarımı Korunmuş Güncellenmiş PDF (.pdf) üret
        modified_mevzuat_ids: List[str] = []
        for m_id, dec in self.package_decisions.items():
            if m_id.endswith("_intibak_gm"):
                continue
            if dec.get("decision") != "ONAYLANDI":
                continue
            art_info = self.doc_loader.get_article(m_id)
            mev_id = art_info.get("mevzuat_id") if art_info else None
            if mev_id and mev_id not in modified_mevzuat_ids:
                modified_mevzuat_ids.append(mev_id)

        exports_list: List[Dict[str, Any]] = []
        bundles: List[Dict[str, Any]] = []
        for mev_id in modified_mevzuat_ids:
            full_doc = self.doc_loader.get_full_document(mev_id)
            if not full_doc:
                continue
            merged_articles: List[Dict[str, Any]] = []
            mod_count = 0
            for orig_art in full_doc.get("maddeler", []):
                art_id = orig_art["madde_id"]
                dec = self.package_decisions.get(art_id)
                if dec and dec.get("decision") == "ONAYLANDI":
                    mod_count += 1
                    merged_articles.append(
                        {
                            "madde_id": art_id,
                            "bolum": orig_art.get("bolum", ""),
                            "madde_no": orig_art.get("madde_no", ""),
                            "madde_basligi": orig_art.get("madde_basligi", ""),
                            "original_text": orig_art.get("tam_metin", ""),
                            "tam_metin": dec["proposed_text"],
                            "is_modified": True,
                            "is_transitional": False,
                            "rationale": dec.get("rationale", ""),
                            "decision": dec.get("decision"),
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
                            "is_modified": False,
                            "is_transitional": False,
                        }
                    )

            doc_gm_key = f"madde:{mev_id.split(':')[-1]}_intibak_gm"
            if doc_gm_key in self.package_decisions and self.package_decisions[doc_gm_key].get("decision") == "ONAYLANDI":
                gm_dec = self.package_decisions[doc_gm_key]
                mod_count += 1
                merged_articles.append(
                    {
                        "madde_id": doc_gm_key,
                        "bolum": "GEÇİŞ VE İNTİBAK HÜKÜMLERİ",
                        "madde_no": gm_dec.get("madde_no", "Geçici Madde"),
                        "madde_basligi": gm_dec.get("madde_basligi", "İntibak ve Geçiş Hükmü"),
                        "original_text": "",
                        "tam_metin": gm_dec.get("proposed_text", ""),
                        "is_modified": True,
                        "is_transitional": True,
                        "is_new_transitional": True,
                        "rationale": gm_dec.get("rationale", ""),
                        "decision": gm_dec.get("decision"),
                    }
                )

            doc_preview_bundle = {
                "mevzuat_id": mev_id,
                "mevzuat_adi": full_doc["mevzuat_adi"],
                "norm_turu": full_doc["norm_turu"],
                "norm_seviyesi": full_doc["norm_seviyesi"],
                "modified_count": mod_count,
                "articles": merged_articles,
            }
            doc_slug = mev_id.split(":")[-1]
            full_docx_path = export_full_modified_document_docx(
                doc_preview_bundle,
                output_filename=self.export_filename(f"guncellenmis_tam_belge_{doc_slug}", ".docx"),
                output_dir=self.exports_dir,
            )
            bundles.append(doc_preview_bundle)
            updated_pdf_path = self._safe_pdf(
                export_document_pdf,
                doc_preview_bundle,
                output_filename=self.export_filename(f"guncel_metin_{doc_slug}", ".pdf"),
                output_dir=self.exports_dir,
            )
            exp_doc = next((d for d in expected["docs"] if d["mevzuat_id"] == mev_id), {})
            self._note_alias(exp_doc.get("full_docx_filename"), full_docx_path)
            self._note_alias(exp_doc.get("updated_pdf_filename"), updated_pdf_path)
            exports_list.append(
                {
                    "mevzuat_id": mev_id,
                    "mevzuat_adi": full_doc["mevzuat_adi"],
                    "modified_count": mod_count,
                    # Ekranda hep beklenen ad gösterilir; farklı adla kaydedildiyse indirmede çevrilir
                    "full_docx_filename": exp_doc.get("full_docx_filename") or (Path(full_docx_path).name if full_docx_path else None),
                    "updated_pdf_filename": (exp_doc.get("updated_pdf_filename") if updated_pdf_path else None),
                }
            )
        self.modified_document_exports = exports_list
        self.comparison_pdf_path = (
            self._safe_pdf(
                export_comparison_pdf,
                bundles,
                output_filename=self.export_filename("karsilastirma_cetveli", ".pdf"),
                output_dir=self.exports_dir,
            )
            if bundles
            else None
        )
        self._note_alias(Path(expected["cetvel"]).name if expected["cetvel"] else None, self.comparison_pdf_path)
        if self.consolidated_docx_path and Path(self.consolidated_docx_path).name in self.export_aliases.values():
            self.consolidated_docx_path = expected["docx"]
        if self.comparison_pdf_path and expected["cetvel"]:
            self.comparison_pdf_path = expected["cetvel"]
        self.exports_dirty = False
        return self.consolidated_docx_path

    @staticmethod
    def _safe_pdf(fn: Any, *args: Any, **kwargs: Any) -> Optional[str]:
        """PDF üretimi başarısız olsa da onay işlemi düşmesin; hata günlüğe yazılır, Word çıktısı yine üretilir."""
        try:
            return fn(*args, **kwargs)
        except Exception:
            logging.getLogger(__name__).exception("PDF çıktısı üretilemedi (%s)", getattr(fn, "__name__", fn))
            return None

    def approve_transitional_article(
        self,
        mevzuat_id: str,
        gecici_madde_no: str,
        gecici_madde_text: str,
        rationale: str = "",
    ) -> Dict[str, Any]:
        """
        Bütün Mevzuat Kontrolü ekranında önerilen (veya düzenlenen) Geçici Madde
        (İntibak Hükmü) taslağını onaylayarak birleşik Word (.docx) paketine ekler.
        """
        full_doc = self.doc_loader.get_full_document(mevzuat_id) or {}
        mev_adi = full_doc.get("mevzuat_adi", "İlgili Mevzuat")
        gm_id = f"madde:{mevzuat_id.split(':')[-1]}_intibak_gm"

        self.package_decisions[gm_id] = {
            "madde_id": gm_id,
            "mevzuat_adi": mev_adi,
            "madde_no": gecici_madde_no.strip() or "Geçici Madde",
            "madde_basligi": "İntibak ve Geçiş Hükmü",
            "is_primary": False,
            "iliski_tipi": "GECICI_MADDE_INTIBAK",
            "decision": "ONAYLANDI",
            "original_text": "(Yeni Eklenen Geçici Madde — Yürürlükteki metinde karşılığı bulunmamaktadır)",
            "proposed_text": gecici_madde_text.strip(),
            "rationale": rationale.strip()
            or "Yapılan mevzuat değişikliğinin mevcut kayıtlı öğrencilerin kazanılmış haklarını koruyarak uygulanması amacıyla eklenmiştir.",
        }
        self.mark_exports_dirty()
        docx_path = self.consolidated_docx_path
        return {
            "madde_id": gm_id,
            "consolidated_docx_path": docx_path,
            "message": f"{mev_adi} için '{gecici_madde_no}' (İntibak Hükmü) onaylandı ve birleşik Word (.docx) belgesine eklendi.",
        }

    def is_all_cascade_completed(self) -> bool:
        if not self.primary_approved:
            return False
        if self.peer_phase in PEER_ACTIVE_PHASES:
            return False
        if self.review_edit:
            return False  # son kontrol düzeltmesi açık: proje onay aşamasına dönmüştür
        if not self.cascade_queue:
            return True
        return all(
            item.status in ("ONAYLANDI", "ONAYLANMADI") for item in self.cascade_queue
        )

    def export_session_snapshot(self) -> Dict[str, Any]:
        """Oturumun tüm versiyon, karar, alt madde ve bağlam önbelleğini JSON uyumlu sözlüğe aktarır."""
        return {
            "active_madde_id": self.active_madde_id,
            "primary_madde_id": self.primary_madde_id,
            "selected_mevzuat_id": self.selected_mevzuat_id,
            "preselected_madde_id": self.preselected_madde_id,
            "primary_approved": self.primary_approved,
            "cascade_active_pos": self.cascade_active_pos,
            "active_version_index": dict(self.active_version_index),
            "version_stacks": {
                k: [v.model_dump(mode="json") for v in stack]
                for k, stack in self.version_stacks.items()
            },
            "approved_articles": {
                k: v.model_dump(mode="json") for k, v in self.approved_articles.items()
            },
            "cached_contexts": dict(self.cached_contexts),
            "package_decisions": dict(self.package_decisions),
            "cascade_queue": [item.model_dump(mode="json") for item in self.cascade_queue],
            "peer_phase": self.peer_phase,
            "full_check_report": self.full_check_report,
            "export_tag": self.export_tag,
            "exports_dirty": self.exports_dirty,
            "review_notes": list(self.review_notes),
            "review_kept": dict(self.review_kept),
            "review_edit": self.review_edit,
            "full_check_stale": self.full_check_stale,
            "review_queue": list(self.review_queue),
            "review_prefetch": dict(self.review_prefetch),
        }

    def load_session_snapshot(self, snapshot: Dict[str, Any]) -> None:
        """Kaydedilmiş bir oturum anlık görüntüsünü (`snapshot`) eksiksiz geri yükler."""
        self.reset_session()
        self.active_madde_id = snapshot.get("active_madde_id")
        self.primary_madde_id = snapshot.get("primary_madde_id")
        self.selected_mevzuat_id = snapshot.get("selected_mevzuat_id")
        self.preselected_madde_id = snapshot.get("preselected_madde_id")
        self.primary_approved = bool(snapshot.get("primary_approved", False))
        self.cascade_active_pos = int(snapshot.get("cascade_active_pos", -1))
        self.active_version_index = {
            str(k): int(v) for k, v in (snapshot.get("active_version_index") or {}).items()
        }
        self.version_stacks = {
            str(k): [DraftVersion(**item) for item in stack]
            for k, stack in (snapshot.get("version_stacks") or {}).items()
        }
        self.approved_articles = {
            str(k): DraftVersion(**val)
            for k, val in (snapshot.get("approved_articles") or {}).items()
        }
        self.cached_contexts = dict(snapshot.get("cached_contexts") or {})
        self.package_decisions = dict(snapshot.get("package_decisions") or {})
        self.cascade_queue = [
            CascadeQueueItem(**item) for item in (snapshot.get("cascade_queue") or [])
        ]
        # Eski kayıtlarda eş madde aşaması yok: ana madde onaylıysa aşama bitmiş sayılır (eski akış aynen sürer)
        self.peer_phase = str(snapshot.get("peer_phase") or ("BITTI" if self.primary_approved else "YOK"))
        self.full_check_report = snapshot.get("full_check_report")
        self.review_notes = list(snapshot.get("review_notes") or [])
        self.review_kept = dict(snapshot.get("review_kept") or {})
        self.review_edit = snapshot.get("review_edit") or None
        self.full_check_stale = bool(snapshot.get("full_check_stale")) and self.full_check_report is not None
        self.review_queue = list(snapshot.get("review_queue") or [])
        self.review_prefetch = dict(snapshot.get("review_prefetch") or {})
        # H19: devam edilen çalışma kendi dosya adlarını korur (eski kayıtlarda etiket yoksa yeni etiket)
        self.export_tag = str(snapshot.get("export_tag") or self.export_tag)
        # 07.12.2026: proje açılırken çıktılar artık baştan üretilmez. Adlar hesaplanır; dosyalar daha önce
        # üretilmiş ve güncelse yeniden yazılmaz, değilse ilk indirmede üretilir.
        if self.package_decisions:
            was_dirty = bool(snapshot.get("exports_dirty", True))
            self.mark_exports_dirty()
            self.exports_dirty = was_dirty or not self._expected_files_exist()
