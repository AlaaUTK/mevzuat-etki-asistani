"""
2. Yol Haritası — Faz 3 / Perşembe Hazırlığı:
PDF Mizanpajlı Yan Yana (VS Code Split-Diff) Belge Önizleme ve Karşılaştırma Bileşeni
(app/components/pdf_diff_viewer.py).

Görsel Mimari:
  - Sol Pencere : Yürürlükteki Orijinal Belge (PDF Mizanpajı) — çıkarılan/değiştirilen kısımlar şeffaf kırmızı.
  - Sağ Pencere : Üzerinde Çalışılan Güncel Taslak Belge (v1, v2, v3...) — eklenen/değiştirilen kısımlar şeffaf yeşil.
  - Odak Madde  : Karşılaştırma kutusunun tam ortasında, %100 net (`opacity: 1.0`) ve odak çerçeveli.
  - Komşu Maddeler: Odak maddenin üstündeki ve altındaki maddeler yarı şeffaf (`opacity: 0.32`) PDF akışı içinde.
"""

from __future__ import annotations

import html
from typing import Any, Dict, List


def _render_neighbor_articles_html(articles: List[Dict[str, Any]]) -> str:
    blocks: List[str] = []
    for art in articles:
        opacity = float(art.get("display_opacity") or 0.32)
        bolum = html.escape(str(art.get("bolum") or ""))
        madde_no = html.escape(str(art.get("madde_no") or ""))
        baslik = html.escape(str(art.get("madde_basligi") or ""))
        metin = html.escape(str(art.get("tam_metin") or "")).replace("\n", "<br>")

        bolum_html = f'<div class="pdf-section-header">{bolum}</div>' if bolum else ""
        blocks.append(
            f"""
            <div class="pdf-article-block neighbor-article" style="opacity: {opacity};">
                {bolum_html}
                <div class="pdf-article-title">{madde_no} – {baslik}</div>
                <div class="pdf-article-body">{metin}</div>
            </div>
            """
        )
    return "\n".join(blocks)


def build_pdf_split_diff_html(comparison_view: Dict[str, Any]) -> str:
    """
    `DraftSessionManager.get_active_comparison_view()` çıktısını alarak
    VS Code tarzı yan yana iki adet PDF sayfası görünümünde HTML üretir.
    """
    doc_bundle = comparison_view.get("document_bundle") or {}
    orig_ver = comparison_view.get("original_version")
    curr_ver = comparison_view.get("current_version")
    split_diff = comparison_view.get("split_diff") or {}
    stats = split_diff.get("stats") or {"added_words": 0, "removed_words": 0, "unchanged_words": 0}

    mevzuat_adi = html.escape(str(doc_bundle.get("mevzuat_adi") or "").upper())
    norm_turu = html.escape(str(doc_bundle.get("norm_turu") or "Mevzuat"))
    norm_seviyesi = doc_bundle.get("norm_seviyesi", "-")

    prev_articles = doc_bundle.get("previous_articles") or []
    target_article = doc_bundle.get("target_article") or {}
    next_articles = doc_bundle.get("next_articles") or []

    prev_html = _render_neighbor_articles_html(prev_articles)
    next_html = _render_neighbor_articles_html(next_articles)

    target_bolum = html.escape(str(target_article.get("bolum") or ""))
    target_no = html.escape(str(target_article.get("madde_no") or ""))
    target_baslik = html.escape(str(target_article.get("madde_basligi") or ""))
    target_id = html.escape(str(target_article.get("madde_id") or ""))

    left_body_html = str(split_diff.get("left_html") or html.escape(str(target_article.get("tam_metin") or ""))).replace("\n", "<br>")
    right_body_html = str(split_diff.get("right_html") or html.escape(str(target_article.get("tam_metin") or ""))).replace("\n", "<br>")

    curr_label = html.escape(curr_ver.version_label if curr_ver else "v0 (Orijinal)")
    bolum_header_html = f'<div class="pdf-section-header">{target_bolum}</div>' if target_bolum else ""

    return f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="utf-8">
<style>
* {{
    box-sizing: border-box;
}}
body {{
    margin: 0;
    padding: 0;
    background-color: transparent;
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
    color: #E2E8F0;
}}
.split-editor-wrapper {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 16px;
    width: 100%;
}}
.editor-pane {{
    display: flex;
    flex-direction: column;
    background-color: #161A23;
    border: 1px solid #2A3142;
    border-radius: 10px;
    overflow: hidden;
}}
.pane-topbar {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 10px 16px;
    background-color: #1D2330;
    border-bottom: 1px solid #2A3142;
    font-size: 0.8rem;
    font-weight: 600;
    letter-spacing: 0.02em;
}}
.pane-badge-left {{
    background-color: rgba(239, 68, 68, 0.16);
    color: #FCA5A5;
    border: 1px solid rgba(239, 68, 68, 0.35);
    padding: 3px 9px;
    border-radius: 4px;
    font-size: 0.74rem;
}}
.pane-badge-right {{
    background-color: rgba(34, 197, 94, 0.16);
    color: #86EFAC;
    border: 1px solid rgba(34, 197, 94, 0.35);
    padding: 3px 9px;
    border-radius: 4px;
    font-size: 0.74rem;
}}
.pdf-viewport {{
    height: 450px;
    overflow-y: auto;
    padding: 18px 20px;
    background-color: #131720;
}}
/* Resmi PDF Sayfa Kağıdı Görünümü */
.pdf-paper {{
    background-color: #FAF9F5;
    color: #1E293B;
    border-radius: 6px;
    padding: 28px 32px;
    box-shadow: 0 4px 18px rgba(0, 0, 0, 0.35);
    font-family: 'Times New Roman', Georgia, 'Cambria', serif;
    line-height: 1.62;
}}
.pdf-doc-header {{
    text-align: center;
    border-bottom: 1.5px solid #334155;
    padding-bottom: 12px;
    margin-bottom: 20px;
}}
.pdf-doc-title {{
    font-size: 0.96rem;
    font-weight: 700;
    color: #0F172A;
    letter-spacing: 0.02em;
}}
.pdf-doc-meta {{
    font-size: 0.76rem;
    color: #475569;
    margin-top: 4px;
    font-family: 'Segoe UI', sans-serif;
}}
.pdf-article-block {{
    margin-bottom: 18px;
    padding: 10px 14px;
    border-radius: 6px;
    transition: opacity 0.2s ease;
}}
.neighbor-article {{
    user-select: none;
    filter: grayscale(25%);
}}
.focus-article-left {{
    opacity: 1.0 !important;
    background-color: #FFFFFF;
    border: 1.5px solid #CBD5E1;
    border-left: 4px solid #EF4444;
    box-shadow: 0 2px 10px rgba(15, 23, 42, 0.08);
}}
.focus-article-right {{
    opacity: 1.0 !important;
    background-color: #FFFFFF;
    border: 1.5px solid #CBD5E1;
    border-left: 4px solid #22C55E;
    box-shadow: 0 2px 10px rgba(15, 23, 42, 0.08);
}}
.focus-tag {{
    display: inline-block;
    font-family: 'Segoe UI', sans-serif;
    font-size: 0.68rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    padding: 2px 7px;
    border-radius: 3px;
    margin-bottom: 6px;
}}
.focus-tag-left {{
    background-color: #FEE2E2;
    color: #991B1B;
}}
.focus-tag-right {{
    background-color: #DCFCE7;
    color: #166534;
}}
.pdf-section-header {{
    text-align: center;
    font-size: 0.82rem;
    font-weight: 700;
    color: #334155;
    margin-bottom: 6px;
    text-transform: uppercase;
}}
.pdf-article-title {{
    font-size: 0.94rem;
    font-weight: 700;
    color: #0F172A;
    margin-bottom: 6px;
}}
.pdf-article-body {{
    font-size: 0.93rem;
    text-align: justify;
    color: #1E293B;
}}
</style>
</head>
<body>
<div class="split-editor-wrapper">
    <!-- SOL PENCERE: ORİJİNAL BELGE -->
    <div class="editor-pane">
        <div class="pane-topbar">
            <span>ORİJİNAL BELGE ÖNİZLEME (v0 — Yürürlükteki Hali)</span>
            <span class="pane-badge-left">Çıkarılan Kelime: -{stats.get('removed_words', 0)}</span>
        </div>
        <div class="pdf-viewport" id="viewport-left">
            <div class="pdf-paper">
                <div class="pdf-doc-header">
                    <div class="pdf-doc-title">{mevzuat_adi}</div>
                    <div class="pdf-doc-meta">{norm_turu} (Norm Seviyesi: {norm_seviyesi})</div>
                </div>
                {prev_html}
                <div class="pdf-article-block focus-article-left" id="focus-left">
                    <div class="focus-tag focus-tag-left">ODAK MADDE ({target_id}) — Orijinal</div>
                    {bolum_header_html}
                    <div class="pdf-article-title">{target_no} – {target_baslik}</div>
                    <div class="pdf-article-body">{left_body_html}</div>
                </div>
                {next_html}
            </div>
        </div>
    </div>

    <!-- SAĞ PENCERE: GÜNCELLENMİŞ TASLAK BELGE -->
    <div class="editor-pane">
        <div class="pane-topbar">
            <span>GÜNCEL TASLAK ÖNİZLEME ({curr_label})</span>
            <span class="pane-badge-right">Eklenen Kelime: +{stats.get('added_words', 0)}</span>
        </div>
        <div class="pdf-viewport" id="viewport-right">
            <div class="pdf-paper">
                <div class="pdf-doc-header">
                    <div class="pdf-doc-title">{mevzuat_adi}</div>
                    <div class="pdf-doc-meta">{norm_turu} (Norm Seviyesi: {norm_seviyesi}) — Aktif Taslak: {curr_label}</div>
                </div>
                {prev_html}
                <div class="pdf-article-block focus-article-right" id="focus-right">
                    <div class="focus-tag focus-tag-right">ODAK MADDE ({target_id}) — {curr_label}</div>
                    {bolum_header_html}
                    <div class="pdf-article-title">{target_no} – {target_baslik}</div>
                    <div class="pdf-article-body">{right_body_html}</div>
                </div>
                {next_html}
            </div>
        </div>
    </div>
</div>

<script>
// Sayfa yüklendiğinde her iki PDF penceresini de otomatik olarak Odak Maddeyi tam ortalayacak şekilde kaydır
window.addEventListener("load", function() {{
    const focusLeft = document.getElementById("focus-left");
    const focusRight = document.getElementById("focus-right");
    if (focusLeft) {{
        focusLeft.scrollIntoView({{ block: "center", behavior: "instant" }});
    }}
    if (focusRight) {{
        focusRight.scrollIntoView({{ block: "center", behavior: "instant" }});
    }}
}});
// Senkronize kaydırma (Sol kaydırıldığında Sağ da aynı oranda kayar)
const vpLeft = document.getElementById("viewport-left");
const vpRight = document.getElementById("viewport-right");
let isSyncingLeft = false;
let isSyncingRight = false;
if (vpLeft && vpRight) {{
    vpLeft.addEventListener("scroll", function() {{
        if (!isSyncingLeft) {{
            isSyncingRight = true;
            vpRight.scrollTop = vpLeft.scrollTop;
        }}
        isSyncingLeft = false;
    }});
    vpRight.addEventListener("scroll", function() {{
        if (!isSyncingRight) {{
            isSyncingLeft = true;
            vpLeft.scrollTop = vpRight.scrollTop;
        }}
        isSyncingRight = false;
    }});
}}
</script>
</body>
</html>"""


def serialize_comparison_view_for_api(comparison_view: Dict[str, Any]) -> Dict[str, Any]:
    """
    FastAPI JSON yanıtı için `DraftSessionManager.get_active_comparison_view()`
    verisini serileştirilebilir sözlüğe dönüştürür.
    """
    if not comparison_view:
        return {}
    orig_v = comparison_view.get("original_version")
    curr_v = comparison_view.get("current_version")
    return {
        "madde_id": comparison_view.get("madde_id"),
        "document_bundle": comparison_view.get("document_bundle"),
        "original_version": orig_v.model_dump(mode="json") if hasattr(orig_v, "model_dump") else orig_v,
        "current_version": curr_v.model_dump(mode="json") if hasattr(curr_v, "model_dump") else curr_v,
        "total_versions": comparison_view.get("total_versions", 1),
        "can_undo": comparison_view.get("can_undo", False),
        "can_redo": comparison_view.get("can_redo", False),
        "split_diff": comparison_view.get("split_diff"),
        "cascade_queue": comparison_view.get("cascade_queue", []),
        "cascade_active_pos": comparison_view.get("cascade_active_pos", -1),
    }
