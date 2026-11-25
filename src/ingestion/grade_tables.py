"""
4'lük → 100'lük not dönüşüm tablolarının ayrıştırılması (src/ingestion/grade_tables.py).

Kaynak PDF'lerde tablolar çok sütunlu olduğundan metin katmanında sütunlar karışık sırayla gelir;
ancak her 4'lük değerin hemen ardından kendi 100'lük karşılığı gelir. Bu modül:
  1. PDF'teki sayıları sırayla okuyup (4'lük, 100'lük) çiftlerine ayırır,
  2. tabloyu doğrular: 0,01 adımlı aralıkta eksik / tekrar eden değer yok, 100'lük değerler artan,
     beklenen satır sayısı tutuyor (doğrulama geçmezse derleme durur, bozuk tablo külliyata girmez),
  3. iki çıktı üretir:
       - data/reference/not_donusum_tablolari.json : kesin hesap için sayısal tablolar
         (src/utils/grade_conversion.py kullanır),
       - data/processed/<belge>.json : aranabilir belge (0,50'lik not aralıkları birer "madde").

Belge metinlerine yalnızca kaynak PDF'te yazan bilgi konur (başlık, dayanak, değerler).
Hangi işlemde hangi tablonun kullanılacağı kuralı belge metnine yazılmaz; bu kural
YÖK Geçiş Yönetmeliği m.7(6)'ya dayanılarak grade_conversion.py içinde uygulanır.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Dict, List, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = PROJECT_ROOT / "data" / "raw"
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
REFERENCE_PATH = PROJECT_ROOT / "data" / "reference" / "not_donusum_tablolari.json"

GRADE_TABLE_SOURCES: Dict[str, Dict[str, Any]] = {
    "36_yok_not_donusum_tablosu.pdf": {
        "key": "yok",
        "mevzuat_stem": "yok_not_donusum_tablosu",
        "madde_prefix": "yok_not_donusum",
        "ad": "YÖK 4'lük Sistemdeki Notların 100'lük Sistemdeki Karşılıkları Tablosu",
        "kisa_ad": "YÖK Not Dönüşüm Tablosu",
        "norm_turu": "YÖK Yürütme Kurulu Kararı",
        "norm_seviyesi": 2,
        "yururluk_tarihi": None,
        "dayanak": "Yükseköğretim Kurulu tarafından yayımlanan tablo (belgede karar sayısı ve tarihi yer almıyor).",
        "beklenen_satir": 301,
    },
    "35_odtu_not_donusum_tablosu.pdf": {
        "key": "odtu",
        "mevzuat_stem": "odtu_not_donusum_tablosu",
        "madde_prefix": "odtu_not_donusum",
        "ad": "Orta Doğu Teknik Üniversitesi 4'lük Sistemi 100'lük Sisteme Dönüştürme Tablosu",
        "kisa_ad": "ODTÜ Not Dönüşüm Tablosu",
        "norm_turu": "Senato Kararı",
        "norm_seviyesi": 4,
        "yururluk_tarihi": "2010-06-15",
        "dayanak": "ODTÜ Senato Kararı, sayı 2010/3-8, tarih 15.06.2010 (ODTÜ Öğrenci İşleri Daire Başkanlığı).",
        "beklenen_satir": 351,
    },
}

_NUM_LINE = re.compile(r"^\d{1,3}(?:[.,]\d{1,2})?$")


def _fmt(x: float) -> str:
    return f"{x:.2f}".replace(".", ",")


def extract_pairs(pdf_path: Path) -> Tuple[Dict[float, float], List[str]]:
    """PDF'teki sayı satırlarını sırayla okuyup {4'lük: 100'lük} sözlüğü ve uyarı listesi döndürür."""
    import fitz  # PyMuPDF

    tokens: List[float] = []
    with fitz.open(str(pdf_path)) as doc:
        for page in doc:
            for line in page.get_text().splitlines():
                s = line.strip()
                if _NUM_LINE.match(s):
                    tokens.append(float(s.replace(",", ".")))
    table: Dict[float, float] = {}
    warnings: List[str] = []
    i = 0
    while i + 1 < len(tokens):
        a, b = tokens[i], tokens[i + 1]
        if 0 < a <= 4.0 and 4.0 < b <= 100.0:
            a = round(a, 2)
            if a in table and abs(table[a] - b) > 1e-9:
                raise ValueError(f"{pdf_path.name}: {a} için iki farklı değer okundu ({table[a]} / {b}).")
            table[a] = round(b, 2)
            i += 2
        else:
            warnings.append(f"eşleşmeyen sayı atlandı: {tokens[i]}")
            i += 1
    return table, warnings


def validate(table: Dict[float, float], expected_rows: int, name: str) -> None:
    if len(table) != expected_rows:
        raise ValueError(f"{name}: {expected_rows} satır bekleniyordu, {len(table)} okundu.")
    lo = min(table)
    grid = [round(lo + k / 100, 2) for k in range(int(round((4.0 - lo) * 100)) + 1)]
    missing = [g for g in grid if g not in table]
    if missing:
        raise ValueError(f"{name}: eksik 4'lük değerler: {missing[:10]}")
    values = [table[g] for g in grid]
    bad = [grid[k + 1] for k in range(len(values) - 1) if values[k + 1] <= values[k]]
    if bad:
        raise ValueError(f"{name}: 100'lük karşılıklar artan değil: {bad[:10]}")
    if table[4.0] != 100.0:
        raise ValueError(f"{name}: 4,00 notunun karşılığı 100 olmalı, {table[4.0]} okundu.")


def _chunks(table: Dict[float, float]) -> List[Tuple[float, float]]:
    """0,50'lik not aralıkları (son aralık 4,00'ı da içerir)."""
    lo = min(table)
    out: List[Tuple[float, float]] = []
    start = lo
    while start < 4.0:
        end = round(min(start + 0.49, 4.0), 2)
        if round(4.0 - end, 2) <= 0.01:
            end = 4.0
        out.append((round(start, 2), end))
        start = round(end + 0.01, 2)
    return out


def _document(meta: Dict[str, Any], table: Dict[float, float], source_file: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    prefix = meta["madde_prefix"]
    lo = min(table)
    intro = (
        f"{meta['ad']}. Dayanak: {meta['dayanak']} "
        f"Tablo, 4'lük sistemdeki {_fmt(lo)} ile 4,00 arasındaki notların 100'lük sistemdeki karşılıklarını "
        f"0,01 aralıklarla vermektedir ({len(table)} satır). Örnekler: "
        + "; ".join(f"{_fmt(g)} → {_fmt(table[g])}" for g in (1.0, 2.0, 2.5, 3.0, 3.5, 4.0) if g in table)
        + "."
    )
    maddeler = [
        {
            "madde_id": f"madde:{prefix}_m1",
            "bolum": "Tablo bilgisi",
            "madde_no": "Madde 1",
            "madde_basligi": "Tablonun dayanağı ve kapsamı",
            "tam_metin": intro,
            "fikralar": [{"fikra_no": 1, "metin": intro, "bentler": []}],
        }
    ]
    chunk_index: List[Dict[str, Any]] = []
    for n, (a, b) in enumerate(_chunks(table), start=2):
        keys = [g for g in sorted(table) if a - 1e-9 <= g <= b + 1e-9]
        body = (
            f"4'lük sistemdeki {_fmt(a)}–{_fmt(b)} notlarının 100'lük sistemdeki karşılıkları ({meta['kisa_ad']}): "
            + "; ".join(f"{_fmt(g)} = {_fmt(table[g])}" for g in keys)
            + "."
        )
        mid = f"madde:{prefix}_m{n}"
        maddeler.append(
            {
                "madde_id": mid,
                "bolum": "Dönüşüm değerleri",
                "madde_no": f"Madde {n}",
                "madde_basligi": f"{_fmt(a)}–{_fmt(b)} aralığının 100'lük karşılıkları",
                "tam_metin": body,
                "fikralar": [{"fikra_no": 1, "metin": body, "bentler": []}],
            }
        )
        chunk_index.append({"madde_id": mid, "min": a, "max": b})
    doc = {
        "mevzuat_id": f"mevzuat:{meta['mevzuat_stem']}",
        "ad": meta["ad"],
        "kisa_ad": meta["kisa_ad"],
        "madde_prefix": prefix,
        "norm_turu": meta["norm_turu"],
        "norm_seviyesi": meta["norm_seviyesi"],
        "degistirilemez": meta["norm_seviyesi"] <= 2,
        "yururluk_tarihi": meta["yururluk_tarihi"],
        "kaynak_dosya": source_file,
        "maddeler": maddeler,
    }
    return doc, chunk_index


def build_grade_tables(
    raw_dir: Path = RAW_DIR, processed_dir: Path = PROCESSED_DIR, reference_path: Path = REFERENCE_PATH
) -> List[Dict[str, Any]]:
    """Tüm dönüşüm tablolarını ayrıştırır, doğrular, belge ve referans JSON'larını yazar."""
    docs: List[Dict[str, Any]] = []
    reference: Dict[str, Any] = {}
    for fname, meta in GRADE_TABLE_SOURCES.items():
        path = raw_dir / fname
        if not path.exists():
            print(f"[UYARI] Not dönüşüm tablosu bulunamadı: {fname}")
            continue
        table, warnings = extract_pairs(path)
        validate(table, meta["beklenen_satir"], fname)
        doc, chunk_index = _document(meta, table, fname)
        (processed_dir / f"{meta['mevzuat_stem']}.json").write_text(
            json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        reference[meta["key"]] = {
            "ad": meta["ad"],
            "kisa_ad": meta["kisa_ad"],
            "dayanak": meta["dayanak"],
            "mevzuat_id": doc["mevzuat_id"],
            "bilgi_madde_id": f"madde:{meta['madde_prefix']}_m1",
            "araliklar": chunk_index,
            "degerler": {f"{g:.2f}": table[g] for g in sorted(table)},
        }
        docs.append(doc)
        print(
            f"\n[TABLO] {fname} -> {meta['mevzuat_stem']}.json: {len(table)} satır doğrulandı "
            f"({_fmt(min(table))}–4,00), {len(doc['maddeler'])} madde"
            + (f", {len(warnings)} atlanan sayı" if warnings else "")
        )
    if reference:
        reference_path.parent.mkdir(parents=True, exist_ok=True)
        reference_path.write_text(json.dumps(reference, ensure_ascii=False, indent=1), encoding="utf-8")
    return docs


if __name__ == "__main__":
    build_grade_tables()
