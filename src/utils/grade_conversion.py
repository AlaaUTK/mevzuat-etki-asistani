"""
4'lük ↔ 100'lük not dönüşümünün kesin hesabı (src/utils/grade_conversion.py).

LLM'ler tablo değerlerini tahmin etmede güvenilir değildir (ör. 2,50'nin YÖK tablosunda 65,00,
ODTÜ tablosunda 75,00 olduğunu karıştırabilir). Bu modül metinde geçen 4'lük notları ve
"100 üzerinden 70" gibi sınırları yakalar, iki resmî tablodan kesin karşılıklarını hesaplar ve
sohbet ajanı ile Kırmızı Duvar denetçisinin prompt'una eklenecek bir "NOT DÖNÜŞÜMÜ" bloğu üretir.

Hangi tablo? YÖK Geçiş Yönetmeliği m.7(6): "Dörtlü veya yüzlü sisteme göre elde edilen başarı
notlarının birbirine dönüştürülmesinde, Yükseköğretim Yürütme Kurulu tarafından belirlenen
dönüştürme tabloları kullanılır." Bu nedenle yatay geçiş, çift anadal ve yan dal işlemlerinde
YÖK tablosu esas alınır. Tablolar `python -m src.ingestion.build_corpus` ile üretilir.
"""

from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

REFERENCE_PATH = Path(__file__).resolve().parents[2] / "data" / "reference" / "not_donusum_tablolari.json"
GECIS_RULE_MADDE_ID = "madde:yok_gecis_m7"
TABLE_ORDER = ("yok", "odtu")

# 4'lük not: 0,50–4,00 arası, en az bir ondalık ("2,5", "2.50", "3,00/4"); yanında not bağlamı olmalı
_GPA_RE = re.compile(r"(?<![\d.,/])([0-4][.,]\d{1,2})(?![\d.,]*\s*/\s*100)(?![\d])")
_GPA_CONTEXT_RE = re.compile(r"ortalama|gno|agno|not|/\s*4|4['’]?\s*l[üu]k|dörtlü|4\s*üzerinden", re.I)
# 100'lük sınır: "100 üzerinden 70", "70/100", "en az 76.66/100"
_T100_RES = (
    re.compile(r"100\s*['’]?\s*(?:üzerinden|lük sistemde|lük sistemdeki)\s*(?:en\s*az\s*)?(\d{2,3}(?:[.,]\d{1,2})?)", re.I),
    re.compile(r"(\d{2,3}(?:[.,]\d{1,2})?)\s*/\s*100\b"),
)


@lru_cache(maxsize=1)
def load_tables() -> Dict[str, Any]:
    if not REFERENCE_PATH.exists():
        return {}
    raw = json.loads(REFERENCE_PATH.read_text(encoding="utf-8"))
    for t in raw.values():
        t["_values"] = {round(float(k), 2): float(v) for k, v in t["degerler"].items()}
    return raw


def _fmt(x: float) -> str:
    return f"{x:.2f}".replace(".", ",")


def to_100(gpa: float, key: str) -> Optional[float]:
    t = load_tables().get(key)
    return t["_values"].get(round(gpa, 2)) if t else None


def min_gpa_for(threshold: float, key: str) -> Optional[float]:
    """100'lük sınırı karşılayan en düşük 4'lük not."""
    t = load_tables().get(key)
    if not t:
        return None
    ok = [g for g, v in t["_values"].items() if v >= threshold - 1e-9]
    return min(ok) if ok else None


# Sorunun not dönüşümünü açıkça sorduğunu gösteren ifadeler ("100'lük karşılığı", "dönüşüm tablosu" ...)
_CONVERSION_ASK_RE = re.compile(r"100'?\s*(?:lük|luk|üzerinden)|yüzlük|dönüşüm|dönüştür|karşılı(?:ğı|k gel)", re.IGNORECASE)


def chunk_madde_id(gpa: float, key: str) -> Optional[str]:
    t = load_tables().get(key)
    if not t:
        return None
    for a in t["araliklar"]:
        if a["min"] - 1e-9 <= gpa <= a["max"] + 1e-9:
            return a["madde_id"]
    return None


def extract_gpas(text: str) -> List[float]:
    out: List[float] = []
    for m in _GPA_RE.finditer(text or ""):
        val = float(m.group(1).replace(",", "."))
        if not 0.5 <= val <= 4.0:
            continue
        window = text[max(0, m.start() - 60): m.end() + 25]
        if _GPA_CONTEXT_RE.search(window) and val not in out:
            out.append(round(val, 2))
    return out


def extract_100_thresholds(text: str) -> List[float]:
    out: List[float] = []
    for rx in _T100_RES:
        for m in rx.finditer(text or ""):
            val = float(m.group(1).replace(",", "."))
            if 30 <= val <= 100 and val not in out:
                out.append(val)
    return out


def conversion_context(
    query_texts: Iterable[str], source_texts: Iterable[str] = (), max_items: int = 4,
    only_if_relevant: bool = False,
) -> Tuple[Optional[str], List[str]]:
    """
    Sorgu/talimat metinlerinde 4'lük not geçiyorsa NOT DÖNÜŞÜMÜ bloğunu ve kaynak olarak
    eklenmesi gereken madde kimliklerini (tablo aralıkları + YÖK Geçiş m.7) döndürür.
    Not geçmiyorsa (None, []) döner.
    only_if_relevant=True (sohbet): soruda veya kaynaklarda 100'lük bir sınır yoksa ve soru dönüşümü
    açıkça sormuyorsa da (None, []) döner; aksi halde model ilgisiz tablo bilgisini cevaba katıyor.
    """
    tables = load_tables()
    if not tables:
        return None, []
    q = " ".join(t for t in query_texts if t)
    gpas = extract_gpas(q)[:max_items]
    if not gpas:
        return None, []
    thresholds = (extract_100_thresholds(q) + extract_100_thresholds(" ".join(t for t in source_texts if t)))[:max_items]
    if only_if_relevant and not thresholds and not _CONVERSION_ASK_RE.search(q):
        return None, []

    keys = [k for k in TABLE_ORDER if k in tables]
    lines = ["NOT DÖNÜŞÜMÜ (resmî tablolardan program tarafından kesin hesaplanmıştır; sayıları buradan al, kendin hesaplama):"]
    ids: List[str] = []
    for g in gpas:
        parts = []
        for k in keys:
            v = to_100(g, k)
            parts.append(f"{tables[k]['kisa_ad']}: {_fmt(v) + '/100' if v is not None else 'tabloda yok'}")
            cid = chunk_madde_id(g, k)
            if cid and cid not in ids:
                ids.append(cid)
        lines.append(f"- {_fmt(g)}/4 → " + " · ".join(parts))
    for th in thresholds:
        parts = []
        for k in keys:
            mg = min_gpa_for(th, k)
            parts.append(f"{tables[k]['kisa_ad']}'na göre en az {_fmt(mg)}/4" if mg is not None else f"{tables[k]['kisa_ad']}: karşılık yok")
        lines.append(f"- '100 üzerinden {_fmt(th).replace(',00', '')}' sınırı → " + " · ".join(parts))
        for g in gpas:
            verdicts = []
            for k in keys:
                v = to_100(g, k)
                if v is not None:
                    verdicts.append(f"{tables[k]['kisa_ad']}'na göre {'KARŞILIYOR' if v >= th else 'KARŞILAMIYOR'} ({_fmt(v)})")
            lines.append(f"  · {_fmt(g)}/4 bu sınırı " + "; ".join(verdicts))
    lines.append(
        "- Hangi tablo uygulanır: YÖK Geçiş Yönetmeliği m.7(6) uyarınca yatay geçiş, çift anadal ve yan dal "
        "işlemlerinde dörtlü/yüzlü not dönüşümünde Yükseköğretim Yürütme Kurulunun belirlediği tablo kullanılır; "
        "bu Yönetmelikteki sınırlar (ör. çift anadal başvurusunda 100 üzerinden 70) YÖK tablosuyla değerlendirilir. "
        "ODTÜ tablosu ODTÜ Senatosunun kendi dönüşüm tablosudur."
    )
    for k in keys:
        bid = tables[k].get("bilgi_madde_id")
        if bid and bid not in ids:
            ids.append(bid)
    ids.append(GECIS_RULE_MADDE_ID)
    return "\n".join(lines), ids
