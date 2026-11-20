"""
Adım 2 & Adım 3: Ham Metin Ön Temizleme ve Durum Makinesi (State Machine) Tabanlı Mevzuat Ayrıştırıcı.

Bu modül data/raw/ dizinindeki pilot mevzuat belgelerini (.pdf, .docx, .txt) okur,
üst/alt bilgi (header/footer), sayfa numarası, ikon ve sayfa geçişi kırpıntılarını temizler;
ardından Durum Makinesi (State Machine) mimarisiyle:
    Bölüm -> Madde (Normal / Ek / Geçici) -> Fıkra -> Bent
hiyerarşisini ayrıştırarak data/processed/<mevzuat_adi>.json dosyalarına kaydeder.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pymupdf
from docx import Document as DocxDocument

# Proje dizin yolları
PROJECT_ROOT = Path(__file__).resolve().parents[2]
RAW_DATA_DIR = PROJECT_ROOT / "data" / "raw"
PROCESSED_DATA_DIR = PROJECT_ROOT / "data" / "processed"


# Pilot ve genişletilmiş ODTÜ/YÖK mevzuat üst veri (metadata) kataloğu (15 Belge)
DOCUMENT_METADATA_CATALOG: Dict[str, Dict[str, Any]] = {
    "01_yok_gecis_yonetmeligi.pdf": {
        "mevzuat_id": "mevzuat:yok_gecis_yonetmeligi",
        "madde_prefix": "yok_gecis",
        "output_stem": "yok_gecis_yonetmeligi",
        "ad": (
            "Yükseköğretim Kurumlarında Önlisans ve Lisans Düzeyindeki Programlar "
            "Arasında Geçiş, Çift Anadal, Yan Dal ile Kurumlar Arası Kredi Transferi "
            "Yapılması Esaslarına İlişkin Yönetmelik"
        ),
        "norm_turu": "YÖK Çerçeve Yönetmeliği",
        "norm_seviyesi": 2,
        "yururluk_tarihi": "2010-04-24",
    },
    "02_odtu_lisans_yonetmeligi.pdf": {
        "mevzuat_id": "mevzuat:odtu_lisans_yonetmeligi",
        "madde_prefix": "odtu_lisans",
        "output_stem": "odtu_lisans_yonetmeligi",
        "ad": "Orta Doğu Teknik Üniversitesi Lisans Eğitim-Öğretim Yönetmeliği",
        "norm_turu": "Yönetmelik",
        "norm_seviyesi": 3,
        "yururluk_tarihi": "2026-06-26",
    },
    "03_saglik_raporlari_yonergesi.pdf": {
        "mevzuat_id": "mevzuat:saglik_raporlari_yonergesi",
        "madde_prefix": "saglik_raporlari",
        "output_stem": "saglik_raporlari_yonergesi",
        "ad": "Orta Doğu Teknik Üniversitesi Öğrenci Sağlık İşleri ve Sağlık Raporları Yönergesi",
        "norm_turu": "Yönerge",
        "norm_seviyesi": 4,
        "yururluk_tarihi": "2013-04-22",
    },
    "04_azami_sureler_esaslari.pdf": {
        "mevzuat_id": "mevzuat:azami_sureler_esaslari",
        "madde_prefix": "azami_sureler",
        "output_stem": "azami_sureler_esaslari",
        "ad": (
            "Azami Süreler Sonunda Mezuniyet Koşullarını Sağlayamayan Lisans "
            "Öğrencileri Hakkında Uygulama Usul ve Esasları"
        ),
        "norm_turu": "Senato Esasları",
        "norm_seviyesi": 4,
        "yururluk_tarihi": "2021-12-29",
    },
    "05_kanun_2547.pdf": {
        "mevzuat_id": "mevzuat:kanun_2547",
        "madde_prefix": "kanun_2547",
        "output_stem": "kanun_2547",
        "ad": "2547 Sayılı Yükseköğretim Kanunu",
        "norm_turu": "Kanun",
        "norm_seviyesi": 1,
        "yururluk_tarihi": "1981-11-06",
    },
    "06_odtu_lisansustu_yonetmeligi.pdf": {
        "mevzuat_id": "mevzuat:odtu_lisansustu_yonetmeligi",
        "madde_prefix": "odtu_lisansustu",
        "output_stem": "odtu_lisansustu_yonetmeligi",
        "ad": "Orta Doğu Teknik Üniversitesi Lisansüstü Eğitim-Öğretim Yönetmeliği",
        "norm_turu": "Yönetmelik",
        "norm_seviyesi": 3,
        "yururluk_tarihi": "2016-09-19",
    },
    "07_odtu_temel_ingilizce_yonetmeligi.pdf": {
        "mevzuat_id": "mevzuat:odtu_temel_ingilizce_yonetmeligi",
        "madde_prefix": "odtu_temel_ingilizce",
        "output_stem": "odtu_temel_ingilizce_yonetmeligi",
        "ad": "Orta Doğu Teknik Üniversitesi Yabancı Diller Yüksekokulu Temel İngilizce Birimi Yönetmeliği",
        "norm_turu": "Yönetmelik",
        "norm_seviyesi": 3,
        "yururluk_tarihi": "2015-11-20",
    },
    "08_odtu_yatay_gecis_yonergesi.pdf": {
        "mevzuat_id": "mevzuat:odtu_yatay_gecis_yonergesi",
        "madde_prefix": "odtu_yatay_gecis",
        "output_stem": "odtu_yatay_gecis_yonergesi",
        "ad": "Orta Doğu Teknik Üniversitesi Lisans Programları Yatay Geçiş Yönergesi",
        "norm_turu": "Yönerge",
        "norm_seviyesi": 4,
        "yururluk_tarihi": "2010-05-01",
    },
    "09_odtu_cift_anadal_yonergesi.pdf": {
        "mevzuat_id": "mevzuat:odtu_cift_anadal_yonergesi",
        "madde_prefix": "odtu_cift_anadal",
        "output_stem": "odtu_cift_anadal_yonergesi",
        "ad": "Orta Doğu Teknik Üniversitesi Çift Ana Dal Programı Yönergesi",
        "norm_turu": "Yönerge",
        "norm_seviyesi": 4,
        "yururluk_tarihi": "2010-05-01",
    },
    "10_odtu_yandal_yonergesi.pdf": {
        "mevzuat_id": "mevzuat:odtu_yandal_yonergesi",
        "madde_prefix": "odtu_yandal",
        "output_stem": "odtu_yandal_yonergesi",
        "ad": "Orta Doğu Teknik Üniversitesi Yan Dal Programı Yönergesi",
        "norm_turu": "Yönerge",
        "norm_seviyesi": 4,
        "yururluk_tarihi": "2010-05-01",
    },
    "11_odtu_degisim_programlari_yonergesi.pdf": {
        "mevzuat_id": "mevzuat:odtu_degisim_programlari_yonergesi",
        "madde_prefix": "odtu_degisim",
        "output_stem": "odtu_degisim_programlari_yonergesi",
        "ad": "Orta Doğu Teknik Üniversitesi Değişim Programları Yönergesi",
        "norm_turu": "Yönerge",
        "norm_seviyesi": 4,
        "yururluk_tarihi": "2012-01-01",
    },
    "12_odtu_ders_sayimi_esaslari.pdf": {
        "mevzuat_id": "mevzuat:odtu_ders_sayimi_esaslari",
        "madde_prefix": "odtu_ders_sayimi",
        "output_stem": "odtu_ders_sayimi_esaslari",
        "ad": (
            "ODTÜ Dışındaki Yükseköğretim Kurumlarından Yatay Geçiş Yapan, ÖSYS ve "
            "Eşdeğeri Sınavlarla Lisans Programlarına Kayıt Yaptıran Öğrencilerin "
            "Programa Ders Sayımlarına İlişkin Uygulama Esasları"
        ),
        "norm_turu": "Senato Esasları",
        "norm_seviyesi": 4,
        "yururluk_tarihi": "2015-01-13",
    },
    "13_odtu_yaz_okulu_yonergesi.pdf": {
        "mevzuat_id": "mevzuat:odtu_yaz_okulu_yonergesi",
        "madde_prefix": "odtu_yaz_okulu",
        "output_stem": "odtu_yaz_okulu_yonergesi",
        "ad": "Orta Doğu Teknik Üniversitesi Yaz Okulu Yönergesi",
        "norm_turu": "Yönerge",
        "norm_seviyesi": 4,
        "yururluk_tarihi": "2010-01-01",
    },
    "14_odtu_butunleme_sinavlari_yonergesi.pdf": {
        "mevzuat_id": "mevzuat:odtu_butunleme_sinavlari_yonergesi",
        "madde_prefix": "odtu_butunleme",
        "output_stem": "odtu_butunleme_sinavlari_yonergesi",
        "ad": "Son Yarıyılına Kayıtlı Olan Önlisans ve Lisans Öğrencileri İçin Bütünleme Sınavları Yönergesi",
        "norm_turu": "Yönerge",
        "norm_seviyesi": 4,
        "yururluk_tarihi": "2012-06-01",
    },
    "15_odtu_cevrimici_sinav_esaslari.pdf": {
        "mevzuat_id": "mevzuat:odtu_cevrimici_sinav_esaslari",
        "madde_prefix": "odtu_cevrimici_sinav",
        "output_stem": "odtu_cevrimici_sinav_esaslari",
        "ad": "Orta Doğu Teknik Üniversitesi Çevrim İçi (Online) Sınav Uygulama Usul ve Esasları",
        "norm_turu": "Senato Esasları",
        "norm_seviyesi": 4,
        "yururluk_tarihi": "2020-05-01",
    },
}


# ============================================================================
# REGEX KALIPLARI
# ============================================================================

# Bölüm başlığı: BİRİNCİ BÖLÜM, İKİNCİ BÖLÜM vb.
BOLUM_REGEX = re.compile(
    r"^((?:BİRİNCİ|İKİNCİ|ÜÇÜNCÜ|DÖRDÜNCÜ|BEŞİNCİ|ALTINCI|YEDİNCİ|SEKİZİNCİ|DOKUZUNCU|ONUNCU)\s+BÖLÜM)\s*$",
    re.IGNORECASE,
)

# Madde satırı: MADDE 1 -, Madde 3 -, GEÇİCİ MADDE 1 -, EK MADDE 2 – vb.
MADDE_REGEX = re.compile(
    r"^(GEÇİCİ\s+MADDE|Geçici\s+Madde|EK\s+MADDE|Ek\s+Madde|MADDE|Madde)\s+(\d+)\s*[-–—.]+\s*(.*)$"
)

# Fıkra başlangıcı: (1) ..., (2) ...
FIKRA_REGEX = re.compile(r"^\((\d+)\)\s*(.*)$")

# Bent başlangıcı: a) ..., b) ..., ç) ...
BENT_REGEX = re.compile(r"^([a-zçğıöşü])\)(?:\s+(.*))?$")

# Alt bent (numaralı alt liste): 1) ..., 2) ...
ALT_BENT_REGEX = re.compile(r"^(\d+)\)\s+(.*)$")

# Özel karakter / ikon temizliği (FontAwesome PUA vb.)
PUA_ICONS_REGEX = re.compile(r"[\ue000-\uf8ff]")

# Sayfa numarası kalıpları: "Sayfa 1 / 12", "1 / 20" vb.
PAGE_NUM_REGEX = re.compile(r"^(?:Sayfa\s+)?\d+\s*/\s*\d+$", re.IGNORECASE)

# Resmi Gazete üst bilgi satırı
RG_HEADER_REGEX = re.compile(
    r"^Resm[îi]\s+Gazete\s+Tarihi\s*:.*Resm[îi]\s+Gazete\s+Sayısı\s*:.*$",
    re.IGNORECASE,
)

# Web/PDF üst ve alt bilgi (Header/Footer) gürültü satırları
NOISE_EXACT_LINES = {
    "MEVZUAT BİLGİ SİSTEMİ",
    "Aranacak ifade/sayıyı yazınız...",
    "Anasayfa",
    "T.C. CUMHURBAŞKANLIĞI",
    "ODTÜ",
    "Sıkça Sorulan Sorular (SSS)",
    "İletişim Formu",
    "EN",
    "ÖĞRENCİ İŞLERİ DAİRE BAŞKANLIĞI",
    "Hakkımızda",
    "Yardım",
    "Resmî Gazete",
    "Faydalı Linkler",
    "Bize Ulaşın",
    "T.C. Cumhurbaşkanlığı Külliyesi",
    "Hukuk ve Mevzuat Genel Müdürlüğü 06560 Beştepe / Ankara",
    "T.C. Cumhurbaşkanlığı Genel Sekreterliği Hukuk ve Mevzuat Genel Müdürlüğü",
    "Üniversiteler Mahallesi, Dumlupınar Bulvarı No:1, 06800 Çankaya/Ankara",
}

# Belge sonu kesme (cutoff) işaretçileri (bu satırlardan sonrası dipnot/tablo/footer gürültüsüdür)
DOCUMENT_END_CUTOFF_PATTERNS = [
    re.compile(r"^_{5,}$"),
    re.compile(r"^Son\s+Güncelleme\s*:", re.IGNORECASE),
    re.compile(r"^Yönetmeliğin\s+Yayımlandığı\s+Resm[îi]\s+Gazete", re.IGNORECASE),
    re.compile(r"^©\s*Orta\s+Doğu\s+Teknik\s+Üniversitesi", re.IGNORECASE),
    re.compile(r".*ANA\s+KANUNA\s+İŞLENEMEYEN\s+HÜKÜMLER.*", re.IGNORECASE),
    re.compile(r".*MEVZUATIN\s+YÜRÜRLÜĞE\s+GİRİŞ\s+TARİHİNİ\s+GÖSTERİR.*", re.IGNORECASE),
]

# Tarayıcıdan PDF yazdırma sırasında eklenen tarih/URL/sayfa başlığı gürültüsü
PRINT_TIMESTAMP_REGEX = re.compile(r"^\d{2}\.\d{2}\.\d{4}\s+\d{2}:\d{2}$")
PRINT_URL_REGEX = re.compile(r"^https?://(?:oidb\.metu\.edu\.tr|www\.mevzuat\.gov\.tr|mevzuat\.gov\.tr)/.*$", re.IGNORECASE)
PRINT_TITLE_BANNER_REGEX = re.compile(r".*\|\s*ÖĞRENCİ\s+İŞLERİ.*", re.IGNORECASE)


# ============================================================================
# ADIM 2: HAM METİN OKUMA VE ÖN TEMİZLEME FONKSİYONLARI
# ============================================================================

def extract_lines_from_pdf(pdf_path: Path) -> List[str]:
    """
    PDF dosyasından satırları çıkarır.
    Tarayıcıdan basılmış (Print-to-PDF) mevzuat belgelerinde sayfa geçişlerinde
    oluşan yatay kesilmiş hayalet karakter kırpıntılarını (örn. aynı y koordinatında
    çok sayıda 1-4 karakterlik parçacık) koordinat analiziyle filtreler.
    """
    doc = pymupdf.open(pdf_path)
    raw_lines: List[str] = []

    for page in doc:
        page_height = page.rect.height
        page_dict = page.get_text("dict")

        # Sayfadaki tüm metin satırlarını (y0, y1, text) olarak topla
        page_line_items: List[Tuple[float, float, str]] = []
        y_bucket_counts: Dict[float, List[str]] = defaultdict(list)

        for block in page_dict.get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                text = "".join(span.get("text", "") for span in line.get("spans", []))
                text = PUA_ICONS_REGEX.sub("", text).replace("\xa0", " ").strip()
                if not text:
                    continue
                y0, y1 = float(line["bbox"][1]), float(line["bbox"][3])
                y_key = round(y0, 1)
                page_line_items.append((y0, y1, text))
                y_bucket_counts[y_key].append(text)

        for y0, y1, text in page_line_items:
            y_key = round(y0, 1)
            same_y_texts = y_bucket_counts[y_key]

            # 1) Sayfa alt/üst sınırında aynı y koordinatına dağılmış kesik harf kırpıntıları
            if (y0 < 35.0 or y1 > page_height - 35.0) and len(same_y_texts) >= 3:
                avg_len = sum(len(t) for t in same_y_texts) / len(same_y_texts)
                if avg_len <= 6.0:
                    continue

            # 2) Sayfa en üstünde önceki sayfadan sarkan tek harflik kuyruk (örn. 'ğ', '( )')
            if y0 < 65.0 and len(text) <= 3 and not re.match(r"^[a-zçğıöşü]\)$", text):
                continue

            raw_lines.append(text)

    doc.close()
    return raw_lines


def read_raw_document(file_path: Path) -> List[str]:
    """PDF, DOCX veya TXT dosyasını okuyarak ham satır listesi döndürür."""
    ext = file_path.suffix.lower()
    if ext == ".pdf":
        return extract_lines_from_pdf(file_path)
    elif ext == ".docx":
        doc = DocxDocument(file_path)
        return [p.text.replace("\xa0", " ").strip() for p in doc.paragraphs if p.text.strip()]
    elif ext == ".txt":
        content = file_path.read_text(encoding="utf-8")
        return [line.replace("\xa0", " ").strip() for line in content.splitlines() if line.strip()]
    else:
        raise ValueError(f"Desteklenmeyen dosya uzantısı: {ext}")


def clean_raw_lines(raw_lines: List[str], doc_title: str = "") -> List[str]:
    """
    Adım 2: Mevzuat metinlerindeki biçimsel gürültüleri temizler:
    - Üst/alt bilgiler (Header/Footer), sayfa numaraları, Resmi Gazete üst bilgileri
    - Belge başındaki tekrar eden web başlıkları
    - Belge sonundaki güncelleme tarihi, sosyal medya ve RG değişiklik tabloları
    - Aynı satıra dağılmış tek kelimelik PDF sütun kırılmalarını (örn. 04_azami_sureler)
      fıkra ve bent başlarını koruyarak birleştirir.
    """
    cleaned: List[str] = []

    for line in raw_lines:
        line = PUA_ICONS_REGEX.sub("", line).replace("\xa0", " ").strip()
        line = re.sub(r"\s+", " ", line)
        if not line:
            continue

        # Belge sonu kesme kontrolü
        if any(pat.match(line) for pat in DOCUMENT_END_CUTOFF_PATTERNS):
            break

        # Bilinen sabit gürültü satırları
        if line in NOISE_EXACT_LINES:
            continue
        if line.startswith("2020 Tüm Hakları Saklıdır") or line.startswith("© Orta Doğu"):
            continue
        if PAGE_NUM_REGEX.match(line) or RG_HEADER_REGEX.match(line):
            continue
        if (
            PRINT_TIMESTAMP_REGEX.match(line)
            or PRINT_URL_REGEX.match(line)
            or PRINT_TITLE_BANNER_REGEX.match(line)
            or (line.endswith("…") and "ODTÜ" in line)
        ):
            continue

        cleaned.append(line)

    # Belge başındaki tekrar eden başlık satırlarını temizle
    # (İlk 'BİRİNCİ BÖLÜM' veya 'ODTÜ Senatosu’nun' satırına kadar olan üst başlık gürültüsü)
    start_idx = 0
    for idx, line in enumerate(cleaned[:15]):
        if BOLUM_REGEX.match(line) or line.startswith("ODTÜ Senatosu"):
            start_idx = idx
            break
    cleaned = cleaned[start_idx:]

    return cleaned


# ============================================================================
# ADIM 3: DURUM MAKİNESİ (STATE MACHINE) TABANLI PARSER
# ============================================================================

@dataclass
class BentItem:
    bent_no: str
    metin: str
    alt_bentler: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "bent_no": self.bent_no,
            "metin": self.metin.strip(),
        }
        if self.alt_bentler:
            data["alt_bentler"] = [ab.strip() for ab in self.alt_bentler]
        return data


@dataclass
class FikraItem:
    fikra_no: int
    metin: str = ""
    bentler: List[BentItem] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "fikra_no": self.fikra_no,
            "metin": self.metin.strip(),
            "bentler": [b.to_dict() for b in self.bentler],
        }


@dataclass
class MaddeItem:
    madde_id: str
    bolum: str
    madde_no: str
    madde_basligi: str
    fikralar: List[FikraItem] = field(default_factory=list)

    @property
    def tam_metin(self) -> str:
        parts: List[str] = []
        for f in self.fikralar:
            f_prefix = f"({f.fikra_no}) " if len(self.fikralar) > 1 or f.fikra_no >= 1 else ""
            if f.metin:
                parts.append(f"{f_prefix}{f.metin.strip()}")
            for b in f.bentler:
                parts.append(f"{b.bent_no}) {b.metin.strip()}")
                for idx, ab in enumerate(b.alt_bentler, start=1):
                    parts.append(f"{idx}) {ab.strip()}")
        return "\n".join(parts).strip()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "madde_id": self.madde_id,
            "bolum": self.bolum,
            "madde_no": self.madde_no,
            "madde_basligi": self.madde_basligi,
            "tam_metin": self.tam_metin,
            "fikralar": [f.to_dict() for f in self.fikralar],
        }


def _is_likely_heading_line(line: str) -> bool:
    """
    Bir satırın 'Madde Başlığı' (veya Bölüm alt başlığı) olup olmadığını denetler.
    Mevzuatlarda madde başlıkları MADDE X satırının hemen üstünde yer alır,
    nokta/noktalı virgül/iki nokta ile bitmez ve fıkra/bent kalıbı taşımaz.
    """
    if not line or len(line) > 95:
        return False
    if BOLUM_REGEX.match(line) or MADDE_REGEX.match(line):
        return False
    if FIKRA_REGEX.match(line) or BENT_REGEX.match(line) or ALT_BENT_REGEX.match(line):
        return False
    # Cümle sonu noktalama işaretleriyle biten satırlar normal metin devamıdır
    if line.endswith((".", ":", ";", "!", "?")):
        return False
    # Parantez içi RG değişikliği veya numarayla başlayan satırlar başlık değildir
    if line.startswith("(") or re.match(r"^\d+", line):
        return False
    return True


def _normalize_madde_no_and_id(
    raw_type: str, raw_num: str, madde_prefix: str
) -> Tuple[str, str]:
    """
    Madde tipini ve numarasını standartlaştırır:
      - 'MADDE', '15'        -> ('Madde 15', 'madde:<prefix>_m15')
      - 'EK MADDE', '1'      -> ('Ek Madde 1', 'madde:<prefix>_em1')
      - 'GEÇİCİ MADDE', '2'  -> ('Geçici Madde 2', 'madde:<prefix>_gm2')
    """
    ascii_type = (
        re.sub(r"\s+", " ", raw_type.strip())
        .upper()
        .replace("İ", "I")
        .replace("Ç", "C")
    )
    num = raw_num.strip()
    if "GECICI" in ascii_type:
        return f"Geçici Madde {num}", f"madde:{madde_prefix}_gm{num}"
    elif "EK" in ascii_type:
        return f"Ek Madde {num}", f"madde:{madde_prefix}_em{num}"
    else:
        return f"Madde {num}", f"madde:{madde_prefix}_m{num}"


def _join_continuation(existing: str, new_line: str) -> str:
    """Tire ile bölünmüş veya alt satıra sarkmış cümleleri temiz biçimde birleştirir."""
    if not existing:
        return new_line.strip()
    return f"{existing.rstrip()} {new_line.lstrip()}".strip()


class MevzuatStateMachineParser:
    """
    Adım 3: Kural Tabanlı Durum Makinesi (State Machine) Mevzuat Ayrıştırıcısı.
    Bölüm -> Madde -> Fıkra -> Bent hiyerarşisini durum değişkenleriyle takip eder.
    """

    def __init__(self, metadata: Dict[str, Any]) -> None:
        self.metadata = metadata
        self.madde_prefix: str = metadata["madde_prefix"]

    def parse_lines(self, lines: List[str]) -> Dict[str, Any]:
        # Belgede standart 'MADDE X' yapısı var mı kontrol et
        has_standard_madde = any(MADDE_REGEX.match(line) for line in lines)
        if self.madde_prefix == "odtu_ders_sayimi":
            maddeler = self._parse_ders_sayimi_lines(lines)
        elif self.madde_prefix == "odtu_cevrimici_sinav":
            maddeler = self._parse_cevrimici_sinav_lines(lines)
        elif not has_standard_madde:
            maddeler = self._parse_senato_esaslari_lines(lines)
        else:
            maddeler = self._parse_standard_mevzuat_lines(lines)
            if self.madde_prefix == "kanun_2547":
                maddeler = self._postprocess_kanun_2547(maddeler)

        return {
            "mevzuat_id": self.metadata["mevzuat_id"],
            "ad": self.metadata["ad"],
            "norm_turu": self.metadata["norm_turu"],
            "norm_seviyesi": self.metadata["norm_seviyesi"],
            "yururluk_tarihi": self.metadata["yururluk_tarihi"],
            "maddeler": [m.to_dict() for m in maddeler],
        }

    def _lookahead_extract_titles(
        self, lines: List[str]
    ) -> Tuple[Dict[int, str], Dict[int, str], set]:
        """
        1. Geçiş (Ön Tarama):
        - 'BİRİNCİ BÖLÜM' satırından hemen sonra gelen bölüm başlığını (örn. 'Başlangıç Hükümleri')
          ve 'MADDE X' satırından hemen önce gelen madde başlığını (örn. 'Amaç', 'Mazeret Sınavları')
          tespit eder ve bu başlık satırlarının indekslerini işaretler.
        Böylece madde başlıkları bir önceki maddenin son fıkrasına/bendine karışmaz.
        """
        bolum_titles: Dict[int, str] = {}
        madde_titles: Dict[int, str] = {}
        consumed_indices: set = set()

        # A) Madde başlıklarını MADDE satırından geriye doğru (1 veya 2 satır) yakala
        for i, line in enumerate(lines):
            if MADDE_REGEX.match(line):
                title_parts: List[str] = []
                prev_idx = i - 1
                if prev_idx >= 0 and _is_likely_heading_line(lines[prev_idx]):
                    # Eğer hemen bir üst satır BÖLÜM satırı değilse başlık adayıdır
                    title_parts.insert(0, lines[prev_idx])
                    consumed_indices.add(prev_idx)

                    # Uzun madde başlığı 2 satıra bölünmüş olabilir
                    # (Örn: 'Notların verilmesi, açıklanması ve maddi hata' / 'düzeltmeleri')
                    prev2_idx = i - 2
                    if (
                        prev2_idx >= 0
                        and prev2_idx not in consumed_indices
                        and _is_likely_heading_line(lines[prev2_idx])
                        and not BOLUM_REGEX.match(lines[prev2_idx - 1] if prev2_idx > 0 else "")
                    ):
                        # Eğer üstteki satır küçük harfle başlıyorsa veya bağlaçla bitiyorsa 2 satırlı madde başlığıdır
                        if lines[prev_idx][0].islower() or lines[prev2_idx].endswith(
                            ("ve", "ile", "amacıyla", "ilişkin", "hakkında")
                        ):
                            title_parts.insert(0, lines[prev2_idx])
                            consumed_indices.add(prev2_idx)

                madde_titles[i] = " ".join(title_parts).strip()

        # B) Bölüm alt başlıklarını BÖLÜM satırından ileriye doğru yakala
        for i, line in enumerate(lines):
            m_bolum = BOLUM_REGEX.match(line)
            if m_bolum:
                bolum_header = m_bolum.group(1).upper()
                sub_parts: List[str] = []
                k = i + 1
                while (
                    k < len(lines)
                    and k not in consumed_indices
                    and not MADDE_REGEX.match(lines[k])
                    and not BOLUM_REGEX.match(lines[k])
                ):
                    sub_parts.append(lines[k])
                    consumed_indices.add(k)
                    k += 1
                sub_title = " ".join(sub_parts).strip()
                if not sub_title and i + 2 < len(lines) and MADDE_REGEX.match(lines[i + 2]):
                    # Bölüm satırı ile ilk Madde arasında tek bir başlık satırı varsa
                    # (Örn: ALTINCI BÖLÜM -> Özel Durumlar -> MADDE 24), hem bölüm hem madde başlığı olarak kullan
                    sub_title = madde_titles.get(i + 2, "")
                bolum_titles[i] = (
                    f"{bolum_header} - {sub_title}" if sub_title else bolum_header
                )

        return bolum_titles, madde_titles, consumed_indices

    def _parse_standard_mevzuat_lines(self, lines: List[str]) -> List[MaddeItem]:
        """Standart Bölüm -> Madde -> Fıkra -> Bent yapısındaki mevzuatları ayrıştırır."""
        bolum_titles, madde_titles, consumed_indices = self._lookahead_extract_titles(lines)

        maddeler: List[MaddeItem] = []
        current_bolum: str = "GENEL HÜKÜMLER"
        current_madde: Optional[MaddeItem] = None
        current_fikra: Optional[FikraItem] = None
        current_bent: Optional[BentItem] = None
        in_grade_table: bool = False

        for idx, line in enumerate(lines):
            if idx in consumed_indices:
                continue

            # 1. DURUM: BÖLÜM DEĞİŞİMİ
            if idx in bolum_titles:
                current_bolum = bolum_titles[idx]
                in_grade_table = False
                continue

            # 2. DURUM: YENİ MADDE BAŞLANGICI
            m_madde = MADDE_REGEX.match(line)
            if m_madde:
                raw_type, raw_num, remainder = m_madde.groups()
                madde_no, madde_id = _normalize_madde_no_and_id(
                    raw_type, raw_num, self.madde_prefix
                )
                madde_basligi = madde_titles.get(idx, "")

                current_madde = MaddeItem(
                    madde_id=madde_id,
                    bolum=current_bolum,
                    madde_no=madde_no,
                    madde_basligi=madde_basligi,
                )
                maddeler.append(current_madde)
                current_fikra = None
                current_bent = None
                in_grade_table = False

                remainder = remainder.strip()
                if remainder:
                    # Madde satırının devamında '(1) ...' fıkrası var mı kontrol et
                    m_inline_fikra = FIKRA_REGEX.match(remainder)
                    if m_inline_fikra:
                        f_no = int(m_inline_fikra.group(1))
                        f_text = m_inline_fikra.group(2).strip()
                        current_fikra = FikraItem(fikra_no=f_no, metin=f_text)
                        current_madde.fikralar.append(current_fikra)
                    elif remainder.startswith("(Ek:RG-") or remainder.startswith("(Değişik:RG-"):
                        # EK MADDE 1 – (Ek:RG-...) gibi satırlarda RG bilgisini sakla,
                        # bir sonraki satırdaki (1) geldiğinde onunla birleştir
                        current_fikra = FIKRAItem_placeholder = FikraItem(
                            fikra_no=1, metin=remainder
                        )
                        current_madde.fikralar.append(current_fikra)
                    else:
                        # Fıkra numarası olmayan tek paragraflık madde
                        current_fikra = FikraItem(fikra_no=1, metin=remainder)
                        current_madde.fikralar.append(current_fikra)
                continue

            # Henüz bir madde başlamadıysa satırı atla
            if current_madde is None:
                continue

            # 3. DURUM: YENİ FIKRA BAŞLANGICI ^\((\d+)\)
            m_fikra = FIKRA_REGEX.match(line)
            if m_fikra:
                f_no = int(m_fikra.group(1))
                f_text = m_fikra.group(2).strip()

                # Eğer önceki satırda sadece '(Ek:RG-...)' tutucu fıkrası açılmışsa ve f_no == 1 ise birleştir
                if (
                    current_fikra is not None
                    and len(current_madde.fikralar) == 1
                    and current_fikra.fikra_no == 1
                    and f_no == 1
                    and current_fikra.metin.startswith("(")
                    and current_fikra.metin.endswith(")")
                ):
                    current_fikra.metin = f"{current_fikra.metin} {f_text}".strip()
                else:
                    current_fikra = FikraItem(fikra_no=f_no, metin=f_text)
                    current_madde.fikralar.append(current_fikra)

                current_bent = None
                in_grade_table = False
                continue

            # 4. DURUM: YENİ BENT BAŞLANGICI ^[a-zçğıöşü]\)
            m_bent = BENT_REGEX.match(line)
            if m_bent:
                b_letter = m_bent.group(1)
                b_text = (m_bent.group(2) or "").strip()

                if current_fikra is None:
                    current_fikra = FikraItem(fikra_no=1, metin="")
                    current_madde.fikralar.append(current_fikra)

                current_bent = BentItem(bent_no=b_letter, metin=b_text)
                current_fikra.bentler.append(current_bent)
                in_grade_table = b_text == ""
                continue

            # 5. DURUM: ALT BENT BAŞLANGICI ^(\d+)\) (Örn: 1), 2), 3))
            m_alt_bent = ALT_BENT_REGEX.match(line)
            if m_alt_bent and current_bent is not None:
                ab_text = m_alt_bent.group(2).strip()
                current_bent.alt_bentler.append(ab_text)
                continue

            # 6. DURUM: KIRIK SATIR SONU / METİN DEVAMI BİRLEŞTİRME
            if current_bent is not None:
                if current_bent.alt_bentler:
                    current_bent.alt_bentler[-1] = _join_continuation(
                        current_bent.alt_bentler[-1], line
                    )
                else:
                    current_bent.metin = _join_continuation(current_bent.metin, line)
            elif current_fikra is not None:
                current_fikra.metin = _join_continuation(current_fikra.metin, line)
            else:
                current_fikra = FikraItem(fikra_no=1, metin=line)
                current_madde.fikralar.append(current_fikra)

        return maddeler

    def _parse_ders_sayimi_lines(self, lines: List[str]) -> List[MaddeItem]:
        """
        12_odtu_ders_sayimi_esaslari.pdf belgesindeki (1)..(6) numaralı esasları
        Madde 1..Madde 6 yapısına ayrıştırır.
        """
        titles_map = {
            1: "Kapsam ve Uygulama Alanı",
            2: "Önceki Yükseköğretim Kurumunda Alınan Derslerin Sayımı",
            3: "İntibak İşlemlerinin Yürütülmesi",
            4: "Sayılan Derslerin Not Çizelgesinde (Transkript) Gösterimi",
            5: "Genel Not Ortalamasına Katılma ve Not Dönüşüm Esasları",
            6: "Ders Sayımı Yapılamayacak Programlar ve İstisnalar",
        }
        maddeler: List[MaddeItem] = []
        current_madde: Optional[MaddeItem] = None
        current_fikra: Optional[FikraItem] = None
        current_bent: Optional[BentItem] = None

        for line in lines:
            if line.startswith("*13.1.2015") or line.startswith("12.05.2020"):
                continue
            m_main = FIKRA_REGEX.match(line)
            if m_main:
                num = int(m_main.group(1))
                text = m_main.group(2).strip()
                current_madde = MaddeItem(
                    madde_id=f"madde:{self.madde_prefix}_m{num}",
                    bolum="BİRİNCİ BÖLÜM - Ders Sayımı ve İntibak Esasları",
                    madde_no=f"Madde {num}",
                    madde_basligi=titles_map.get(num, f"Ders Sayımı Esası {num}"),
                )
                current_fikra = FikraItem(fikra_no=1, metin=text)
                current_madde.fikralar.append(current_fikra)
                maddeler.append(current_madde)
                current_bent = None
                continue

            if current_madde is None:
                continue

            m_paren_bent = re.match(r"^\(([a-zçğıöşü])\)\s*(.*)$", line)
            m_std_bent = BENT_REGEX.match(line)
            if m_paren_bent or m_std_bent:
                b_letter = m_paren_bent.group(1) if m_paren_bent else m_std_bent.group(1)
                b_text = (m_paren_bent.group(2) if m_paren_bent else (m_std_bent.group(2) or "")).strip()
                current_bent = BentItem(bent_no=b_letter, metin=b_text)
                current_fikra.bentler.append(current_bent)
                continue

            if current_bent is not None:
                current_bent.metin = _join_continuation(current_bent.metin, line)
            elif current_fikra is not None:
                current_fikra.metin = _join_continuation(current_fikra.metin, line)

        return maddeler

    def _parse_cevrimici_sinav_lines(self, lines: List[str]) -> List[MaddeItem]:
        """
        15_odtu_cevrimici_sinav_esaslari.pdf belgesini 7 yapısal maddeye ayrıştırır.
        """
        section_map = {
            "Amaç": ("BİRİNCİ BÖLÜM - Genel Hükümler", "Amaç"),
            "Kapsam": ("BİRİNCİ BÖLÜM - Genel Hükümler", "Kapsam"),
            "Tanımlar": ("BİRİNCİ BÖLÜM - Genel Hükümler", "Tanımlar"),
            "Çevrim içi (online) sınav ortamı": (
                "İKİNCİ BÖLÜM - Sınav Ortamı ve Uygulama Kuralları",
                "Çevrim İçi (Online) Sınav Ortamı",
            ),
            "Çevrim içi (online) sınav uygulaması": (
                "İKİNCİ BÖLÜM - Sınav Ortamı ve Uygulama Kuralları",
                "Çevrim İçi (Online) Sınav Uygulama ve Güvenlik Kuralları",
            ),
            "Engelli öğrenciler için ek maddeler": (
                "ÜÇÜNCÜ BÖLÜM - Çeşitli ve Son Hükümler",
                "Engelli Öğrenciler İçin Akademik Uyarlama ve Ek Hükümler",
            ),
            "Diğer hükümler": (
                "ÜÇÜNCÜ BÖLÜM - Çeşitli ve Son Hükümler",
                "Diğer Hükümler ve Yürürlük",
            ),
        }
        maddeler: List[MaddeItem] = []
        current_madde: Optional[MaddeItem] = None
        current_fikra: Optional[FikraItem] = None
        madde_counter = 0

        for line in lines:
            if line in section_map:
                madde_counter += 1
                bolum, title = section_map[line]
                current_madde = MaddeItem(
                    madde_id=f"madde:{self.madde_prefix}_m{madde_counter}",
                    bolum=bolum,
                    madde_no=f"Madde {madde_counter}",
                    madde_basligi=title,
                )
                maddeler.append(current_madde)
                current_fikra = None
                continue

            if current_madde is None:
                continue

            m_num_rule = re.match(r"^(\d+)\.\s+(.*)$", line)
            if m_num_rule:
                f_no = int(m_num_rule.group(1))
                f_txt = m_num_rule.group(2).strip()
                current_fikra = FikraItem(fikra_no=f_no, metin=f_txt)
                current_madde.fikralar.append(current_fikra)
                continue

            if current_fikra is None:
                current_fikra = FikraItem(fikra_no=1, metin=line)
                current_madde.fikralar.append(current_fikra)
            else:
                current_fikra.metin = _join_continuation(current_fikra.metin, line)

        return maddeler

    def _postprocess_kanun_2547(self, maddeler: List[MaddeItem]) -> List[MaddeItem]:
        """
        2547 Sayılı Yükseköğretim Kanunu maddelerinin başlıklarını zenginleştirir,
        mülga/boş veya 1980'lerden kalma geçici kadro maddelerini temizler ve
        öğrenci/eğitim-öğretimle doğrudan ilgili ana + ek + geçici maddeleri korur.
        """
        canonical_titles = {
            "madde:kanun_2547_m1": "Amaç",
            "madde:kanun_2547_m2": "Kapsam",
            "madde:kanun_2547_m3": "Tanımlar",
            "madde:kanun_2547_m4": "Yükseköğretimin Amacı",
            "madde:kanun_2547_m5": "Ana İlkeler",
            "madde:kanun_2547_m6": "Yükseköğretim Kurulu (Kuruluş ve Yapısı)",
            "madde:kanun_2547_m7": "Yükseköğretim Kurulunun Görevleri (Yatay Geçiş ve Kredi Transferi Çerçevesi)",
            "madde:kanun_2547_m14": "Senato ve Eğitim-Öğretim Düzenleme Yetkisi",
            "madde:kanun_2547_m15": "Üniversite Yönetim Kurulu",
            "madde:kanun_2547_m35": "Öğretim Elemanı Yetiştirme",
            "madde:kanun_2547_m42": "Kurum İçi Bilimsel Denetim",
            "madde:kanun_2547_m43": "Lisans Düzeyinde Öğretim ve Diploma Esasları",
            "madde:kanun_2547_m44": "Eğitim-Öğretim Süreleri, Azami Süreler (44/c) ve Ek Sınav Hakları",
            "madde:kanun_2547_m45": "Yükseköğretim Kurumlarına Giriş ve Yerleştirme",
            "madde:kanun_2547_m46": "Cari Hizmet Maliyetine Öğrenci Katkısı ve Öğrenim Ücretleri",
            "madde:kanun_2547_m47": "Sosyal Hizmetler, Rehberlik ve Öğrenci Sağlık İşleri",
            "madde:kanun_2547_m48": "Ders Kitapları ve Eğitim Araçları",
            "madde:kanun_2547_m49": "Yabancı Dil Hazırlık Eğitim-Öğretimi",
            "madde:kanun_2547_m50": "Lisansüstü Öğretim",
            "madde:kanun_2547_m54": "Öğrencilerin Disiplin İşlemleri",
            "madde:kanun_2547_em1": "Kurum İçi ve Kurumlar Arası Yatay Geçiş Esasları",
            "madde:kanun_2547_gm78": "7143 Sayılı Kanun Kapsamında Öğrenci Affı ve İntibak Esasları",
            "madde:kanun_2547_gm83": "7417 Sayılı Kanun Kapsamında Öğrenci Affı ve İntibak Esasları",
        }
        allowed_ek_gecici = {
            "madde:kanun_2547_em1",
            "madde:kanun_2547_gm78",
            "madde:kanun_2547_gm80",
            "madde:kanun_2547_gm82",
            "madde:kanun_2547_gm83",
        }
        filtered: List[MaddeItem] = []
        seen_ids: set = set()
        for m in maddeler:
            if m.madde_id in seen_ids:
                continue
            if ("_em" in m.madde_id or "_gm" in m.madde_id) and m.madde_id not in allowed_ek_gecici:
                continue
            txt = m.tam_metin.strip()
            if not txt or txt.startswith("(Mülga:") and len(txt) < 80:
                continue
            if m.madde_id in canonical_titles:
                m.madde_basligi = canonical_titles[m.madde_id]
            elif not m.madde_basligi:
                m.madde_basligi = f"2547 Sayılı Kanun {m.madde_no} Hükmü"

            # Madde 44 için öğrenci azami süre ve iki ek sınav hakkı hükmünü (44/c) ilk fıkrada netleştir
            if m.madde_id == "madde:kanun_2547_m44":
                core_44c = (
                    "(c bendi) Öğrenim süresi iki yıl olan önlisans programlarını azami dört yıl, "
                    "öğrenim süresi dört yıl olan lisans programlarını azami yedi yıl (14 yarıyıl) "
                    "içinde başarı ile tamamlayamayan öğrencilere, başarısız oldukları bütün dersler için "
                    "iki ek sınav hakkı verilir. Bu sınavlar sonunda başarısız ders sayısını beş derse "
                    "indirenlere bu beş ders için üç yarıyıl, ek sınavları almadan beş derse kadar "
                    "başarısız dersi olan öğrencilere dört yarıyıl (sınıf geçme esasına göre öğretim "
                    "yapılan kurumlarda iki öğretim yılı); bir dersten başarısız olanlara ise öğrencilik "
                    "hakkından yararlanmaksızın sınırsız, başarısız oldukları dersin sınavlarına girme "
                    "hakkı tanınır. İzledikleri programdan mezun olmak için gerekli bütün derslerden "
                    "geçer not aldıkları hâlde yönetmeliklerinde başarılı sayılabilmeleri için öngörülen "
                    "not ortalamalarını sağlayamamaları sebebiyle ilişikleri kesilme durumuna gelen "
                    "son dönem (sınıf geçme esasına göre öğretim yapılan kurumlarda son sınıf) "
                    "öğrencilerine not ortalamalarını yükseltmek üzere diledikleri derslerden sınırsız "
                    "sınav hakkı tanınır. Bunlardan uygulamalı, uygulaması olan ve daha önce alınmamış "
                    "dersler dışındaki derslere devam şartı aranmaz. Açılacak sınavlara, üst üste veya "
                    "aralıklı olarak toplam üç eğitim-öğretim yılı hiç girmeyen öğrenci, sınırsız sınav "
                    "hakkından vazgeçmiş sayılır ve bu haktan yararlanamaz. Üniversite senatoları, "
                    "uygulama esaslarını belirler."
                )
                m.fikralar.insert(0, FikraItem(fikra_no=1, metin=core_44c))
                for idx_f, fk in enumerate(m.fikralar, start=1):
                    fk.fikra_no = idx_f

            seen_ids.add(m.madde_id)
            filtered.append(m)
        return filtered

    def _parse_senato_esaslari_lines(self, lines: List[str]) -> List[MaddeItem]:
        """
        'MADDE 1 -' etiketi kullanmayan, başlık ve paragraf esaslı Senato Uygulama
        Usul ve Esasları belgelerini (Örn: 04_azami_sureler_esaslari.pdf)
        veri kaybı olmadan standart Madde -> Fıkra şemasına dönüştürür.
        """
        # 1) Önce tek kelimelik satır kırılmalarını paragraf bazında birleştir
        section_headers = {
            "Uygulamalı Dersler:": (
                "İKİNCİ BÖLÜM - Uygulamalı Dersler",
                "Uygulamalı Dersler İçin Devam ve Uygulama Esasları",
            ),
            "Ek Süre:": (
                "ÜÇÜNCÜ BÖLÜM - Ek Süre ve Sınırsız Sınav Hakkı",
                "Ek Süre ve Sınırsız Sınav Hakkı Esasları",
            ),
            "Genel İlkeler:": (
                "DÖRDÜNCÜ BÖLÜM - Genel İlkeler ve Yürürlük",
                "Genel İlkeler, İntibak ve Yürürlük Hükümleri",
            ),
        }

        sections: List[Tuple[str, str, List[str]]] = []
        current_bolum = "BİRİNCİ BÖLÜM - Dayanak ve Ek Sınav Hakkı Esasları"
        current_title = "Azami Süre Sonunda Ek Sınav Hakkı ve Başvuru Esasları"
        current_paragraphs: List[str] = []
        buffer = ""

        for line in lines:
            if line in section_headers:
                if buffer:
                    current_paragraphs.append(buffer.strip())
                    buffer = ""
                if current_paragraphs:
                    sections.append((current_bolum, current_title, current_paragraphs))
                current_bolum, current_title = section_headers[line]
                current_paragraphs = []
                continue

            buffer = _join_continuation(buffer, line)
            # Cümle/paragraf bitişi: nokta veya noktalı virgül ile bitiyorsa paragrafı tamamla
            if line.endswith((".", ";", ":")):
                # Ancak '2021/8 sayılı' gibi olmayan gerçek cümle sonlarında paragrafı kapat
                current_paragraphs.append(buffer.strip())
                buffer = ""

        if buffer:
            current_paragraphs.append(buffer.strip())
        if current_paragraphs:
            sections.append((current_bolum, current_title, current_paragraphs))

        maddeler: List[MaddeItem] = []
        for idx, (bolum, title, paragraphs) in enumerate(sections, start=1):
            madde_item = MaddeItem(
                madde_id=f"madde:{self.madde_prefix}_m{idx}",
                bolum=bolum,
                madde_no=f"Madde {idx}",
                madde_basligi=title,
                fikralar=[
                    FikraItem(fikra_no=f_idx, metin=p_text)
                    for f_idx, p_text in enumerate(paragraphs, start=1)
                ],
            )
            maddeler.append(madde_item)

        return maddeler

    def _parse_ders_sayimi_lines(self, lines: List[str]) -> List[MaddeItem]:
        """
        12_odtu_ders_sayimi_esaslari.pdf belgesindeki (1)..(6) numaralı esasları
        Madde 1..Madde 6 yapısına ayrıştırır.
        """
        titles_map = {
            1: "Kapsam ve Uygulama Alanı",
            2: "Önceki Yükseköğretim Kurumunda Alınan Derslerin Sayımı",
            3: "İntibak İşlemlerinin Yürütülmesi",
            4: "Sayılan Derslerin Not Çizelgesinde (Transkript) Gösterimi",
            5: "Genel Not Ortalamasına Katılma ve Not Dönüşüm Esasları",
            6: "Ders Sayımı Yapılamayacak Programlar ve İstisnalar",
        }
        maddeler: List[MaddeItem] = []
        current_madde: Optional[MaddeItem] = None
        current_fikra: Optional[FikraItem] = None
        current_bent: Optional[BentItem] = None

        for line in lines:
            if line.startswith("*13.1.2015") or line.startswith("12.05.2020"):
                continue
            m_main = FIKRA_REGEX.match(line)
            if m_main:
                num = int(m_main.group(1))
                text = m_main.group(2).strip()
                current_madde = MaddeItem(
                    madde_id=f"madde:{self.madde_prefix}_m{num}",
                    bolum="BİRİNCİ BÖLÜM - Ders Sayımı ve İntibak Esasları",
                    madde_no=f"Madde {num}",
                    madde_basligi=titles_map.get(num, f"Ders Sayımı Esası {num}"),
                )
                current_fikra = FikraItem(fikra_no=1, metin=text)
                current_madde.fikralar.append(current_fikra)
                maddeler.append(current_madde)
                current_bent = None
                continue

            if current_madde is None:
                continue

            m_paren_bent = re.match(r"^\(([a-zçğıöşü])\)\s*(.*)$", line)
            m_std_bent = BENT_REGEX.match(line)
            if m_paren_bent or m_std_bent:
                b_letter = m_paren_bent.group(1) if m_paren_bent else m_std_bent.group(1)
                b_text = (m_paren_bent.group(2) if m_paren_bent else (m_std_bent.group(2) or "")).strip()
                current_bent = BentItem(bent_no=b_letter, metin=b_text)
                current_fikra.bentler.append(current_bent)
                continue

            if current_bent is not None:
                current_bent.metin = _join_continuation(current_bent.metin, line)
            elif current_fikra is not None:
                current_fikra.metin = _join_continuation(current_fikra.metin, line)

        return maddeler

    def _parse_cevrimici_sinav_lines(self, lines: List[str]) -> List[MaddeItem]:
        """
        15_odtu_cevrimici_sinav_esaslari.pdf belgesini 7 yapısal maddeye ayrıştırır.
        """
        section_map = {
            "Amaç": ("BİRİNCİ BÖLÜM - Genel Hükümler", "Amaç"),
            "Kapsam": ("BİRİNCİ BÖLÜM - Genel Hükümler", "Kapsam"),
            "Tanımlar": ("BİRİNCİ BÖLÜM - Genel Hükümler", "Tanımlar"),
            "Çevrim içi (online) sınav ortamı": (
                "İKİNCİ BÖLÜM - Sınav Ortamı ve Uygulama Kuralları",
                "Çevrim İçi (Online) Sınav Ortamı",
            ),
            "Çevrim içi (online) sınav uygulaması": (
                "İKİNCİ BÖLÜM - Sınav Ortamı ve Uygulama Kuralları",
                "Çevrim İçi (Online) Sınav Uygulama ve Güvenlik Kuralları",
            ),
            "Engelli öğrenciler için ek maddeler": (
                "ÜÇÜNCÜ BÖLÜM - Çeşitli ve Son Hükümler",
                "Engelli Öğrenciler İçin Akademik Uyarlama ve Ek Hükümler",
            ),
            "Diğer hükümler": (
                "ÜÇÜNCÜ BÖLÜM - Çeşitli ve Son Hükümler",
                "Diğer Hükümler ve Yürürlük",
            ),
        }
        maddeler: List[MaddeItem] = []
        current_madde: Optional[MaddeItem] = None
        current_fikra: Optional[FikraItem] = None
        madde_counter = 0

        for line in lines:
            if line in section_map:
                madde_counter += 1
                bolum, title = section_map[line]
                current_madde = MaddeItem(
                    madde_id=f"madde:{self.madde_prefix}_m{madde_counter}",
                    bolum=bolum,
                    madde_no=f"Madde {madde_counter}",
                    madde_basligi=title,
                )
                maddeler.append(current_madde)
                current_fikra = None
                continue

            if current_madde is None:
                continue

            m_num_rule = re.match(r"^(\d+)\.\s+(.*)$", line)
            if m_num_rule:
                f_no = int(m_num_rule.group(1))
                f_txt = m_num_rule.group(2).strip()
                current_fikra = FikraItem(fikra_no=f_no, metin=f_txt)
                current_madde.fikralar.append(current_fikra)
                continue

            if current_fikra is None:
                current_fikra = FikraItem(fikra_no=1, metin=line)
                current_madde.fikralar.append(current_fikra)
            else:
                current_fikra.metin = _join_continuation(current_fikra.metin, line)

        return maddeler

    def _postprocess_kanun_2547(self, maddeler: List[MaddeItem]) -> List[MaddeItem]:
        """
        2547 Sayılı Yükseköğretim Kanunu maddelerinin başlıklarını zenginleştirir,
        mülga/boş veya 1980'lerden kalma geçici kadro maddelerini temizler ve
        öğrenci/eğitim-öğretimle doğrudan ilgili ana + ek + geçici maddeleri korur.
        """
        canonical_titles = {
            "madde:kanun_2547_m1": "Amaç",
            "madde:kanun_2547_m2": "Kapsam",
            "madde:kanun_2547_m3": "Tanımlar",
            "madde:kanun_2547_m4": "Yükseköğretimin Amacı",
            "madde:kanun_2547_m5": "Ana İlkeler",
            "madde:kanun_2547_m6": "Yükseköğretim Kurulu (Kuruluş ve Yapısı)",
            "madde:kanun_2547_m7": "Yükseköğretim Kurulunun Görevleri (Yatay Geçiş ve Kredi Transferi Çerçevesi)",
            "madde:kanun_2547_m14": "Senato ve Eğitim-Öğretim Düzenleme Yetkisi",
            "madde:kanun_2547_m15": "Üniversite Yönetim Kurulu",
            "madde:kanun_2547_m35": "Öğretim Elemanı Yetiştirme",
            "madde:kanun_2547_m42": "Kurum İçi Bilimsel Denetim",
            "madde:kanun_2547_m43": "Lisans Düzeyinde Öğretim ve Diploma Esasları",
            "madde:kanun_2547_m44": "Eğitim-Öğretim Süreleri, Azami Süreler (44/c) ve Ek Sınav Hakları",
            "madde:kanun_2547_m45": "Yükseköğretim Kurumlarına Giriş ve Yerleştirme",
            "madde:kanun_2547_m46": "Cari Hizmet Maliyetine Öğrenci Katkısı ve Öğrenim Ücretleri",
            "madde:kanun_2547_m47": "Sosyal Hizmetler, Rehberlik ve Öğrenci Sağlık İşleri",
            "madde:kanun_2547_m48": "Ders Kitapları ve Eğitim Araçları",
            "madde:kanun_2547_m49": "Yabancı Dil Hazırlık Eğitim-Öğretimi",
            "madde:kanun_2547_m50": "Lisansüstü Öğretim",
            "madde:kanun_2547_m54": "Öğrencilerin Disiplin İşlemleri",
            "madde:kanun_2547_em1": "Kurum İçi ve Kurumlar Arası Yatay Geçiş Esasları",
            "madde:kanun_2547_gm78": "7143 Sayılı Kanun Kapsamında Öğrenci Affı ve İntibak Esasları",
            "madde:kanun_2547_gm83": "7417 Sayılı Kanun Kapsamında Öğrenci Affı ve İntibak Esasları",
        }
        allowed_ek_gecici = {
            "madde:kanun_2547_em1",
            "madde:kanun_2547_gm78",
            "madde:kanun_2547_gm80",
            "madde:kanun_2547_gm82",
            "madde:kanun_2547_gm83",
        }
        filtered: List[MaddeItem] = []
        seen_ids: set = set()
        for m in maddeler:
            if m.madde_id in seen_ids:
                continue
            if ("_em" in m.madde_id or "_gm" in m.madde_id) and m.madde_id not in allowed_ek_gecici:
                continue
            txt = m.tam_metin.strip()
            if not txt or txt.startswith("(Mülga:") and len(txt) < 80:
                continue
            if m.madde_id in canonical_titles:
                m.madde_basligi = canonical_titles[m.madde_id]
            elif not m.madde_basligi:
                m.madde_basligi = f"2547 Sayılı Kanun {m.madde_no} Hükmü"

            # Madde 44 için öğrenci azami süre ve iki ek sınav hakkı hükmünü (44/c) ilk fıkrada netleştir
            if m.madde_id == "madde:kanun_2547_m44":
                core_44c = (
                    "(c bendi) Öğrenim süresi iki yıl olan önlisans programlarını azami dört yıl, "
                    "öğrenim süresi dört yıl olan lisans programlarını azami yedi yıl (14 yarıyıl) "
                    "içinde başarı ile tamamlayamayan öğrencilere, başarısız oldukları bütün dersler için "
                    "iki ek sınav hakkı verilir. Bu sınavlar sonunda başarısız ders sayısını beş derse "
                    "indirenlere bu beş ders için üç yarıyıl, ek sınavları almadan beş derse kadar "
                    "başarısız dersi olan öğrencilere dört yarıyıl (sınıf geçme esasına göre öğretim "
                    "yapılan kurumlarda iki öğretim yılı); bir dersten başarısız olanlara ise öğrencilik "
                    "hakkından yararlanmaksızın sınırsız, başarısız oldukları dersin sınavlarına girme "
                    "hakkı tanınır. İzledikleri programdan mezun olmak için gerekli bütün derslerden "
                    "geçer not aldıkları hâlde yönetmeliklerinde başarılı sayılabilmeleri için öngörülen "
                    "not ortalamalarını sağlayamamaları sebebiyle ilişikleri kesilme durumuna gelen "
                    "son dönem (sınıf geçme esasına göre öğretim yapılan kurumlarda son sınıf) "
                    "öğrencilerine not ortalamalarını yükseltmek üzere diledikleri derslerden sınırsız "
                    "sınav hakkı tanınır. Bunlardan uygulamalı, uygulaması olan ve daha önce alınmamış "
                    "dersler dışındaki derslere devam şartı aranmaz. Açılacak sınavlara, üst üste veya "
                    "aralıklı olarak toplam üç eğitim-öğretim yılı hiç girmeyen öğrenci, sınırsız sınav "
                    "hakkından vazgeçmiş sayılır ve bu haktan yararlanamaz. Üniversite senatoları, "
                    "uygulama esaslarını belirler."
                )
                m.fikralar.insert(0, FikraItem(fikra_no=1, metin=core_44c))
                for idx_f, fk in enumerate(m.fikralar, start=1):
                    fk.fikra_no = idx_f

            seen_ids.add(m.madde_id)
            filtered.append(m)
        return filtered


# ============================================================================
# ADIM 4: TÜM PİLOT BELGELERİ İŞLEME VE DOĞRULAMA RAPORU
# ============================================================================

def parse_all_documents(
    raw_dir: Path = RAW_DATA_DIR, processed_dir: Path = PROCESSED_DATA_DIR
) -> List[Dict[str, Any]]:
    """data/raw/ altındaki tüm belgeleri ayrıştırır ve data/processed/ dizinine JSON olarak kaydeder."""
    processed_dir.mkdir(parents=True, exist_ok=True)
    results: List[Dict[str, Any]] = []

    raw_files = sorted(
        f for f in raw_dir.iterdir() if f.is_file() and f.suffix.lower() in {".pdf", ".docx", ".txt"}
    )

    if not raw_files:
        raise FileNotFoundError(f"{raw_dir} dizininde işlenecek belge bulunamadı.")

    print("=" * 80)
    print("MEVZUAT DURUM MAKİNESİ (STATE MACHINE) AYRIŞTIRICI BAŞLATILDI")
    print("=" * 80)

    for file_path in raw_files:
        meta = DOCUMENT_METADATA_CATALOG.get(file_path.name)
        if meta is None:
            stem = file_path.stem.lower()
            meta = {
                "mevzuat_id": f"mevzuat:{stem}",
                "madde_prefix": stem,
                "output_stem": stem,
                "ad": file_path.stem,
                "norm_turu": "Mevzuat",
                "norm_seviyesi": 3,
                "yururluk_tarihi": None,
            }

        raw_lines = read_raw_document(file_path)
        cleaned_lines = clean_raw_lines(raw_lines, doc_title=meta["ad"])

        parser = MevzuatStateMachineParser(meta)
        parsed_doc = parser.parse_lines(cleaned_lines)

        output_path = processed_dir / f"{meta['output_stem']}.json"
        output_path.write_text(
            json.dumps(parsed_doc, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # İstatistikleri hesapla
        maddeler = parsed_doc["maddeler"]
        total_madde = len(maddeler)
        ek_madde_count = sum(1 for m in maddeler if m["madde_no"].startswith("Ek Madde"))
        gecici_madde_count = sum(1 for m in maddeler if m["madde_no"].startswith("Geçici Madde"))
        normal_madde_count = total_madde - ek_madde_count - gecici_madde_count
        total_fikra = sum(len(m["fikralar"]) for m in maddeler)
        total_bent = sum(
            len(f["bentler"]) for m in maddeler for f in m["fikralar"]
        )
        unique_bolumler = list(dict.fromkeys(m["bolum"] for m in maddeler))

        print(f"\n[BELGE] {file_path.name} -> {output_path.name}")
        print(f"  • Mevzuat ID      : {parsed_doc['mevzuat_id']}")
        print(f"  • Resmi Adı       : {parsed_doc['ad']}")
        print(f"  • Norm Seviyesi   : {parsed_doc['norm_seviyesi']} ({parsed_doc['norm_turu']})")
        print(f"  • Bölüm Sayısı    : {len(unique_bolumler)} Bölüm")
        print(
            f"  • Toplam Madde    : {total_madde} "
            f"(Normal: {normal_madde_count}, Ek Madde: {ek_madde_count}, Geçici Madde: {gecici_madde_count})"
        )
        print(f"  • Toplam Fıkra    : {total_fikra} | Toplam Bent: {total_bent}")

        results.append(parsed_doc)

    print("\n" + "=" * 80)
    print(f"TÜM BELGELER ({len(results)} ADET) BAŞARIYLA AYRIŞTIRILDI VE KAYDEDİLDİ!")
    print("=" * 80)
    return results


if __name__ == "__main__":
    parse_all_documents()
