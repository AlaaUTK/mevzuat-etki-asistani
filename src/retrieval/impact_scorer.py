"""
Faz 5 (Çarşamba - Görev 1): Domino Etki Puanlayıcı Modülü (ImpactScorer).

Bir madde değiştirilmek istendiğinde, bu maddenin SurrealDB grafındaki içeri gelen
oklarını (<-atif_yapar<-) 1. derece ve 2. derece derinlikte inceleyerek kurumsal
etkiyi, domino sarsıntısını (0 - 100) ve revizyon yükünü hesaplar.

Ağırlıklandırma Kuralları:
  - SURE_VEYA_SAYI_BAGLAR          : 25 Puan (Sayısal süre/hak doğrudan değiştiği için anında uyumsuzluk yaratır)
  - DAYANAK_ALIR                   : 15 Puan (Hukuki zemin sarsılır)
  - USUL_BELIRLER / ISTISNA_GETIRIR: 10 Puan
  - Derece Katsayısı               : 1. Derece komşular x1.0, 2. Derece komşular x0.5
  - Maksimum Skor                  : min(score, 100)

Etki Şiddeti Seviyesi (ImpactLevel):
  - 0  - 20 : DUSUK  (Yalnızca münferit usul maddeleri etkilenir)
  - 21 - 50 : ORTA   (Birden fazla alt fıkra veya tek bir senato esası revizyon gerektirir)
  - 51 - 80 : YUKSEK (Yönetmelik ve senato esaslarında zincirleme revizyon zorunludur)
  - 81 - 100: KRITIK (Tüm alt mevzuat ve senato usul esasları doğrudan kadük kalır)
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from dotenv import load_dotenv

from src.agents.schemas import ImpactLevel

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")


class ImpactScorer:
    """
    SurrealDB üzerindeki yönlü atıf grafını (<-atif_yapar<-) dolaşarak bir maddenin
    değişmesi halinde alt normlarda ve yatay maddelerde oluşacak domino etkisini puanlar.
    """

    RELATION_WEIGHTS: Dict[str, int] = {
        "SURE_VEYA_SAYI_BAGLAR": 25,
        "DAYANAK_ALIR": 15,
        "USUL_BELIRLER": 10,
        "ISTISNA_GETIRIR": 10,
    }

    DEGREE_MULTIPLIERS: Dict[int, float] = {
        1: 1.0,
        2: 0.5,
    }

    def __init__(self, timeout: float = 30.0) -> None:
        self.surreal_url = os.getenv("SURREALDB_URL", "http://localhost:8000").rstrip("/")
        self.surreal_user = os.getenv("SURREALDB_USER", "root")
        self.surreal_pass = os.getenv("SURREALDB_PASS", "root")
        self.surreal_ns = os.getenv("SURREALDB_NS", "mevzuat_ns")
        self.surreal_db = os.getenv("SURREALDB_DB", "mevzuat_db")
        self.client = httpx.Client(timeout=timeout)
        self._ensure_surrealdb_ready()

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> "ImpactScorer":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def _ensure_surrealdb_ready(self) -> None:
        """SurrealDB 8000 portunda yanıt vermiyorsa (yalnızca Docker/konteyner kuruluysa) ayağa kaldırır."""
        import shutil

        try:
            r = self.client.get(f"{self.surreal_url}/version", timeout=2.0)
            if r.status_code == 200 and "surrealdb" in r.text.lower():
                return
        except Exception:
            pass

        if not shutil.which("docker"):
            return

        daemon_check = subprocess.run(
            ["docker", "info"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
            check=False,
        )
        if daemon_check.returncode != 0:
            return

        has_container = subprocess.run(
            ["docker", "ps", "-a", "-q", "-f", "name=mevzuat_surrealdb"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if not (has_container.stdout or "").strip():
            return

        subprocess.run(
            ["docker", "start", "mevzuat_surrealdb"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )

    def _execute_surql(self, sql_query: str) -> List[Dict[str, Any]]:
        headers = {
            "Accept": "application/json",
            "surreal-ns": self.surreal_ns,
            "surreal-db": self.surreal_db,
        }
        resp = self.client.post(
            f"{self.surreal_url}/sql",
            content=sql_query.encode("utf-8"),
            headers=headers,
            auth=(self.surreal_user, self.surreal_pass),
        )
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def _classify_impact_level(score: float) -> ImpactLevel:
        if score <= 20:
            return ImpactLevel.DUSUK
        if score <= 50:
            return ImpactLevel.ORTA
        if score <= 80:
            return ImpactLevel.YUKSEK
        return ImpactLevel.KRITIK

    @staticmethod
    def _is_procedural_change(change_description: Optional[str]) -> bool:
        """
        Kullanıcı talebinin sayısal bir hak/süre daraltması veya genişletmesi yerine
        yalnızca ilan, takvim, duyuru, başvuru tarihi gibi idari/usulî bir düzenleme
        olup olmadığını tespit eder.
        """
        if not change_description:
            return False
        text = change_description.lower()
        procedural_keywords = [
            "ilan edil",
            "duyurul",
            "başvuru tarih",
            "takvim",
            "dönem başlangıcında",
            "usul",
            "bildirim",
            "form",
            "web sayfası",
        ]
        substantive_keywords = [
            "üçe çıkar",
            "dörde çıkar",
            "bire indir",
            "kaldırıl",
            "iptal",
            "azaltıl",
            "artırıl",
            "sınırsız",
            "yedi yıldan",
        ]
        has_proc = any(k in text for k in procedural_keywords)
        has_subs = any(k in text for k in substantive_keywords)
        return has_proc and not has_subs

    def calculate_impact(
        self,
        target_madde_id: str,
        change_description: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Hedef maddenin 1. derece (<-atif_yapar<-) ve 2. derece (<-atif_yapar<-.<-atif_yapar<-)
        bağımlı maddelerini SurrealDB'den çekerek ağırlıklı domino etki puanını (0-100),
        etki seviyesini (ImpactLevel) ve revizyon gerektiren maddelerin özet dökümünü döndürür.
        """
        t0 = time.perf_counter()
        if not target_madde_id.startswith("madde:"):
            target_madde_id = f"madde:{target_madde_id}"

        surql = f"""
        SELECT
            id AS madde_id,
            madde_no,
            madde_basligi,
            mevzuat_id AS mevzuat_id,
            mevzuat_id.ad AS mevzuat_adi,
            mevzuat_id.norm_turu AS norm_turu,
            mevzuat_id.norm_seviyesi AS norm_seviyesi,
            <-atif_yapar.{{
                iliski_tipi,
                atif_metni,
                fikra_no,
                kaynak: in.{{
                    madde_id: id,
                    madde_no,
                    madde_basligi,
                    tam_metin,
                    mevzuat_id,
                    mevzuat_adi: mevzuat_id.ad,
                    norm_turu: mevzuat_id.norm_turu,
                    norm_seviyesi: mevzuat_id.norm_seviyesi,
                    alt_gelenler: <-atif_yapar.{{
                        iliski_tipi,
                        atif_metni,
                        fikra_no,
                        kaynak2: in.{{
                            madde_id: id,
                            madde_no,
                            madde_basligi,
                            tam_metin,
                            mevzuat_id,
                            mevzuat_adi: mevzuat_id.ad,
                            norm_turu: mevzuat_id.norm_turu,
                            norm_seviyesi: mevzuat_id.norm_seviyesi
                        }}
                    }}
                }}
            }} AS gelen_oklar
        FROM {target_madde_id};
        """
        res = self._execute_surql(surql)
        graph_latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        rows = res[0].get("result", []) if res else []
        if not rows:
            return {
                "target_madde_id": target_madde_id,
                "impact_score": 0,
                "raw_structural_score": 0,
                "impact_level": ImpactLevel.DUSUK.value,
                "direct_dependents": [],
                "indirect_dependents": [],
                "revision_summary": "Hedef madde veritabanında bulunamadı veya bağımlı alt maddesi yok.",
                "graph_latency_ms": graph_latency_ms,
            }

        root = rows[0]
        target_norm_level = int(root.get("norm_seviyesi") or 3)
        procedural_mode = self._is_procedural_change(change_description)

        direct_dependents: List[Dict[str, Any]] = []
        indirect_dependents: List[Dict[str, Any]] = []
        seen_direct: set[str] = set()
        seen_indirect: set[str] = set()

        raw_score: float = 0.0
        effective_score: float = 0.0

        # 1. Derece Bağımlı Maddeler (<-atif_yapar<-)
        for edge in root.get("gelen_oklar", []):
            k1 = edge.get("kaynak") or {}
            m1_id = str(k1.get("madde_id") or "")
            if not m1_id or m1_id == target_madde_id:
                continue

            rel_type = str(edge.get("iliski_tipi") or "DAYANAK_ALIR")
            base_weight = self.RELATION_WEIGHTS.get(rel_type, 10)
            deg1_weight = float(base_weight) * self.DEGREE_MULTIPLIERS[1]

            # Eğer değişiklik salt ilan/başvuru tarihi gibi usulî bir düzenleme ise,
            # SURE_VEYA_SAYI_BAGLAR kenarları özsel sayı değişikliği yerine usul güncellemesi (10p) olarak etkilenir
            if procedural_mode and rel_type == "SURE_VEYA_SAYI_BAGLAR":
                applied_weight = 10.0 * self.DEGREE_MULTIPLIERS[1]
            else:
                applied_weight = deg1_weight

            if m1_id not in seen_direct:
                seen_direct.add(m1_id)
                raw_score += deg1_weight
                effective_score += applied_weight
                direct_dependents.append(
                    {
                        "madde_id": m1_id,
                        "madde_no": k1.get("madde_no", ""),
                        "madde_basligi": k1.get("madde_basligi", ""),
                        "mevzuat_id": str(k1.get("mevzuat_id", "")),
                        "mevzuat_adi": k1.get("mevzuat_adi", ""),
                        "norm_turu": k1.get("norm_turu", ""),
                        "norm_seviyesi": int(k1.get("norm_seviyesi") or 4),
                        "derece": 1,
                        "iliski_tipi": rel_type,
                        "atif_metni": edge.get("atif_metni", ""),
                        "katsayi": self.DEGREE_MULTIPLIERS[1],
                        "taban_puan": base_weight,
                        "etki_puani": round(applied_weight, 1),
                    }
                )

            # 2. Derece Dolaylı Bağımlı Maddeler (<-atif_yapar<-.<-atif_yapar<-)
            for edge2 in k1.get("alt_gelenler", []):
                k2 = edge2.get("kaynak2") or {}
                m2_id = str(k2.get("madde_id") or "")
                if not m2_id or m2_id == target_madde_id or m2_id in seen_direct:
                    continue

                rel2_type = str(edge2.get("iliski_tipi") or "DAYANAK_ALIR")
                base2_weight = self.RELATION_WEIGHTS.get(rel2_type, 10)
                deg2_weight = float(base2_weight) * self.DEGREE_MULTIPLIERS[2]

                if procedural_mode and rel2_type == "SURE_VEYA_SAYI_BAGLAR":
                    applied2_weight = 10.0 * self.DEGREE_MULTIPLIERS[2]
                else:
                    applied2_weight = deg2_weight

                if m2_id not in seen_indirect:
                    seen_indirect.add(m2_id)
                    raw_score += deg2_weight
                    effective_score += applied2_weight
                    indirect_dependents.append(
                        {
                            "madde_id": m2_id,
                            "madde_no": k2.get("madde_no", ""),
                            "madde_basligi": k2.get("madde_basligi", ""),
                            "mevzuat_id": str(k2.get("mevzuat_id", "")),
                            "mevzuat_adi": k2.get("mevzuat_adi", ""),
                            "norm_turu": k2.get("norm_turu", ""),
                            "norm_seviyesi": int(k2.get("norm_seviyesi") or 4),
                            "derece": 2,
                            "araci_madde_id": m1_id,
                            "iliski_tipi": rel2_type,
                            "atif_metni": edge2.get("atif_metni", ""),
                            "katsayi": self.DEGREE_MULTIPLIERS[2],
                            "taban_puan": base2_weight,
                            "etki_puani": round(applied2_weight, 1),
                        }
                    )

        # Puan sıralaması (en yüksek etki puanlı bağımlı maddeler üstte)
        direct_dependents.sort(key=lambda x: x["etki_puani"], reverse=True)
        indirect_dependents.sort(key=lambda x: x["etki_puani"], reverse=True)

        final_score = int(min(round(effective_score), 100))
        structural_cap_score = int(min(round(raw_score), 100))
        impact_level = self._classify_impact_level(final_score)

        revision_items: List[str] = []
        for dep in direct_dependents:
            revision_items.append(
                f"[1. Derece | +{dep['etki_puani']}p | {dep['iliski_tipi']}] "
                f"{dep['madde_id']} ({dep['mevzuat_adi']} - {dep['madde_no']}: {dep['madde_basligi']})"
            )
        for dep2 in indirect_dependents:
            revision_items.append(
                f"[2. Derece (via {dep2['araci_madde_id']}) | +{dep2['etki_puani']}p | {dep2['iliski_tipi']}] "
                f"{dep2['madde_id']} ({dep2['mevzuat_adi']} - {dep2['madde_no']}: {dep2['madde_basligi']})"
            )

        summary_text = (
            f"Hedef madde '{target_madde_id}' ({root.get('mevzuat_adi')} - {root.get('madde_no')}, "
            f"Norm Seviyesi: {target_norm_level}) üzerinde yapılacak düzenleme; "
            f"{len(direct_dependents)} adet doğrudan (1. derece) ve {len(indirect_dependents)} adet dolaylı "
            f"(2. derece) alt/yatay maddeyi etkilemektedir. "
            f"Hesaplanan Domino Etki Skoru: {final_score}/100 ({impact_level.value})."
        )

        return {
            "target_madde_id": target_madde_id,
            "target_madde_no": root.get("madde_no", ""),
            "target_madde_basligi": root.get("madde_basligi", ""),
            "target_mevzuat_adi": root.get("mevzuat_adi", ""),
            "target_norm_seviyesi": target_norm_level,
            "impact_score": final_score,
            "raw_structural_score": structural_cap_score,
            "impact_level": impact_level.value,
            "procedural_adjustment_applied": procedural_mode,
            "direct_dependents": direct_dependents,
            "indirect_dependents": indirect_dependents,
            "revision_required_list": revision_items,
            "revision_summary": summary_text,
            "graph_latency_ms": graph_latency_ms,
        }
