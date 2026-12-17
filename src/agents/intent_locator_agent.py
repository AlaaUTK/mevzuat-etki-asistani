"""
Niyet analizi ve madde konumlandırıcı ajan (IntentLocatorAgent).

Bu modül, kullanıcının girdiği serbest metni analiz ederek:
  1. Kullanıcının niyetini (UserIntentType),
  2. Hedef mevzuatı (target_mevzuat) ve varsa madde numarasını (target_madde_no),
  3. Külliyattaki madde ID'sini (target_madde_id) ve optimize arama sorgusunu (arama_sorgusu) çıkarır,
  4. Ardından HybridRetriever'ı tetikleyerek hem niyet analiz sonucunu hem de geri çağrılan
     Top-N bağlam maddelerini birleşik bir sözlükte döndürür.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

from src.agents.llm_client import EvrenLLMClient, thinking_for
from src.agents.schemas import (
    IntentExtractionResult,
    SessionTurnIntentType,
    TurnIntentClassificationResult,
)
from src.retrieval.hybrid_retriever import HybridRetriever

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"


# ---------------------------------------------------------------------------
# Hızlı kurallar için kelime sınırlı eşleşme yardımcıları
# ---------------------------------------------------------------------------
_WORD_CHARS = "a-z0-9çğıöşüâîû"


def _has_phrase(low_text: str, phrase: str) -> bool:
    """`phrase` metinde bağımsız kelime(ler) olarak geçiyor mu? ("geri al" ≠ "geri alma")."""
    pattern = rf"(?<![{_WORD_CHARS}]){re.escape(phrase)}(?![{_WORD_CHARS}])"
    return re.search(pattern, low_text) is not None


# Açık bir metin değişikliği bildiren fiil kökleri (çekimli halleri de kapsar: "ekle", "eklensin", "eklenmeli")
_EDIT_VERB_RE = re.compile(
    rf"(?<![{_WORD_CHARS}])(?:"
    r"ekle|çıkar|değiştir|sil|kaldır|düzenle|güncelle|art[ıt]?ır|azalt|indir|düşür|yükselt|uzat|kısalt|"
    r"revize|düzelt|yeniden yaz|yaz|olsun|olmalı|yapılsın|yap|getir|dahil et|ifade et|belirt|"
    r"sadeleştir|netleştir|birleştir|ayır|taşı|koru"
    rf")[{_WORD_CHARS}]*"
)

# Soru ya da açıklama isteği işaretleri: bunlar varsa taslak değiştirilmez, karar LLM'e bırakılır
_QUESTION_RE = re.compile(
    rf"(?<![{_WORD_CHARS}])(?:"
    r"nedir|nelerdir|ne(?:den|için)|niçin|nasıl|hangi|hangileri|kaç|kim|ne zaman|ne olur|"
    r"m[ıiuü]|m[ıiuü]s[ıiuü]n|m[ıiuü]d[ıiuü]r|m[ıiuü]y[ıiuü]m|"
    r"açıkla|anlat|özetle|göster|listele|karşılaştır|yorumla|değerlendir|söyle|etkisi|etkiler"
    rf")(?![{_WORD_CHARS}])"
)


def _looks_like_question(low_text: str) -> bool:
    return low_text.rstrip().endswith("?") or _QUESTION_RE.search(low_text) is not None


def _has_edit_verb(low_text: str) -> bool:
    return _EDIT_VERB_RE.search(low_text) is not None


INTENT_LOCATOR_SYSTEM_PROMPT = """Sen Türk yükseköğretim mevzuatı ve normlar hiyerarşisi konusunda uzman bir "Niyet Analizi ve Madde Konumlandırıcı" (Intent & Article Locator) ajansın.

GÖREVİN:
Kullanıcının serbest metin olarak girdiği talebi analiz ederek aşağıdaki bilgileri eksiksiz ve yüksek doğrulukla çıkarmaktır:

1. KULLANICI NİYETİ (`intent_type`):
   - `MADDE_DEGISIKLIGI`: Mevcut bir maddenin/fıkranın/bendin metnini, süresini, sayısını veya koşulunu değiştirme ya da mevcut maddeye fıkra ekleme talebi.
   - `YENI_MADDE_EKLEME`: Bir mevzuata bağımsız yeni bir madde, ek madde veya geçici madde/hüküm ekleme talebi.
   - `MADDE_MULGA`: Mevcut bir maddeyi veya fıkrayı yürürlükten kaldırma (mülga etme) talebi.
   - `BILGI_VE_ANALIZ`: Mevzuat hükmü hakkında soru sorma, danışma, durum/etki analizi öğrenme talebi.

2. VERİTABANINDAKİ 34 MEVZUAT KAPSAMI (`target_mevzuat`):
   Yalnızca aşağıdaki kısa kodlardan birini (veya hedef mevzuat belirsizse `null`) kullan:
   - `"kanun_2547"`           : 2547 Sayılı Yükseköğretim Kanunu (En üst norm: m.7 YÖK görevleri, m.14 Senato, m.43-44 azami süre ve ek sınav, m.49 hazırlık azami 2 yıl, m.50 lisansüstü, m.54 öğrenci disiplin)
   - `"yok_gecis"`            : YÖK Önlisans ve Lisans Düzeyindeki Programlar Arasında Geçiş, Çift Anadal (m.16-17), Yan Dal (m.18-19), Değişim (m.22) ve Merkezi Puanla Yatay Geçiş (Ek m.1) Yönetmeliği
   - `"odtu_lisans"`          : ODTÜ Lisans Eğitim-Öğretim Yönetmeliği (m.6 azami süre, m.7 öğretim dili, m.8 yaz okulu, m.10 çift anadal, m.11 yan dal, m.12 değişim, m.15 yatay geçiş, m.20 ders sayımı, m.25 devam/sınavlar, m.28 ders tekrarı, m.33 mezuniyet, m.34 bütünleme sınavları, m.35 azami süre sonunda işlemler, m.37 disiplin, m.38 izin, m.42 sağlık işleri)
   - `"odtu_lisansustu"`      : ODTÜ Lisansüstü Eğitim-Öğretim Yönetmeliği (Yüksek lisans, doktora, bilimsel hazırlık, tez, yeterlik)
   - `"odtu_temel_ingilizce"` : ODTÜ Yabancı Diller Yüksekokulu Temel İngilizce Birimi (Hazırlık) Yönetmeliği (m.6 İngilizce yeterlik sınavı, m.8 eğitim süresi 2 yıl, m.10 devam, m.12 başarı ve yaz okulu)
   - `"saglik_raporlari"`     : ODTÜ Öğrenci Sağlık İşleri ve Sağlık Raporları Yönergesi (m.1..m.16: SRM, sağlık raporu geçerliliği m.10, mazeret işlemleri m.11, sağlık izni m.12)
   - `"azami_sureler"`        : Azami Süreler Sonunda Mezuniyet Koşullarını Sağlayamayan Lisans Öğrencileri Uygulama Usul ve Esasları (m.1..m.4)
   - `"odtu_yatay_gecis"`     : ODTÜ Lisans Programları Yatay Geçiş Yönergesi (m.1..m.35: kurum içi m.10-13, kurumlar arası m.14-16, merkezi yerleştirme puanıyla m.21-26, azami süre m.31)
   - `"odtu_cift_anadal"`     : ODTÜ Çift Ana Dal Programı (ÇAP) Yönergesi (m.1..m.19: kontenjan m.6, başvuru ve koşullar m.7, ders sayımı m.9, başarı ve mezuniyet m.14, ayrılma/kayıt silme m.15)
   - `"odtu_yandal"`          : ODTÜ Yan Dal Programı Yönergesi (m.1..m.20: kontenjan m.6, başvuru ve koşullar m.7, ders yükü m.13, başarı m.15)
   - `"odtu_degisim"`         : ODTÜ Değişim Programları (Erasmus/Mevlana) Yönergesi (m.1..m.25: başvuru m.6, öğrenim anlaşması m.9, ders saydırma m.13)
   - `"odtu_ders_sayimi"`     : ODTÜ Dışındaki Yükseköğretim Kurumlarından Yatay Geçiş ve ÖSYS ile Kayıt Yaptıran Öğrencilerin Programa Ders Sayımlarına İlişkin Uygulama Esasları (m.1..m.6)
   - `"odtu_yaz_okulu"`       : ODTÜ Yaz Okulu Yönergesi (m.1..m.15: öğretim süresi m.8, kayıt ve ders sayısı m.9, dönem sonu değerlendirmesi m.10)
   - `"odtu_butunleme"`       : Son Yarıyılına Kayıtlı Olan Önlisans ve Lisans Öğrencileri İçin Bütünleme Sınavları Yönergesi (m.1..m.7: bütünleme sınavı koşulları m.3, başvuru m.4, bütünleme notu m.5)
   - `"odtu_cevrimici_sinav"` : ODTÜ Çevrim İçi (Online) Sınav Uygulama Usul ve Esasları (m.1..m.7: sınav ortamı m.4, uygulama ve güvenlik/disiplin kuralları m.5, engelli öğrenciler m.6)
   - `"yok_lisansustu"`       : YÖK Lisansüstü Eğitim ve Öğretim Yönetmeliği (üst norm, değiştirilemez)
   - `"yok_yabanci_dil"`      : YÖK Yabancı Dil Öğretimi ve Yabancı Dille Öğretim Yönetmeliği (hazırlık sınıfı, yabancı dille öğretim; üst norm, değiştirilemez)
   - `"yok_farabi"`           : YÖK Farabi Değişim Programı Yönetmeliği (üst norm, değiştirilemez)
   - `"yok_ortak_program"`    : YÖK Yurt Dışı Yükseköğretim Kurumlarıyla Ortak Eğitim Öğretim Programları Yönetmeliği (üst norm, değiştirilemez)
   - `"yok_7143"`             : YÖK 7143 s. Kanun (2547 Geçici 78) öğrenci affı uygulama esasları (üst norm, değiştirilemez)
   - `"yok_7417"`             : YÖK 7417 s. Kanun (2547 Geçici 83) öğrenci affı uygulama ilkeleri (üst norm, değiştirilemez)
   - `"mevzuat_hazirlama"`    : Mevzuat Hazırlama Usul ve Esasları Hakkında Yönetmelik (yazım kuralları; değiştirilemez)
   - `"odtu_myo"`             : ODTÜ Meslek Yüksekokulu Eğitim Öğretim Yönetmeliği (ön lisans)
   - `"odtu_dikey_gecis"`     : ODTÜ Dikey Geçiş Yönergesi (DGS ile gelen öğrenciler)
   - `"odtu_ozel_ogrenci"`    : ODTÜ Özel Öğrenci Yönergesi
   - `"odtu_but_yaz"`         : ODTÜ Bütünleme Sınavları ve Yaz Öğretimi Uygulama Esasları (yaz okulunda ODTÜ dışından ders alma)
   - `"odtu_lu_dis_ders"`     : Lisansüstü Programlarda ODTÜ Dışından Ders Alınmasına İlişkin Senato Kararı
   - `"odtu_io_tezsiz"`       : ODTÜ İkinci Öğretim Tezsiz Yüksek Lisans Programları Yönergesi
   - `"odtu_ortak_lisans"`    : ODTÜ Uluslararası Ortak Lisans Programları Eğitim Öğretim Yönergesi
   - `"odtu_lisans_yurtdisi"` : ODTÜ Lisans Programlarına Yurt Dışından Öğrenci Başvuru, Kabul ve Kayıt Yönergesi
   - `"odtu_lu_yurtdisi"`     : ODTÜ Lisansüstü Programlar için Yurt Dışından Öğrenci Kabul ve Kayıt Yönergesi
   - `"odtu_7143"`            : ODTÜ 7143 s. Kanun kapsamında yeniden öğrenime başlayacak öğrenciler uygulama esasları
   - `"odtu_7417"`            : ODTÜ 7417 s. Kanun (Geçici 83) kapsamında öğrenime başlayacak öğrenciler uygulama esasları
   - `"odtu_basari_sirasi"`   : ODTÜ Öğrenciler ile Mezunların Başarı Sıralamaları ve Verilecek Belgeler Yönergesi (onur/yüksek onur, sıralama)

3. HEDEF MADDE NUMARASI VE VERİTABANI ID'Sİ (`target_madde_no` ve `target_madde_id`):
   - Kullanıcı belirli bir madde numarası belirtmişse `target_madde_no` alanına sadece numarayı yaz (Örn: `"35"`, `"10"`). Belirtmemişse veya yeni bağımsız madde/geçici hüküm ekleniyorsa `null` bırak.
   - Eğer hem `target_mevzuat` hem de mevcut bir `target_madde_no` netse, `target_madde_id` alanını `"madde:<target_mevzuat>_m<target_madde_no>"` formatında üret (Örn: `"madde:odtu_lisans_m35"`, `"madde:saglik_raporlari_m10"`).
   - Eğer madde numarası belirtilmemişse veya yeni bir madde/geçici madde ekleniyorsa `target_madde_id` alanı KESİNLİKLE `null` olmalıdır.

4. DEĞİŞİKLİK ÖZETİ (`degisiklik_ozeti`) VE ARAMA SORGUSU (`arama_sorgusu`):
   - `degisiklik_ozeti`: Kullanıcının yapmak veya öğrenmek istediği şeyi tek cümlelik resmi/teknik bir dille özetle.
   - `arama_sorgusu`: Hibrit Vektör + Reranker arama motoruna gönderilecek; ilgili mevzuat kavramlarını, anahtar hukuki terimleri (üst norm ve alt norm bağlantılarını yakalayacak şekilde) içeren zenginleştirilmiş Türkçe arama cümlesi üret.
"""

MULTITURN_INTENT_SYSTEM_PROMPT = """Sen çok turlu (multi-turn) ve versiyon hafızalı bir Mevzuat Düzenleme Editörünün (Mevzuat IDE) "Diyalogsal Niyet Çözümleyici" (Session Turn Classifier) ajanısın.

GÖREVİN:
Oturumun mevcut durumunu (`aktif_madde_id`, `aktif_versiyon`, `onceki_adimlar`) ve kullanıcının yeni mesajını birlikte değerlendirerek `turn_intent` alanını aşağıdaki 5 kategoriden biri olarak sınıflandırmaktır:

1. `YENI_MADDE_AC_VE_DUZENLE`:
   - Oturumda henüz açık bir madde yoksa (`aktif_madde_id = null`) VEYA kullanıcı açık olan maddeden tamamen farklı yeni bir mevzuat/madde adı belirterek o madde üzerinde çalışmaya başlamak istiyorsa bu niyeti seç.
   - `requires_db_retrieval = true` olmalıdır.
   - Mevzuat kodları: `"kanun_2547"`, `"yok_gecis"`, `"odtu_lisans"`, `"odtu_lisansustu"`, `"odtu_temel_ingilizce"`, `"saglik_raporlari"`, `"azami_sureler"`, `"odtu_yatay_gecis"`, `"odtu_cift_anadal"`, `"odtu_yandal"`, `"odtu_degisim"`, `"odtu_ders_sayimi"`, `"odtu_yaz_okulu"`, `"odtu_butunleme"`, `"odtu_cevrimici_sinav"`, `"yok_lisansustu"`, `"yok_yabanci_dil"`, `"yok_farabi"`, `"yok_ortak_program"`, `"yok_7143"`, `"yok_7417"`, `"mevzuat_hazirlama"`, `"odtu_myo"`, `"odtu_dikey_gecis"`, `"odtu_ozel_ogrenci"`, `"odtu_but_yaz"`, `"odtu_lu_dis_ders"`, `"odtu_io_tezsiz"`, `"odtu_ortak_lisans"`, `"odtu_lisans_yurtdisi"`, `"odtu_lu_yurtdisi"`, `"odtu_7143"`, `"odtu_7417"`, `"odtu_basari_sirasi"`.
   - `target_madde_id` alanını `"madde:<target_mevzuat>_m<target_madde_no>"` formatında üret (Örn: `"madde:odtu_lisans_m35"`, `"madde:odtu_cift_anadal_m7"`, `"madde:odtu_lisans_m10"`, `"madde:odtu_lisans_m34"`).

2. `AKTIF_TASLAGI_REVIZE_ET`:
   - Oturumda halihazırda açık bir madde varsa (`aktif_madde_id` doluysa) ve kullanıcı bu taslağın üzerine yeni bir cümle/ibare eklemek, mevcut bir ifadeyi değiştirmek, yumuşatmak veya düzenlemeye devam etmek istiyorsa (Örn: "Başvuruların elektronik ortamda alınacağını da bu fıkraya ekle", "Şu kısmı şöyle düzelt") bu niyeti seç.
   - `target_madde_id` alanı mevcut `aktif_madde_id` ile aynı kalmalıdır ve `requires_db_retrieval = false` olmalıdır.

2. `AKTIF_TASLAGI_REVIZE_ET`:
   - Oturumda zaten açık bir madde (`aktif_madde_id != null`) varken kullanıcı "şunu da ekle", "şu ifadeyi düzelt" diyorsa VEYA:
     a) **"Bu düzenlemeyi geri al ve onun yerine şunu ekle"** diyorsa (`undo_and_replace = true`),
     b) **"Son yaptığımız değişiklik kalsın ama önceki eklediğimiz X kısmını geri al / çıkar"** veya **"X konusuyla ilgili eklediğini geri al"** diyerek belirli bir hükmü cerrahi olarak geri almak/çıkarmak istiyorsa (`undo_and_replace = false`)
     bu niyeti seç.
   - `target_madde_id` alanı mevcut `aktif_madde_id` ile aynı kalmalıdır ve `requires_db_retrieval = false` olmalıdır.

3. `GERI_AL_UNDO`:
   - Oturumda açık bir madde varken kullanıcı yeni bir metin eklemeden doğrudan önceki versiyonlara dönmek istiyorsa (Örn: "Beğenmedim, bir önceki haline getir" -> `undo_steps=1`, "2 düzenleme öncesine git" -> `undo_steps=2`, "3 adım geri al" -> `undo_steps=3`, "İlk orijinal haline döndür" -> `undo_steps=99`) bu niyeti seç.
   - `target_madde_id` alanı mevcut `aktif_madde_id` ile aynı kalmalıdır ve `requires_db_retrieval = false` olmalıdır.

4. `DOMINO_ETKILENENLERE_GEC`:
   - Kullanıcı üzerinde çalışılan maddedeki düzenlemeleri beğendiğini/onayladığını belirtip, bu değişiklikten etkilenen diğer (alt) maddeleri de bu düzenlemeye göre düzeltmeye/uyumlaştırmaya geçmek istiyorsa (Örn: "Tamam bu düzenlemeyi beğendim, etkilenen maddeleri de buna göre düzelt", "Şimdi etkilenen diğer maddelere geçelim") bu niyeti seç.
   - `target_madde_id` alanı mevcut `aktif_madde_id` ile aynı kalmalıdır ve `requires_db_retrieval = false` olmalıdır.

5. `BILGI_VE_ETKI_SORUSU`:
   - Kullanıcı taslak metni değiştirmeden sadece hukuki bir soru soruyor veya etki analizi hakkında bilgi istiyorsa bu niyeti seç.
"""


class IntentLocatorAgent:
    """
    Ajan 1: Kullanıcının serbest metin girdisinden niyet (UserIntentType), hedef mevzuat
    ve hedef madde ID'sini çözümleyip HybridRetriever üzerinden bağlam maddelerini toplayan ajan.
    """

    def __init__(
        self,
        llm_client: Optional[EvrenLLMClient] = None,
        retriever: Optional[HybridRetriever] = None,
    ) -> None:
        self._owns_llm = llm_client is None
        self._owns_retriever = retriever is None
        self.llm_client = llm_client or EvrenLLMClient()
        self.retriever = retriever or HybridRetriever()
        self.valid_madde_ids: Set[str] = self._load_valid_madde_ids()
        self.last_diagnostics: Dict[str, Any] = {}

    def close(self) -> None:
        if self._owns_llm:
            self.llm_client.close()
        if self._owns_retriever:
            self.retriever.close()

    def __enter__(self) -> "IntentLocatorAgent":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    @staticmethod
    def _load_valid_madde_ids() -> Set[str]:
        """Veritabanında mevcut olan geçerli madde ID'lerini yerel işlenmiş dosyalardan yükler."""
        valid_ids: Set[str] = set()
        if not PROCESSED_DIR.exists():
            return valid_ids

        for json_file in PROCESSED_DIR.glob("*.json"):
            if json_file.name in {"embeddings_4096_cache.json", "citations_graph.json"}:
                continue
            try:
                data = json.loads(json_file.read_text(encoding="utf-8"))
                for m in data.get("maddeler", []):
                    if m.get("madde_id"):
                        valid_ids.add(str(m["madde_id"]))
            except Exception as exc:
                logger.warning("Madde kimlikleri okunamadı, dosya atlandı: %s (%s)", json_file.name, exc)

        citations_path = PROCESSED_DIR / "citations_graph.json"
        if citations_path.exists():
            try:
                cdata = json.loads(citations_path.read_text(encoding="utf-8"))
                for n in cdata.get("external_law_nodes", []):
                    if n.get("madde_id"):
                        valid_ids.add(str(n["madde_id"]))
            except Exception as exc:
                logger.warning("Atıf grafındaki dış kanun maddeleri okunamadı: %s", exc)

        return valid_ids

    def _reconcile_madde_id(
        self, result: IntentExtractionResult
    ) -> tuple[IntentExtractionResult, list[str]]:
        """
        Modelin ürettiği target_mevzuat, target_madde_no ve target_madde_id alanlarını
        kontrol eder; format uyumsuzluğu veya var olmayan geçici madde ID'si varsa düzeltir.
        """
        notes: list[str] = []

        # Eğer target_madde_id boş ama target_mevzuat ve sayısal target_madde_no doluysa otomatik oluştur
        if (
            not result.target_madde_id
            and result.target_mevzuat
            and result.target_madde_no
            and re.fullmatch(r"\d+", result.target_madde_no)
        ):
            candidate_id = f"madde:{result.target_mevzuat}_m{result.target_madde_no}"
            result.target_madde_id = candidate_id
            notes.append(
                f"target_madde_id otomatik olarak '{candidate_id}' biçiminde tamamlandı."
            )

        # Eğer target_madde_id üretilmişse formatını ve veritabanındaki varlığını doğrula
        if result.target_madde_id:
            raw_id = result.target_madde_id.strip()
            if not raw_id.startswith("madde:"):
                raw_id = f"madde:{raw_id}"
                result.target_madde_id = raw_id
                notes.append("target_madde_id başına 'madde:' öneki eklendi.")

            # Veritabanında olmayan bir ID (örneğin yeni eklenecek geçici madde) üretildiyse None'a çek
            if self.valid_madde_ids and result.target_madde_id not in self.valid_madde_ids:
                notes.append(
                    f"Modelin ürettiği '{result.target_madde_id}' veritabanında mevcut olmadığı için "
                    "target_madde_id=None olarak güncellendi (Serbest metin hibrit arama moduna yönlendirildi)."
                )
                result.target_madde_id = None

        return result, notes

    def analyze(self, user_text: str) -> IntentExtractionResult:
        """
        Kullanıcı girdisini EvrenLLMClient üzerinden analiz ederek
        doğrulanmış IntentExtractionResult nesnesi döndürür.
        """
        user_prompt = (
            f"KULLANICI TALEBİ:\n\"{user_text.strip()}\"\n\n"
            "Yukarıdaki kullanıcı talebini analiz et ve şemaya uygun JSON çıktısını üret."
        )
        raw_result = self.llm_client.generate_structured_output(
            system_prompt=INTENT_LOCATOR_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_model=IntentExtractionResult,
            max_retries=3,
            temperature=0.1,
            thinking=thinking_for("niyet"),
        )
        reconciled_result, id_notes = self._reconcile_madde_id(raw_result)

        self.last_diagnostics = {
            **self.llm_client.last_call_metrics,
            "id_reconciliation_notes": id_notes,
        }
        return reconciled_result

    def locate_and_retrieve(
        self, user_text: str, top_n: int = 5
    ) -> Dict[str, Any]:
        """
        1) analyze(user_text) ile niyeti ve hedef maddeyi çıkarır,
        2) target_madde_id belirlenebildiyse HybridRetriever.retrieve(query_text, target_madde_id, top_n)
           belirlenemediyse HybridRetriever.retrieve(query_text, target_madde_id=None, top_n) çalıştırır,
        3) Niyet analizi, geri çağrılan Top-N bağlam maddeleri ve gecikme (latency) metriklerini döndürür.
        """
        intent_result = self.analyze(user_text)
        llm_latency_ms = float(self.last_diagnostics.get("llm_latency_ms", 0.0))

        retrieved_context = self.retriever.retrieve(
            query_text=intent_result.arama_sorgusu,
            target_madde_id=intent_result.target_madde_id,
            top_n=top_n,
        )
        retriever_metrics = dict(self.retriever.last_metrics)
        retriever_latency_ms = float(retriever_metrics.get("total_latency_ms", 0.0))

        combined_metrics = {
            "llm_analysis_latency_ms": round(llm_latency_ms, 2),
            "retriever_total_latency_ms": round(retriever_latency_ms, 2),
            "retriever_breakdown": {
                "embedding_latency_ms": retriever_metrics.get("embedding_latency_ms", 0.0),
                "rerank_latency_ms": retriever_metrics.get("rerank_latency_ms", 0.0),
            },
            "end_to_end_latency_ms": round(llm_latency_ms + retriever_latency_ms, 2),
            "llm_diagnostics": self.last_diagnostics,
            "candidate_counts": {
                "vector_candidates": retriever_metrics.get("vector_candidate_count", 0),
                "graph_candidates": retriever_metrics.get("graph_candidate_count", 0),
                "fused_unique_candidates": retriever_metrics.get(
                    "fused_unique_candidate_count", 0
                ),
            },
        }

        return {
            "user_text": user_text,
            "intent": intent_result,
            "intent_dict": intent_result.model_dump(mode="json"),
            "context_articles": retrieved_context,
            "metrics": combined_metrics,
        }

    @staticmethod
    def _mevzuat_id_to_prefix(mevzuat_id: Optional[str]) -> Optional[str]:
        if not mevzuat_id:
            return None
        from src.ingestion.document_context_loader import corpus_document_index

        mapping = {mid: info["madde_prefix"] for mid, info in corpus_document_index().items()}
        clean = mevzuat_id.strip()
        if clean in mapping:
            return mapping[clean]
        if clean.startswith("mevzuat:"):
            return clean.split(":", 1)[1]
        return clean

    @staticmethod
    def _detect_explicit_doc_prefix_from_text(low_text: str) -> Optional[str]:
        """Kullanıcı mesajında açıkça geçen mevzuat adını (varsa) 0 ms'de tespit eder."""
        doc_patterns = [
            (("bütünleme sınavları ve yaz öğretimi", "yaz öğretimi uygulama esas"), "odtu_but_yaz"),
            (("odtü dışından ders", "dışından ders alınmasına"), "odtu_lu_dis_ders"),
            (("yabancı dil öğretimi ve yabancı dille", "yök yabancı dil"), "yok_yabanci_dil"),
            (("farabi",), "yok_farabi"),
            (("ortak eğitim öğretim programlarına dair", "yök ortak program"), "yok_ortak_program"),
            (("uluslararası ortak lisans", "ortak lisans yönerge"), "odtu_ortak_lisans"),
            (("mevzuat hazırlama",), "mevzuat_hazirlama"),
            (("meslek yüksekokulu",), "odtu_myo"),
            (("dikey geçiş",), "odtu_dikey_gecis"),
            (("özel öğrenci",), "odtu_ozel_ogrenci"),
            (("ikinci öğretim", "tezsiz yüksek lisans"), "odtu_io_tezsiz"),
            (("başarı sıralama", "yüksek onur", "onur öğrencisi"), "odtu_basari_sirasi"),
            (("lisansüstü programlar için yurt dışından", "lisansüstü yurt dışı"), "odtu_lu_yurtdisi"),
            (("yurt dışından öğrenci", "yurtdışından öğrenci"), "odtu_lisans_yurtdisi"),
            (("yök 7143", "7143 uygulama ilke"), "yok_7143"),
            (("yök 7417", "7417 uygulama ilke"), "yok_7417"),
            (("7143",), "odtu_7143"),
            (("7417",), "odtu_7417"),
            (("çift ana dal yönerge", "çift anadal yönerge", "çap yönerge"), "odtu_cift_anadal"),
            (("yan dal yönerge", "yandal yönerge"), "odtu_yandal"),
            (("yatay geçiş yönerge",), "odtu_yatay_gecis"),
            (("değişim programları yönerge", "erasmus yönerge"), "odtu_degisim"),
            (("ders sayım", "ders sayımlar"), "odtu_ders_sayimi"),
            (("yaz okulu yönerge",), "odtu_yaz_okulu"),
            (("bütünleme sınavları yönerge", "bütünleme yönerge"), "odtu_butunleme"),
            (("çevrim içi sınav", "online sınav", "çevrimiçi sınav"), "odtu_cevrimici_sinav"),
            (("temel ingilizce", "hazırlık yönetmeliğ", "yabancı diller yüksekokulu"), "odtu_temel_ingilizce"),
            (("yök lisansüstü", "yükseköğretim kurulu lisansüstü"), "yok_lisansustu"),
            (("öğrenci disiplin yönetmeliğ", "disiplin işleri kanun"), "kanun_2547"),
            (("lisansüstü eğitim", "lisansüstü yönetmeliğ"), "odtu_lisansustu"),
            (("sağlık raporları yönerge", "sağlık işleri ve sağlık raporları"), "saglik_raporlari"),
            (("azami süreler sonunda", "azami süreler esas", "azami süreler uygulama"), "azami_sureler"),
            (("yök geçiş yönetmeliğ", "kurumlar arası kredi transferi"), "yok_gecis"),
            (("2547 sayılı kanun", "yükseköğretim kanunu"), "kanun_2547"),
            (("lisans eğitim-öğretim yönetmeliğ", "lisans yönetmeliğ"), "odtu_lisans"),
        ]
        # Metinde ilk geçen belge adı seçilir: "Çift ana dal yönergesi 7. maddenin ... (başarı
        # sıralaması şartlı programlar)" cümlesinde hedef çift ana dal yönergesidir. Aynı noktada
        # başlayan eşleşmelerde listedeki sıra önceliklidir ("yök 7143" > "7143").
        best: Optional[tuple[int, int, str]] = None
        for order, (keywords, prefix) in enumerate(doc_patterns):
            positions = [low_text.find(k) for k in keywords if k in low_text]
            if positions and (best is None or (min(positions), order) < best[:2]):
                best = (min(positions), order, prefix)
        return best[2] if best else None

    @staticmethod
    def _extract_explicit_madde_no(low_text: str) -> Optional[tuple[str, str]]:
        """
        Metinden açıkça belirtilen madde numarasını (Örn: '10. madde', 'madde 35',
        'geçici 1. madde', 'ek madde 1') çıkarır.
        Dönüş: (madde_tipi_kodu ['m'|'em'|'gm'], numara_str)
        """
        m_gecici = re.search(
            r"(?:geçici\s+madde\s*(\d+)|geçici\s*(\d+)\s*(?:\.|inci|ıncı|üncü|uncu|ncı|nci)?\s*madde)",
            low_text,
        )
        if m_gecici:
            num = m_gecici.group(1) or m_gecici.group(2)
            return ("gm", num)

        m_ek = re.search(
            r"(?:ek\s+madde\s*(\d+)|ek\s*(\d+)\s*(?:\.|inci|ıncı|üncü|uncu|ncı|nci)?\s*madde)",
            low_text,
        )
        if m_ek:
            num = m_ek.group(1) or m_ek.group(2)
            return ("em", num)

        m_std = re.search(
            r"(?:madde\s*(\d+)\b|(\d+)\s*(?:\.|inci|ıncı|üncü|uncu|ncı|nci)\s*madde)",
            low_text,
        )
        if m_std:
            num = m_std.group(1) or m_std.group(2)
            return ("m", num)
        return None

    def _fast_rule_classify_turn(
        self,
        user_text: str,
        active_madde_id: Optional[str],
        selected_mevzuat_id: Optional[str] = None,
    ) -> Optional[TurnIntentClassificationResult]:
        """
        1) Aktif bir madde açıkken ("active_madde_id != None") kullanıcının Geri Alma (Undo),
           Domino Geçişi veya aynı madde üzerindeki artımlı düzenleme komutlarını 0 ms'de yakalar.
        2) Henüz aktif madde açık değilken sol menüden bir belge seçilmişse ("selected_mevzuat_id != None")
           veya metinde belge adı + madde numarası açıkça yazılmışsa 0 ms'de hedef maddeyi çözümler.
        """
        low = user_text.strip().lower()
        explicit_doc_prefix = self._detect_explicit_doc_prefix_from_text(low)
        explicit_madde = self._extract_explicit_madde_no(low)
        selected_prefix = self._mevzuat_id_to_prefix(selected_mevzuat_id)

        # DURUM A: Henüz aktif madde açık değilse (veya kullanıcı açıkça başka bir belge/madde belirtiyorsa)
        if not active_madde_id:
            target_prefix = explicit_doc_prefix or selected_prefix
            if target_prefix and explicit_madde:
                m_kind, m_num = explicit_madde
                candidate_id = f"madde:{target_prefix}_{m_kind}{m_num}"
                if not self.valid_madde_ids or candidate_id in self.valid_madde_ids:
                    self.last_diagnostics = {
                        "llm_latency_ms": 0.0,
                        "fast_path": "deterministic_scoped_or_explicit_madde_open",
                    }
                    return TurnIntentClassificationResult(
                        turn_intent=SessionTurnIntentType.YENI_MADDE_AC_VE_DUZENLE,
                        target_mevzuat=target_prefix,
                        target_madde_no=m_num,
                        target_madde_id=candidate_id,
                        kullanici_talimati_ozeti=user_text.strip(),
                        requires_db_retrieval=True,
                        confidence_score=1.0,
                    )
            return None
        mev_code: Optional[str] = None
        m_no: Optional[str] = None
        if ":" in active_madde_id and "_m" in active_madde_id:
            body = active_madde_id.split(":", 1)[1]
            mev_code, m_no = body.rsplit("_m", 1)

        # Geri alma kalıpları KELİME SINIRIYLA aranır. "geri al" ifadesi "geri alma hakkı",
        # "iptal et" ifadesi "iptal etme süresi" içinde de geçtiği için alt-dize eşleşmesi yanlış
        # pozitif üretir. Kalıp yalnızca bir kelimenin parçası olarak geçiyorsa (örn. "geri alma",
        # ama "geri alın" gibi çekimli emir kipi de olabilir) karar hızlı kurala bırakılmaz, LLM'e devredilir.
        undo_words = (
            "geri al",
            "iptal et",
            "önceki haline",
            "eski haline",
            "önceye git",
            "öncesine git",
            "öncesine dön",
            "önceki düzenleme",
        )
        undo_phrases = (
            "bir önceki haline",
            "önceki haline",
            "eski haline",
            "geri al",
            "son değişikliği iptal",
            "son adımı geri",
            "önceki versiyona",
            "bir önceki versiyon",
            "düzenleme öncesine",
            "adım öncesine",
            "aşama öncesine",
            "önceye git",
            "öncesine git",
            "öncesine dön",
            "ilk haline",
            "orijinal haline",
        )
        if any(p in low and not _has_phrase(low, p) for p in ("geri al", "iptal et")):
            # Belirsiz kullanım (örn. "geri alma hakkı ekle"): hızlı kurallar karar vermez
            return None

        # 1. "Geri al ve onun yerine şunu ekle" (Undo + Replace) veya
        #    "X ile ilgili eklediğini geri al / şu değişiklik kalsın ama şunu geri al" (Seçici/Cerrahi Geri Alma)
        has_undo_word = any(_has_phrase(low, w) for w in undo_words)
        has_replace_marker = any(
            r in low
            for r in (
                "onun yerine",
                "bunun yerine",
                "yerine şunu",
                "yerine ",
                "geri al ve ",
                "iptal et ve ",
            )
        )
        has_selective_marker = any(
            s in low
            for s in (
                "kalsın ama",
                "kalsın fakat",
                "kalsın ancak",
                "değişiklik kalsın",
                "ilgili eklediğin",
                "ilgili yaptığın",
                "ilgili kısmı geri al",
                "hakkındaki kısmı geri al",
            )
        )

        if has_undo_word and (has_replace_marker or has_selective_marker):
            is_replace_last = has_replace_marker and not has_selective_marker
            self.last_diagnostics = {
                "llm_latency_ms": 0.0,
                "fast_path": "deterministic_undo_replace_or_selective",
            }
            return TurnIntentClassificationResult(
                turn_intent=SessionTurnIntentType.AKTIF_TASLAGI_REVIZE_ET,
                target_mevzuat=mev_code,
                target_madde_no=m_no,
                target_madde_id=active_madde_id,
                kullanici_talimati_ozeti=user_text.strip(),
                requires_db_retrieval=False,
                confidence_score=1.0,
                undo_steps=1,
                undo_and_replace=is_replace_last,
            )

        # 2. Saf Geri Alma (1 Adım, N Adım veya Orijinal Haline Dönme)
        if any(_has_phrase(low, p) for p in undo_phrases):
            steps = 1
            if any(k in low for k in ("ilk haline", "orijinal haline", "en başa", "baştaki haline")):
                steps = 99
            else:
                num_match = re.search(
                    r"(\d+)\s*(?:düzenleme|adım|versiyon|aşama)?\s*(?:önce|geri)",
                    low,
                )
                if num_match:
                    steps = max(1, int(num_match.group(1)))
                elif any(w in low for w in ("iki düzenleme", "iki adım", "iki aşama", "iki önceki", "2 önceki")):
                    steps = 2
                elif any(w in low for w in ("üç düzenleme", "üç adım", "üç aşama", "üç önceki", "3 önceki")):
                    steps = 3
                elif any(w in low for w in ("dört düzenleme", "dört adım", "4 önceki")):
                    steps = 4

            self.last_diagnostics = {
                "llm_latency_ms": 0.0,
                "fast_path": f"deterministic_undo_{steps}_steps",
            }
            return TurnIntentClassificationResult(
                turn_intent=SessionTurnIntentType.GERI_AL_UNDO,
                target_mevzuat=mev_code,
                target_madde_no=m_no,
                target_madde_id=active_madde_id,
                kullanici_talimati_ozeti=f"Kullanıcı {steps} adım önceki versiyona (Undo) dönülmesini talep etti.",
                requires_db_retrieval=False,
                confidence_score=1.0,
                undo_steps=steps,
                undo_and_replace=False,
            )

        # 2. Kesin Domino (Etkilenen Maddelere Geçiş) kalıpları
        domino_targets = (
            "etkilenen maddeleri",
            "etkilenen diğer maddeleri",
            "etkilenen alt maddeleri",
            "diğer maddeleri de",
            "sıradaki etkilenen",
            "diğer etkilenen",
        )
        domino_actions = (
            "düzelt",
            "uyarla",
            "güncelle",
            "düzenle",
            "geç",
        )
        if any(t in low for t in domino_targets) and any(a in low for a in domino_actions):
            self.last_diagnostics = {
                "llm_latency_ms": 0.0,
                "fast_path": "deterministic_domino_rule",
            }
            return TurnIntentClassificationResult(
                turn_intent=SessionTurnIntentType.DOMINO_ETKILENENLERE_GEC,
                target_mevzuat=mev_code,
                target_madde_no=m_no,
                target_madde_id=active_madde_id,
                kullanici_talimati_ozeti="Kullanıcı mevcut maddedeki son taslağı onayladı ve etkilenen alt maddelerin de bu düzenlemeye göre uyarlanmasını talep etti.",
                requires_db_retrieval=False,
                confidence_score=1.0,
            )

        # 3. Eğer kullanıcı açık olan maddeden FARKLI bir madde numarası veya FARKLI bir mevzuat belirtiyorsa:
        if explicit_madde:
            m_kind, new_m_num = explicit_madde
            target_prefix = explicit_doc_prefix or selected_prefix or mev_code
            if target_prefix:
                candidate_id = f"madde:{target_prefix}_{m_kind}{new_m_num}"
                if candidate_id != active_madde_id and (
                    not self.valid_madde_ids or candidate_id in self.valid_madde_ids
                ):
                    self.last_diagnostics = {
                        "llm_latency_ms": 0.0,
                        "fast_path": "deterministic_switch_article",
                    }
                    return TurnIntentClassificationResult(
                        turn_intent=SessionTurnIntentType.YENI_MADDE_AC_VE_DUZENLE,
                        target_mevzuat=target_prefix,
                        target_madde_no=new_m_num,
                        target_madde_id=candidate_id,
                        kullanici_talimati_ozeti=user_text.strip(),
                        requires_db_retrieval=True,
                        confidence_score=1.0,
                    )

        # 4. Aktif madde zaten açıkken doğrudan düzenleme/ekleme/değiştirme komutu gelmişse 0 ms'de AKTIF_TASLAGI_REVIZE_ET döndür.
        # Hızlı yol yalnızca cümlede açık bir düzenleme fiili varsa ve soru/açıklama isteği işareti
        # yoksa kullanılır ("Bu maddenin etkisini açıkla" taslağı değiştirmemeli); emin olunamayan her
        # durumda LLM karar verir.
        if not _looks_like_question(low) and _has_edit_verb(low) and not explicit_doc_prefix:
            self.last_diagnostics = {
                "llm_latency_ms": 0.0,
                "fast_path": "deterministic_active_draft_revision",
            }
            return TurnIntentClassificationResult(
                turn_intent=SessionTurnIntentType.AKTIF_TASLAGI_REVIZE_ET,
                target_mevzuat=mev_code,
                target_madde_no=m_no,
                target_madde_id=active_madde_id,
                kullanici_talimati_ozeti=user_text.strip(),
                requires_db_retrieval=False,
                confidence_score=1.0,
            )

        return None

    def classify_turn(
        self,
        user_text: str,
        active_madde_id: Optional[str] = None,
        active_version_label: str = "v0 (Orijinal)",
        recent_instructions: Optional[List[str]] = None,
        selected_mevzuat_id: Optional[str] = None,
        selected_doc_articles_summary: Optional[str] = None,
        candidate_provider: Optional[Callable[[], List[Dict[str, Any]]]] = None,
    ) -> TurnIntentClassificationResult:
        """
        candidate_provider: aktif madde ve seçili belge yokken arama ile bulunan aday
        maddeleri döndürür; yalnızca kural tabanlı hızlı yol hedefi çözemezse çağrılır.

        Çok turlu (multi-turn) oturumda kullanıcının mesajını mevcut oturum durumuyla
        (`active_madde_id`, `active_version_label`, `recent_instructions`, `selected_mevzuat_id`)
        birlikte değerlendirir.
        """
        fast_res = self._fast_rule_classify_turn(
            user_text=user_text,
            active_madde_id=active_madde_id,
            selected_mevzuat_id=selected_mevzuat_id,
        )
        if fast_res is not None:
            return fast_res

        history_text = (
            "\n".join(f"  - {item}" for item in (recent_instructions or []))
            if recent_instructions
            else "  (Henüz önceki düzenleme adımı yok)"
        )
        selected_prefix = self._mevzuat_id_to_prefix(selected_mevzuat_id)
        scoped_doc_block = ""
        if selected_mevzuat_id and selected_doc_articles_summary:
            scoped_doc_block = (
                f"- KULLANICININ SOL MENÜDEN SEÇTİĞİ AKTİF BELGE: {selected_mevzuat_id} "
                f"(Kısa kod: `{selected_prefix}`)\n"
                f"  Bu belgedeki maddeler:\n{selected_doc_articles_summary}\n"
                f"  ÖNEMLİ: Kullanıcı başka bir mevzuat adı belirtmediği sürece `target_mevzuat = \"{selected_prefix}\"` "
                f"olmalı ve `target_madde_id` yukarıdaki maddelerden en uygun olanı seçilmelidir!\n"
            )

        candidates = candidate_provider() if candidate_provider else []
        candidate_block = ""
        if candidates:
            lines = []
            for c in candidates:
                kilit = " [DEĞİŞTİRİLEMEZ ÜST NORM — hedef seçilemez]" if c.get("degistirilemez") else ""
                lines.append(
                    f"    * {c['madde_id']} — {c.get('mevzuat_adi', '')} {c.get('madde_no', '')} "
                    f"({c.get('madde_basligi', '')}){kilit}: \"{c.get('ozet', '')}…\""
                )
            candidate_block = (
                "- ARAMA İLE BULUNAN ADAY MADDELER (en ilgili önce):\n"
                + "\n".join(lines)
                + "\n  ÖNEMLİ: Kullanıcı açıkça başka bir belge ve madde numarası yazmadıysa `target_madde_id` "
                "YALNIZCA bu listedeki düzenlenebilir maddelerden seçilmelidir. Madde numarasını ezberden tahmin etme; "
                "listede uygun madde yoksa `target_madde_id = null` bırak.\n"
            )

        session_context_block = (
            f"MEVCUT OTURUM DURUMU:\n"
            f"- Açık Olan Aktif Madde ID (`aktif_madde_id`): {active_madde_id or 'null (Henüz madde karşılaştırması açılmadı)'}\n"
            f"{scoped_doc_block}"
            f"{candidate_block}"
            f"- Aktif Versiyon (`aktif_versiyon`): {active_version_label}\n"
            f"- Önceki Düzenleme Adımları:\n{history_text}\n\n"
            f"KULLANICININ YENİ MESAJI:\n\"{user_text.strip()}\"\n\n"
            "Yukarıdaki oturum durumunu ve kullanıcının yeni mesajını değerlendirerek "
            "`TurnIntentClassificationResult` şemasına uygun JSON çıktısını üret."
        )

        result = self.llm_client.generate_structured_output(
            system_prompt=MULTITURN_INTENT_SYSTEM_PROMPT,
            user_prompt=session_context_block,
            response_model=TurnIntentClassificationResult,
            max_retries=3,
            temperature=0.1,
            # Sınıflandırma + listeden seçim; düşünme kapalı (ölçümde ~25 sn yerine ~5 sn,
            # hedef ve karar aynı kaldı).
            thinking=thinking_for("hedef"),
        )

        # Hedef madde ID ve veritabanı erişim bayrağı tutarlılık kontrolü
        if result.turn_intent == SessionTurnIntentType.YENI_MADDE_AC_VE_DUZENLE:
            result.requires_db_retrieval = True
            if (
                not result.target_madde_id
                and result.target_mevzuat
                and result.target_madde_no
                and re.fullmatch(r"\d+", result.target_madde_no)
            ):
                result.target_madde_id = f"madde:{result.target_mevzuat}_m{result.target_madde_no}"
            if result.target_madde_id and not result.target_madde_id.startswith("madde:"):
                result.target_madde_id = f"madde:{result.target_madde_id.strip()}"
            # LLM'in ürettiği kimlik külliyatta yoksa (uydurma / yanlış biçim) None'a çekilir.
            # Orkestratör hedefi olmayan komutta kullanıcıya "hangi madde?" diye sorar.
            if (
                result.target_madde_id
                and self.valid_madde_ids
                and result.target_madde_id not in self.valid_madde_ids
            ):
                fallback_id = None
                if result.target_mevzuat and result.target_madde_no:
                    m_no = str(result.target_madde_no).strip().lower()
                    for kind in ("m", "gm", "em"):
                        cand = f"madde:{result.target_mevzuat}_{kind}{m_no}"
                        if cand in self.valid_madde_ids:
                            fallback_id = cand
                            break
                result.target_madde_id = fallback_id
            # Aday listesi verildiyse ve kullanıcı açık bir madde numarası yazmadıysa,
            # listede olmayan ya da kilitli bir hedef kabul edilmez -> orkestratör "hangi madde?" diye sorar.
            # Böylece yanlış madde sessizce düzenlenmez.
            if candidates and result.target_madde_id:
                allowed = {c["madde_id"] for c in candidates if not c.get("degistirilemez")}
                explicit_no = self._extract_explicit_madde_no(user_text.strip().lower())
                if result.target_madde_id not in allowed and not explicit_no:
                    result.target_madde_id = None
        elif result.turn_intent in {
            SessionTurnIntentType.AKTIF_TASLAGI_REVIZE_ET,
            SessionTurnIntentType.GERI_AL_UNDO,
            SessionTurnIntentType.DOMINO_ETKILENENLERE_GEC,
        }:
            result.requires_db_retrieval = False
            if active_madde_id:
                result.target_madde_id = active_madde_id
                if ":" in active_madde_id and "_m" in active_madde_id:
                    body = active_madde_id.split(":", 1)[1]
                    mev_code, m_no = body.rsplit("_m", 1)
                    result.target_mevzuat = result.target_mevzuat or mev_code
                    result.target_madde_no = result.target_madde_no or m_no

        self.last_diagnostics = dict(self.llm_client.last_call_metrics)
        return result

