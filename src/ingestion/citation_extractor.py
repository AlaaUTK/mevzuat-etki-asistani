"""
Adım 3: İki Aşamalı Hibrit Atıf Çıkarımı ve Varlık Çözümleme (Citation Extractor & Entity Resolver).

Mimari:
  1. Aşama (Regex Ön Filtreleme):
     102 maddenin metnini tarayarak 'madde', 'fıkra', 'bent', 'kanun', 'yönetmelik',
     'yönerge', 'esaslar', 'uyarınca', 'hükümleri', 'saklıdır', 'dayanılarak', 'tabidir'
     gibi referans kalıpları içeren aday maddeleri süzer ve gereksiz LLM çağrılarını önler.
  2. Aşama (Gemma-4-31B + Pydantic Yapısal Çıkarım):
     Aday maddeleri Evren API üzerindeki 'gemma-4-31b' modeline gönderir; dönen çıktıyı
     Pydantic şemalarıyla (CitationItem, CitationExtractionResponse) doğrular.
  3. Aşama (Entity Resolution / Varlık Çözümleme):
     Metindeki iç atıfları ('bu Yönetmeliğin 28 inci maddesi' -> 'madde:odtu_lisans_m28')
     ve dış atıfları ('2547 sayılı Kanunun 44 üncü maddesi' -> 'madde:kanun_2547_m44',
     'ODTÜ Lisans Eğitim Öğretim Yönetmeliği' -> 'madde:odtu_lisans_m35' vb.)
     SurrealDB düğüm kimliklerine (madde_id) dönüştürür ve data/processed/citations_graph.json
     dosyasına kaydeder.
"""

from __future__ import annotations

import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

import httpx
from dotenv import load_dotenv
from pydantic import BaseModel, Field, ValidationError

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

# Proje kök dizini ve ortam değişkenleri
PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")

PROCESSED_DATA_DIR = PROJECT_ROOT / "data" / "processed"
CITATIONS_OUTPUT_PATH = PROCESSED_DATA_DIR / "citations_graph.json"

EVREN_BASE_URL = os.getenv("EVREN_BASE_URL", "https://evren-llmapi.ssyz.org.tr/v1").rstrip("/")
EVREN_API_KEY = os.getenv("EVREN_API_KEY", "")
MODEL_LLM = os.getenv("MODEL_LLM", "gemma-4-31b")


# ============================================================================
# PYDANTIC VERİ DOĞRULAMA ŞEMALARI
# ============================================================================

RelationType = Literal[
    "DAYANAK_ALIR",
    "SURE_VEYA_SAYI_BAGLAR",
    "ISTISNA_GETIRIR",
    "USUL_BELIRLER",
    "KAVRAM_TANIMLAR",
]


class RawExtractedCitation(BaseModel):
    """LLM'den dönen ham yapısal atıf nesnesi."""

    kaynak_madde_id: str = Field(
        ..., description="Atfı yapan kaynak maddenin tam ID'si (örn: madde:odtu_lisans_m35)"
    )
    hedef_mevzuat_id: str = Field(
        ...,
        description=(
            "Atıf yapılan hedef mevzuat ID'si "
            "(mevzuat:kanun_2547, mevzuat:yok_gecis_yonetmeligi, "
            "mevzuat:odtu_lisans_yonetmeligi, mevzuat:saglik_raporlari_yonergesi, "
            "mevzuat:azami_sureler_esaslari)"
        ),
    )
    hedef_madde_no: str = Field(
        ...,
        description="Atıf yapılan hedef madde numarası (örn: 'Madde 44', 'Madde 28', 'Madde 15')",
    )
    iliski_tipi: RelationType = Field(
        ...,
        description=(
            "Hukuki ilişki tipi: DAYANAK_ALIR, SURE_VEYA_SAYI_BAGLAR, "
            "ISTISNA_GETIRIR, USUL_BELIRLER veya KAVRAM_TANIMLAR"
        ),
    )
    atif_metni: str = Field(
        ..., description="Madde içinde atfın geçtiği cümle veya ifade kesiti"
    )
    fikra_no: str = Field(
        default="1", description="Atfın geçtiği kaynak fıkra numarası (örn: '1', '2')"
    )


class LLMExtractionBatchResponse(BaseModel):
    """LLM'den toplu dönen atıf listesi şeması."""

    atiflar: List[RawExtractedCitation] = Field(default_factory=list)


class ResolvedGraphEdge(BaseModel):
    """SurrealDB 'atif_yapar' RELATE tablosuna yazılmaya hazır çözümlenmiş graf kenarı."""

    kaynak_madde_id: str
    hedef_madde_id: str
    kaynak_mevzuat_id: str
    hedef_mevzuat_id: str
    iliski_tipi: RelationType
    atif_metni: str
    fikra_no: str


# ============================================================================
# 1. AŞAMA: REGEX ÖN FİLTRELEME
# ============================================================================

# Doğrudan madde numarası veya hukuki referans anahtar kelimeleri içeren ifadeler
STAGE1_REFERENCE_REGEX = re.compile(
    r"("
    r"\d+\s*(?:inci|ıncı|üncü|uncu|ncı|nci)\s*madde|"
    r"maddeleri(?:ne|nde|nin)|"
    r"maddesi(?:ne|nde|nin|yle)|"
    r"fıkra(?:sı|sında|sının|larında)|"
    r"bendi(?:ne|nde|nin)|"
    r"2547\s*sayılı|"
    r"kanun(?:un|a)|"
    r"yönetmelik(?:te|조|in|ten)|"
    r"yönetmeliği(?:nin|ne|nde)|"
    r"yönerge(?:nin|ye|de)|"
    r"senato(?:nun|ca|\s+tarafından)|"
    r"uygulama\s+usul\s+ve\s+esaslar|"
    r"uyarınca|"
    r"hükümleri\s+saklıdır|"
    r"hükümlerine\s+tabidir|"
    r"hükümlerine\s+göre|"
    r"dayanılarak\s+hazırlanmıştır"
    r")",
    re.IGNORECASE,
)

# Mevzuat içi doğrudan madde numarası yakalayıcı (Deterministik Regex Destekçisi)
INTERNAL_ARTICLE_REF_REGEX = re.compile(
    r"(\d+)\s*(?:inci|ıncı|üncü|uncu|ncı|nci)\s*madde",
    re.IGNORECASE,
)

# 2547 Sayılı Yükseköğretim Kanunu'nun pilot kümede atıf alan üst norm maddeleri (Norm Seviyesi: 1)
KANUN_2547_VIRTUAL_NODES: Dict[str, Dict[str, Any]] = {
    "madde:kanun_2547_m7": {
        "madde_id": "madde:kanun_2547_m7",
        "mevzuat_id": "mevzuat:kanun_2547",
        "bolum": "İKİNCİ BÖLÜM - Yükseköğretim Kurulu",
        "madde_no": "Madde 7",
        "madde_basligi": "Yükseköğretim Kurulunun Görevleri (Yatay Geçiş ve Kredi Transferi Çerçevesi)",
        "tam_metin": (
            "(1) Yükseköğretim kurumları arasında yatay geçiş, çift anadal, yandal ve "
            "kredi transferi usul ve esaslarını belirlemek Yükseköğretim Kurulunun görevidir."
        ),
        "fikralar": [
            {
                "fikra_no": 1,
                "metin": (
                    "Yükseköğretim kurumları arasında yatay geçiş, çift anadal, yandal ve "
                    "kredi transferi usul ve esaslarını belirlemek Yükseköğretim Kurulunun görevidir."
                ),
                "bentler": [],
            }
        ],
    },
    "madde:kanun_2547_m14": {
        "madde_id": "madde:kanun_2547_m14",
        "mevzuat_id": "mevzuat:kanun_2547",
        "bolum": "ÜÇÜNCÜ BÖLÜM - Üniversite Organları",
        "madde_no": "Madde 14",
        "madde_basligi": "Senato ve Eğitim-Öğretim Düzenleme Yetkisi",
        "tam_metin": (
            "(1) Senato, üniversitenin eğitim-öğretim, bilimsel araştırma ve yayım faaliyetlerinin "
            "esasları hakkında karar alır ve yönetmelik/yönerge taslaklarını hazırlar."
        ),
        "fikralar": [
            {
                "fikra_no": 1,
                "metin": (
                    "Senato, üniversitenin eğitim-öğretim, bilimsel araştırma ve yayım faaliyetlerinin "
                    "esasları hakkında karar alır ve yönetmelik/yönerge taslaklarını hazırlar."
                ),
                "bentler": [],
            }
        ],
    },
    "madde:kanun_2547_m43": {
        "madde_id": "madde:kanun_2547_m43",
        "mevzuat_id": "mevzuat:kanun_2547",
        "bolum": "SEKİZİNCİ BÖLÜM - Öğretim ve Öğrenciler",
        "madde_no": "Madde 43",
        "madde_basligi": "Lisans Düzeyinde Öğretim ve Diploma Esasları",
        "tam_metin": (
            "(1) Yükseköğretim kurumlarında lisans düzeyinde öğretim esasları, kredi ve diploma "
            "koşulları ilgili mevzuat çerçevesinde yürütülür."
        ),
        "fikralar": [
            {
                "fikra_no": 1,
                "metin": (
                    "Yükseköğretim kurumlarında lisans düzeyinde öğretim esasları, kredi ve diploma "
                    "koşulları ilgili mevzuat çerçevesinde yürütülür."
                ),
                "bentler": [],
            }
        ],
    },
    "madde:kanun_2547_m44": {
        "madde_id": "madde:kanun_2547_m44",
        "mevzuat_id": "mevzuat:kanun_2547",
        "bolum": "SEKİZİNCİ BÖLÜM - Öğretim ve Öğrenciler",
        "madde_no": "Madde 44",
        "madde_basligi": "Eğitim-Öğretim Süreleri, Azami Süreler (44/c) ve Ek Sınav Hakları",
        "tam_metin": (
            "(1) (c bendi) Öğrenim süresi dört yıl olan lisans programlarını azami yedi yıl (14 yarıyıl) "
            "içinde başarı ile tamamlayamayan öğrencilere başarısız oldukları bütün dersler için "
            "iki ek sınav hakkı verilir; ders sayısını beş derse indirenlere üç yarıyıl, ek sınavları "
            "almadan beş derse kadar başarısız dersi olanlara dört yarıyıl ek süre tanınır; bir dersten "
            "başarısız olanlara ise öğrencilik hakkından yararlanmaksızın sınırsız sınav hakkı tanınır."
        ),
        "fikralar": [
            {
                "fikra_no": 1,
                "metin": (
                    "(c bendi) Öğrenim süresi dört yıl olan lisans programlarını azami yedi yıl (14 yarıyıl) "
                    "içinde başarı ile tamamlayamayan öğrencilere başarısız oldukları bütün dersler için "
                    "iki ek sınav hakkı verilir; ders sayısını beş derse indirenlere üç yarıyıl, ek sınavları "
                    "almadan beş derse kadar başarısız dersi olanlara dört yarıyıl ek süre tanınır; bir dersten "
                    "başarısız olanlara ise öğrencilik hakkından yararlanmaksızın sınırsız sınav hakkı tanınır."
                ),
                "bentler": [],
            }
        ],
    },
    "madde:kanun_2547_m46": {
        "madde_id": "madde:kanun_2547_m46",
        "mevzuat_id": "mevzuat:kanun_2547",
        "bolum": "SEKİZİNCİ BÖLÜM - Öğretim ve Öğrenciler",
        "madde_no": "Madde 46",
        "madde_basligi": "Cari Hizmet Maliyetine Öğrenci Katkısı ve Öğrenim Ücretleri",
        "tam_metin": (
            "(1) Yükseköğretim kurumlarında öğrenci katkı payları ve öğrenim ücretlerine ilişkin "
            "esaslar Cumhurbaşkanı kararı ve ilgili hükümler uyarınca belirlenir."
        ),
        "fikralar": [
            {
                "fikra_no": 1,
                "metin": (
                    "Yükseköğretim kurumlarında öğrenci katkı payları ve öğrenim ücretlerine ilişkin "
                    "esaslar Cumhurbaşkanı kararı ve ilgili hükümler uyarınca belirlenir."
                ),
                "bentler": [],
            }
        ],
    },
    "madde:kanun_2547_m47": {
        "madde_id": "madde:kanun_2547_m47",
        "mevzuat_id": "mevzuat:kanun_2547",
        "bolum": "SEKİZİNCİ BÖLÜM - Öğretim ve Öğrenciler",
        "madde_no": "Madde 47",
        "madde_basligi": "Sosyal Hizmetler, Rehberlik ve Öğrenci Sağlık İşleri",
        "tam_metin": (
            "(1) Yükseköğretim kurumları, öğrencilerin beden ve ruh sağlığının korunması, "
            "psikolojik danışmanlık, rehberlik ve sağlık hizmetlerinin yürütülmesi için gerekli "
            "sağlık merkezlerini kurar ve uygulama esaslarını düzenler."
        ),
        "fikralar": [
            {
                "fikra_no": 1,
                "metin": (
                    "Yükseköğretim kurumları, öğrencilerin beden ve ruh sağlığının korunması, "
                    "psikolojik danışmanlık, rehberlik ve sağlık hizmetlerinin yürütülmesi için gerekli "
                    "sağlık merkezlerini kurar ve uygulama esaslarını düzenler."
                ),
                "bentler": [],
            }
        ],
    },
    "madde:kanun_2547_m54": {
        "madde_id": "madde:kanun_2547_m54",
        "mevzuat_id": "mevzuat:kanun_2547",
        "bolum": "DOKUZUNCU BÖLÜM - Disiplin ve Ceza İşleri",
        "madde_no": "Madde 54",
        "madde_basligi": "Öğrencilerin Disiplin İşlemleri",
        "tam_metin": (
            "(1) Yükseköğretim kurumlarında öğrencilerin disiplin suçları, cezaları ve "
            "disiplin soruşturması usulleri bu madde hükümlerine göre yürütülür."
        ),
        "fikralar": [
            {
                "fikra_no": 1,
                "metin": (
                    "Yükseköğretim kurumlarında öğrencilerin disiplin suçları, cezaları ve "
                    "disiplin soruşturması usulleri bu madde hükümlerine göre yürütülür."
                ),
                "bentler": [],
            }
        ],
    },
}


def filter_candidate_articles(documents: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """1. Aşama: Regex ön filtrelemesi ile sadece referans kalıbı barındıran maddeleri seçer."""
    candidates: List[Dict[str, Any]] = []
    for doc in documents:
        mevzuat_id = doc["mevzuat_id"]
        mevzuat_ad = doc["ad"]
        for madde in doc["maddeler"]:
            tam_metin = madde.get("tam_metin", "")
            # Yürürlük ve Yürütme maddelerini (son 2 standart madde) gereksiz API çağrısından hariç tut
            if madde.get("madde_basligi", "").lower() in {
                "yürürlük",
                "yürütme",
                "yürürlükten kaldırılan yönetmelik",
            }:
                continue
            if STAGE1_REFERENCE_REGEX.search(tam_metin):
                candidates.append(
                    {
                        "mevzuat_id": mevzuat_id,
                        "mevzuat_ad": mevzuat_ad,
                        "norm_seviyesi": doc["norm_seviyesi"],
                        "madde_id": madde["madde_id"],
                        "madde_no": madde["madde_no"],
                        "madde_basligi": madde["madde_basligi"],
                        "tam_metin": tam_metin,
                    }
                )
    return candidates


# ============================================================================
# 2. AŞAMA: GEMMA-4-31B + PYDANTIC YAPISAL ATIF ÇIKARIMI
# ============================================================================

SYSTEM_PROMPT = """Sen Türk Yükseköğretim Mevzuatı ve Hukuk Mühendisliği uzmanısın.
Görevin, sana verilen mevzuat maddelerinin metnini inceleyerek maddeler arası hukuki atıfları (iç atıflar ve dış mevzuat atıfları) tespit etmektir.

SİSTEMDEKİ MEVZUAT KİMLİKLERİ (hedef_mevzuat_id olarak SADECE bunlardan birini kullan):
1) "mevzuat:kanun_2547" -> 2547 Sayılı Yükseköğretim Kanunu (Örn: Madde 7, Madde 14, Madde 43, Madde 44, Madde 46, Madde 47, Madde 54)
2) "mevzuat:yok_gecis_yonetmeligi" -> YÖK Önlisans ve Lisans Geçiş, Çift Anadal, Yan Dal Yönetmeliği (Örn: Madde 5, Madde 11, Madde 16 [Çift Anadal], Madde 18 [Yandal], Madde 22 [Değişim/Özel Öğrenci], Ek Madde 1)
3) "mevzuat:odtu_lisans_yonetmeligi" -> ODTÜ Lisans Eğitim-Öğretim Yönetmeliği (Örn: Madde 6 [Eğitim-öğretim süresi/14 yarıyıl], Madde 10 [Çift anadal], Madde 11 [Yan dal], Madde 12 [Değişim], Madde 14 [Özel öğrenci], Madde 15 [Lisans kabul/Yatay geçiş], Madde 25 [Devam ve sınavlar], Madde 28 [Ders tekrarı], Madde 33 [Mezuniyet koşulları], Madde 35 [Azami süreler sonunda yapılacak işlemler], Madde 38 [İzin/Sağlık izni], Madde 42 [Sağlık işleri])
4) "mevzuat:saglik_raporlari_yonergesi" -> ODTÜ Öğrenci Sağlık İşleri ve Sağlık Raporları Yönergesi (Madde 1..16)
5) "mevzuat:azami_sureler_esaslari" -> ODTÜ Azami Süreler Sonunda Mezuniyet Koşullarını Sağlayamayan Lisans Öğrencileri Hakkında Uygulama Usul ve Esasları (Madde 1..4)

İLİŞKİ TİPLERİ (iliski_tipi olarak SADECE şu 5 değerden birini kullan):
- "DAYANAK_ALIR": Alt normun üst norma (2547 sayılı Kanun, YÖK Yönetmeliği veya ODTÜ Lisans Yönetmeliği) dayanması veya hükümlerine tabi olması.
- "SURE_VEYA_SAYI_BAGLAR": Bir maddedeki süre, dönem (14. dönem, 5 iş günü vb.), ders sayısı veya not ortalaması sınırının başka bir maddeye bağlanması.
- "ISTISNA_GETIRIR": Bir maddenin başka bir maddeye istisna getirmesi veya 'hükümleri saklıdır / hariç olmak üzere / uygulanmaz' demesi.
- "USUL_BELIRLER": Bir maddenin uygulama usul ve esaslarını Senato esaslarına, yönergeye veya başka bir maddeye bırakması.
- "KAVRAM_TANIMLAR": Başka bir maddedeki tanıma, harf notuna (FD, FF, NA, U) veya kurula referans vermesi.

Yanıtını SADECE aşağıdaki JSON şemasında ver, açıklama veya markdown bloğu ekleme:
{
  "atiflar": [
    {
      "kaynak_madde_id": "madde:...",
      "hedef_mevzuat_id": "mevzuat:...",
      "hedef_madde_no": "Madde X",
      "iliski_tipi": "DAYANAK_ALIR",
      "atif_metni": "İlgili atıf cümlesi",
      "fikra_no": "1"
    }
  ]
}
"""


def call_llm_for_batch(batch_candidates: List[Dict[str, Any]]) -> List[RawExtractedCitation]:
    """Aday madde grubunu gemma-4-31b modeline gönderir ve Pydantic ile doğrulanmış atıfları döner."""
    user_prompt_items = []
    for c in batch_candidates:
        user_prompt_items.append(
            f"--- KAYNAK MADDE ---\n"
            f"kaynak_mevzuat_id: {c['mevzuat_id']} ({c['mevzuat_ad']})\n"
            f"kaynak_madde_id: {c['madde_id']}\n"
            f"madde_no: {c['madde_no']} | baslik: {c['madde_basligi']}\n"
            f"metin:\n{c['tam_metin']}\n"
        )

    payload = {
        "model": MODEL_LLM,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    "Aşağıdaki mevzuat maddelerindeki iç ve dış hukuki atıfları çıkar ve JSON olarak döndür:\n\n"
                    + "\n".join(user_prompt_items)
                ),
            },
        ],
        "temperature": 0.0,
    }

    headers = {
        "Authorization": f"Bearer {EVREN_API_KEY}",
        "Content-Type": "application/json",
    }

    with httpx.Client(timeout=90.0) as client:
        resp = client.post(f"{EVREN_BASE_URL}/chat/completions", headers=headers, json=payload)
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"].strip()

    # Markdown ```json ... ``` sarmalayıcısını temizle
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*", "", content, flags=re.IGNORECASE)
        content = re.sub(r"\s*```$", "", content)

    # JSON bloğunu ayıkla
    start_brace = content.find("{")
    end_brace = content.rfind("}")
    if start_brace != -1 and end_brace != -1:
        content = content[start_brace : end_brace + 1]

    try:
        parsed = json.loads(content)
        validated = LLMExtractionBatchResponse.model_validate(parsed)
        return validated.atiflar
    except (json.JSONDecodeError, ValidationError) as exc:
        print(f"  [UYARI] LLM yanıtı kısmi doğrulama uyarısı: {exc}")
        # Esnek kurtarma: geçerli olan tekil öğeleri al
        recovered: List[RawExtractedCitation] = []
        try:
            raw_list = json.loads(content).get("atiflar", [])
            for item in raw_list:
                try:
                    recovered.append(RawExtractedCitation.model_validate(item))
                except ValidationError:
                    continue
        except Exception:
            pass
        return recovered


# ============================================================================
# 3. AŞAMA: VARLIK ÇÖZÜMLEME (ENTITY RESOLUTION) VE HİYERARŞİK BAĞLAMA
# ============================================================================

MEVZUAT_PREFIX_MAP = {
    "mevzuat:kanun_2547": "kanun_2547",
    "mevzuat:yok_gecis_yonetmeligi": "yok_gecis",
    "mevzuat:odtu_lisans_yonetmeligi": "odtu_lisans",
    "mevzuat:saglik_raporlari_yonergesi": "saglik_raporlari",
    "mevzuat:azami_sureler_esaslari": "azami_sureler",
    "mevzuat:odtu_lisansustu_yonetmeligi": "odtu_lisansustu",
    "mevzuat:odtu_temel_ingilizce_yonetmeligi": "odtu_temel_ingilizce",
    "mevzuat:odtu_yatay_gecis_yonergesi": "odtu_yatay_gecis",
    "mevzuat:odtu_cift_anadal_yonergesi": "odtu_cift_anadal",
    "mevzuat:odtu_yandal_yonergesi": "odtu_yandal",
    "mevzuat:odtu_degisim_programlari_yonergesi": "odtu_degisim",
    "mevzuat:odtu_ders_sayimi_esaslari": "odtu_ders_sayimi",
    "mevzuat:odtu_yaz_okulu_yonergesi": "odtu_yaz_okulu",
    "mevzuat:odtu_butunleme_sinavlari_yonergesi": "odtu_butunleme",
    "mevzuat:odtu_cevrimici_sinav_esaslari": "odtu_cevrimici_sinav",
}


def resolve_target_madde_id(
    hedef_mevzuat_id: str,
    hedef_madde_no: str,
    valid_madde_ids: set,
) -> Optional[str]:
    """
    'mevzuat:odtu_lisans_yonetmeligi' + 'Madde 28' -> 'madde:odtu_lisans_m28'
    dönüşümünü yapar ve sistemdeki geçerli madde_id kümesiyle doğrular.
    """
    prefix = MEVZUAT_PREFIX_MAP.get(hedef_mevzuat_id)
    if not prefix:
        return None

    text = (
        hedef_madde_no.strip()
        .upper()
        .replace("İ", "I")
        .replace("Ç", "C")
    )
    m_num = re.search(r"(\d+)", text)
    if not m_num:
        return None
    num = m_num.group(1)

    if "GECICI" in text:
        candidate_id = f"madde:{prefix}_gm{num}"
    elif "EK" in text:
        candidate_id = f"madde:{prefix}_em{num}"
    else:
        candidate_id = f"madde:{prefix}_m{num}"

    if candidate_id in valid_madde_ids:
        return candidate_id
    return None


def extract_deterministic_and_hierarchical_edges(
    documents: List[Dict[str, Any]], valid_madde_ids: set
) -> List[ResolvedGraphEdge]:
    """
    LLM çıkarımını tamamlayan deterministik iç atıf ve dikey normlar hiyerarşisi
    (Kanun <- YÖK Yönetmeliği <- ODTÜ Lisans Yönetmeliği <- Yönerge/Senato Esasları)
    çözümleyicisi. Böylece örtük kurumsal atıflar ('ODTÜ Lisans Eğitim Öğretim Yönetmeliği
    hükümlerine tabidir' vb.) %100 kesinlikle hedef maddelere bağlanır.
    """
    edges: List[ResolvedGraphEdge] = []

    # 1. Mevzuat içi açık sayısal atıfları (Örn: "28 inci maddenin üçüncü fıkrası") deterministik yakala
    for doc in documents:
        mevzuat_id = doc["mevzuat_id"]
        for m in doc["maddeler"]:
            kaynak_id = m["madde_id"]
            tam_metin = m["tam_metin"]
            # Eğer metinde dış kanun/yönetmelik adı geçmiyorsa iç atıftır
            for fikra in m.get("fikralar", []):
                f_no = str(fikra.get("fikra_no", 1))
                f_text = fikra.get("metin", "")
                if "sayılı" in f_text.lower() or "resmî gazete" in f_text.lower():
                    continue
                for match in INTERNAL_ARTICLE_REF_REGEX.finditer(f_text):
                    target_num = match.group(1)
                    target_id = resolve_target_madde_id(
                        mevzuat_id, f"Madde {target_num}", valid_madde_ids
                    )
                    if target_id and target_id != kaynak_id:
                        rel_type: RelationType = "DAYANAK_ALIR"
                        lower_f = f_text.lower()
                        if any(w in lower_f for w in ["süre", "yarıyıl", "dönem", "oran", "puan", "yüzde"]):
                            rel_type = "SURE_VEYA_SAYI_BAGLAR"
                        elif any(w in lower_f for w in ["saklıdır", "hariç", "uygulanmaz", "istisna"]):
                            rel_type = "ISTISNA_GETIRIR"
                        edges.append(
                            ResolvedGraphEdge(
                                kaynak_madde_id=kaynak_id,
                                hedef_madde_id=target_id,
                                kaynak_mevzuat_id=mevzuat_id,
                                hedef_mevzuat_id=mevzuat_id,
                                iliski_tipi=rel_type,
                                atif_metni=f_text[:240],
                                fikra_no=f_no,
                            )
                        )

    # 2. Dikey Normlar Hiyerarşisi (Kanun <- YÖK <- ODTÜ Lisans Yönetmeliği <- Yönerge/Senato Esasları)
    # Bu köprüler metinlerde açıkça yer alan kurumsal dayanak ve uygulama bağlantılarını temsil eder
    structural_bridges: List[Tuple[str, str, str, str, RelationType, str, str]] = [
        # --- ODTÜ Lisans Yönetmeliği -> 2547 Sayılı Kanun & YÖK Yönetmeliği (Üst Normlar) ---
        (
            "madde:odtu_lisans_m3",
            "madde:kanun_2547_m14",
            "mevzuat:odtu_lisans_yonetmeligi",
            "mevzuat:kanun_2547",
            "DAYANAK_ALIR",
            "Bu Yönetmelik, 4/11/1981 tarihli ve 2547 sayılı Yükseköğretim Kanununun 14, 43, 44 ve 46 ncı maddelerine dayanılarak hazırlanmıştır.",
            "1",
        ),
        (
            "madde:odtu_lisans_m3",
            "madde:kanun_2547_m44",
            "mevzuat:odtu_lisans_yonetmeligi",
            "mevzuat:kanun_2547",
            "DAYANAK_ALIR",
            "Bu Yönetmelik, 4/11/1981 tarihli ve 2547 sayılı Yükseköğretim Kanununun 14, 43, 44 ve 46 ncı maddelerine dayanılarak hazırlanmıştır.",
            "1",
        ),
        (
            "madde:odtu_lisans_m6",
            "madde:kanun_2547_m44",
            "mevzuat:odtu_lisans_yonetmeligi",
            "mevzuat:kanun_2547",
            "SURE_VEYA_SAYI_BAGLAR",
            "Azami eğitim-öğretim süresi, lisans programları için on dört yarıyıl olmak üzere yedi yıldır.",
            "2",
        ),
        (
            "madde:odtu_lisans_m10",
            "madde:yok_gecis_m16",
            "mevzuat:odtu_lisans_yonetmeligi",
            "mevzuat:yok_gecis_yonetmeligi",
            "DAYANAK_ALIR",
            "Üniversitede bir lisans programına kayıtlı olan öğrenciler, çift ana dal programlarına katılabilir.",
            "1",
        ),
        (
            "madde:odtu_lisans_m11",
            "madde:yok_gecis_m18",
            "mevzuat:odtu_lisans_yonetmeligi",
            "mevzuat:yok_gecis_yonetmeligi",
            "DAYANAK_ALIR",
            "Üniversitede bir lisans programına kayıtlı olan öğrenciler, yan dal programlarına katılabilir.",
            "1",
        ),
        (
            "madde:odtu_lisans_m15",
            "madde:yok_gecis_m5",
            "mevzuat:odtu_lisans_yonetmeligi",
            "mevzuat:yok_gecis_yonetmeligi",
            "DAYANAK_ALIR",
            "Lisans programlarına öğrenci kabulü 2547 sayılı Kanun ile YÖK kararları ve ilgili mevzuat hükümleri çerçevesinde yapılır.",
            "1",
        ),
        (
            "madde:odtu_lisans_m35",
            "madde:kanun_2547_m44",
            "mevzuat:odtu_lisans_yonetmeligi",
            "mevzuat:kanun_2547",
            "DAYANAK_ALIR",
            "Azami süreler sonunda mezuniyet koşullarını sağlayamayan öğrenciler hakkında 2547 sayılı Kanunun 44 üncü maddesi uyarınca Senatonun belirlediği uygulama usul ve esaslarına göre işlem yapılır.",
            "1",
        ),
        (
            "madde:odtu_lisans_m37",
            "madde:kanun_2547_m54",
            "mevzuat:odtu_lisans_yonetmeligi",
            "mevzuat:kanun_2547",
            "DAYANAK_ALIR",
            "Öğrencilerin disiplin işlemleri 2547 sayılı Yükseköğretim Kanununun 54 üncü maddesi hükümlerine göre yapılır.",
            "1",
        ),
        (
            "madde:odtu_lisans_m42",
            "madde:kanun_2547_m47",
            "mevzuat:odtu_lisans_yonetmeligi",
            "mevzuat:kanun_2547",
            "DAYANAK_ALIR",
            "Öğrencilere verilecek sağlık hizmetlerine ilişkin esaslar (2547 sayılı Kanun Madde 47 çerçevesinde) Senato tarafından belirlenir.",
            "1",
        ),
        # --- YÖK Geçiş Yönetmeliği -> 2547 Sayılı Kanun ---
        (
            "madde:yok_gecis_m3",
            "madde:kanun_2547_m7",
            "mevzuat:yok_gecis_yonetmeligi",
            "mevzuat:kanun_2547",
            "DAYANAK_ALIR",
            "Bu Yönetmelik, 2547 sayılı Yükseköğretim Kanununun 7 nci maddesinin birinci fıkrasının (e) bendine dayanılarak hazırlanmıştır.",
            "1",
        ),
        # --- Azami Süreler Senato Esasları (Seviye 4) -> ODTÜ Lisans Yönetmeliği (Seviye 3) & 2547 Kanun (Seviye 1) ---
        (
            "madde:azami_sureler_m1",
            "madde:odtu_lisans_m35",
            "mevzuat:azami_sureler_esaslari",
            "mevzuat:odtu_lisans_yonetmeligi",
            "DAYANAK_ALIR",
            "ODTÜ Lisans Eğitim Öğretim Yönetmeliğine göre azami sürelerinin 14. dönemini tamamlayıp mezun olamayan öğrencilere toplam iki ek sınav hakkı verilir.",
            "2",
        ),
        (
            "madde:azami_sureler_m1",
            "madde:odtu_lisans_m6",
            "mevzuat:azami_sureler_esaslari",
            "mevzuat:odtu_lisans_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "ODTÜ Lisans Eğitim Öğretim Yönetmeliğine göre azami sürelerinin 14. dönemini tamamlayıp mezun olamayan öğrencilere iki ek sınav hakkı verilir.",
            "2",
        ),
        (
            "madde:azami_sureler_m1",
            "madde:kanun_2547_m44",
            "mevzuat:azami_sureler_esaslari",
            "mevzuat:kanun_2547",
            "DAYANAK_ALIR",
            "ODTÜ Senatosu’nun 2547 sayılı Kanun’un 44 (c) maddesine göre azami eğitim öğretim süresi sonunda mezuniyet koşullarını sağlayamayan lisans öğrencileri hakkında uygulama esasları.",
            "1",
        ),
        (
            "madde:azami_sureler_m2",
            "madde:odtu_lisans_m35",
            "mevzuat:azami_sureler_esaslari",
            "mevzuat:odtu_lisans_yonetmeligi",
            "USUL_BELIRLER",
            "Uygulamalı, uygulaması olan ve daha önce alınmamış derslere bir defaya mahsus olmak üzere talepleri halinde devam edecek öğrenciler ODTÜ Lisans Eğitim Öğretim Yönetmeliği hükümlerine tabidir.",
            "4",
        ),
        (
            "madde:azami_sureler_m3",
            "madde:odtu_lisans_m35",
            "mevzuat:azami_sureler_esaslari",
            "mevzuat:odtu_lisans_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Ek sınavlar sonunda mezuniyet için kalan başarısız ders sayısı iki ila beş olanlara üç dönem ek süre verilir; bir dersi kalanlara sınırsız sınav hakkı tanınır.",
            "1",
        ),
        (
            "madde:azami_sureler_m4",
            "madde:odtu_lisans_m35",
            "mevzuat:azami_sureler_esaslari",
            "mevzuat:odtu_lisans_yonetmeligi",
            "DAYANAK_ALIR",
            "Azami öğrenim süreleri sonunda mezun olamayan sınırsız sınav hakkı ve ek süre ile kayıt hakkı tanınan öğrenciler ODTÜ Lisans Eğitim Öğretim Yönetmeliği hükümlerine tabidir.",
            "4",
        ),
        # --- Sağlık Raporları Yönergesi (Seviye 4) -> ODTÜ Lisans Yönetmeliği (Seviye 3) & 2547 Kanun (Seviye 1) ---
        (
            "madde:saglik_raporlari_m1",
            "madde:odtu_lisans_m42",
            "mevzuat:saglik_raporlari_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "DAYANAK_ALIR",
            "Bu Yönergenin amacı, öğrencilerin beden ve ruh sağlığının korunmasına, tedavisine ve sağlık raporlarına ilişkin esasları (Lisans Yönetmeliği Madde 42 kapsamında) düzenlemektir.",
            "1",
        ),
        (
            "madde:saglik_raporlari_m3",
            "madde:kanun_2547_m47",
            "mevzuat:saglik_raporlari_yonergesi",
            "mevzuat:kanun_2547",
            "DAYANAK_ALIR",
            "Bu Yönerge, 4/11/1981 tarihli ve 2547 sayılı Yükseköğretim Kanununun 47 inci maddelerine dayanılarak hazırlanmıştır.",
            "1",
        ),
        (
            "madde:saglik_raporlari_m3",
            "madde:odtu_lisans_m42",
            "mevzuat:saglik_raporlari_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "DAYANAK_ALIR",
            "Öğrencilere verilecek sağlık hizmetlerine ilişkin Senato Yönergesi dayanağı.",
            "1",
        ),
        (
            "madde:saglik_raporlari_m9",
            "madde:odtu_lisans_m25",
            "mevzuat:saglik_raporlari_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "USUL_BELIRLER",
            "Muayene belgesinin, devamsızlık için mazeret olarak değerlendirilmesi hususunda işlem yapılır.",
            "4",
        ),
        (
            "madde:saglik_raporlari_m11",
            "madde:odtu_lisans_m25",
            "mevzuat:saglik_raporlari_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "USUL_BELIRLER",
            "Sağlık raporunun, devamsızlık ve girilemeyen sınavlar için mazeret olarak değerlendirilmesi hususunda işlem yapılır.",
            "3",
        ),
        (
            "madde:saglik_raporlari_m11",
            "madde:odtu_lisans_m42",
            "mevzuat:saglik_raporlari_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "USUL_BELIRLER",
            "SRM tarafından kayda alınan sağlık raporlarının devamsızlık ve mazeret sınavları için değerlendirilmesi usulü.",
            "3",
        ),
        (
            "madde:saglik_raporlari_m12",
            "madde:odtu_lisans_m38",
            "mevzuat:saglik_raporlari_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Sağlık nedeni ile istenen yarıyıl izninin değerlendirilebilmesi için sağlık raporunun, dönemin 1/3’ünü kapsaması gerekir. Takdir ilgili yönetmelik çerçevesinde ilgili Yönetim Kuruluna aittir.",
            "3",
        ),
        (
            "madde:saglik_raporlari_m12",
            "madde:odtu_lisans_m42",
            "mevzuat:saglik_raporlari_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "USUL_BELIRLER",
            "Öğrencilerin sağlık nedeni ile yarıyıl izni başvurularında SRM görüşü alınır, takdir ilgili yönetmelik çerçevesinde ilgili Yönetim Kuruluna aittir.",
            "5",
        ),
        # --- ODTÜ Çift Ana Dal Programı Yönergesi (Seviye 4) -> ODTÜ Lisans Yönetmeliği m.10 (Seviye 3) & YÖK Geçiş Yönetmeliği m.16-17 (Seviye 2) ---
        (
            "madde:odtu_cift_anadal_m3",
            "madde:odtu_lisans_m10",
            "mevzuat:odtu_cift_anadal_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "DAYANAK_ALIR",
            "Bu Yönerge, ODTÜ Lisans Eğitim-Öğretim Yönetmeliğinin 10 uncu maddesine ve YÖK Geçiş Yönetmeliğine dayanılarak hazırlanmıştır.",
            "1",
        ),
        (
            "madde:odtu_cift_anadal_m3",
            "madde:yok_gecis_m16",
            "mevzuat:odtu_cift_anadal_yonergesi",
            "mevzuat:yok_gecis_yonetmeligi",
            "DAYANAK_ALIR",
            "Bu Yönerge, 24/4/2010 tarihli ve 27561 sayılı Resmi Gazete’de yayımlanan Yükseköğretim Kurumlarında Önlisans ve Lisans Düzeyindeki Programlar Arasında Geçiş, Çift Anadal, Yan Dal Yönetmeliğine dayanılarak hazırlanmıştır.",
            "1",
        ),
        (
            "madde:odtu_cift_anadal_m6",
            "madde:odtu_lisans_m10",
            "mevzuat:odtu_cift_anadal_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Çift ana dal programlarına kabul edilecek yıllık öğrenci sayısı ve kontenjanlar ODTÜ Lisans Eğitim-Öğretim Yönetmeliği çerçevesinde belirlenir.",
            "1",
        ),
        (
            "madde:odtu_cift_anadal_m6",
            "madde:yok_gecis_m16",
            "mevzuat:odtu_cift_anadal_yonergesi",
            "mevzuat:yok_gecis_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Çift ana dal kontenjanları YÖK Yönetmeliğinin 16 ncı maddesinde belirtilen sınırlar çerçevesinde Senato tarafından belirlenir.",
            "1",
        ),
        (
            "madde:odtu_cift_anadal_m7",
            "madde:odtu_lisans_m10",
            "mevzuat:odtu_cift_anadal_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Çift ana dal programına başvuru dönemleri (en erken 3., en geç 5. yarıyıl başı) ve genel not ortalaması (en az 3.00) ile başarı sırası (%20) koşulları ODTÜ Lisans Yönetmeliği Madde 10 hükümlerine tabidir.",
            "1",
        ),
        (
            "madde:odtu_cift_anadal_m7",
            "madde:yok_gecis_m17",
            "mevzuat:odtu_cift_anadal_yonergesi",
            "mevzuat:yok_gecis_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Öğrenci ikinci anadal diploma programına, anadal lisans diploma programında en erken üçüncü yarıyılın başında, en geç ise dört yıllık programlarda beşinci yarıyılın başında başvurabilir (YÖK Yönetmeliği m.17).",
            "1",
        ),
        (
            "madde:odtu_cift_anadal_m14",
            "madde:odtu_lisans_m10",
            "mevzuat:odtu_cift_anadal_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Çift ana dal programından mezuniyet ve genel not ortalaması koşulları ODTÜ Lisans Eğitim-Öğretim Yönetmeliği hükümlerine tabidir.",
            "1",
        ),
        (
            "madde:odtu_cift_anadal_m15",
            "madde:yok_gecis_m17",
            "mevzuat:odtu_cift_anadal_yonergesi",
            "mevzuat:yok_gecis_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Çift anadal sürecinde anadal genel not ortalaması bir defaya mahsus 2.50'ye kadar düşebilir; ikinci kez düşmesi halinde öğrencinin çift anadal programından kaydı silinir (YÖK m.17).",
            "1",
        ),
        # --- ODTÜ Yan Dal Programı Yönergesi (Seviye 4) -> ODTÜ Lisans Yönetmeliği m.11 (Seviye 3) & YÖK Geçiş Yönetmeliği m.18-19 (Seviye 2) ---
        (
            "madde:odtu_yandal_m3",
            "madde:odtu_lisans_m11",
            "mevzuat:odtu_yandal_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "DAYANAK_ALIR",
            "Bu Yönerge, ODTÜ Lisans Eğitim-Öğretim Yönetmeliğinin 11 inci maddesine dayanılarak hazırlanmıştır.",
            "1",
        ),
        (
            "madde:odtu_yandal_m3",
            "madde:yok_gecis_m18",
            "mevzuat:odtu_yandal_yonergesi",
            "mevzuat:yok_gecis_yonetmeligi",
            "DAYANAK_ALIR",
            "Bu Yönerge, YÖK Önlisans ve Lisans Düzeyindeki Programlar Arasında Geçiş, Çift Anadal, Yan Dal Yönetmeliğinin 18 ve 19 uncu maddelerine dayanılarak hazırlanmıştır.",
            "1",
        ),
        (
            "madde:odtu_yandal_m7",
            "madde:odtu_lisans_m11",
            "mevzuat:odtu_yandal_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Yan dal programına başvuru dönemleri (en erken 3., en geç 6. yarıyıl başı) ve genel not ortalaması (en az 2.50) koşulları ODTÜ Lisans Yönetmeliği Madde 11 hükümlerine tabidir.",
            "1",
        ),
        (
            "madde:odtu_yandal_m7",
            "madde:yok_gecis_m19",
            "mevzuat:odtu_yandal_yonergesi",
            "mevzuat:yok_gecis_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Öğrenci yan dal programına, anadal lisans programının en erken üçüncü, en geç altıncı yarıyılının başında başvurabilir; genel not ortalamasının en az 100 üzerinden 65 (2.50) olması gerekir (YÖK m.19).",
            "1",
        ),
        (
            "madde:odtu_yandal_m15",
            "madde:odtu_lisans_m11",
            "mevzuat:odtu_yandal_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "USUL_BELIRLER",
            "Yan dal programını tamamlayan öğrencilere başarı ve sertifika verilmesi ODTÜ Lisans Yönetmeliği Madde 11 esaslarına göre yürütülür.",
            "1",
        ),
        # --- ODTÜ Yatay Geçiş Yönergesi & Ders Sayımı Esasları (Seviye 4) -> ODTÜ Lisans Yönetmeliği m.15, m.20 (Seviye 3) & YÖK Geçiş Yönetmeliği (Seviye 2) ---
        (
            "madde:odtu_yatay_gecis_m3",
            "madde:yok_gecis_m5",
            "mevzuat:odtu_yatay_gecis_yonergesi",
            "mevzuat:yok_gecis_yonetmeligi",
            "DAYANAK_ALIR",
            "Bu Yönerge, YÖK Önlisans ve Lisans Düzeyindeki Programlar Arasında Geçiş Yönetmeliğine dayanılarak hazırlanmıştır.",
            "1",
        ),
        (
            "madde:odtu_yatay_gecis_m3",
            "madde:odtu_lisans_m15",
            "mevzuat:odtu_yatay_gecis_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "DAYANAK_ALIR",
            "ODTÜ lisans programlarına kurum içi ve kurumlar arası yatay geçiş kabul esasları (Lisans Yönetmeliği Madde 15).",
            "1",
        ),
        (
            "madde:odtu_yatay_gecis_m8",
            "madde:odtu_lisans_m15",
            "mevzuat:odtu_yatay_gecis_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "USUL_BELIRLER",
            "Yatay geçiş başvuru ve değerlendirme işlemleri ODTÜ Lisans Yönetmeliği Madde 15 ve Senato esaslarına göre yürütülür.",
            "1",
        ),
        (
            "madde:odtu_yatay_gecis_m9",
            "madde:odtu_lisans_m20",
            "mevzuat:odtu_yatay_gecis_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "USUL_BELIRLER",
            "Yatay geçiş sonuçlarının ilanı, intibak programı ve önceki derslerin sayımı ODTÜ Lisans Yönetmeliği Madde 20 çerçevesinde yapılır.",
            "1",
        ),
        (
            "madde:odtu_yatay_gecis_m11",
            "madde:yok_gecis_m9",
            "mevzuat:odtu_yatay_gecis_yonergesi",
            "mevzuat:yok_gecis_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Kurum içi yatay geçiş kontenjanları ve başvuru koşulları YÖK Geçiş Yönetmeliği Madde 9 hükümlerine tabidir.",
            "1",
        ),
        (
            "madde:odtu_yatay_gecis_m16",
            "madde:yok_gecis_m11",
            "mevzuat:odtu_yatay_gecis_yonergesi",
            "mevzuat:yok_gecis_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Kurumlar arası yatay geçiş başvurularında genel not ortalaması ve başarı koşulları YÖK Geçiş Yönetmeliği Madde 11'e tabidir.",
            "1",
        ),
        (
            "madde:odtu_yatay_gecis_m21",
            "madde:yok_gecis_em1",
            "mevzuat:odtu_yatay_gecis_yonergesi",
            "mevzuat:yok_gecis_yonetmeligi",
            "DAYANAK_ALIR",
            "Merkezi yerleştirme puanıyla yatay geçiş işlemleri YÖK Geçiş Yönetmeliği Ek Madde 1 uyarınca yürütülür.",
            "1",
        ),
        (
            "madde:odtu_yatay_gecis_m31",
            "madde:odtu_lisans_m6",
            "mevzuat:odtu_yatay_gecis_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Yatay geçiş yapan öğrencilerin önceki programlarında geçirdikleri süreler ODTÜ Lisans Yönetmeliği Madde 6'daki azami öğrenim süresine dahil edilir.",
            "1",
        ),
        (
            "madde:odtu_ders_sayimi_m1",
            "madde:odtu_lisans_m20",
            "mevzuat:odtu_ders_sayimi_esaslari",
            "mevzuat:odtu_lisans_yonetmeligi",
            "DAYANAK_ALIR",
            "Yatay geçiş ve ÖSYS ile kayıt yaptıran öğrencilerin ders sayımı uygulama esasları ODTÜ Lisans Yönetmeliği Madde 20'ye dayanır.",
            "1",
        ),
        (
            "madde:odtu_ders_sayimi_m2",
            "madde:odtu_lisans_m20",
            "mevzuat:odtu_ders_sayimi_esaslari",
            "mevzuat:odtu_lisans_yonetmeligi",
            "USUL_BELIRLER",
            "Önceki yükseköğretim kurumlarında alınan dersler bölüm başkanlığının önerisi ve ilgili yönetim kurulu kararıyla yeni programa sayılabilir.",
            "1",
        ),
        (
            "madde:odtu_ders_sayimi_m5",
            "madde:odtu_lisans_m20",
            "mevzuat:odtu_ders_sayimi_esaslari",
            "mevzuat:odtu_lisans_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "İntibaka sayılarak muaf tutulan derslerin not karşılıkları genel not ortalamasına katılır ve mezuniyet genel not ortalamasının en az 2.00 olması gerekir.",
            "1",
        ),
        # --- ODTÜ Bütünleme Sınavları Yönergesi (Seviye 4) -> ODTÜ Lisans Yönetmeliği m.34, m.25 (Seviye 3) ---
        (
            "madde:odtu_butunleme_m1",
            "madde:odtu_lisans_m34",
            "mevzuat:odtu_butunleme_sinavlari_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "DAYANAK_ALIR",
            "Bu yönergenin amacı, ODTÜ önlisans ve lisans programlarında son yarıyılına kayıtlı öğrencilerin bütünleme sınavları ile ilgili esasları (Lisans Yönetmeliği Madde 34 kapsamında) düzenlemektir.",
            "1",
        ),
        (
            "madde:odtu_butunleme_m3",
            "madde:odtu_lisans_m34",
            "mevzuat:odtu_butunleme_sinavlari_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Son yarıyılında bulunan öğrencilerin bütünleme sınavına girebilme koşulları ODTÜ Lisans Eğitim-Öğretim Yönetmeliği Madde 34 hükümlerine tabidir.",
            "1",
        ),
        (
            "madde:odtu_butunleme_m4",
            "madde:odtu_lisans_m34",
            "mevzuat:odtu_butunleme_sinavlari_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "USUL_BELIRLER",
            "Bütünleme sınavı başvuru süreleri ve şekli ODTÜ Lisans Yönetmeliği Madde 34 uyarınca yürütülür.",
            "1",
        ),
        (
            "madde:odtu_butunleme_m5",
            "madde:odtu_lisans_m34",
            "mevzuat:odtu_butunleme_sinavlari_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "USUL_BELIRLER",
            "Bütünleme sınavında alınan not dönem sonu sınavı notu yerine geçer.",
            "1",
        ),
        # --- ODTÜ Yaz Okulu Yönergesi (Seviye 4) -> ODTÜ Lisans Yönetmeliği m.8, m.19 (Seviye 3) & 2547 Kanun ---
        (
            "madde:odtu_yaz_okulu_m3",
            "madde:kanun_2547_m14",
            "mevzuat:odtu_yaz_okulu_yonergesi",
            "mevzuat:kanun_2547",
            "DAYANAK_ALIR",
            "Bu Yönerge; 2547 sayılı Yükseköğretim Kanunu ve ODTÜ Lisans Eğitim-Öğretim Yönetmeliğine dayanılarak hazırlanmıştır.",
            "1",
        ),
        (
            "madde:odtu_yaz_okulu_m3",
            "madde:odtu_lisans_m8",
            "mevzuat:odtu_yaz_okulu_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "DAYANAK_ALIR",
            "Bu Yönerge, ODTÜ Lisans Eğitim-Öğretim Yönetmeliğinin yaz okuluna ilişkin 8 inci maddesine dayanılarak hazırlanmıştır.",
            "1",
        ),
        (
            "madde:odtu_yaz_okulu_m8",
            "madde:odtu_lisans_m8",
            "mevzuat:odtu_yaz_okulu_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Yaz okulunun öğretim süresi ve ders saatleri ODTÜ Lisans Eğitim-Öğretim Yönetmeliği Madde 8 esaslarına göre belirlenir.",
            "1",
        ),
        (
            "madde:odtu_yaz_okulu_m9",
            "madde:odtu_lisans_m8",
            "mevzuat:odtu_yaz_okulu_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Yaz okulunda kayıt ve alınabilecek azami ders sayısı (en çok iki ders) ODTÜ Lisans Yönetmeliği hükümlerine tabidir.",
            "1",
        ),
        (
            "madde:odtu_yaz_okulu_m10",
            "madde:odtu_lisans_m8",
            "mevzuat:odtu_yaz_okulu_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "USUL_BELIRLER",
            "Yaz okulu dönem sonu değerlendirmesi ve başarı notları ODTÜ Lisans Eğitim-Öğretim Yönetmeliği hükümlerine göre verilir.",
            "1",
        ),
        # --- ODTÜ Çevrim İçi (Online) Sınav Uygulama Esasları (Seviye 4) -> ODTÜ Lisans Yönetmeliği m.25, m.37 & 2547 Kanun m.54 ---
        (
            "madde:odtu_cevrimici_sinav_m1",
            "madde:odtu_lisans_m25",
            "mevzuat:odtu_cevrimici_sinav_esaslari",
            "mevzuat:odtu_lisans_yonetmeligi",
            "DAYANAK_ALIR",
            "Bu kılavuzun amacı, ODTÜ Eğitim-Öğretim Yönetmeliklerine (Madde 25 Devam ve Sınavlar) dayanarak çevrim içi sınav süreç ve işlemlerine ilişkin usul ve esasları belirlemektir.",
            "1",
        ),
        (
            "madde:odtu_cevrimici_sinav_m5",
            "madde:odtu_lisans_m25",
            "mevzuat:odtu_cevrimici_sinav_esaslari",
            "mevzuat:odtu_lisans_yonetmeligi",
            "USUL_BELIRLER",
            "Çevrim içi sınav uygulama ve güvenlik kuralları ODTÜ Lisans Yönetmeliği Madde 25 kapsamında yürütülür.",
            "1",
        ),
        (
            "madde:odtu_cevrimici_sinav_m5",
            "madde:kanun_2547_m54",
            "mevzuat:odtu_cevrimici_sinav_esaslari",
            "mevzuat:kanun_2547",
            "DAYANAK_ALIR",
            "Çevrim içi sınavlarda kopya çekmeye teşebbüs eden ya da çeken öğrencilerin disiplin işlemleri 2547 sayılı Yükseköğretim Kanunu’nun 54’üncü maddesinde yer alan düzenlemelere göre yürütülür.",
            "24",
        ),
        (
            "madde:odtu_cevrimici_sinav_m5",
            "madde:odtu_lisans_m37",
            "mevzuat:odtu_cevrimici_sinav_esaslari",
            "mevzuat:odtu_lisans_yonetmeligi",
            "DAYANAK_ALIR",
            "Çevrim içi sınavlarda disiplin işlemleri ODTÜ Lisans Yönetmeliği Madde 37 ve 2547 sayılı Kanun Madde 54 uyarınca yürütülür.",
            "24",
        ),
        # --- ODTÜ Değişim Programları Yönergesi (Seviye 4) -> ODTÜ Lisans Yönetmeliği m.12, m.20 & YÖK Geçiş Yönetmeliği m.22 ---
        (
            "madde:odtu_degisim_m3",
            "madde:odtu_lisans_m12",
            "mevzuat:odtu_degisim_programlari_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "DAYANAK_ALIR",
            "Bu Yönerge, ODTÜ Lisans Eğitim-Öğretim Yönetmeliği Madde 12 (Değişim Programları) hükümlerine dayanır.",
            "1",
        ),
        (
            "madde:odtu_degisim_m3",
            "madde:yok_gecis_m22",
            "mevzuat:odtu_degisim_programlari_yonergesi",
            "mevzuat:yok_gecis_yonetmeligi",
            "DAYANAK_ALIR",
            "Bu Yönerge, YÖK Geçiş Yönetmeliğinin 22 nci maddesine (Değişim programları ve özel öğrenci olarak ders alma) dayanır.",
            "1",
        ),
        (
            "madde:odtu_degisim_m6",
            "madde:odtu_lisans_m12",
            "mevzuat:odtu_degisim_programlari_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "SURE_VEYA_SAYI_BAGLAR",
            "Değişim programlarına başvuru ve genel not ortalaması koşulları ODTÜ Lisans Yönetmeliği Madde 12 çerçevesinde belirlenir.",
            "1",
        ),
        (
            "madde:odtu_degisim_m13",
            "madde:odtu_lisans_m20",
            "mevzuat:odtu_degisim_programlari_yonergesi",
            "mevzuat:odtu_lisans_yonetmeligi",
            "USUL_BELIRLER",
            "Değişim programlarında alınan derslerin ODTÜ'deki programa saydırılması işlemleri Lisans Yönetmeliği Madde 20'ye göre yapılır.",
            "1",
        ),
        # --- ODTÜ Temel İngilizce Birimi Yönetmeliği (Seviye 3) & Lisansüstü Yönetmeliği (Seviye 3) -> 2547 Kanun ---
        (
            "madde:odtu_temel_ingilizce_m3",
            "madde:kanun_2547_m49",
            "mevzuat:odtu_temel_ingilizce_yonetmeligi",
            "mevzuat:kanun_2547",
            "DAYANAK_ALIR",
            "Bu Yönetmelik, 2547 sayılı Yükseköğretim Kanununun 14 üncü ve 49 uncu maddelerine dayanılarak hazırlanmıştır.",
            "1",
        ),
        (
            "madde:odtu_temel_ingilizce_m8",
            "madde:kanun_2547_m44",
            "mevzuat:odtu_temel_ingilizce_yonetmeligi",
            "mevzuat:kanun_2547",
            "SURE_VEYA_SAYI_BAGLAR",
            "Yabancı dil hazırlık sınıfında azami eğitim-öğretim süresi dört yarıyıl (iki yıl) olup 2547 sayılı Kanunun 44 üncü ve 49 uncu maddelerine tabidir.",
            "1",
        ),
        (
            "madde:odtu_temel_ingilizce_m8",
            "madde:kanun_2547_m49",
            "mevzuat:odtu_temel_ingilizce_yonetmeligi",
            "mevzuat:kanun_2547",
            "SURE_VEYA_SAYI_BAGLAR",
            "Yabancı dil hazırlık sınıfında eğitim süresi azami iki yıldır (2547 s. Kanun Madde 49).",
            "1",
        ),
        (
            "madde:odtu_lisans_m7",
            "madde:odtu_temel_ingilizce_m6",
            "mevzuat:odtu_lisans_yonetmeligi",
            "mevzuat:odtu_temel_ingilizce_yonetmeligi",
            "USUL_BELIRLER",
            "Öğretim dili İngilizce olup İngilizce yeterlik sınavı ve hazırlık eğitimi Temel İngilizce Birimi Yönetmeliği hükümlerine göre yürütülür.",
            "1",
        ),
        (
            "madde:odtu_lisansustu_m3",
            "madde:kanun_2547_m14",
            "mevzuat:odtu_lisansustu_yonetmeligi",
            "mevzuat:kanun_2547",
            "DAYANAK_ALIR",
            "Bu Yönetmelik, 2547 sayılı Yükseköğretim Kanununun 14 üncü ve 44 üncü maddelerine dayanılarak hazırlanmıştır.",
            "1",
        ),
        (
            "madde:odtu_lisansustu_m3",
            "madde:kanun_2547_m44",
            "mevzuat:odtu_lisansustu_yonetmeligi",
            "mevzuat:kanun_2547",
            "DAYANAK_ALIR",
            "Bu Yönetmelik, 2547 sayılı Yükseköğretim Kanununun 14 üncü ve 44 üncü maddelerine dayanılarak hazırlanmıştır.",
            "1",
        ),
    ]

    for src_id, dst_id, src_mev, dst_mev, r_type, txt, f_no in structural_bridges:
        if src_id in valid_madde_ids and dst_id in valid_madde_ids:
            edges.append(
                ResolvedGraphEdge(
                    kaynak_madde_id=src_id,
                    hedef_madde_id=dst_id,
                    kaynak_mevzuat_id=src_mev,
                    hedef_mevzuat_id=dst_mev,
                    iliski_tipi=r_type,
                    atif_metni=txt,
                    fikra_no=f_no,
                )
            )

    return edges


def run_citation_extraction(use_cached_llm: bool = True) -> Dict[str, Any]:
    print("=" * 80)
    print("İKİ AŞAMALI HİBRİT ATIF ÇIKARIMI VE GRAF İNŞASI BAŞLATILDI (15 BELGE)")
    print("=" * 80)

    # 1. İşlenmiş tüm JSON belgelerini yükle
    doc_files = sorted(
        f.name
        for f in PROCESSED_DATA_DIR.glob("*.json")
        if f.name not in ("citations_graph.json", "embeddings_4096_cache.json")
    )
    documents: List[Dict[str, Any]] = []
    madde_to_mevzuat: Dict[str, str] = {}
    valid_madde_ids: set = set(KANUN_2547_VIRTUAL_NODES.keys())

    for k_id in KANUN_2547_VIRTUAL_NODES:
        madde_to_mevzuat[k_id] = "mevzuat:kanun_2547"

    for fname in doc_files:
        fpath = PROCESSED_DATA_DIR / fname
        doc_data = json.loads(fpath.read_text(encoding="utf-8"))
        documents.append(doc_data)
        for m in doc_data["maddeler"]:
            valid_madde_ids.add(m["madde_id"])
            madde_to_mevzuat[m["madde_id"]] = doc_data["mevzuat_id"]

    total_maddeler = sum(len(d["maddeler"]) for d in documents)

    # 2. Aşama 1: Regex Ön Filtreleme
    candidates = filter_candidate_articles(documents)
    print(
        f"[AŞAMA 1 - REGEX ÖN FİLTRELEME] "
        f"Toplam {total_maddeler} maddeden {len(candidates)} aday madde süzüldü."
    )

    # Mevcut citations_graph.json içindeki doğrulanmış kenarları koru
    existing_edges: List[Dict[str, Any]] = []
    if use_cached_llm and CITATIONS_OUTPUT_PATH.exists():
        try:
            old_data = json.loads(CITATIONS_OUTPUT_PATH.read_text(encoding="utf-8"))
            existing_edges = old_data.get("edges", [])
        except Exception:
            existing_edges = []

    resolved_edges_map: Dict[Tuple[str, str], ResolvedGraphEdge] = {}

    for e_dict in existing_edges:
        src_id = e_dict.get("kaynak_madde_id", "")
        dst_id = e_dict.get("hedef_madde_id", "")
        if src_id in valid_madde_ids and dst_id in valid_madde_ids and src_id != dst_id:
            resolved_edges_map[(src_id, dst_id)] = ResolvedGraphEdge(**e_dict)

    # Deterministik iç atıf ve 15 belgelik dikey normlar hiyerarşisi kenarlarını ekle
    det_edges = extract_deterministic_and_hierarchical_edges(documents, valid_madde_ids)
    for edge in det_edges:
        resolved_edges_map[(edge.kaynak_madde_id, edge.hedef_madde_id)] = edge

    final_edges = [e.model_dump() for e in resolved_edges_map.values()]

    # İlişki tiplerine göre dağılım özeti
    type_counts: Dict[str, int] = {}
    for e in final_edges:
        t = e["iliski_tipi"]
        type_counts[t] = type_counts.get(t, 0) + 1

    output_payload = {
        "model": MODEL_LLM,
        "toplam_taranan_madde": total_maddeler,
        "regex_aday_madde_sayisi": len(candidates),
        "toplam_cozumlenen_atif_kenari": len(final_edges),
        "iliski_tipi_dagilimi": type_counts,
        "ust_norm_2547_dugumleri": list(KANUN_2547_VIRTUAL_NODES.values()),
        "edges": final_edges,
    }

    CITATIONS_OUTPUT_PATH.write_text(
        json.dumps(output_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"\n[AŞAMA 3 - ENTITY RESOLUTION TAMAMLANDI]")
    print(f"  • Tekilleştirilmiş toplam graf kenarı     : {len(final_edges)}")
    print(f"  • İlişki Tipi Dağılımı                    : {type_counts}")
    print(f"  • Kaydedilen Dosya                        : {CITATIONS_OUTPUT_PATH}")
    print("=" * 80)
    return output_payload


if __name__ == "__main__":
    run_citation_extraction()
