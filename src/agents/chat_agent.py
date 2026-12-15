"""
Mevzuat Sohbeti — Kaynak gösterimli soru-cevap ve fikir danışma ajanı (src/agents/chat_agent.py).

Bir kullanıcı mesajı şu adımlarla işlenir:
  0. Bekleyen öneriye yanıt: Bir önceki cevapta "masada denemek ister misiniz?" önerisi varsa ve
     kullanıcı "evet / dene / olur" ya da "hayır" yazdıysa LLM'e gitmeden karar verilir.
  1. Soru planı (LLM, yapısal çıktı): Takip sorusu sohbet geçmişiyle birlikte okunup tek başına
     anlaşılır bir soruya çevrilir ve niyet belirlenir (BILGI / DEGISIKLIK_FIKRI / ONAY / SOHBET).
  2. Arama: HybridRetriever (yerel vektör araması + atıf grafı + rerank) ile ilgili maddeler bulunur.
     Önceki cevabın kaynakları da havuza eklenir; böylece "bu madde" gibi atıflar kopmaz.
     Fikir danışmada aday maddelerin dayandığı üst normlar ve onlara atıf yapan (etkilenebilecek)
     maddeler de atıf grafından eklenir.
  3. Cevap (LLM, yapısal çıktı): Yalnızca verilen kaynaklara dayanan, her iddiada [K#] etiketi
     taşıyan cevap; fikir danışmada ek olarak hedef madde, masaya verilecek talimat ve ön değerlendirme.
  4. Doğrulama: Kaynak havuzunda olmayan etiketler metinden ve listeden atılır (uydurma atıf olmaz);
     değiştirilemez (Kanun / YÖK) maddeler için masaya geçiş önerisi üretilmez.
"""

from __future__ import annotations

from datetime import datetime
import logging
import re
import time
from typing import Any, Callable, Dict, Iterable, List, Optional

from src.agents.intent_locator_agent import IntentLocatorAgent
from src.agents import model_settings
from src.agents.llm_client import EvrenLLMClient, thinking_for
from src.agents.schemas import ChatAnswerOutput, ChatIntentType, ChatQueryPlan
from src.ingestion.document_context_loader import corpus_document_index
from src.retrieval.hybrid_retriever import HybridRetriever
from src.utils.grade_conversion import conversion_context
from src.utils.text_excerpt import relevant_excerpt, tr_lower

logger = logging.getLogger(__name__)

LEVEL_LABEL = {
    1: "Kanun",
    2: "YÖK / Cumhurbaşkanlığı düzenlemesi",
    3: "ODTÜ yönetmeliği",
    4: "Yönerge / usul ve esaslar",
}

HISTORY_WINDOW = 6          # plana ve cevaba verilen son mesaj sayısı
PREVIOUS_SOURCE_LIMIT = 4   # önceki cevaptan taşınan kaynak sayısı
RELATION_LIMIT = 4          # fikir danışmada aday başına eklenen üst norm / etkilenen madde sayısı
MAX_SOURCES = 16
SOURCE_TEXT_LIMIT = 2200    # prompta giren madde metninin azami uzunluğu (uzunsa soruyla ilgili cümleler seçilir)

# Modelin düşünme (reasoning) aşaması .env'deki LLM_THINKING_STEPS ile adım bazında seçilir (llm_client.thinking_for).
# Soru planı basit bir yeniden yazma + sınıflandırma olduğu için varsayılan olarak düşünmesiz çalışır.
# Cevap adımında niyete göre seçilir: fikir danışmada üst norm sınırı karşılaştırması için düşünme açık kalır.
PLAN_STEP = "sohbet_plan"
ANSWER_STEPS = {
    ChatIntentType.BILGI: "sohbet_bilgi",
    ChatIntentType.SOHBET: "sohbet_sohbet",
    ChatIntentType.DEGISIKLIK_FIKRI: "sohbet_fikir",
}

Emit = Callable[[str, Dict[str, Any]], None]

_YES_RE = re.compile(
    r"^(evet|olur|tamam|tabii|tabi|elbette|dene|deneyelim|deneyin|başlat|başlatalım|yapalım|uygula|onaylıyorum|kabul)\b"
)
_NO_RE = re.compile(r"^(hayır|hayir|gerek yok|vazgeç|vazgec|istemiyorum|şimdilik değil|simdilik degil|kalsın|kalsin)\b")
_LABEL_RE = re.compile(r"\[K(\d+)\]")
# Modelin standart dışı yazdığı etiketler: "(K7, K9)", "[K1, K3]", "(K2 ve K4)", metin içinde çıplak "K7"
_LABEL_GROUP_RE = re.compile(r"[\(\[]\s*(K\d{1,2}(?:\s*(?:,|;|ve|/)\s*K\d{1,2})*)\s*[\)\]]")
_BARE_LABEL_RE = re.compile(r"(?<![\[\w])K(\d{1,2})(?![\]\w])")


def normalize_labels(text: str, valid: Iterable[str] = ()) -> str:
    """Standart dışı kaynak etiketlerini [K#] biçimine çevirir (sonra havuz dışı olanlar silinir).
    Metin içindeki çıplak "K7" yalnızca havuzdaki bir etiketse çevrilir; değilse metne dokunulmaz."""
    valid = set(valid)
    text = _LABEL_GROUP_RE.sub(lambda m: "".join(f"[K{n}]" for n in re.findall(r"K(\d{1,2})", m.group(1))), text)
    return _BARE_LABEL_RE.sub(lambda m: f"[K{m.group(1)}]" if f"K{m.group(1)}" in valid else m.group(0), text)


_tr_lower = tr_lower


def _now() -> str:
    return datetime.now().strftime("%d.%m.%Y %H:%M")


PLAN_SYSTEM_PROMPT = """Sen ODTÜ Mevzuat Danışmanı'nın soru çözümleme adımısın. Kullanıcının SON MESAJINI sohbet geçmişiyle birlikte okursun ve iki şey üretirsin:

1) bagimsiz_soru: Sohbet geçmişini bilmeyen bir arama motorunun da anlayacağı, tek başına tam bir soru.
   - "peki lisansüstünde?", "bu madde neyi kapsıyor?", "o süre uzatılabilir mi?" gibi eksik/zamirli ifadeleri,
     geçmişteki konu ve ÖNCEKİ CEVABIN KAYNAKLARI listesindeki belge/madde adlarıyla açık hale getir.
   - Belge adını ve konuyu içersin (ör. "ODTÜ Lisansüstü Eğitim-Öğretim Yönetmeliğine göre azami öğrenim süresi nedir?").
   - Yeni ve bağımsız bir soru ise olduğu gibi (gerekirse biraz düzelterek) yaz.

2) niyet:
   - BILGI: Mevzuatta ne yazdığını, bir kuralı, süreyi, koşulu öğrenmek istiyor.
   - DEGISIKLIK_FIKRI: Bir maddeyi değiştirmeyi, eklemeyi, kaldırmayı düşünüyor ve bunun olurluğunu/etkisini soruyor
     ("şöyle değiştirsek ne olur", "bunu yapabilir miyiz", "süreyi uzatmak mümkün mü", "neler etkilenir").
   - ONAY: Bir önceki cevaptaki değişiklik önerisini masada denemeyi kabul ediyor ("evet", "deneyelim", "masada aç").
     Yalnızca BEKLEYEN ÖNERİ "var" ise seçilebilir.
   - SOHBET: Selamlaşma, teşekkür, sistemin ne yaptığını sorma gibi mevzuat dışı mesaj.

hedef_madde_ipucu: Kullanıcı belirli bir belge veya maddeden söz ediyorsa kısa tarifi (ör. "Lisans Yönetmeliği madde 18"), yoksa null.
onerilen_degisiklik: Yalnızca DEGISIKLIK_FIKRI ise düşünülen değişikliğin tek cümlelik özeti, değilse null."""


ANSWER_SYSTEM_PROMPT = """Sen ODTÜ Mevzuat Danışmanı'sın. ODTÜ ve YÖK mevzuatı hakkındaki soruları YALNIZCA sana verilen KAYNAKLAR'a dayanarak cevaplarsın.

KURALLAR:
1. Her bilgi cümlesinden sonra dayandığın kaynağı köşeli parantezle yaz: [K1]; birden fazlaysa [K1][K3].
   Kaynaklarda olmayan bilgi, madde numarası, süre, sayı veya tarih UYDURMA.
2. Kaynaklar soruyu cevaplamaya yetmiyorsa bunu açıkça söyle ("Bu konu yüklü mevzuat külliyatında bulunamadı." gibi),
   yeterli_bilgi=false yap ve genel bilgiyle tahmin yürütme. Kısmen cevaplanabiliyorsa cevaplanabilen kısmı ver, eksik kısmı belirt.
3. Normlar hiyerarşisi: Kanun (1) > YÖK / Cumhurbaşkanlığı düzenlemesi (2) > ODTÜ yönetmeliği (3) > yönerge / esaslar (4).
   Kaynaklar çelişirse üst normu esas al ve çelişkiyi belirt.
4. BİÇİM: Önce soruyu doğrudan cevaplayan tek bir giriş cümlesi yaz (belge adı ve madde numarasıyla).
   Giriş cümlesi bir sonuç bildirir; soruyu tekrar etmez ve soru cümlesi olamaz.
   Ardından her ayrı hükmü, koşulu, statüyü veya sonucu "- " ile başlayan AYRI bir madde olarak yaz; birden fazla
   hükmü tek uzun paragrafa sığdırma. Başlık (#) kullanma; vurgu için **kalın** kullanabilirsin.
5. ÜSLUP: Resmî ve nesnel idari dil kullan (mevzuat bilgi notu gibi). Konuşma dili, hitap ve dolgu ifadeleri kullanma.
   Kaynaklardaki terimleri aynen kullan (ör. "başarısız öğrenci", "sınamalı öğrenci").
6. KAPSAM: Yalnızca sorulana cevap ver. Kaynaklarda dayanağı olmayan değerlendirme, öngörü veya tavsiye ekleme
   (ör. "öğrencileri olumsuz etkileyebilir" gibi kaynaksız yorumlar yasaktır). Soruyla ilgili kaynaklardaki tüm
   hükümleri say (ör. ilişik kesilme gibi sonuçları atlama); ilgisiz kaynaklara değinme.
   NOT DÖNÜŞÜMÜ bloğu verilse bile, üst normda 100'lük bir sınır yoksa not dönüşümünden ve tablolardan hiç söz etme.
7. Belge adını ve madde numarasını cümlede doğal olarak an (ör. "Lisans Yönetmeliği m.18'e göre ...").
   Kaynak etiketlerini YALNIZCA [K1] biçiminde, cümle sonunda yaz; "(K7, K9)" veya "K7 tablosu" gibi metnin içinde kullanma.
8. Hukuki görüş değil bilgilendirme yaptığını yalnızca gerektiğinde tek cümleyle belirt.
9. kullanilan_kaynaklar alanına cevapta gerçekten dayandığın etiketleri yaz (ör. ["K1", "K3"]).

ÖRNEK CEVAP (biçim ve üslup için; içeriği değil, yapıyı örnek al):
Soru: "Lisansta sınıfta kalma şartları nelerdir?"
Cevap:
ODTÜ Lisans Eğitim-Öğretim Yönetmeliği'nde "sınıfta kalma" yerine başarısız ve sınamalı öğrenci statüleri düzenlenmektedir.
- Genel ve/veya yarıyıl not ortalaması 2,00'ın altında olan öğrenciler **başarısız öğrenci** sayılır (m.31) [K1].
- Genel not ortalaması iki yarıyıl üst üste 2,00'ın altında olan öğrenciler **sınamalı öğrenci** statüsüne geçer (m.31) [K1].
- Azami süre sonunda tanınan ek sınavlardan sonra mezuniyet için kalan başarısız ders sayısı altı veya daha fazla olanların Üniversite ile ilişiği kesilir (m.35) [K2]."""


CHANGE_IDEA_RULES = """
BU MESAJ BİR DEĞİŞİKLİK FİKRİDİR. Cevabında sırasıyla:
a) Değiştirilmek istenen maddeyi belirle ve hedef_kaynak alanına etiketini yaz. Hangi madde olduğu belirsizse
   kullanıcıya hangi maddeyi kastettiğini sor ve hedef_kaynak'ı null bırak.
b) Maddenin bugün ne dediğini kısaca özetle.
   Cevabı şu yapıda yaz (kalın etiketler aynen, her başlığın altındaki her husus ayrı "- " maddesi):
   **Mevcut düzenleme:** ... / **Üst norm uyumu:** ... / **Etkilenecek maddeler:** ...
   Etkilenecek madde yoksa son başlığı yazma.
c) Değişikliğin üst normlarla (Kanun, YÖK düzenlemeleri) uyumunu değerlendir; üst normun koyduğu sınırları kaynakla göster.
   Süre, sayı, oran, kredi gibi bir sınırı değiştiren fikirlerde üst norm kaynaklarında AYNI KONUDA sayısal bir sınır
   olup olmadığını tek tek kontrol et. ODTÜ düzenlemesi üst normun koyduğu sınırı aşamaz: aşıyorsa degerlendirme=UYGUN_DEGIL
   yap, üst normdaki sınırı kaynağıyla yaz ve sınırın içinde kalan bir alternatif öner.
   "Değiştirilemez: evet" olan maddeler ODTÜ tarafından değiştirilemez: bunu açıkça söyle, degerlendirme=UYGUN_DEGIL yap
   ve varsa bu maddeye dayanan, değiştirilebilir ODTÜ maddelerini öner.
d) Değişiklikten etkilenebilecek maddeleri (ilişkisi "atıf yapıyor" olan kaynaklar) etiketleriyle say.
e) degerlendirme: UYGUN (sorun görünmüyor) / DIKKAT (yapılabilir ama sınır veya bağlı maddelere dikkat) / UYGUN_DEGIL.
   UYGUN_DEGIL YALNIZCA üst norm sınırı aşılıyorsa veya madde değiştirilemezse seçilir. Bağlı maddelerin de
   güncellenmesi gerekiyorsa bu bir aykırılık değildir: DIKKAT seç ve bağlı maddeleri "Etkilenecek maddeler"de say.
   Değerlendirme kodunu (UYGUN, DIKKAT, UYGUN_DEGIL) cevap metnine YAZMA; arayüz onu ayrıca gösterir.
f) degisiklik_talimati: Değişiklik Masası'na verilecek, emir kipinde, tek başına anlaşılır net talimat
   (ör. "Azami öğrenim süresini yedi yıldan sekiz yıla çıkar."). Madde belirsizse null.
g) Cevabın sonunda "denemek ister misiniz?" diye SORMA; arayüz bunu kendisi soracak."""


SMALL_TALK_RULES = """
BU MESAJ MEVZUAT DIŞI BİR SOHBET MESAJIDIR. Kısaca ve nazikçe cevap ver; gerekiyorsa neler yapabildiğini
(mevzuat sorularını kaynak göstererek cevaplamak, bir değişiklik fikrinin olurluğunu ve etkilerini değerlendirmek)
bir-iki cümleyle anlat. Kaynak etiketi kullanma, kullanilan_kaynaklar boş liste olsun."""


class MevzuatChatAgent:
    """Mevzuat Sohbeti sayfasının arkasındaki ajan. Durum tutmaz; sohbet geçmişi her çağrıda verilir."""

    def __init__(
        self,
        retriever: HybridRetriever,
        llm_client: Optional[EvrenLLMClient] = None,
        doc_index: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> None:
        self.retriever = retriever
        self.llm = llm_client or EvrenLLMClient()
        self.doc_index = doc_index if doc_index is not None else corpus_document_index()

    # ------------------------------------------------------------------
    # Yardımcılar
    # ------------------------------------------------------------------
    def _is_locked(self, mevzuat_id: str, norm_seviyesi: int) -> bool:
        info = self.doc_index.get(str(mevzuat_id or ""))
        if info is not None:
            return bool(info.get("degistirilemez"))
        return int(norm_seviyesi or 4) <= 2

    def _explicit_article(self, texts: List[str]) -> Optional[Dict[str, Any]]:
        """
        Soruda belge adı ve madde numarası açıkça yazılmışsa (ör. "Lisans yönetmeliği 35. madde")
        o maddeyi LLM'siz çözer. Anlamsal arama, soru bir alıntıya dayanıyorsa (ör. "Senatonun
        belirlediği usul ve esaslar") aynı ifadeyi taşıyan başka maddeleri getirip adı geçen maddeyi
        kaçırabiliyordu. Belge adı yoksa tahmin yapılmaz.
        """
        for raw in texts:
            low = tr_lower(raw or "")
            if not low:
                continue
            prefix = IntentLocatorAgent._detect_explicit_doc_prefix_from_text(low)  # noqa: SLF001
            ref = IntentLocatorAgent._extract_explicit_madde_no(low)  # noqa: SLF001
            if prefix and ref:
                art = self.retriever.get_local_article(f"madde:{prefix}_{ref[0]}{ref[1]}")
                if art:
                    return art
        return None

    def _source_item(self, art: Dict[str, Any], relation: str) -> Dict[str, Any]:
        level = int(art.get("norm_seviyesi") or 4)
        return {
            "madde_id": art["madde_id"],
            "mevzuat_id": art.get("mevzuat_id", ""),
            "mevzuat_adi": art.get("mevzuat_adi", ""),
            "madde_no": art.get("madde_no", ""),
            "madde_basligi": art.get("madde_basligi", ""),
            "norm_seviyesi": level,
            "degistirilemez": self._is_locked(art.get("mevzuat_id", ""), level),
            "iliski": relation,
            "_metin": art.get("tam_metin", ""),
        }

    @staticmethod
    def _last_assistant(history: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        for msg in reversed(history):
            if msg.get("role") == "assistant":
                return msg
        return None

    @staticmethod
    def _history_text(history: List[Dict[str, Any]]) -> str:
        lines: List[str] = []
        for msg in history[-HISTORY_WINDOW:]:
            who = "Kullanıcı" if msg.get("role") == "user" else "Asistan"
            text = re.sub(r"\s+", " ", str(msg.get("content", "")))[:700]
            lines.append(f"{who}: {text}")
        return "\n".join(lines) or "(yok — bu sohbetin ilk mesajı)"

    @staticmethod
    def _sources_line(sources: List[Dict[str, Any]]) -> str:
        if not sources:
            return "(yok)"
        return "; ".join(
            f"{s.get('mevzuat_adi', '')} — {s.get('madde_no', '')} ({s.get('madde_basligi', '')})" for s in sources
        )

    def _reply(self, content: str, niyet: str, **extra: Any) -> Dict[str, Any]:
        msg = {
            "role": "assistant",
            "content": content,
            "niyet": niyet,
            "kaynaklar": [],
            "yeterli_bilgi": True,
            "proposal": None,
            "timestamp": _now(),
        }
        msg.update(extra)
        return msg

    # ------------------------------------------------------------------
    # Ana akış
    # ------------------------------------------------------------------
    def answer(self, history: List[Dict[str, Any]], message: str, emit: Optional[Emit] = None) -> Dict[str, Any]:
        """
        `history`: bu mesajdan ÖNCEKİ sohbet mesajları (yerinde güncellenebilir: reddedilen önerinin durumu).
        Dönen sözlük, sohbete eklenecek asistan mesajıdır.
        `emit(tur, veri)`: verilirse ara olaylar yayılır (akışlı arayüz için):
          ("status", {"stage": "plan"|"arama"|"dusunuyor"|"yaziyor", "text": ...}) ve ("delta", {"text": ...}).
        """
        t0 = time.perf_counter()

        def _emit(kind: str, **data: Any) -> None:
            if emit is not None:
                try:
                    emit(kind, data)
                except Exception:  # noqa: BLE001 — arayüz tarafındaki hata cevabı bozmasın
                    # İstemci bağlantıyı kapatınca her pakette tekrarlanabilir; bu yüzden ayrıntı düzeyinde
                    logger.debug("Akış olayı iletilemedi (%s)", kind, exc_info=True)
        text = (message or "").strip()
        last = self._last_assistant(history)
        pending = (last or {}).get("proposal") if last else None
        pending_index = history.index(last) if (last is not None and pending and pending.get("status") == "BEKLIYOR") else None

        # 0. Bekleyen öneriye kısa evet / hayır cevabı (LLM'e gerek yok)
        low = _tr_lower(text)
        if pending_index is not None and len(low) <= 60:
            if _YES_RE.match(low):
                return self._reply(
                    f"Tamam. **{pending.get('label', '')}** için önerilen değişikliği Değişiklik Masası'nda yeni bir çalışma olarak başlatıyorum.",
                    ChatIntentType.ONAY.value,
                    start_draft_for=pending_index,
                )
            if _NO_RE.match(low):
                pending["status"] = "REDDEDILDI"
                return self._reply(
                    "Peki, değişikliği masada denemiyoruz. Başka bir sorunuz ya da denemek istediğiniz bir fikir varsa yazabilirsiniz.",
                    ChatIntentType.SOHBET.value,
                )

        prev_sources = list((last or {}).get("kaynaklar") or [])

        # 1. Soru planı
        plan_prompt = (
            f"SOHBET GEÇMİŞİ:\n{self._history_text(history)}\n\n"
            f"ÖNCEKİ CEVABIN KAYNAKLARI: {self._sources_line(prev_sources)}\n"
            f"BEKLEYEN ÖNERİ: {'var — ' + str(pending.get('label', '')) + ': ' + str(pending.get('talimat', '')) if pending_index is not None else 'yok'}\n\n"
            f"SON MESAJ: {text}"
        )
        _emit("status", stage="plan", text="Soru çözümleniyor")
        plan = self.llm.generate_structured_output(
            PLAN_SYSTEM_PROMPT, plan_prompt, ChatQueryPlan, temperature=0.0, thinking=thinking_for(PLAN_STEP)
        )
        plan_ms = float(self.llm.last_call_metrics.get("llm_latency_ms", 0.0))

        if plan.niyet == ChatIntentType.ONAY:
            if pending_index is not None:
                return self._reply(
                    f"Tamam. **{pending.get('label', '')}** için önerilen değişikliği Değişiklik Masası'nda yeni bir çalışma olarak başlatıyorum.",
                    ChatIntentType.ONAY.value,
                    start_draft_for=pending_index,
                )
            plan.niyet = ChatIntentType.SOHBET

        # 2. Kaynak havuzu
        pool: Dict[str, Dict[str, Any]] = {}
        retrieval_ms = 0.0
        if plan.niyet != ChatIntentType.SOHBET:
            query = plan.bagimsiz_soru
            if plan.hedef_madde_ipucu and plan.hedef_madde_ipucu.lower() not in query.lower():
                query = f"{query} ({plan.hedef_madde_ipucu})"
            _emit("status", stage="arama", text="Mevzuat taranıyor")
            t_r = time.perf_counter()
            results = self.retriever.retrieve(query, top_n=int(model_settings.get("chat_source_count")), vector_top_k=20)
            retrieval_ms = round((time.perf_counter() - t_r) * 1000, 2)
            # Soruda adı geçen madde her zaman ilk kaynaktır (arama onu kaçırsa bile)
            explicit = self._explicit_article([text, plan.hedef_madde_ipucu or "", plan.bagimsiz_soru])
            if explicit:
                pool[explicit["madde_id"]] = self._source_item(explicit, "Soruda adı geçen madde")
            for r in results:
                pool.setdefault(r["madde_id"], self._source_item(r, "Arama sonucu"))
            for s in prev_sources[:PREVIOUS_SOURCE_LIMIT]:
                art = self.retriever.get_local_article(s.get("madde_id", ""))
                if art and art["madde_id"] not in pool:
                    pool[art["madde_id"]] = self._source_item(art, "Önceki cevapta kullanıldı")

            if plan.niyet == ChatIntentType.DEGISIKLIK_FIKRI:
                seeds = ([explicit["madde_id"]] if explicit else []) + [
                    r["madde_id"] for r in results[:2] if not explicit or r["madde_id"] != explicit["madde_id"]
                ]
                if prev_sources:
                    seeds.append(prev_sources[0].get("madde_id", ""))
                for seed in [s for s in seeds if s]:
                    seed_label = f"{pool[seed]['mevzuat_adi']} {pool[seed]['madde_no']}" if seed in pool else seed
                    rel = self.retriever.article_relations(seed, limit=RELATION_LIMIT)
                    for art in rel["ust_normlar"]:
                        if len(pool) < MAX_SOURCES and art["madde_id"] not in pool:
                            pool[art["madde_id"]] = self._source_item(art, f"{seed_label} maddesinin dayandığı üst norm")
                    for art in rel["etkilenenler"]:
                        if len(pool) < MAX_SOURCES and art["madde_id"] not in pool:
                            pool[art["madde_id"]] = self._source_item(
                                art, f"{seed_label} maddesine atıf yapıyor — değişiklikten etkilenebilir"
                            )

            elif explicit and "etkile" in tr_lower(text):
                # "Bu maddeyi değiştirirsek neler etkilenir?" bilgi sorusu olarak sınıflansa da atıf ilişkileri gerekir
                label = f"{explicit['mevzuat_adi']} {explicit['madde_no']}"
                rel = self.retriever.article_relations(explicit["madde_id"], limit=RELATION_LIMIT)
                for art in rel["etkilenenler"]:
                    if len(pool) < MAX_SOURCES and art["madde_id"] not in pool:
                        pool[art["madde_id"]] = self._source_item(art, f"{label} maddesine atıf yapıyor — değişiklikten etkilenebilir")
                for art in rel["ust_normlar"]:
                    if len(pool) < MAX_SOURCES and art["madde_id"] not in pool:
                        pool[art["madde_id"]] = self._source_item(art, f"{label} maddesinin dayandığı üst norm")

        # Not dönüşümü: mesajda 4'lük not geçiyorsa tablolardan kesin hesap + tablo maddeleri kaynak olarak
        conversion_note, conv_ids = (None, [])
        if plan.niyet != ChatIntentType.SOHBET:
            conversion_note, conv_ids = conversion_context(
                [text, plan.bagimsiz_soru, plan.onerilen_degisiklik or ""],
                [s["_metin"] for s in pool.values()],
                only_if_relevant=True,
            )
        conv_items: List[Dict[str, Any]] = []
        for mid in conv_ids:
            art = self.retriever.get_local_article(mid)
            if art:
                relation = (
                    "Not dönüşümünde hangi tablonun kullanılacağını belirler"
                    if mid.startswith("madde:yok_gecis") else "Not dönüşüm tablosu"
                )
                conv_items.append(pool.pop(mid, None) or self._source_item(art, relation))
        base = list(pool.values())
        sources = base[: MAX_SOURCES - len(conv_items)] + conv_items
        for i, s in enumerate(sources, start=1):
            s["label"] = f"K{i}"
        by_label = {s["label"]: s for s in sources}

        # 3. Cevap
        system = ANSWER_SYSTEM_PROMPT
        if plan.niyet == ChatIntentType.DEGISIKLIK_FIKRI:
            system += "\n" + CHANGE_IDEA_RULES
        elif plan.niyet == ChatIntentType.SOHBET:
            system += "\n" + SMALL_TALK_RULES

        excerpt_query = " ".join(x for x in (text, plan.bagimsiz_soru, plan.onerilen_degisiklik or "") if x)
        source_blocks = []
        for s in sources:
            body = relevant_excerpt(s["_metin"], excerpt_query, SOURCE_TEXT_LIMIT)
            source_blocks.append(
                f"[{s['label']}] {s['mevzuat_adi']} — {s['madde_no']} ({s['madde_basligi'] or 'başlıksız'})\n"
                f"Norm seviyesi: {s['norm_seviyesi']} ({LEVEL_LABEL.get(s['norm_seviyesi'], '')}) | "
                f"Değiştirilemez: {'evet' if s['degistirilemez'] else 'hayır'} | İlişki: {s['iliski']}\n{body}"
            )
        answer_prompt = (
            f"SOHBET GEÇMİŞİ:\n{self._history_text(history)}\n\n"
            f"KULLANICININ MESAJI: {text}\n"
            f"BAĞIMSIZ HALİ: {plan.bagimsiz_soru}\n"
            + (f"DÜŞÜNÜLEN DEĞİŞİKLİK: {plan.onerilen_degisiklik}\n" if plan.onerilen_degisiklik else "")
            + "\nKAYNAKLAR:\n"
            + ("\n---\n".join(source_blocks) if source_blocks else "(kaynak yok)")
            + (
                f"\n\n{conversion_note}\n(Bu hesapları kullanırken dayandığın tablo maddesinin ve YÖK Geçiş "
                "Yönetmeliği m.7'nin kaynak etiketlerini göster. Bu bilgiyi YALNIZCA soru 4'lük bir notu 100'lük bir "
                "sınırla karşılaştırmayı gerektiriyorsa kullan; gerektirmiyorsa not dönüşümünden hiç söz etme.)"
                if conversion_note else ""
            )
        )
        answer_thinking = thinking_for(ANSWER_STEPS.get(plan.niyet, "sohbet_fikir"))
        if emit is None:
            out = self.llm.generate_structured_output(
                system, answer_prompt, ChatAnswerOutput, temperature=0.1, thinking=answer_thinking
            )
        else:
            state = {"thinking_sent": False, "writing_sent": False}

            def _on_reasoning() -> None:
                if not state["thinking_sent"]:
                    state["thinking_sent"] = True
                    _emit("status", stage="dusunuyor", text="Kaynaklar değerlendiriliyor")

            def _on_delta(piece: str) -> None:
                if not state["writing_sent"]:
                    state["writing_sent"] = True
                    _emit("status", stage="yaziyor", text="Cevap yazılıyor")
                _emit("delta", text=piece)

            _emit("status", stage="dusunuyor" if answer_thinking else "yaziyor",
                  text="Kaynaklar değerlendiriliyor" if answer_thinking else "Cevap hazırlanıyor")
            out = self.llm.stream_structured_output(
                system, answer_prompt, ChatAnswerOutput, stream_field="cevap",
                on_delta=_on_delta, on_reasoning=_on_reasoning, temperature=0.1, thinking=answer_thinking,
            )
        answer_metrics = dict(self.llm.last_call_metrics)
        answer_ms = float(answer_metrics.get("llm_latency_ms", 0.0))

        # 4. Doğrulama: yalnızca havuzdaki etiketler kalır
        content = normalize_labels(out.cevap.strip(), by_label)
        content = _LABEL_RE.sub(lambda m: m.group(0) if f"K{m.group(1)}" in by_label else "", content)
        used: List[str] = []
        for lab in [f"K{n}" for n in _LABEL_RE.findall(content)] + [
            str(x).strip().strip("[]").upper() for x in out.kullanilan_kaynaklar
        ]:
            if lab in by_label and lab not in used:
                used.append(lab)

        proposal = None
        target = by_label.get(str(out.hedef_kaynak or "").strip().strip("[]").upper())
        if plan.niyet == ChatIntentType.DEGISIKLIK_FIKRI and target is not None:
            if target["label"] not in used:
                used.insert(0, target["label"])
            if not target["degistirilemez"] and (out.degisiklik_talimati or "").strip():
                proposal = {
                    "madde_id": target["madde_id"],
                    "mevzuat_id": target["mevzuat_id"],
                    "label": f"{target['mevzuat_adi']} — {target['madde_no']}",
                    "talimat": out.degisiklik_talimati.strip(),
                    "degerlendirme": (out.degerlendirme.value if out.degerlendirme else "DIKKAT"),
                    "status": "BEKLIYOR",
                }

        def _public(s: Dict[str, Any]) -> Dict[str, Any]:
            return {k: v for k, v in s.items() if not k.startswith("_")}

        used_sorted = sorted(used, key=lambda lab: int(lab[1:]))
        return self._reply(
            content,
            plan.niyet.value,
            bagimsiz_soru=plan.bagimsiz_soru,
            kaynaklar=[_public(by_label[lab]) for lab in used_sorted],
            diger_kaynaklar=[_public(s) for s in sources if s["label"] not in used],
            yeterli_bilgi=bool(out.yeterli_bilgi),
            degerlendirme=(out.degerlendirme.value if out.degerlendirme else None),
            proposal=proposal,
            metrics={
                "plan_ms": round(plan_ms, 1),
                "retrieval_ms": retrieval_ms,
                "answer_ms": round(answer_ms, 1),
                "answer_first_token_ms": answer_metrics.get("first_token_ms"),
                "answer_thinking": answer_thinking,
                "total_ms": round((time.perf_counter() - t0) * 1000, 1),
            },
        )
