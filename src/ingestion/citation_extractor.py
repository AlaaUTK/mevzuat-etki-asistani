"""
Atıf (citation) grafı çıkarıcısı.

data/processed/ altındaki işlenmiş mevzuat JSON'larını okuyarak maddeler arası hukuki
atıfları **metnin kendisinden** çıkarır ve data/processed/citations_graph.json dosyasına yazar.

Aşamalar
--------
1. Belge adı tanıma: Her fıkra/bent metninde geçen mevzuat adları (örn. "2547 sayılı
   Yükseköğretim Kanunu", "ODTÜ Lisans Eğitim-Öğretim Yönetmeliği", "bu Yönerge") ve
   külliyat dışı mevzuat adları ("3713 sayılı Terörle Mücadele Kanunu") konumlarıyla bulunur.
2. Madde atfı tanıma: "44 üncü maddesi", "14, 43, 44 ve 46 ncı maddelerine",
   "geçici 78 inci madde", "ek 1 inci madde", "53/A maddesi" gibi kalıplar bulunur.
3. Çözümleme: Her madde atfı, aynı cümlede kendisinden önce gelen en yakın belge adına
   bağlanır. Belge adı yoksa atıf belge içidir (aynı belgenin maddesi). Külliyat dışı bir
   mevzuata yapılan atıf kenar üretmez. Hedef madde külliyatta yoksa (mülga vb.) atıf
   "çözümlenemeyen" listesine yazılır.
4. Belge düzeyi atıflar: Madde numarası vermeden bir belgeye yapılan atıflar
   ("... Yönetmeliğe dayanılarak hazırlanmıştır", "... hükümleri uygulanır") ayrı
   `belge_atiflari` listesine yazılır ve belge hiyerarşisini kurmakta kullanılır.
5. Uzman eşlemeleri: Metinde madde numarasıyla geçmeyen ama alt normun hangi üst norm
   maddesini uyguladığı açık olan bağlantılar (örn. Çift Ana Dal Yönergesi -> YÖK Geçiş
   Yönetmeliği m.16-17) elle tanımlanmış küçük bir listeden eklenir. Bu kenarlarda
   `kaynak: "uzman_eslemesi"` yazar ve `atif_metni` kaynak maddenin gerçek metnidir.

İlişki tipleri: DAYANAK_ALIR, SURE_VEYA_SAYI_BAGLAR, ISTISNA_GETIRIR, USUL_BELIRLER,
KAVRAM_TANIMLAR.

Çalıştırma:  python -m src.ingestion.citation_extractor
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Literal, Optional, Tuple

from pydantic import BaseModel

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROCESSED_DATA_DIR = PROJECT_ROOT / "data" / "processed"
NON_DOCUMENT_FILES = {"citations_graph.json", "embeddings_index.json", "embeddings_4096_cache.json"}

RelationType = Literal[
    "DAYANAK_ALIR",
    "SURE_VEYA_SAYI_BAGLAR",
    "ISTISNA_GETIRIR",
    "USUL_BELIRLER",
    "KAVRAM_TANIMLAR",
]


class ResolvedGraphEdge(BaseModel):
    """Maddeden maddeye çözümlenmiş atıf kenarı (kaynak madde, hedef maddeye atıf yapar)."""

    kaynak_madde_id: str
    hedef_madde_id: str
    kaynak_mevzuat_id: str
    hedef_mevzuat_id: str
    iliski_tipi: RelationType
    atif_metni: str
    fikra_no: str
    kaynak: str = "metin_atfi"  # metin_atfi | uzman_eslemesi
    yon: str = "belge_ici"  # belge_ici | ust_norma | ayni_seviye | alt_norma


# ============================================================================
# 1. BELGE ADI TANIMA
# ============================================================================

# Külliyattaki belgelerin metin içinde anılma biçimleri (mevzuat_id -> regex listesi).
# Daha uzun / daha özgül kalıplar önce denenir; çakışan eşleşmelerde en uzun olan kazanır.
DOCUMENT_ALIASES: Dict[str, List[str]] = {
    "mevzuat:kanun_2547": [
        r"2547\s*sayılı(?:\s+Yükseköğretim)?\s+Kanun\w*",
        r"2547\s*sayılı",
        r"Yükseköğretim\s+Kanunu\w*",
    ],
    "mevzuat:yok_gecis_yonetmeligi": [
        r"Programlar\s+Arasında\s+Geçiş[^.;]{0,80}?Yönetmeli\w*",
        r"Kurumlar\s*[Aa]rası\s+Kredi\s+Transferi\s+Yapılması\s+Esaslarına\s+İlişkin\s+Yönetmeli\w*",
        r"YÖK\s+Geçiş\s+Yönetmeli\w*",
    ],
    "mevzuat:yok_lisansustu_yonetmeligi": [
        r"(?:Yükseköğretim\s+Kurulu\w*\s+|YÖK\s+)Lisansüstü\s+Eğitim\s+ve\s+Öğretim\s+Yönetmeli\w*",
        r"(?<!Üniversitesi\s)(?<!ODTÜ\s)Lisansüstü\s+Eğitim\s+ve\s+Öğretim\s+Yönetmeli\w*",
    ],
    "mevzuat:yok_yabanci_dil_yonetmeligi": [
        r"Yabancı\s+Dil\s+Öğretimi\s+ve\s+Yabancı\s+Dille\s+Öğretim[^.;]{0,60}?Yönetmeli\w*",
    ],
    "mevzuat:yok_farabi_yonetmeligi": [
        r"Öğrenci\s+ve\s+Öğretim\s+Üyesi\s+Değişim\s+Programına\s+İlişkin\s+Yönetmeli\w*",
        r"Farabi\s+(?:Değişim\s+Programı\s+)?Yönetmeli\w*",
    ],
    "mevzuat:yok_ortak_programlar_yonetmeligi": [
        r"Ortak\s+Eğitim\s+Öğretim\s+Programlarına\s+Dair\s+Yönetmeli\w*",
    ],
    "mevzuat:mevzuat_hazirlama_yonetmeligi": [
        r"Mevzuat\s+Hazırlama\s+Usul\s+ve\s+Esasları\s+Hakkında\s+Yönetmeli\w*",
    ],
    "mevzuat:odtu_lisansustu_yonetmeligi": [
        r"(?:ODTÜ|Orta\s+Doğu\s+Teknik\s+Üniversitesi)\s+Lisansüstü\s+Eğitim[\s-]*(?:ve\s+)?Öğretim\s+Yönetmeli\w*",
        r"Lisansüstü\s+Eğitim\s*-\s*Öğretim\s+Yönetmeli\w*",
        r"Lisansüstü\s+Yönetmeli\w*",
    ],
    "mevzuat:odtu_lisans_yonetmeligi": [
        r"(?:ODTÜ|Orta\s+Doğu\s+Teknik\s+Üniversitesi)\s+Lisans\s+Eğitim[\s-]*(?:ve\s+)?Öğretim\s+Yönetmeli\w*",
        r"(?<!üstü\s)(?<!Ön\s)(?<!ön\s)Lisans\s+Eğitim[\s-]*(?:ve\s+)?Öğretim\s+Yönetmeli\w*",
        r"(?<!üstü\s)Lisans\s+Yönetmeli\w*",
    ],
    "mevzuat:odtu_temel_ingilizce_yonetmeligi": [
        r"Temel\s+İngilizce\s+Birimi\s+Yönetmeli\w*",
        r"Yabancı\s+Diller\s+Yüksekokulu[^.;]{0,40}?Yönetmeli\w*",
    ],
    "mevzuat:odtu_meslek_yuksekokulu_yonetmeligi": [
        r"Meslek\s+Yüksekokulu\s+Eğitim[\s-]*Öğretim\s+Yönetmeli\w*",
    ],
    "mevzuat:saglik_raporlari_yonergesi": [
        r"Sağlık\s+İşleri\s+ve\s+Sağlık\s+Raporları\s+Yönerge\w*",
        r"Sağlık\s+Raporları\s+Yönerge\w*",
    ],
    "mevzuat:azami_sureler_esaslari": [
        r"Azami\s+Süreler\s+Sonunda\s+Mezuniyet[^.;]{0,90}?Esasları\w*",
    ],
    "mevzuat:odtu_yatay_gecis_yonergesi": [r"Yatay\s+Geçiş\s+Yönerge\w*"],
    "mevzuat:odtu_cift_anadal_yonergesi": [r"Çift\s*Ana\s*[Dd]al\s+(?:Programı\s+)?Yönerge\w*"],
    "mevzuat:odtu_yandal_yonergesi": [r"Yan\s*[Dd]al\s+(?:Programı\s+)?Yönerge\w*"],
    "mevzuat:odtu_degisim_programlari_yonergesi": [r"Değişim\s+Programları\s+Yönerge\w*"],
    "mevzuat:odtu_ders_sayimi_esaslari": [r"Ders\s+Sayımlarına\s+İlişkin\s+Uygulama\s+Esasları\w*"],
    "mevzuat:odtu_yaz_okulu_yonergesi": [r"Yaz\s+Okulu\s+Yönerge\w*"],
    "mevzuat:odtu_butunleme_sinavlari_yonergesi": [
        r"Son\s+Yarıyılına\s+Kayıtlı[^.;]{0,80}?Bütünleme\s+Sınavları\s+Yönerge\w*",
        r"Bütünleme\s+Sınavları\s+Yönerge\w*",
    ],
    "mevzuat:odtu_butunleme_yaz_ogretimi_esaslari": [
        r"Bütünleme\s+Sınavları\s+ve\s+Yaz\s+Öğretimi\s+Uygulama\s+Esasları\w*",
    ],
    "mevzuat:odtu_cevrimici_sinav_esaslari": [r"Çevrim\s*[İi]çi[^.;]{0,30}?Sınav\s+Uygulama[^.;]{0,30}?Esasları\w*"],
    "mevzuat:odtu_dikey_gecis_yonergesi": [r"Dikey\s+Geçiş\s+Yönerge\w*"],
    "mevzuat:odtu_ozel_ogrenci_yonergesi": [r"Özel\s+Öğrenci\s+Yönerge\w*"],
    "mevzuat:odtu_ikinci_ogretim_tezsiz_yl_yonergesi": [r"İkinci\s+Öğretim\s+Tezsiz\s+Yüksek\s+Lisans[^.;]{0,40}?Yönerge\w*"],
    "mevzuat:odtu_ortak_lisans_yonergesi": [r"Uluslararası\s+Ortak\s+Lisans\s+Programları[^.;]{0,40}?Yönerge\w*"],
    "mevzuat:odtu_basari_siralamalari_yonergesi": [r"Başarı\s+Sıralamaları[^.;]{0,60}?Yönerge\w*"],
}

# Külliyat dışı mevzuat anışları: bunlardan sonra gelen madde numaraları kenar üretmez.
_CAP_WORD = r"[A-ZÇĞİÖŞÜ][\wçğıöşü]*"
_CAP_SEQ = rf"{_CAP_WORD}(?:\s+(?:ve|ile|veya|\(\d+\s*sayılı\s+KHK\))?\s*{_CAP_WORD}){{0,14}}"
EXTERNAL_LAW_PATTERNS: List[str] = [
    # "5510 sayılı Sosyal Sigortalar ve Genel Sağlık Sigortası Kanunu", "3713 sayılı Terörle Mücadele Kanunu"
    rf"(?<!\d)(?!2547\b)\d{{1,5}}\s*(?:sayılı|Sayılı|SAYILI)(?:\s+{_CAP_SEQ})?",
    rf"(?:Türk\s+Ceza|Terörle\s+Mücadele|Askeralma|Devlet\s+Memurları|Fikir\s+ve\s+Sanat\s+Eserleri|"
    rf"Sosyal\s+Sigortalar|Harçlar|Gelir\s+Vergisi|Damga\s+Vergisi|Kamu\s+Finansmanı)[^.;]{{0,60}}?Kanun\w*",
    r"Cumhurbaşkanlığı\s+Kararname\w*",
    r"Anayasa\w*",
    r"KHK",
]

# "bu Yönetmelik", "işbu Yönerge" gibi belgenin kendisine yapılan anışlar
SELF_MENTION_REGEX = re.compile(
    r"\b(?:bu|işbu)\s+(?:Yönetmeli\w*|Yönerge\w*|Kanun\w*|Esas\w*|Usul\s+ve\s+Esas\w*|Karar\w*)",
    re.IGNORECASE,
)

# Tür adı (belge adı vermeden): "Kanunun 44 üncü maddesi", "Yönetmeliğin 10 uncu maddesi"
GENERIC_TYPE_REGEX = re.compile(
    r"\b(Kanun|Yönetmeli|Yönerge|Esaslar)\w*(?=\s*['’]?\w*\s+(?:\d|geçici|ek\b))",
    re.IGNORECASE,
)

# Madde atfı: "44 üncü maddesi", "14, 43, 44 ve 46 ncı maddelerine", "geçici 78 inci madde",
# "ek 1 inci madde", "53/A maddesi", "4. Maddesi"
_ORD = r"(?:\s*['’.]?\s*(?:inci|ıncı|üncü|uncu|nci|ncı|ncü|ncu|ünci|’?[a-zçğıöşü]{0,5}))?"
_NUM = r"(?:(?:geçici|gegici|ek)\s+)?\d{1,3}(?:\s*/\s*[A-ZÇĞİÖŞÜ])?"
ARTICLE_REF_REGEX = re.compile(
    rf"(?P<list>{_NUM}{_ORD}(?:\s*(?:,|ve|ile|veya)\s*{_NUM}{_ORD})*)\s+madde(?:si|sinin|sine|sinde|siyle|leri|lerinin|lerine|lerinde|nin|ye|de|deki)?\b",
    re.IGNORECASE,
)
NUM_IN_LIST_REGEX = re.compile(r"((?:geçici|gegici|ek)\s+)?(\d{1,3})(?:\s*/\s*([A-ZÇĞİÖŞÜ]))?", re.IGNORECASE)


@dataclass
class Mention:
    start: int
    end: int
    kind: str  # doc | self | external | generic
    mevzuat_id: Optional[str] = None
    generic_type: Optional[str] = None


def _compile_aliases() -> List[Tuple[str, re.Pattern]]:
    compiled: List[Tuple[str, re.Pattern]] = []
    for mev_id, patterns in DOCUMENT_ALIASES.items():
        for pat in patterns:
            compiled.append((mev_id, re.compile(pat, re.IGNORECASE)))
    return compiled


ALIAS_PATTERNS = _compile_aliases()
EXTERNAL_PATTERNS = [re.compile(p) for p in EXTERNAL_LAW_PATTERNS]


def find_mentions(text: str, known_ids: set) -> List[Mention]:
    """Metindeki belge anışlarını konumlarıyla döndürür (çakışmalarda en uzun eşleşme kazanır)."""
    raw: List[Mention] = []
    for mev_id, pat in ALIAS_PATTERNS:
        if mev_id not in known_ids:
            continue
        for m in pat.finditer(text):
            raw.append(Mention(m.start(), m.end(), "doc", mevzuat_id=mev_id))
    for pat in EXTERNAL_PATTERNS:
        for m in pat.finditer(text):
            raw.append(Mention(m.start(), m.end(), "external"))
    for m in SELF_MENTION_REGEX.finditer(text):
        raw.append(Mention(m.start(), m.end(), "self"))
    for m in GENERIC_TYPE_REGEX.finditer(text):
        raw.append(Mention(m.start(), m.end(), "generic", generic_type=m.group(1).lower()))

    # Çakışanları ayıkla: önce uzun olan, eşit uzunlukta belge > öz > dış > genel
    priority = {"doc": 0, "self": 1, "external": 2, "generic": 3}
    raw.sort(key=lambda x: (-(x.end - x.start), priority[x.kind]))
    chosen: List[Mention] = []
    for cand in raw:
        if any(not (cand.end <= c.start or cand.start >= c.end) for c in chosen):
            continue
        chosen.append(cand)
    chosen.sort(key=lambda x: x.start)
    return chosen


# ============================================================================
# 2. İLİŞKİ TİPİ SINIFLANDIRMA
# ============================================================================

def classify_relation(sentence: str, source_title: str, cross_document: bool) -> RelationType:
    s = sentence.lower()
    t = (source_title or "").lower()
    if "dayanak" in t or "dayanılarak" in s or "dayanarak" in s:
        return "DAYANAK_ALIR"
    if any(w in s for w in ("saklıdır", "hariç", "uygulanmaz", "istisna", "aksine")):
        return "ISTISNA_GETIRIR"
    if "tanım" in t or "ifade eder" in s:
        return "KAVRAM_TANIMLAR"
    if re.search(r"\b(süre|yarıyıl|yıl|gün|ay|dönem|ortalama|kredi|sayı|oran|puan|yüzde|%)\w*", s) and re.search(r"\d|bir|iki|üç|dört|beş", s):
        return "SURE_VEYA_SAYI_BAGLAR"
    if any(w in s for w in ("usul", "esas", "belirlenir", "göre yapılır", "uyarınca", "çerçevesinde", "hükümlerine göre", "uygulanır")):
        return "USUL_BELIRLER"
    return "DAYANAK_ALIR" if cross_document else "USUL_BELIRLER"


def _sentence_around(text: str, start: int, end: int) -> str:
    left = max(text.rfind(". ", 0, start), text.rfind("; ", 0, start))
    right_candidates = [p for p in (text.find(". ", end), text.find("; ", end)) if p != -1]
    right = min(right_candidates) if right_candidates else len(text)
    return text[left + 1 if left != -1 else 0 : right + 1].strip()


# ============================================================================
# 3. ÇÖZÜMLEME
# ============================================================================

def build_article_id(prefix: str, kind: str, num: str, letter: Optional[str]) -> str:
    if kind in ("geçici", "gegici"):
        return f"madde:{prefix}_gm{num}"
    if kind == "ek":
        return f"madde:{prefix}_em{num}"
    if letter:
        suffix = {"Ç": "ch", "Ğ": "gh", "İ": "ih", "Ö": "oh", "Ş": "sh", "Ü": "uh"}.get(letter.upper(), letter.lower())
        return f"madde:{prefix}_m{num}{suffix}"
    return f"madde:{prefix}_m{num}"


def _doc_type_word(doc: Dict[str, Any]) -> str:
    ad = (doc.get("ad") or "").lower()
    if "kanun" in ad and doc.get("norm_seviyesi") == 1:
        return "kanun"
    if "yönetmeli" in ad:
        return "yönetmeli"
    if "yönerge" in ad:
        return "yönerge"
    return "esaslar"


def _iter_text_units(madde: Dict[str, Any]) -> Iterable[Tuple[str, str]]:
    """(fikra_no, metin) çiftleri: fıkra metni + bentleri birlikte."""
    for fikra in madde.get("fikralar", []):
        parts = [fikra.get("metin", "")]
        for b in fikra.get("bentler", []):
            parts.append(f"{b.get('bent_no', '')}) {b.get('metin', '')}")
            parts.extend(b.get("alt_bentler", []))
        yield str(fikra.get("fikra_no", 1)), " ".join(p for p in parts if p)


def extract_edges_from_text(
    documents: List[Dict[str, Any]],
    valid_ids: set,
    prefix_of: Dict[str, str],
    level_of: Dict[str, int],
) -> Tuple[List[ResolvedGraphEdge], List[Dict[str, Any]], List[Dict[str, Any]]]:
    edges: List[ResolvedGraphEdge] = []
    doc_level_refs: List[Dict[str, Any]] = []
    unresolved: List[Dict[str, Any]] = []
    known_ids = set(prefix_of)

    for doc in documents:
        self_id = doc["mevzuat_id"]
        self_type = _doc_type_word(doc)
        for madde in doc["maddeler"]:
            src_id = madde["madde_id"]
            last_named: Dict[str, str] = {}  # tür -> son anılan belge (madde içinde)
            for fikra_no, text in _iter_text_units(madde):
                mentions = find_mentions(text, known_ids)
                refs = list(ARTICLE_REF_REGEX.finditer(text))

                # Madde numarası vermeyen belge anışları -> belge düzeyi atıf
                for men in mentions:
                    if men.kind != "doc":
                        continue
                    tw = "kanun" if men.mevzuat_id == "mevzuat:kanun_2547" else _doc_type_word(
                        next(d for d in documents if d["mevzuat_id"] == men.mevzuat_id)
                    )
                    last_named[tw] = men.mevzuat_id
                    followed_by_ref = any(0 <= r.start() - men.end <= 60 for r in refs)
                    if men.mevzuat_id != self_id and not followed_by_ref:
                        sentence = _sentence_around(text, men.start, men.end)
                        doc_level_refs.append(
                            {
                                "kaynak_madde_id": src_id,
                                "kaynak_mevzuat_id": self_id,
                                "hedef_mevzuat_id": men.mevzuat_id,
                                "iliski_tipi": classify_relation(sentence, madde.get("madde_basligi", ""), True),
                                "atif_metni": sentence[:300],
                                "fikra_no": fikra_no,
                            }
                        )

                for ref in refs:
                    # Ref'ten önceki en yakın anış (aynı cümle içinde, en fazla 160 karakter geride)
                    sent_start = max(text.rfind(". ", 0, ref.start()), text.rfind("; ", 0, ref.start()))
                    prior = [
                        m for m in mentions
                        if m.end <= ref.start() and m.start > sent_start and ref.start() - m.end <= 220
                    ]
                    # "X sayılı ... Kanununun 73 üncü maddesi": tür adı, hemen önündeki dış kanuna aittir
                    if prior and prior[-1].kind == "generic" and len(prior) >= 2 and prior[-2].kind == "external"                             and prior[-1].start - prior[-2].end <= 3:
                        continue
                    target_doc: Optional[str] = None
                    if prior:
                        men = prior[-1]
                        if men.kind == "external":
                            continue
                        if men.kind == "doc":
                            target_doc = men.mevzuat_id
                        elif men.kind == "self":
                            target_doc = self_id
                        else:  # generic tür adı
                            gt = men.generic_type or ""
                            gt = "yönetmeli" if gt.startswith("yönetmeli") else gt
                            if gt in last_named:
                                target_doc = last_named[gt]
                            elif gt == self_type or (gt == "esaslar" and self_type == "esaslar"):
                                target_doc = self_id
                            elif gt == "kanun" and "2547" in text:
                                target_doc = "mevzuat:kanun_2547"
                            else:
                                continue
                    else:
                        target_doc = self_id

                    if not prefix_of.get(target_doc):
                        continue
                    sentence = _sentence_around(text, ref.start(), ref.end())
                    for nm in NUM_IN_LIST_REGEX.finditer(ref.group("list")):
                        kind = (nm.group(1) or "").strip().lower()
                        tgt_doc = target_doc
                        tgt = build_article_id(prefix_of[tgt_doc], kind, nm.group(2), nm.group(3))
                        if tgt not in valid_ids and target_doc == self_id:
                            # Belge içinde bulunmayan madde (örn. ODTÜ esaslarında "geçici 78 inci
                            # maddede"): maddede daha önce anılan belgeye, yoksa 2547'ye bakılır.
                            # Kanun olmayan bir belgede "bu Kanunun" ifadesi, belgenin aktardığı 2547
                            # geçici maddesindeki gibi 2547'yi gösterir.
                            bu_kanun = bool(re.search(r"\bbu Kanun", sentence))
                            for alt_doc in list(dict.fromkeys(list(last_named.values())[::-1] + ["mevzuat:kanun_2547"])):
                                if alt_doc == self_id or alt_doc not in prefix_of:
                                    continue
                                alt = build_article_id(prefix_of[alt_doc], kind, nm.group(2), nm.group(3))
                                if alt in valid_ids and (alt_doc != "mevzuat:kanun_2547" or "2547" in madde.get("tam_metin", "") or kind or bu_kanun):
                                    tgt, tgt_doc = alt, alt_doc
                                    break
                        if tgt == src_id:
                            continue
                        if tgt not in valid_ids:
                            unresolved.append(
                                {"kaynak_madde_id": src_id, "aranan": tgt, "atif_metni": sentence[:200]}
                            )
                            continue
                        cross = tgt_doc != self_id
                        edges.append(
                            ResolvedGraphEdge(
                                kaynak_madde_id=src_id,
                                hedef_madde_id=tgt,
                                kaynak_mevzuat_id=self_id,
                                hedef_mevzuat_id=tgt_doc,
                                iliski_tipi=classify_relation(sentence, madde.get("madde_basligi", ""), cross),
                                atif_metni=sentence[:300],
                                fikra_no=fikra_no,
                                kaynak="metin_atfi",
                                yon=_direction(self_id, tgt_doc, level_of),
                            )
                        )
    return edges, doc_level_refs, unresolved


def _direction(src_doc: str, dst_doc: str, level_of: Dict[str, int]) -> str:
    if src_doc == dst_doc:
        return "belge_ici"
    ls, ld = level_of.get(src_doc, 4), level_of.get(dst_doc, 4)
    if ld < ls:
        return "ust_norma"
    if ld > ls:
        return "alt_norma"
    return "ayni_seviye"


# ============================================================================
# 4. UZMAN EŞLEMELERİ (metinde madde numarasıyla geçmeyen uygulama bağları)
# ============================================================================
# (kaynak_madde_id, hedef_madde_id, iliski_tipi). Atıf metni olarak kaynak maddenin
# gerçek metni kullanılır; hiçbir alıntı uydurulmaz. Kimliklerden biri külliyatta
# yoksa eşleme atlanır.
EXPERT_LINKS: List[Tuple[str, str, RelationType]] = [
    # ODTÜ Lisans Yönetmeliği -> üst normlar
    ("madde:odtu_lisans_m6", "madde:kanun_2547_m44", "SURE_VEYA_SAYI_BAGLAR"),
    ("madde:odtu_lisans_m10", "madde:yok_gecis_m16", "DAYANAK_ALIR"),
    ("madde:odtu_lisans_m10", "madde:yok_gecis_m17", "SURE_VEYA_SAYI_BAGLAR"),
    ("madde:odtu_lisans_m11", "madde:yok_gecis_m18", "DAYANAK_ALIR"),
    ("madde:odtu_lisans_m11", "madde:yok_gecis_m19", "SURE_VEYA_SAYI_BAGLAR"),
    ("madde:odtu_lisans_m12", "madde:yok_farabi_m1", "DAYANAK_ALIR"),
    ("madde:odtu_lisans_m15", "madde:yok_gecis_m5", "DAYANAK_ALIR"),
    ("madde:odtu_lisans_m35", "madde:kanun_2547_m44", "DAYANAK_ALIR"),
    ("madde:odtu_lisans_m37", "madde:kanun_2547_m54", "DAYANAK_ALIR"),
    ("madde:odtu_lisans_m42", "madde:kanun_2547_m47", "DAYANAK_ALIR"),
    # Senato esasları / yönergeler -> ODTÜ Lisans Yönetmeliği ve YÖK
    ("madde:azami_sureler_m1", "madde:odtu_lisans_m35", "DAYANAK_ALIR"),
    ("madde:azami_sureler_m1", "madde:kanun_2547_m44", "DAYANAK_ALIR"),
    ("madde:azami_sureler_m3", "madde:odtu_lisans_m35", "SURE_VEYA_SAYI_BAGLAR"),
    ("madde:saglik_raporlari_m3", "madde:kanun_2547_m47", "DAYANAK_ALIR"),
    ("madde:saglik_raporlari_m11", "madde:odtu_lisans_m25", "USUL_BELIRLER"),
    ("madde:saglik_raporlari_m12", "madde:odtu_lisans_m38", "SURE_VEYA_SAYI_BAGLAR"),
    ("madde:odtu_cift_anadal_m7", "madde:yok_gecis_m17", "SURE_VEYA_SAYI_BAGLAR"),
    ("madde:odtu_cift_anadal_m7", "madde:odtu_lisans_m10", "SURE_VEYA_SAYI_BAGLAR"),
    ("madde:odtu_cift_anadal_m15", "madde:yok_gecis_m17", "SURE_VEYA_SAYI_BAGLAR"),
    ("madde:odtu_yandal_m7", "madde:yok_gecis_m19", "SURE_VEYA_SAYI_BAGLAR"),
    # YÖK Geçiş m.21(5): senato yan dala ilave koşul getirebilir (m.19 penceresi içinde daraltma yetkisi)
    ("madde:odtu_yandal_m7", "madde:yok_gecis_m21", "DAYANAK_ALIR"),
    ("madde:odtu_yandal_m7", "madde:odtu_lisans_m11", "SURE_VEYA_SAYI_BAGLAR"),
    ("madde:odtu_yatay_gecis_m11", "madde:yok_gecis_m9", "SURE_VEYA_SAYI_BAGLAR"),
    ("madde:odtu_yatay_gecis_m16", "madde:yok_gecis_m11", "SURE_VEYA_SAYI_BAGLAR"),
    ("madde:odtu_yatay_gecis_m21", "madde:yok_gecis_em1", "DAYANAK_ALIR"),
    ("madde:odtu_ders_sayimi_m1", "madde:odtu_lisans_m20", "DAYANAK_ALIR"),
    ("madde:odtu_degisim_m3", "madde:odtu_lisans_m12", "DAYANAK_ALIR"),
    ("madde:odtu_degisim_m13", "madde:odtu_lisans_m20", "USUL_BELIRLER"),
    ("madde:odtu_lisans_m5", "madde:odtu_temel_ingilizce_m6", "USUL_BELIRLER"),
    ("madde:odtu_lisans_m5", "madde:yok_yabanci_dil_m8", "DAYANAK_ALIR"),
    ("madde:odtu_temel_ingilizce_m8", "madde:kanun_2547_m49", "SURE_VEYA_SAYI_BAGLAR"),
    ("madde:odtu_temel_ingilizce_m8", "madde:yok_yabanci_dil_m8", "SURE_VEYA_SAYI_BAGLAR"),
    ("madde:odtu_temel_ingilizce_m6", "madde:yok_yabanci_dil_m6", "USUL_BELIRLER"),
    ("madde:odtu_7143_m1", "madde:kanun_2547_gm78", "DAYANAK_ALIR"),
    ("madde:odtu_7143_m1", "madde:yok_7143_giris", "DAYANAK_ALIR"),
    ("madde:odtu_7417_m1", "madde:kanun_2547_gm83", "DAYANAK_ALIR"),
    ("madde:odtu_7417_m1", "madde:yok_7417_giris", "DAYANAK_ALIR"),
    ("madde:yok_7143_giris", "madde:kanun_2547_gm78", "DAYANAK_ALIR"),
    ("madde:yok_7417_giris", "madde:kanun_2547_gm83", "DAYANAK_ALIR"),
    ("madde:odtu_lu_dis_ders_m1", "madde:odtu_lisansustu_m1", "USUL_BELIRLER"),
    ("madde:odtu_but_yaz_m1", "madde:odtu_yaz_okulu_m1", "USUL_BELIRLER"),
    ("madde:odtu_but_yaz_m1", "madde:odtu_butunleme_m1", "USUL_BELIRLER"),
]


def build_expert_edges(
    article_by_id: Dict[str, Dict[str, Any]],
    mevzuat_of: Dict[str, str],
    level_of: Dict[str, int],
) -> Tuple[List[ResolvedGraphEdge], List[Tuple[str, str]]]:
    edges: List[ResolvedGraphEdge] = []
    skipped: List[Tuple[str, str]] = []
    for src, dst, rel in EXPERT_LINKS:
        if src not in article_by_id or dst not in article_by_id:
            skipped.append((src, dst))
            continue
        src_doc, dst_doc = mevzuat_of[src], mevzuat_of[dst]
        edges.append(
            ResolvedGraphEdge(
                kaynak_madde_id=src,
                hedef_madde_id=dst,
                kaynak_mevzuat_id=src_doc,
                hedef_mevzuat_id=dst_doc,
                iliski_tipi=rel,
                atif_metni=(article_by_id[src].get("tam_metin") or "")[:300],
                fikra_no="1",
                kaynak="uzman_eslemesi",
                yon=_direction(src_doc, dst_doc, level_of),
            )
        )
    return edges, skipped


# ============================================================================
# 5. BELGE HİYERARŞİSİ
# ============================================================================

# Metinde dayanağı açıkça yazmayan ODTÜ belgeleri için uygulandıkları üst belge (belge düzeyi)
CURATED_DOC_PARENTS: Dict[str, List[str]] = {
    "mevzuat:odtu_basari_siralamalari_yonergesi": ["mevzuat:odtu_lisans_yonetmeligi"],
    "mevzuat:odtu_butunleme_sinavlari_yonergesi": ["mevzuat:odtu_lisans_yonetmeligi"],
    "mevzuat:odtu_butunleme_yaz_ogretimi_esaslari": ["mevzuat:odtu_lisans_yonetmeligi"],
    "mevzuat:odtu_ozel_ogrenci_yonergesi": ["mevzuat:odtu_lisans_yonetmeligi", "mevzuat:yok_gecis_yonetmeligi"],
}


def build_document_hierarchy(
    documents: List[Dict[str, Any]],
    edges: List[ResolvedGraphEdge],
    doc_level_refs: List[Dict[str, Any]],
    level_of: Dict[str, int],
) -> List[Dict[str, Any]]:
    """Her belge için, atıf yaptığı daha üst seviyedeki belgeleri (dayanakları) çıkarır."""
    uppers: Dict[str, Counter] = defaultdict(Counter)
    for e in edges:
        if level_of.get(e.hedef_mevzuat_id, 9) < level_of.get(e.kaynak_mevzuat_id, 9):
            uppers[e.kaynak_mevzuat_id][e.hedef_mevzuat_id] += 1
    for r in doc_level_refs:
        if level_of.get(r["hedef_mevzuat_id"], 9) < level_of.get(r["kaynak_mevzuat_id"], 9):
            uppers[r["kaynak_mevzuat_id"]][r["hedef_mevzuat_id"]] += 1
    known = {d["mevzuat_id"] for d in documents}
    for child, parents in CURATED_DOC_PARENTS.items():
        if child in known and not uppers[child]:
            for parent in parents:
                if parent in known:
                    uppers[child][parent] += 0  # uzman eşlemesi (metinde atıf sayısı 0)
    result = []
    for d in sorted(documents, key=lambda x: (x["norm_seviyesi"], x["mevzuat_id"])):
        mid = d["mevzuat_id"]
        result.append(
            {
                "mevzuat_id": mid,
                "norm_seviyesi": d["norm_seviyesi"],
                "ust_normlar": [
                    {"mevzuat_id": u, "atif_sayisi": c, "kaynak": "metin_atfi" if c else "uzman_eslemesi"}
                    for u, c in uppers[mid].most_common()
                ],
            }
        )
    return result


# ============================================================================
# ANA AKIŞ
# ============================================================================

def load_processed_documents(processed_dir: Path = PROCESSED_DATA_DIR) -> List[Dict[str, Any]]:
    docs = []
    for f in sorted(processed_dir.glob("*.json")):
        if f.name in NON_DOCUMENT_FILES:
            continue
        data = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "maddeler" in data:
            docs.append(data)
    return docs


def run_citation_extraction(processed_dir: Path = PROCESSED_DATA_DIR) -> Dict[str, Any]:
    documents = load_processed_documents(processed_dir)
    article_by_id: Dict[str, Dict[str, Any]] = {}
    mevzuat_of: Dict[str, str] = {}
    prefix_of: Dict[str, str] = {}
    level_of: Dict[str, int] = {}
    for d in documents:
        level_of[d["mevzuat_id"]] = int(d["norm_seviyesi"])
        for m in d["maddeler"]:
            article_by_id[m["madde_id"]] = m
            mevzuat_of[m["madde_id"]] = d["mevzuat_id"]
        if d.get("madde_prefix"):
            prefix_of[d["mevzuat_id"]] = d["madde_prefix"]
            continue
        first_id = d["maddeler"][0]["madde_id"] if d["maddeler"] else ""
        mm = re.match(r"madde:(.+?)_(?:m|em|gm)\d|madde:(.+?)_giris$", first_id)
        if mm:
            prefix_of[d["mevzuat_id"]] = mm.group(1) or mm.group(2)
    valid_ids = set(article_by_id)

    text_edges, doc_level_refs, unresolved = extract_edges_from_text(documents, valid_ids, prefix_of, level_of)
    expert_edges, skipped = build_expert_edges(article_by_id, mevzuat_of, level_of)

    # Tekilleştirme: aynı (kaynak, hedef) çiftinde metin atfı uzman eşlemesine tercih edilir
    merged: Dict[Tuple[str, str], ResolvedGraphEdge] = {}
    for e in expert_edges + text_edges:
        merged[(e.kaynak_madde_id, e.hedef_madde_id)] = e
    final_edges = sorted(merged.values(), key=lambda e: (e.kaynak_madde_id, e.hedef_madde_id))

    # Belge düzeyi atıfları tekilleştir
    seen_doc_refs = set()
    doc_refs_unique = []
    for r in doc_level_refs:
        key = (r["kaynak_madde_id"], r["hedef_mevzuat_id"])
        if key not in seen_doc_refs:
            seen_doc_refs.add(key)
            doc_refs_unique.append(r)

    hierarchy = build_document_hierarchy(documents, final_edges, doc_refs_unique, level_of)

    payload = {
        "surum": 2,
        "olusturma_zamani": datetime.now().isoformat(timespec="seconds"),
        "yontem": "metin içi atıf çözümleme (regex) + uzman eşlemeleri",
        "belge_sayisi": len(documents),
        "toplam_taranan_madde": len(article_by_id),
        "toplam_cozumlenen_atif_kenari": len(final_edges),
        "iliski_tipi_dagilimi": dict(Counter(e.iliski_tipi for e in final_edges)),
        "kaynak_dagilimi": dict(Counter(e.kaynak for e in final_edges)),
        "yon_dagilimi": dict(Counter(e.yon for e in final_edges)),
        "belgeler": [
            {
                "mevzuat_id": d["mevzuat_id"],
                "ad": d["ad"],
                "kisa_ad": d.get("kisa_ad") or d["ad"],
                "norm_turu": d["norm_turu"],
                "norm_seviyesi": d["norm_seviyesi"],
                "degistirilemez": bool(d.get("degistirilemez")),
                "madde_sayisi": len(d["maddeler"]),
            }
            for d in sorted(documents, key=lambda x: (x["norm_seviyesi"], x["mevzuat_id"]))
        ],
        "belge_hiyerarsisi": hierarchy,
        "edges": [e.model_dump() for e in final_edges],
        "belge_atiflari": doc_refs_unique,
        "cozumlenemeyen_atiflar": unresolved,
        "atlanan_uzman_eslemeleri": [list(s) for s in skipped],
    }
    (processed_dir / "citations_graph.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("=" * 80)
    print("ATIF GRAFI ÜRETİLDİ")
    print(f"  Belge / madde                 : {len(documents)} / {len(article_by_id)}")
    print(f"  Madde-madde kenarı            : {len(final_edges)}  {payload['kaynak_dagilimi']}")
    print(f"  Yön dağılımı                  : {payload['yon_dagilimi']}")
    print(f"  İlişki tipleri                : {payload['iliski_tipi_dagilimi']}")
    print(f"  Belge düzeyi atıf             : {len(doc_refs_unique)}")
    print(f"  Çözümlenemeyen madde atfı     : {len(unresolved)}")
    print(f"  Atlanan uzman eşlemesi        : {len(skipped)}")
    print("=" * 80)
    return payload


if __name__ == "__main__":
    run_citation_extraction()
