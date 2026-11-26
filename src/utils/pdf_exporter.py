"""
18. Gün (Perşembe — 4. Hafta):
Orijinal PDF Tasarımını Bozmadan Yerinde Güncellenmiş Mevzuat PDF Üreticisi
(src/utils/pdf_exporter.py).

`data/raw/` klasöründeki orijinal mevzuat PDF belgelerini (`01_yok_gecis_yonetmeligi.pdf` ..
`15_odtu_cevrimici_sinav_esaslari.pdf`) PyMuPDF (`fitz`) ile açar:
  1. Değişiklik yapılmayan tüm sayfaları %100 orijinal vektörel yapısıyla korur.
  2. Değişiklik yapılan maddenin bulunduğu sayfada:
     - Maddenin üstündeki alanı (üst bilgi, logo ve önceki maddeler) orijinal vektörel PDF
       dilimi (`show_pdf_page(..., clip=...)`) olarak birebir korur.
     - Değişen maddenin yeni metnini orijinal sol/sağ kenar boşlukları, punto ve Türkçe
       Unicode TrueType yazı tipiyle yerleştirir.
     - Maddenin altında kalan diğer maddeleri (`MADDE N+1` vb.) yeni metnin uzunluğuna göre
       otomatik olarak aşağı kaydırır; sayfa sonunu aşarsa taşan kısmı yeni sayfaya aktarır
       (böylece hiçbir metin üst üste binmez).
  3. Onaylanmış bir Geçici Madde (İntibak Hükmü) varsa belgenin sonuna aynı mizanpajla ekler.
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple

import pymupdf as fitz  # PyMuPDF

from src.ingestion.document_parser import DOCUMENT_METADATA_CATALOG
from src.utils.export_paths import save_with_fallback

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RAW_DATA_DIR = PROJECT_ROOT / "data" / "raw"
EXPORTS_DIR = PROJECT_ROOT / "data" / "processed" / "exports"


def _find_raw_pdf_path(mevzuat_id: str) -> Optional[Path]:
    """`mevzuat_id` değerine karşılık gelen `data/raw/*.pdf` dosyasını döndürür."""
    for filename, meta in DOCUMENT_METADATA_CATALOG.items():
        if meta.get("mevzuat_id") == mevzuat_id:
            candidate = RAW_DATA_DIR / filename
            if candidate.exists():
                return candidate
    return None


def _get_turkish_fonts() -> Tuple[fitz.Font, fitz.Font]:
    """
    Türkçe karakter uyumlu TrueType yazı tiplerini yükler (H20).
    Windows, Linux ve macOS'taki yaygın yollar denenir; seçilen yazı tipinin ş, ğ, ı, İ gliflerini
    gerçekten içerdiği doğrulanır. Hiçbiri yoksa PyMuPDF'in gömülü Helvetica (Nimbus Sans) yazı tipi
    kullanılır; TextWriter ile gömüldüğünde Türkçe karakterleri doğru basar (1.27 ile doğrulandı).
    """
    candidates = [
        ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
        ("C:/Windows/Fonts/calibri.ttf", "C:/Windows/Fonts/calibrib.ttf"),
        ("C:/Windows/Fonts/times.ttf", "C:/Windows/Fonts/timesbd.ttf"),
        ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
        ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
        ("/usr/share/fonts/truetype/msttcorefonts/Arial.ttf", "/usr/share/fonts/truetype/msttcorefonts/Arial_Bold.ttf"),
        ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        ("/usr/share/fonts/liberation-sans/LiberationSans-Regular.ttf", "/usr/share/fonts/liberation-sans/LiberationSans-Bold.ttf"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ("/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf", "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf"),
    ]
    for reg_path, bold_path in candidates:
        if Path(reg_path).exists() and Path(bold_path).exists():
            try:
                reg, bold = fitz.Font(fontfile=reg_path), fitz.Font(fontfile=bold_path)
            except Exception:
                continue
            if all(f.has_glyph(ord(ch)) for f in (reg, bold) for ch in _TURKISH_CHARS):
                return reg, bold
    return fitz.Font("helv"), fitz.Font("hebo")


_TURKISH_CHARS = "şŞğĞıİçÇöÖüÜ"


def _clean_search_prefix(text: str, word_count: int = 6) -> str:
    cleaned = re.sub(
        r"^(?:\(\d+\)\s*|MADDE\s+\d+\s*[-–]?\s*|Madde\s+\d+\s*[-–]?\s*)+",
        "",
        (text or "").strip(),
    )
    words = cleaned.split()
    return " ".join(words[:word_count]).strip()


def _extract_article_number(madde_no: str) -> Optional[str]:
    m = re.search(r"(\d+)", madde_no or "")
    return m.group(1) if m else None


def _locate_article_on_pdf(
    src_doc: fitz.Document,
    article: Dict[str, Any],
    next_article: Optional[Dict[str, Any]],
    min_page: int = 0,
    min_y: float = 0.0,
) -> Optional[Dict[str, Any]]:
    """
    Orijinal PDF içinde `article` hükmünün başladığı `(start_page, y_start, x_left, has_madde_prefix)`
    ve bittiği `(end_page, y_end)` koordinatlarını tespit eder.
    """
    orig_text = str(article.get("original_text") or article.get("tam_metin") or "").strip()
    madde_no = str(article.get("madde_no") or "").strip()
    num_str = _extract_article_number(madde_no)

    start_page: Optional[int] = None
    y_start: Optional[float] = None
    x_left: float = 104.6
    has_madde_prefix = False

    # 1. Önce 'MADDE <no>-' veya 'MADDE <no>' başlığını ara
    if num_str:
        for p_idx in range(min_page, len(src_doc)):
            page = src_doc[p_idx]
            for pat in (f"MADDE {num_str}-", f"MADDE {num_str} -", f"MADDE {num_str}–", f"Madde {num_str}-"):
                rects = page.search_for(pat)
                valid_rects = [
                    r for r in rects if (p_idx > min_page or r.y0 >= min_y - 5.0)
                ]
                if valid_rects:
                    start_page = p_idx
                    y_start = valid_rects[0].y0
                    x_left = valid_rects[0].x0
                    has_madde_prefix = True
                    break
            if start_page is not None:
                break

    # 2. Bulunamadıysa maddenin ilk kelimelerinden ara (6, 4, 3 kelime)
    if start_page is None:
        for wc in (7, 5, 4, 3):
            q = _clean_search_prefix(orig_text, word_count=wc)
            if not q or len(q) < 10:
                continue
            for p_idx in range(min_page, len(src_doc)):
                page = src_doc[p_idx]
                rects = page.search_for(q)
                valid_rects = [
                    r for r in rects if (p_idx > min_page or r.y0 >= min_y - 5.0)
                ]
                if valid_rects:
                    start_page = p_idx
                    y_start = valid_rects[0].y0
                    x_left = valid_rects[0].x0
                    break
            if start_page is not None:
                break

    if start_page is None or y_start is None:
        return None

    # 3. Bitiş konumunu (`end_page`, `y_end`) bul:
    # Bir sonraki maddenin başlığı veya başlangıcı varsa onun hemen üstü,
    # yoksa mevcut maddenin son cümlesinin bittiği y1 koordinatı.
    end_page = start_page
    y_end = y_start + 55.0

    if next_article is not None:
        next_no = _extract_article_number(str(next_article.get("madde_no") or ""))
        next_title = str(next_article.get("madde_basligi") or "").strip()
        next_orig = str(next_article.get("original_text") or next_article.get("tam_metin") or "").strip()

        next_p: Optional[int] = None
        next_y: Optional[float] = None

        # Sonraki maddenin başlığını veya MADDE N+1 etiketini ara
        for p_idx in range(start_page, len(src_doc)):
            page = src_doc[p_idx]
            candidates_y: List[float] = []
            if next_no:
                for pat in (f"MADDE {next_no}-", f"MADDE {next_no} -", f"MADDE {next_no}–", f"Madde {next_no}-"):
                    for r in page.search_for(pat):
                        if p_idx > start_page or r.y0 > y_start + 12.0:
                            candidates_y.append(r.y0)
            for wc in (6, 4):
                nq = _clean_search_prefix(next_orig, word_count=wc)
                if nq and len(nq) >= 12:
                    for r in page.search_for(nq):
                        if p_idx > start_page or r.y0 > y_start + 12.0:
                            candidates_y.append(r.y0)
                            break
            if candidates_y:
                next_p = p_idx
                next_y = min(candidates_y)
                # Eğer sonraki maddenin hemen üstünde madde başlığı satırı varsa onu koru
                if next_title and len(next_title) >= 4:
                    for tr in page.search_for(next_title[:35]):
                        if (next_y - 45.0) <= tr.y0 < next_y:
                            next_y = tr.y0
                            break
                break

        if next_p is not None and next_y is not None:
            if next_p == start_page:
                end_page = start_page
                y_end = max(y_start + 18.0, next_y - 6.0)
            else:
                end_page = start_page
                # Sayfadaki son metin bloğunun alt sınırını bul
                blocks = src_doc[start_page].get_text("blocks")
                content_blocks = [
                    b for b in blocks if b[1] >= y_start and b[3] <= 805.0 and str(b[4]).strip()
                ]
                y_end = max((b[3] for b in content_blocks), default=785.0)
            return {
                "start_page": start_page,
                "y_start": y_start,
                "end_page": end_page,
                "y_end": y_end,
                "x_left": x_left,
                "has_madde_prefix": has_madde_prefix,
            }

    # Sonraki madde bulunamadıysa veya son maddeyse: maddenin son kelimelerini ara
    orig_words = orig_text.split()
    tail_found = False
    for wc in (6, 4, 3):
        if len(orig_words) >= wc:
            tail_q = " ".join(orig_words[-wc:])
            for r in src_doc[start_page].search_for(tail_q):
                if r.y0 >= y_start:
                    y_end = max(y_end, r.y1 + 4.0)
                    tail_found = True
            if tail_found:
                break

    if not tail_found:
        blocks = src_doc[start_page].get_text("blocks")
        content_blocks = [
            b for b in blocks if b[1] >= y_start and b[3] <= 795.0 and str(b[4]).strip()
        ]
        if content_blocks:
            y_end = content_blocks[-1][3] + 4.0

    return {
        "start_page": start_page,
        "y_start": y_start,
        "end_page": end_page,
        "y_end": y_end,
        "x_left": x_left,
        "has_madde_prefix": has_madde_prefix,
    }


def _wrap_paragraph_lines(
    text: str,
    font: fitz.Font,
    fontsize: float,
    max_width: float,
) -> List[str]:
    """Metni satır sonlarına ve genişlik sınırına (`max_width`) göre satırlara böler."""
    lines: List[str] = []
    for raw_para in (text or "").splitlines():
        para = raw_para.strip()
        if not para:
            lines.append("")
            continue
        words = para.split()
        current_line = ""
        for word in words:
            candidate = f"{current_line} {word}".strip() if current_line else word
            if font.text_length(candidate, fontsize=fontsize) <= max_width:
                current_line = candidate
            else:
                if current_line:
                    lines.append(current_line)
                current_line = word
        if current_line:
            lines.append(current_line)
    return lines


def export_updated_original_pdf(
    doc_preview: Dict[str, Any],
    output_filename: Optional[str] = None,
    output_dir: Optional[Path] = None,
) -> Optional[str]:
    """
    Değişiklik yapılan mevzuat belgesinin `data/raw/` altındaki orijinal PDF dosyasını açar,
    tasarımını ve dokunulmayan sayfalarını birebir koruyarak yalnızca değişen maddeleri
    (ve varsa onaylanan Geçici Maddeyi) yerinde güncelleyip `data/processed/exports/`
    altına kaydeder.
    """
    mevzuat_id = str(doc_preview.get("mevzuat_id") or "")
    raw_pdf_path = _find_raw_pdf_path(mevzuat_id)
    if not raw_pdf_path or not raw_pdf_path.exists():
        return None

    # Çok kullanıcılı modda her kullanıcının çıktıları kendi klasörüne yazılır (output_dir)
    target_dir = Path(output_dir) if output_dir else EXPORTS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    slug = mevzuat_id.split(":")[-1]
    if not output_filename:
        output_filename = f"guncellenmis_orijinal_{slug}.pdf"
    output_file = target_dir / output_filename

    src_doc = fitz.open(str(raw_pdf_path))
    out_doc = fitz.open()
    reg_font, bold_font = _get_turkish_fonts()

    articles: List[Dict[str, Any]] = (
        doc_preview.get("articles") or doc_preview.get("maddeler") or []
    )
    normal_articles = [
        a for a in articles if not a.get("is_transitional") and not a.get("is_new_transitional")
    ]
    transitional_articles = [
        a for a in articles if a.get("is_transitional") or a.get("is_new_transitional")
    ]

    # Değiştirilen maddelerin orijinal PDF üzerindeki sayfa ve koordinatlarını bul
    edits_by_page: Dict[int, List[Dict[str, Any]]] = {}
    last_page_hint = 0
    last_y_hint = 0.0

    for idx, art in enumerate(normal_articles):
        next_art = normal_articles[idx + 1] if idx + 1 < len(normal_articles) else None
        loc = _locate_article_on_pdf(
            src_doc=src_doc,
            article=art,
            next_article=next_art,
            min_page=last_page_hint,
            min_y=last_y_hint,
        )
        if loc:
            last_page_hint = loc["start_page"]
            last_y_hint = loc["y_start"]
            if art.get("is_modified"):
                p_no = loc["start_page"]
                edits_by_page.setdefault(p_no, []).append(
                    {
                        "article": art,
                        "loc": loc,
                    }
                )

    fontsize = 10.2
    line_height = 15.2
    text_color = (0.13, 0.13, 0.13)
    bottom_limit_margin = 48.0
    top_continuation_y = 52.0

    for p_idx in range(len(src_doc)):
        if p_idx not in edits_by_page:
            out_doc.insert_pdf(src_doc, from_page=p_idx, to_page=p_idx)
            continue

        src_page = src_doc[p_idx]
        page_w = src_page.rect.width
        page_h = src_page.rect.height
        page_edits = sorted(edits_by_page[p_idx], key=lambda x: x["loc"]["y_start"])

        curr_out_page = out_doc.new_page(width=page_w, height=page_h)
        src_y_cursor = 0.0
        out_y_cursor = 0.0

        for edit_item in page_edits:
            art = edit_item["article"]
            loc = edit_item["loc"]
            y_start = float(loc["y_start"])
            y_end = float(loc["y_end"])
            x_left = max(72.0, min(float(loc["x_left"]), 140.0))
            x_right = page_w - 95.0
            max_w = x_right - x_left

            # 1. Değişen maddenin üstündeki orijinal PDF dilimini vektörel olarak kopyala
            slice_h = max(0.0, (y_start - 3.0) - src_y_cursor)
            if slice_h > 2.0:
                if out_y_cursor + slice_h > page_h - bottom_limit_margin:
                    curr_out_page = out_doc.new_page(width=page_w, height=page_h)
                    out_y_cursor = top_continuation_y
                src_clip = fitz.Rect(0, src_y_cursor, page_w, y_start - 3.0)
                dst_rect = fitz.Rect(0, out_y_cursor, page_w, out_y_cursor + slice_h)
                curr_out_page.show_pdf_page(dst_rect, src_doc, p_idx, clip=src_clip)
                out_y_cursor += slice_h + 4.0

            # 2. Yeni madde metnini hazırla ve orijinal hizasında yaz
            new_text = str(art.get("tam_metin") or "").strip()
            num_str = _extract_article_number(str(art.get("madde_no") or ""))
            if loc.get("has_madde_prefix") and num_str:
                if not re.match(r"^(?:MADDE|Madde)\s+\d+", new_text):
                    new_text = f"MADDE {num_str}- {new_text}"

            wrapped_lines = _wrap_paragraph_lines(
                text=new_text,
                font=reg_font,
                fontsize=fontsize,
                max_width=max_w,
            )

            for l_idx, line in enumerate(wrapped_lines):
                if not line:
                    out_y_cursor += 5.0
                    continue
                if out_y_cursor + line_height > page_h - bottom_limit_margin:
                    curr_out_page = out_doc.new_page(width=page_w, height=page_h)
                    out_y_cursor = top_continuation_y

                baseline_y = out_y_cursor + fontsize
                # İlk satırda 'MADDE XX-' varsa kalın yaz
                m_head = re.match(r"^(MADDE\s+\d+\s*[-–])\s*(.*)$", line) if l_idx == 0 else None
                if m_head:
                    prefix_str = m_head.group(1) + " "
                    rest_str = m_head.group(2)
                    tw = fitz.TextWriter(curr_out_page.rect)
                    tw.append((x_left, baseline_y), prefix_str, font=bold_font, fontsize=fontsize)
                    prefix_w = bold_font.text_length(prefix_str, fontsize=fontsize)
                    tw.append((x_left + prefix_w, baseline_y), rest_str, font=reg_font, fontsize=fontsize)
                    tw.write_text(curr_out_page, color=text_color)
                else:
                    tw = fitz.TextWriter(curr_out_page.rect)
                    tw.append((x_left, baseline_y), line, font=reg_font, fontsize=fontsize)
                    tw.write_text(curr_out_page, color=text_color)

                out_y_cursor += line_height

            out_y_cursor += 8.0
            src_y_cursor = y_end + 2.0

        # 3. Sayfanın son değişen maddesinden sonraki alt dilimini (MADDE N+1 vb.) aşağı kaydırarak koru
        blocks = src_page.get_text("blocks")
        remaining_blocks = [
            b for b in blocks if b[1] >= src_y_cursor - 2.0 and str(b[4]).strip()
        ]
        if remaining_blocks:
            rem_bottom = min(page_h - 15.0, max(b[3] for b in remaining_blocks) + 8.0)
            rem_h = max(0.0, rem_bottom - src_y_cursor)
            if rem_h > 4.0:
                avail_h = (page_h - 24.0) - out_y_cursor
                if rem_h <= avail_h:
                    src_clip = fitz.Rect(0, src_y_cursor, page_w, rem_bottom)
                    dst_rect = fitz.Rect(0, out_y_cursor, page_w, out_y_cursor + rem_h)
                    curr_out_page.show_pdf_page(dst_rect, src_doc, p_idx, clip=src_clip)
                    out_y_cursor += rem_h
                else:
                    # Sayfada kalan boşluğa sığan bloğu mevcut sayfaya, kalanı yeni sayfaya aktar
                    split_y = src_y_cursor
                    for b in sorted(remaining_blocks, key=lambda x: x[1]):
                        if (b[3] - src_y_cursor) <= avail_h - 6.0:
                            split_y = b[3] + 2.0
                        else:
                            break
                    if split_y > src_y_cursor + 5.0:
                        first_h = split_y - src_y_cursor
                        src_clip1 = fitz.Rect(0, src_y_cursor, page_w, split_y)
                        dst_rect1 = fitz.Rect(0, out_y_cursor, page_w, out_y_cursor + first_h)
                        curr_out_page.show_pdf_page(dst_rect1, src_doc, p_idx, clip=src_clip1)
                        src_y_cursor = split_y

                    rem_h2 = max(0.0, rem_bottom - src_y_cursor)
                    if rem_h2 > 4.0:
                        curr_out_page = out_doc.new_page(width=page_w, height=page_h)
                        out_y_cursor = top_continuation_y
                        src_clip2 = fitz.Rect(0, src_y_cursor, page_w, rem_bottom)
                        dst_rect2 = fitz.Rect(0, out_y_cursor, page_w, out_y_cursor + rem_h2)
                        curr_out_page.show_pdf_page(dst_rect2, src_doc, p_idx, clip=src_clip2)
                        out_y_cursor += rem_h2

    # 4. Onaylanmış Geçici Madde (İntibak Hükmü) varsa belgenin sonuna ekle
    if transitional_articles and len(out_doc) > 0:
        last_page = out_doc[-1]
        page_w = last_page.rect.width
        page_h = last_page.rect.height
        x_left = 104.6
        max_w = (page_w - 95.0) - x_left

        last_blocks = last_page.get_text("blocks")
        last_y = max((b[3] for b in last_blocks if b[3] < page_h - 40.0), default=120.0)
        y_cursor = last_y + 24.0

        for gm in transitional_articles:
            gm_no = str(gm.get("madde_no") or "GEÇİCİ MADDE 1").upper()
            gm_title = str(gm.get("madde_basligi") or "İntibak ve Geçiş Hükmü").strip()
            gm_text = str(gm.get("tam_metin") or "").strip()
            wrapped = _wrap_paragraph_lines(
                text=f"{gm_no}- {gm_text}",
                font=reg_font,
                fontsize=fontsize,
                max_width=max_w,
            )
            needed_h = (len(wrapped) + 2) * line_height + 20.0
            if y_cursor + needed_h > page_h - bottom_limit_margin:
                last_page = out_doc.new_page(width=page_w, height=page_h)
                y_cursor = top_continuation_y

            tw_title = fitz.TextWriter(last_page.rect)
            tw_title.append((x_left, y_cursor + fontsize), gm_title, font=bold_font, fontsize=fontsize)
            tw_title.write_text(last_page, color=text_color)
            y_cursor += line_height + 4.0

            for l_idx, line in enumerate(wrapped):
                if not line:
                    y_cursor += 5.0
                    continue
                if y_cursor + line_height > page_h - bottom_limit_margin:
                    last_page = out_doc.new_page(width=page_w, height=page_h)
                    y_cursor = top_continuation_y
                baseline_y = y_cursor + fontsize
                m_head = re.match(r"^(GEÇİCİ\s+MADDE\s+\d+\s*[-–])\s*(.*)$", line) if l_idx == 0 else None
                tw = fitz.TextWriter(last_page.rect)
                if m_head:
                    p_str = m_head.group(1) + " "
                    r_str = m_head.group(2)
                    tw.append((x_left, baseline_y), p_str, font=bold_font, fontsize=fontsize)
                    pw = bold_font.text_length(p_str, fontsize=fontsize)
                    tw.append((x_left + pw, baseline_y), r_str, font=reg_font, fontsize=fontsize)
                else:
                    tw.append((x_left, baseline_y), line, font=reg_font, fontsize=fontsize)
                tw.write_text(last_page, color=text_color)
                y_cursor += line_height

    # H19: hedef PDF açıksa (kilitli) saat damgalı yeni adla kaydedilir, işlem düşmez
    saved = save_with_fallback(lambda path: out_doc.save(path, garbage=3, deflate=True), output_file)
    out_doc.close()
    src_doc.close()
    return str(saved)
