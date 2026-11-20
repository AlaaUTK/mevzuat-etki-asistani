"""
Faz 5 (Perşembe - Görev 3) & 2. Yol Haritası Faz 1/Faz 3:
Kelime Bazlı Görsel Diff ve Yan Yana (VS Code Split-Diff) Motoru (src/utils/diff_engine.py).

İki farklı görselleştirme modunu destekler:
  1. `generate_html_diff(old_text, new_text)` : Tek metin üzerinde satır içi (+/-) fark görünümü.
  2. `generate_split_diff_html(old_text, new_text)` : VS Code karşılaştırma ekranı gibi
     Sol (Orijinal Belge — silinen/değişen kısımlar şeffaf kırmızı arka planlı) ve
     Sağ (Güncellenmiş Belge — eklenen/değişen kısımlar şeffaf yeşil arka planlı)
     olmak üzere iki ayrı HTML metni döndürür.
"""

from __future__ import annotations

import difflib
import html
import re
from typing import Any, Dict, List


ADDED_SPAN_STYLE = (
    "background-color: #d4edda; color: #155724; font-weight: bold; text-decoration: underline;"
)
REMOVED_SPAN_STYLE = (
    "background-color: #f8d7da; color: #721c24; text-decoration: line-through;"
)

# VS Code Split-Diff (Yan Yana PDF Önizleme) için şeffaf yeşil ve şeffaf kırmızı stiller
SPLIT_REMOVED_STYLE = (
    "background-color: rgba(239, 68, 68, 0.22); "
    "border-bottom: 1px solid rgba(220, 38, 38, 0.65); "
    "border-radius: 3px; padding: 1px 3px;"
)
SPLIT_ADDED_STYLE = (
    "background-color: rgba(34, 197, 94, 0.24); "
    "border-bottom: 1px solid rgba(22, 163, 74, 0.70); "
    "border-radius: 3px; padding: 1px 3px;"
)


def _strip_framing_preamble(text: str) -> tuple[str, str]:
    """
    Eğer önerilen metnin başında 'MADDE 1 – Aynı Yönetmeliğin ... aşağıdaki şekilde değiştirilmiştir:'
    gibi bir çerçeve hüküm cümlesi varsa, asıl madde gövdesiyle diff alabilmek için onu ayırır.
    """
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    if len(lines) >= 2 and re.match(
        r"^(MADDE|Madde)\s+\d+\s*[-–—].*değiştirilmiştir\s*:?\s*$",
        lines[0],
        flags=re.IGNORECASE,
    ):
        return lines[0], "\n".join(lines[1:])
    return "", text.strip()


def generate_html_diff(old_text: str, new_text: str) -> str:
    """
    difflib.ndiff kullanarak eski ve yeni mevzuat metinleri arasındaki farkları
    kelime bazında karşılaştırır ve tek blok HTML üretir.
    """
    preamble, core_new_text = _strip_framing_preamble(new_text)
    old_words = old_text.strip().split()
    new_words = core_new_text.strip().split()

    diff_tokens = list(difflib.ndiff(old_words, new_words))
    html_parts: List[str] = []

    if preamble:
        escaped_preamble = html.escape(preamble)
        html_parts.append(
            f'<div style="margin-bottom: 8px; font-style: italic; color: #2c3e50;">'
            f'<span style="{ADDED_SPAN_STYLE}">+{escaped_preamble}</span></div>'
        )

    for token in diff_tokens:
        code = token[:2]
        word = html.escape(token[2:])
        if code == "+ ":
            html_parts.append(f'<span style="{ADDED_SPAN_STYLE}">+{word}</span>')
        elif code == "- ":
            html_parts.append(f'<span style="{REMOVED_SPAN_STYLE}">-{word}</span>')
        elif code == "  ":
            html_parts.append(word)

    return " ".join(html_parts)


def generate_split_diff_html(old_text: str, new_text: str) -> Dict[str, Any]:
    """
    VS Code yan yana karşılaştırma (Split-Diff) ekranı için:
      - `left_html`  : Orijinal metin (çıkarılan/değiştirilen kelimeler şeffaf kırmızı arka planlı).
      - `right_html` : Güncellenmiş taslak metin (eklenen/değiştirilen kelimeler şeffaf yeşil arka planlı).
      - `preamble`   : Varsa çerçeve hüküm başlığı.
      - `stats`      : Kelime bazlı fark istatistikleri.
    """
    preamble, core_new_text = _strip_framing_preamble(new_text)
    old_words = old_text.strip().split()
    new_words = core_new_text.strip().split()

    matcher = difflib.SequenceMatcher(None, old_words, new_words)
    left_parts: List[str] = []
    right_parts: List[str] = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            segment = html.escape(" ".join(old_words[i1:i2]))
            if segment:
                left_parts.append(segment)
                right_parts.append(segment)
        elif tag == "delete":
            removed_segment = html.escape(" ".join(old_words[i1:i2]))
            if removed_segment:
                left_parts.append(
                    f'<span class="diff-removed" style="{SPLIT_REMOVED_STYLE}">{removed_segment}</span>'
                )
        elif tag == "insert":
            added_segment = html.escape(" ".join(new_words[j1:j2]))
            if added_segment:
                right_parts.append(
                    f'<span class="diff-added" style="{SPLIT_ADDED_STYLE}">{added_segment}</span>'
                )
        elif tag == "replace":
            removed_segment = html.escape(" ".join(old_words[i1:i2]))
            added_segment = html.escape(" ".join(new_words[j1:j2]))
            if removed_segment:
                left_parts.append(
                    f'<span class="diff-removed" style="{SPLIT_REMOVED_STYLE}">{removed_segment}</span>'
                )
            if added_segment:
                right_parts.append(
                    f'<span class="diff-added" style="{SPLIT_ADDED_STYLE}">{added_segment}</span>'
                )

    return {
        "left_html": " ".join(left_parts),
        "right_html": " ".join(right_parts),
        "preamble": preamble,
        "stats": get_diff_statistics(old_text, new_text),
    }


def get_diff_statistics(old_text: str, new_text: str) -> Dict[str, int]:
    """Eklenen, çıkarılan ve korunan kelime sayılarını özet istatistik olarak döndürür."""
    _, core_new_text = _strip_framing_preamble(new_text)
    old_words = old_text.strip().split()
    new_words = core_new_text.strip().split()

    added = 0
    removed = 0
    unchanged = 0
    for token in difflib.ndiff(old_words, new_words):
        if token.startswith("+ "):
            added += 1
        elif token.startswith("- "):
            removed += 1
        elif token.startswith("  "):
            unchanged += 1

    return {
        "added_words": added,
        "removed_words": removed,
        "unchanged_words": unchanged,
    }
