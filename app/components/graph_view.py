"""
Canlı Bilgi Grafı Veri Üretici Bileşeni (app/components/graph_view.py).

Streamlit bağımlılığı tamamen kaldırılmıştır. FastAPI tabanlı Web IDE arayüzündeki
interaktif `vis-network` tuvali için düğüm (`nodes`) ve yönlü kenar (`edges`)
verisini JSON formatında üretir.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CITATIONS_GRAPH_PATH = PROJECT_ROOT / "data" / "processed" / "citations_graph.json"

NORM_LEVEL_COLORS: Dict[int, str] = {
    1: "#991B1B",  # Kanun (Koyu Bordo)
    2: "#D97706",  # YÖK Çerçeve Yönetmeliği (Kehribar / Turuncu)
    3: "#1E3A8A",  # Üniversite Yönetmeliği (Kurumsal Lacivert)
    4: "#15803D",  # Yönerge / Senato Esasları (Koyu Yeşil)
}

NORM_LEVEL_SIZES: Dict[int, int] = {
    1: 30,
    2: 25,
    3: 27,
    4: 22,
}

EDGE_RELATION_COLORS: Dict[str, str] = {
    "DAYANAK_ALIR": "#64748B",
    "SURE_VEYA_SAYI_BAGLAR": "#EF4444",
    "USUL_BELIRLER": "#3B82F6",
    "ISTISNA_GETIRIR": "#8B5CF6",
}


def _short_mevzuat_tag(madde_id: str, mevzuat_adi: str = "") -> str:
    """Düğüm etiketinin okunaklı olması için kısa mevzuat etiketi üretir."""
    m_id = str(madde_id).lower()
    tag_map = [
        ("kanun_2547", "2547 s. Kanun"),
        ("yok_gecis", "YÖK Geçiş Yön."),
        ("odtu_lisansustu", "Lisansüstü Yön."),
        ("odtu_lisans", "ODTÜ Lisans Yön."),
        ("odtu_temel_ingilizce", "Temel İng. Yön."),
        ("saglik_raporlari", "Sağlık Rap. Yön."),
        ("azami_sureler", "Azami Süreler Es."),
        ("odtu_yatay_gecis", "Yatay Geçiş Yön."),
        ("odtu_cift_anadal", "Çift Anadal Yön."),
        ("odtu_yandal", "Yan Dal Yön."),
        ("odtu_degisim", "Değişim Prog. Yön."),
        ("odtu_ders_sayimi", "Ders Sayımı Es."),
        ("odtu_yaz_okulu", "Yaz Okulu Yön."),
        ("odtu_butunleme", "Bütünleme Yön."),
        ("odtu_cevrimici_sinav", "Çevrimiçi Sın. Es."),
    ]
    for prefix, label in tag_map:
        if prefix in m_id:
            return label
    return (mevzuat_adi[:18] + "...") if len(mevzuat_adi) > 18 else (mevzuat_adi or "Mevzuat")


def _load_known_edges() -> List[Dict[str, Any]]:
    """data/processed/citations_graph.json içindeki doğrulanmış kenarları yükler."""
    if not CITATIONS_GRAPH_PATH.exists():
        return []
    try:
        data = json.loads(CITATIONS_GRAPH_PATH.read_text(encoding="utf-8"))
        return data.get("edges", [])
    except Exception:
        return []


def build_legislation_graph_data(
    target_madde: Dict[str, Any],
    context_articles: List[Dict[str, Any]],
    impact_data: Dict[str, Any],
) -> Dict[str, List[Dict[str, Any]]]:
    """
    Hedef maddeyi, bağlamdaki üst/alt norm maddelerini ve Domino Etki Puanlayıcının
    tespit ettiği bağımlı maddeleri Web IDE `vis-network` graf formatında döndürür.
    """
    node_map: Dict[str, Dict[str, Any]] = {}
    target_id = str(
        (target_madde or {}).get("madde_id")
        or (impact_data or {}).get("target_madde_id")
        or ""
    )

    if target_id:
        node_map[target_id] = {
            "madde_id": target_id,
            "madde_no": (target_madde or {}).get("madde_no")
            or (impact_data or {}).get("target_madde_no")
            or target_id.split("_")[-1],
            "madde_basligi": (target_madde or {}).get("madde_basligi")
            or (impact_data or {}).get("target_madde_basligi")
            or "",
            "mevzuat_adi": (target_madde or {}).get("mevzuat_adi")
            or (impact_data or {}).get("target_mevzuat_adi")
            or "",
            "norm_seviyesi": int(
                (target_madde or {}).get("norm_seviyesi")
                or (impact_data or {}).get("target_norm_seviyesi")
                or 3
            ),
        }

    for art in context_articles or []:
        m_id = str(art.get("madde_id") or "")
        if not m_id:
            continue
        node_map[m_id] = {
            "madde_id": m_id,
            "madde_no": art.get("madde_no", ""),
            "madde_basligi": art.get("madde_basligi", ""),
            "mevzuat_adi": art.get("mevzuat_adi", ""),
            "norm_seviyesi": int(art.get("norm_seviyesi") or 3),
        }

    for dep in (impact_data or {}).get("direct_dependents", []):
        m_id = str(dep.get("madde_id") or "")
        if m_id and m_id not in node_map:
            node_map[m_id] = {
                "madde_id": m_id,
                "madde_no": dep.get("madde_no", ""),
                "madde_basligi": dep.get("madde_basligi", ""),
                "mevzuat_adi": dep.get("mevzuat_adi", ""),
                "norm_seviyesi": int(dep.get("norm_seviyesi") or 4),
            }

    for dep2 in (impact_data or {}).get("indirect_dependents", []):
        m_id = str(dep2.get("madde_id") or "")
        if m_id and m_id not in node_map:
            node_map[m_id] = {
                "madde_id": m_id,
                "madde_no": dep2.get("madde_no", ""),
                "madde_basligi": dep2.get("madde_basligi", ""),
                "mevzuat_adi": dep2.get("mevzuat_adi", ""),
                "norm_seviyesi": int(dep2.get("norm_seviyesi") or 4),
            }

    nodes: List[Dict[str, Any]] = []
    for m_id, info in node_map.items():
        level = int(info.get("norm_seviyesi") or 3)
        is_center = m_id == target_id
        short_tag = _short_mevzuat_tag(m_id, info.get("mevzuat_adi", ""))
        madde_no = str(info.get("madde_no") or m_id.split(":")[-1])
        if not madde_no.lower().startswith("madde"):
            madde_no = f"Madde {madde_no}"
        baslik = info.get("madde_basligi") or ""

        nodes.append(
            {
                "id": m_id,
                "label": f"[ODAK]\n{short_tag}\n{madde_no}" if is_center else f"{short_tag}\n{madde_no}",
                "title": f"{info.get('mevzuat_adi', short_tag)} | {madde_no} - {baslik} (Seviye {level})",
                "size": 34 if is_center else NORM_LEVEL_SIZES.get(level, 24),
                "color": {
                    "background": NORM_LEVEL_COLORS.get(level, "#1E3A8A"),
                    "border": "#F59E0B" if is_center else "#475569",
                },
                "borderWidth": 4 if is_center else 2,
                "level": level,
            }
        )

    edges: List[Dict[str, Any]] = []
    seen_edges: Set[Tuple[str, str, str]] = set()

    def add_edge(src: str, dst: str, rel_type: str) -> None:
        if not src or not dst or src == dst:
            return
        if src not in node_map or dst not in node_map:
            return
        key = (src, dst, rel_type)
        if key in seen_edges:
            return
        seen_edges.add(key)

        edge_color = EDGE_RELATION_COLORS.get(rel_type, "#64748B")
        edges.append(
            {
                "from": src,
                "to": dst,
                "label": rel_type,
                "color": {"color": edge_color, "highlight": "#F59E0B"},
                "dashes": rel_type == "SURE_VEYA_SAYI_BAGLAR",
                "width": 2.4 if rel_type == "SURE_VEYA_SAYI_BAGLAR" else 1.8,
                "arrows": "to",
            }
        )

    if target_id:
        for dep in (impact_data or {}).get("direct_dependents", []):
            add_edge(
                src=str(dep.get("madde_id") or ""),
                dst=target_id,
                rel_type=str(dep.get("iliski_tipi") or "DAYANAK_ALIR"),
            )
        for dep2 in (impact_data or {}).get("indirect_dependents", []):
            add_edge(
                src=str(dep2.get("madde_id") or ""),
                dst=str(dep2.get("araci_madde_id") or target_id),
                rel_type=str(dep2.get("iliski_tipi") or "DAYANAK_ALIR"),
            )

    for k_edge in _load_known_edges():
        add_edge(
            str(k_edge.get("kaynak_madde_id") or ""),
            str(k_edge.get("hedef_madde_id") or ""),
            str(k_edge.get("iliski_tipi") or "DAYANAK_ALIR"),
        )

    return {"nodes": nodes, "edges": edges}


def build_full_corpus_graph_data(doc_loader: Any) -> Dict[str, Any]:
    """
    15 mevzuat belgesi arasındaki tüm 91 hiyerarşik bağlantıyı (`citations_graph.json`)
    norm seviyelerine göre renklendirilmiş tam külliyat `vis-network` grafı olarak döndürür.
    """
    known_edges = _load_known_edges()
    node_map: Dict[str, Dict[str, Any]] = {}

    for edge in known_edges:
        for key in ("kaynak_madde_id", "hedef_madde_id"):
            m_id = str(edge.get(key) or "")
            if not m_id or m_id in node_map:
                continue
            art = doc_loader.get_article(m_id) if doc_loader else None
            if art:
                node_map[m_id] = {
                    "madde_id": m_id,
                    "madde_no": art.get("madde_no", m_id.split("_")[-1]),
                    "madde_basligi": art.get("madde_basligi", ""),
                    "mevzuat_adi": art.get("mevzuat_adi", ""),
                    "norm_seviyesi": int(art.get("norm_seviyesi") or 3),
                }
            else:
                # Yedek norm seviyesi tahmini
                lvl = 1 if "kanun_2547" in m_id else (2 if "yok_gecis" in m_id else (3 if "_lisans" in m_id or "temel_ingilizce" in m_id else 4))
                node_map[m_id] = {
                    "madde_id": m_id,
                    "madde_no": m_id.split("_")[-1],
                    "madde_basligi": "",
                    "mevzuat_adi": _short_mevzuat_tag(m_id),
                    "norm_seviyesi": lvl,
                }

    nodes: List[Dict[str, Any]] = []
    for m_id, info in node_map.items():
        level = int(info.get("norm_seviyesi") or 3)
        short_tag = _short_mevzuat_tag(m_id, info.get("mevzuat_adi", ""))
        madde_no = str(info.get("madde_no") or m_id.split(":")[-1])
        if not madde_no.lower().startswith("madde") and not madde_no.lower().startswith("geçici") and not madde_no.lower().startswith("ek"):
            madde_no = f"Madde {madde_no}"
        baslik = info.get("madde_basligi") or ""
        nodes.append(
            {
                "id": m_id,
                "label": f"{short_tag}\n{madde_no}",
                "title": f"{info.get('mevzuat_adi', short_tag)} | {madde_no}" + (f" - {baslik}" if baslik else "") + f" (Seviye {level}) — Açmak için tıklayın",
                "size": NORM_LEVEL_SIZES.get(level, 22),
                "color": {
                    "background": NORM_LEVEL_COLORS.get(level, "#1E3A8A"),
                    "border": "#475569",
                },
                "borderWidth": 2,
                "level": level,
            }
        )

    edges: List[Dict[str, Any]] = []
    seen_edges: Set[Tuple[str, str, str]] = set()
    for edge in known_edges:
        src = str(edge.get("kaynak_madde_id") or "")
        dst = str(edge.get("hedef_madde_id") or "")
        rel_type = str(edge.get("iliski_tipi") or "DAYANAK_ALIR")
        if not src or not dst or src == dst:
            continue
        if src not in node_map or dst not in node_map:
            continue
        key = (src, dst, rel_type)
        if key in seen_edges:
            continue
        seen_edges.add(key)
        edge_color = EDGE_RELATION_COLORS.get(rel_type, "#64748B")
        edges.append(
            {
                "from": src,
                "to": dst,
                "label": rel_type,
                "color": {"color": edge_color, "highlight": "#F59E0B"},
                "dashes": rel_type == "SURE_VEYA_SAYI_BAGLAR",
                "width": 2.0 if rel_type == "SURE_VEYA_SAYI_BAGLAR" else 1.4,
                "arrows": "to",
            }
        )

    return {"nodes": nodes, "edges": edges}
