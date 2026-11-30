"""
Kod inceleme raporundaki H bulgularının düzeltmeleri için LLM'siz regresyon testi
(src/agents/test_bulgu_duzeltmeleri.py).

LLM ajanları sahte (deterministik) sürümlerle değiştirilir; Evren API'ye istek atılmaz.
Çalıştırma:  python -m src.agents.test_bulgu_duzeltmeleri
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.agents.intent_locator_agent import IntentLocatorAgent
from src.agents.schemas import (
    AdvisorResponse,
    ConflictLevel,
    DraftOutput,
    HierarchyConflictReport,
    SessionTurnIntentType,
    TurnIntentClassificationResult,
)
from src.agents.session_state import DraftSessionManager
from src.agents.stateful_orchestrator import StatefulMevzuatOrchestrator

TARGET = "madde:odtu_lisans_m35"
YASAK_IFADE = "üç ek sınav"


# ---------------------------------------------------------------------------
# Sahte bileşenler
# ---------------------------------------------------------------------------
class FakeLLM:
    def __init__(self) -> None:
        self.last_call_metrics: Dict[str, Any] = {"llm_latency_ms": 0.0}
        self.next_structured: Any = None

    def generate_structured_output(self, **kwargs: Any) -> Any:
        if self.next_structured is None:
            raise AssertionError("Bu testte LLM çağrılmamalıydı.")
        out, self.next_structured = self.next_structured, None
        return out

    def close(self) -> None:
        pass


class FakeRetriever:
    def retrieve(self, query_text: str, target_madde_id: Any = None, top_n: int = 5, **_: Any) -> List[Dict[str, Any]]:
        return [{"madde_id": TARGET}, {"madde_id": "madde:odtu_lisans_m6"}]

    def close(self) -> None:
        pass


class FakeImpact:
    def close(self) -> None:
        pass


class FakeDrafter:
    """Talimatta 'YASAKLI' geçerse yasak ifadeyi içeren metin üretir (halüsinasyon benzetimi)."""

    def __init__(self) -> None:
        self.calls = 0
        self.last_drafter_metrics = {"llm_latency_ms": 0.0}

    def draft_incremental(self, user_instruction: str, current_draft_text: str, **_: Any) -> DraftOutput:
        self.calls += 1
        extra = f" Öğrenciye {YASAK_IFADE} hakkı verilir." if "YASAKLI" in user_instruction else f" [ek {self.calls}]"
        return DraftOutput(
            orijinal_metin=current_draft_text,
            onerilen_metin=current_draft_text + extra,
            degisiklik_gerekcesi="test",
        )


class FakeAuditor:
    """Yalnızca denetlenen METİN yasak ifadeyi içeriyorsa Kırmızı Duvar verir."""

    def __init__(self) -> None:
        self.last_audit_metrics: Dict[str, Any] = {}
        self.text_audits = 0

    @staticmethod
    def _report(blocked: bool) -> HierarchyConflictReport:
        return HierarchyConflictReport(
            is_conflict=blocked,
            conflict_level=ConflictLevel.BLOKLAYICI_KIRMIZI_DUVAR if blocked else ConflictLevel.YOK,
            ihlal_edilen_ust_norm_id="madde:kanun_2547_m44" if blocked else None,
            gerekce="test gerekçesi",
        )

    def audit_turn(self, user_instruction: str, **_: Any) -> HierarchyConflictReport:
        return self._report("üçe çıkar" in user_instruction.lower())

    def audit_proposed_text(self, proposed_text: str, **_: Any) -> HierarchyConflictReport:
        self.text_audits += 1
        return self._report(YASAK_IFADE in proposed_text)


class FakeAdvisor:
    def advise(self, **_: Any) -> AdvisorResponse:
        return AdvisorResponse(durum_ozeti="x", onerilen_alternatifler=["a", "b"], hukuki_tavsiye="y")


def build() -> StatefulMevzuatOrchestrator:
    tmp = Path(tempfile.mkdtemp(prefix="mevzuat_test_"))
    orch = StatefulMevzuatOrchestrator(
        session_manager=DraftSessionManager(exports_dir=tmp),
        llm_client=FakeLLM(),
        retriever=FakeRetriever(),
        impact_scorer=FakeImpact(),
    )
    orch.drafter_agent = FakeDrafter()
    orch.conflict_auditor = FakeAuditor()
    orch.advisor_agent = FakeAdvisor()
    return orch


def revise(orch: StatefulMevzuatOrchestrator, text: str, undo_and_replace: bool = False) -> Dict[str, Any]:
    """Niyet sınıflandırmasını sabitleyip process_turn çalıştırır."""
    cls = TurnIntentClassificationResult(
        turn_intent=SessionTurnIntentType.AKTIF_TASLAGI_REVIZE_ET,
        target_mevzuat="odtu_lisans",
        target_madde_no="35",
        target_madde_id=TARGET,
        kullanici_talimati_ozeti=text,
        requires_db_retrieval=False,
        confidence_score=1.0,
        undo_steps=1,
        undo_and_replace=undo_and_replace,
    )
    orch.intent_agent.classify_turn = lambda **_: cls  # type: ignore[assignment]
    return orch.process_turn(text)


results: List[tuple] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, cond))
    print(f"  [{'GEÇTİ' if cond else 'KALDI'}] {name}" + (f" — {detail}" if detail and not cond else ""))


# ---------------------------------------------------------------------------
def test_h1() -> None:
    orch = build()
    s = orch.session
    for i in range(3):
        revise(orch, f"düzenleme {i + 1} ekle")
    v1_text = s.version_stacks[TARGET][1].draft_text
    s.active_version_index[TARGET] = 1  # kullanıcı v3'ten v1'e döndü
    s.record_article_decision("ONAYLANDI")
    pkg = s.package_decisions[TARGET]["proposed_text"]
    check("H1: geri dönülüp onaylanan v1 pakete yazılır", pkg == v1_text)
    check("H1: approved_articles ile paket aynı metni taşır", s.approved_articles[TARGET].draft_text == pkg)


def test_h3_h16() -> None:
    orch = build()
    revise(orch, "başvuru süresini ekle")
    before = len(orch.session.version_stacks[TARGET])
    res = revise(orch, "masum görünen YASAKLI talimat ekle")
    check("H3: aykırı ÜRETİLEN metin Kırmızı Duvar'a takılır", res["turn_action"] == "RED_WALL_BLOCKED")
    check("H3: aykırı metin sürüm yığınına yazılmaz", len(orch.session.version_stacks[TARGET]) == before)
    check("H3: engel aşaması 'URETILEN_METIN'", res.get("blocked_stage") == "URETILEN_METIN")

    calls_before = orch.drafter_agent.calls
    res2 = revise(orch, "ek sınav hakkını üçe çıkar")
    check("H16: açık ihlalde taslak hiç yazdırılmaz", orch.drafter_agent.calls == calls_before)
    check("H16: engel aşaması 'TALIMAT'", res2.get("blocked_stage") == "TALIMAT")

    ok = revise(orch, "bildirim süresini ekle")
    cur = orch.session.get_current_version(TARGET)
    check("H3: kabul edilen sürüm denetlendi olarak işaretlenir", ok["turn_action"] == "DRAFT_UPDATED" and cur.audited)


def test_h4() -> None:
    orch = build()
    revise(orch, "birinci düzenleme ekle")
    revise(orch, "ikinci düzenleme ekle")
    idx_before = orch.session.active_version_index[TARGET]
    res = revise(orch, "geri al ve yerine YASAKLI ifade ekle", undo_and_replace=True)
    check("H4: Kırmızı Duvar'da aktif sürüm değişmez (v2 kalır)",
          res["turn_action"] == "RED_WALL_BLOCKED" and orch.session.active_version_index[TARGET] == idx_before)
    res_ok = revise(orch, "geri al ve yerine uygun ifade ekle", undo_and_replace=True)
    stack = orch.session.version_stacks[TARGET]
    check("H4: başarılı değiştirmede v2 atılır, yeni metin v1 üzerine kurulur",
          res_ok["turn_action"] == "DRAFT_UPDATED" and len(stack) == 3 and stack[2].draft_text.startswith(stack[1].draft_text))


def test_h6_h11() -> None:
    orch = build()
    cls = TurnIntentClassificationResult(
        turn_intent=SessionTurnIntentType.YENI_MADDE_AC_VE_DUZENLE,
        target_mevzuat=None, target_madde_no=None, target_madde_id=None,
        kullanici_talimati_ozeti="süreyi uzat", requires_db_retrieval=True, confidence_score=0.3,
    )
    orch.intent_agent.classify_turn = lambda **_: cls  # type: ignore[assignment]
    prep = orch.prepare_turn_target("süreyi uzat")
    check("H6: hedef yoksa prepare hiçbir madde açmaz", prep["target_madde_id"] is None and orch.session.active_madde_id is None)
    res = orch.process_turn("süreyi uzat")
    check("H6: hedef yoksa kullanıcıya madde sorulur", res["turn_action"] == "TARGET_NEEDED")
    check("H6: aday maddeler önerilir", len(res.get("target_candidates") or []) >= 1)
    check("H6: hiçbir madde değiştirilmez", not orch.session.version_stacks)

    # H11: LLM uydurma kimlik üretirse None'a çekilir
    agent = IntentLocatorAgent(llm_client=FakeLLM(), retriever=FakeRetriever())
    agent.llm_client.next_structured = TurnIntentClassificationResult(
        turn_intent=SessionTurnIntentType.YENI_MADDE_AC_VE_DUZENLE,
        target_mevzuat="odtu_lisans", target_madde_no="999", target_madde_id="madde:odtu_lisans_m999",
        kullanici_talimati_ozeti="x", requires_db_retrieval=True, confidence_score=0.9,
    )
    out = agent.classify_turn("lisans yönetmeliğinde bir şeyi değiştirmek istiyorum")
    check("H11: külliyatta olmayan kimlik None'a çekilir", out.target_madde_id is None, str(out.target_madde_id))


def test_h9_h10() -> None:
    agent = IntentLocatorAgent(llm_client=FakeLLM(), retriever=FakeRetriever())
    r = agent._fast_rule_classify_turn("kayıt dondurma talebini geri alma hakkı ekle", TARGET)
    check("H9: 'geri alma hakkı' hızlı kuralda geri al sayılmaz",
          r is None or r.turn_intent != SessionTurnIntentType.GERI_AL_UNDO)
    r = agent._fast_rule_classify_turn("geri al", TARGET)
    check("H9: düz 'geri al' hâlâ hızlı geri almadır", r is not None and r.turn_intent == SessionTurnIntentType.GERI_AL_UNDO)
    r = agent._fast_rule_classify_turn("bu maddenin etkisini açıkla", TARGET)
    check("H10: açıklama isteği taslağı değiştirmez (LLM'e devredilir)", r is None)
    r = agent._fast_rule_classify_turn("başvuru süresini 30 güne çıkar", TARGET)
    check("H10: açık düzenleme komutu hızlı yoldan gider",
          r is not None and r.turn_intent == SessionTurnIntentType.AKTIF_TASLAGI_REVIZE_ET)


def test_h2() -> None:
    orch = build()
    revise(orch, "ana madde düzenlemesi ekle")
    orch.session.record_article_decision("ONAYLANDI")
    queue = orch.session.cascade_queue
    if not queue:
        check("H2: (atlandı) ana maddenin bağlı maddesi yok", True)
        return
    sub_id = queue[0].madde_id
    prep = orch.prepare_cascade_adaptation_inputs(cascade_target_id=sub_id, switch_active=True)
    prep["cascade_instruction"] += " YASAKLI"
    draft = orch.drafter_agent.draft_incremental(user_instruction=prep["cascade_instruction"], current_draft_text=prep["orig_text"])
    report = orch.audit_cascade_draft(prep, draft)
    res = orch.finalize_cascade_adaptation(prep, draft, 0.0, conflict_report=report)
    check("H2: intibak taslağı denetlenir ve Kırmızı Duvar işaretlenir",
          orch.session.get_current_version(sub_id).conflict_level == "BLOKLAYICI_KIRMIZI_DUVAR"
          and "Kırmızı Duvar" in res["status_message"])
    try:
        orch.session.record_article_decision("ONAYLANDI")
        check("H2: Kırmızı Duvar'lı intibak taslağı onaylanamaz", False)
    except ValueError:
        check("H2: Kırmızı Duvar'lı intibak taslağı onaylanamaz", True)


def test_h5_h7() -> None:
    orch = build()
    revise(orch, "denetimli düzenleme ekle")  # açık, onaylanmamış taslak
    rep = orch.run_full_legislation_check()
    check("H7: açık taslak 'kabul edildi' sayılmaz", rep["approved_changes_count"] == 0 and rep["open_draft_count"] == 1)
    item = rep["comparison_items"][0]
    check("H5: denetlenmiş metin gerçek denetim sonucuyla etiketlenir", item["uyum_kodu"] == "UYUMLU")
    labels = {u["uyum_kodu"] for u in rep["upper_norm_relations"]}
    check("H5: üst norm ilişkileri sabit etiket taşımaz", labels <= {"UYUMLU"} and all("uyum_kodu" in u for u in rep["upper_norm_relations"]))

    # denetlenmemiş sürüm (eski kayıtlardan gelen) "DENETLENMEDİ" görünür ve Senato metni ihlal yok demez
    orch.session.apply_edit(user_instruction="eski kayıt", new_draft_text="eski kayıttan gelen metin")
    rep2 = orch.run_full_legislation_check()
    check("H5: denetlenmemiş metin 'DENETLENMEDİ' etiketi alır", rep2["comparison_items"][0]["uyum_kodu"] == "DENETLENMEDI")
    gerekce = rep2["senate_summary"]["genel_gerekce"]
    check("H5: Senato metni denetlenmemiş değişiklikte 'aşan husus yok' demez",
          "tespit edilmemiştir" not in gerekce and "inceleme gerekmektedir" in gerekce)


def test_h12_h15_h19_h22() -> None:
    from src.agents.llm_client import EvrenLLMClient
    from src.utils.diff_engine import generate_split_diff_html
    from src.utils.export_paths import save_with_fallback
    import threading

    orch = build()
    orch.session.open_article("madde:odtu_lisans_m6")  # yalnızca göz atma
    check("H12: göz atılan madde ana madde olmaz", orch.session.primary_madde_id is None)
    revise(orch, "ilk düzenleme ekle")
    check("H12: ilk düzenlenen madde ana madde olur", orch.session.primary_madde_id == TARGET)

    llm = EvrenLLMClient()
    llm.last_call_metrics = {"llm_latency_ms": 1.0}
    seen: List[Any] = []
    t = threading.Thread(target=lambda: seen.append(llm.last_call_metrics))
    t.start(); t.join()
    llm.close()
    check("H15: LLM metrikleri iş parçacıkları arasında paylaşılmaz", seen == [{}])

    tmp = Path(tempfile.mkdtemp(prefix="mevzuat_lock_"))
    target = tmp / "paket.docx"
    calls: List[str] = []

    def locked_save(path: str) -> None:
        calls.append(path)
        if path == str(target):
            raise PermissionError("Word'de açık")
        Path(path).write_text("x", encoding="utf-8")

    saved = save_with_fallback(locked_save, target)
    check("H19: kilitli dosyada kayıt düşmez, yeni adla yazılır", saved != target and saved.exists())
    s = orch.session
    check("H19: dosya adları çalışma etiketini taşır",
          s.export_tag in s.export_filename("degisiklik_paketi", ".docx"))

    r = generate_split_diff_html("(1) A metni.\n(2) B metni.", "(1) A metni.\n(2) B yeni metni.")
    check("H22: fıkra sonları karşılaştırmada korunur", "<br>" in r["left_html"] and "<br>" in r["right_html"])


def test_pdf_ciktilari() -> None:
    """30.11: PDF'ler madde verisinden reportlab ile dizilir (güncel metin + karşılaştırma cetveli)."""
    import pymupdf as fitz

    orch = build()
    s = orch.session
    revise(orch, "pdf denemesi ekle")
    s.record_article_decision("ONAYLANDI")
    exports = s.modified_document_exports
    pdf_name = exports[0]["updated_pdf_filename"] if exports else None
    check("PDF: onay sonrası güncel metin PDF'i üretilir", bool(pdf_name) and (s.exports_dir / pdf_name).exists())
    if pdf_name:
        text = "".join(pg.get_text() for pg in fitz.open(s.exports_dir / pdf_name))
        proposed = s.package_decisions[TARGET]["proposed_text"]
        check("PDF: onaylanan metin ve 'Değişik: Taslak' notu PDF'te yer alır",
              proposed.split()[-1].strip(".") in text and "Değişik: Taslak" in text and "TASLAKTIR" in text)
        check("PDF: Türkçe karakterler metin olarak okunur", "Değişik" in text and "ı" in text)
    cetvel = s.comparison_pdf_path
    check("PDF: karşılaştırma cetveli üretilir", bool(cetvel) and Path(cetvel).exists())
    if cetvel:
        ctext = "".join(pg.get_text() for pg in fitz.open(cetvel))
        check("PDF: cetvelde Mevcut / Önerilen / Gerekçe sütunları var",
              all(h in ctext for h in ("Mevcut Metin", "Önerilen Metin", "Gerekçe")))
    rep = orch.run_full_legislation_check()
    check("PDF: son kontrol raporu cetvel dosyasını verir", bool(rep.get("comparison_pdf_filename")))


def main() -> None:
    print("=" * 80)
    print("KOD İNCELEME BULGULARI (H) — LLM'SİZ REGRESYON TESTİ")
    print("=" * 80)
    for fn in (test_h1, test_h3_h16, test_h4, test_h6_h11, test_h9_h10, test_h2, test_h5_h7, test_h12_h15_h19_h22, test_pdf_ciktilari):
        print(f"\n{fn.__name__}")
        fn()
    failed = [n for n, ok in results if not ok]
    print("\n" + "-" * 80)
    print(f"{len(results) - len(failed)}/{len(results)} kontrol geçti.")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
