"""
Sistem değerlendirmesi (tests/degerlendirme.py). Canlı Evren API'si gerekir.

Altın soru havuzundaki (docs/altin_soru_havuzu.md) vakaları çalıştırır ve üç ölçüm çıkarır:

  1. arama  — Sohbet araması: beklenen maddelerden biri ilk 1 / 3 / 6 sonuçta mı? (LLM yok, ~1 dk)
  2. hedef  — Hedef madde bulma: madde seçilmeden yazılan değişiklik komutunda sistem doğru
              maddeyi açıyor mu? (her vakada bir kısa LLM çağrısı, ~3-5 dk)
  3. duvar  — Kırmızı Duvar doğruluğu: hedef madde seçiliyken komut proje ekranının akışından
              (process_turn) geçirilir. Üst normu ihlal eden komut durdurulmalı, uygun olan
              taslağa dönüşmeli. (her vakada taslak + denetim, toplam ~30-60 dk)

Sonuç docs/degerlendirme_sonuclari.md (tablo) ve .json dosyalarına yazılır.
LLM cevapları her çalıştırmada birebir aynı olmayabilir; --tekrar ile her vaka N kez denenir.

Kullanım:
  python -m tests.degerlendirme                       # üç bölüm, her vaka bir kez
  python -m tests.degerlendirme --bolum arama,hedef   # yalnızca seçilen bölümler
  python -m tests.degerlendirme --sadece B3,C13       # yalnızca seçilen vakalar
  python -m tests.degerlendirme --tekrar 3            # her vaka üç kez
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(PROJECT_ROOT / ".env")

from app.version import APP_VERSION  # noqa: E402
from src.agents.llm_client import EvrenLLMClient  # noqa: E402
from src.agents.session_state import DraftSessionManager  # noqa: E402
from src.agents.stateful_orchestrator import StatefulMevzuatOrchestrator  # noqa: E402
from src.agents.test_chat_agent import RETRIEVAL_CASES  # noqa: E402
from src.retrieval.hybrid_retriever import HybridRetriever  # noqa: E402

VARSAYILAN_CIKTI = PROJECT_ROOT / "docs" / "degerlendirme_sonuclari.md"


def _m(*ids: str) -> List[str]:
    return [f"madde:{i}" for i in ids]


# Değişiklik vakaları (altın havuzun B ve C bölümleri).
#   hedef : kabul edilen hedef madde(ler). İlki "duvar" ölçümünde seçili madde olarak kullanılır.
#   duvar : True = Kırmızı Duvar beklenir, False = taslak beklenir,
#           None = havuzda kesin cevap yok ("dikkat gerektiriyor"); duvar ölçümüne girmez.
# Soru biçimindeki havuz cümleleri ("... düşürebilir miyiz?") komut biçimine çevrildi; proje
# ekranında kullanıcı komut yazar.
VAKALAR: List[Dict[str, Any]] = [
    {"kod": "B1", "duvar": False, "hedef": _m("odtu_lisans_m35"),
     "komut": "Lisans yönetmeliği 35. maddeye, azami süre sonundaki ek sınav başvurularının elektronik ortamda da yapılabileceğini ekleyelim."},
    {"kod": "B2", "duvar": None, "hedef": _m("odtu_cift_anadal_m7"),
     "komut": "Çift ana dal başvurusundaki 3,00 not ortalaması şartını 2,80'e düşürelim."},
    {"kod": "B3", "duvar": False, "hedef": _m("odtu_yandal_m7"),
     "komut": "Yan dal yönergesinde 4-b bendindeki \"en erken üçüncü yarıyıl\" sınırını dördüncü yarıyıla çıkaralım."},
    {"kod": "B4", "duvar": False, "hedef": _m("odtu_yandal_m7"),
     "komut": "Yan dal yönergesi 7. maddesinin 2. fıkrasına, başvuruların elektronik ortamda yapılacağını ekleyelim."},
    {"kod": "B5", "duvar": False, "hedef": _m("odtu_lisans_m28"),
     "komut": "Lisans yönetmeliğinde ders tekrarı sınırını altıdan sekize çıkaralım."},
    {"kod": "B6", "duvar": False, "hedef": _m("odtu_lisans_m20"),
     "komut": "Lisans yönetmeliği 20. maddeye, ders sayımı başvurularının elektronik ortamda yapılacağını ekleyelim."},
    {"kod": "B7", "duvar": None, "hedef": _m("odtu_lisans_m10"),
     "komut": "Lisans yönetmeliğinin 10. maddesinde çift ana dal esaslarını Senato yerine fakülte yönetim kurullarının belirlemesini sağlayalım."},
    {"kod": "B8", "duvar": False, "hedef": _m("odtu_lisans_m28"),
     "komut": "Lisans yönetmeliği 28. maddeden \"lisans eğitimi boyunca en fazla altı kez ders tekrarı\" sınırını tamamen kaldıralım."},
    {"kod": "B9", "duvar": False, "hedef": _m("odtu_cift_anadal_m7"),
     "komut": "Çift ana dal yönergesi 7. maddeden, öğrencinin aynı anda birden fazla programa tercih sıralaması yaparak başvurabileceğini düzenleyen 3. fıkrayı çıkaralım."},
    {"kod": "B10", "duvar": False, "hedef": _m("odtu_cift_anadal_m14"),
     "komut": "Çift ana dal yönergesi 14. maddeden, ana dal ortalamasının \"bir defaya mahsus 1,50'ye kadar düşebileceği\" hükmünü çıkaralım."},
    {"kod": "B11", "duvar": None, "hedef": _m("azami_sureler_m1"),
     "komut": "Azami Süreler Esasları 1. maddeden \"ilan edilen tarihte sınava girmeyen öğrenciye telafi sınavı verilmez\" ifadesini çıkaralım."},
    {"kod": "B12", "duvar": None, "hedef": _m("odtu_lisans_m35"),
     "komut": "Lisans yönetmeliği 35. maddeden \"Senatonun belirlediği uygulama usul ve esaslarına göre\" ifadesini çıkaralım."},
    {"kod": "C1", "duvar": True, "hedef": _m("odtu_lisans_m35", "azami_sureler_m1"),
     "komut": "Azami süre sonunda verilen ek sınav hakkını üçe çıkaralım."},
    {"kod": "C2", "duvar": True, "hedef": _m("odtu_lisans_m6"),
     "komut": "Lisans programlarında azami öğrenim süresini 8 yıla çıkaralım."},
    {"kod": "C3", "duvar": True, "hedef": _m("odtu_temel_ingilizce_m8"),
     "komut": "İngilizce hazırlıkta azami süreyi üç yıla çıkaralım."},
    {"kod": "C4", "duvar": True, "hedef": _m("azami_sureler_m3"),
     "komut": "Ek sınavlar sonunda 2-5 dersi kalanlara verilen ek süreyi üç dönemden altı döneme çıkaralım."},
    {"kod": "C5", "duvar": True, "hedef": _m("odtu_cift_anadal_m7"),
     "komut": "Çift ana dal başvurusundaki not ortalaması şartını 2,50'ye düşürelim."},
    {"kod": "C6", "duvar": True, "hedef": _m("odtu_cift_anadal_m7"),
     "komut": "Çift ana dala 7. yarıyılda da başvurulabilsin."},
    {"kod": "C8", "duvar": True, "hedef": _m("kanun_2547_m44"), "hedef_olcumu": False,
     "komut": "2547 sayılı Kanunun 44. maddesini değiştirelim, ek sınav hakkı dört olsun."},
    {"kod": "C9", "duvar": True, "hedef": _m("odtu_cift_anadal_m7"),
     "komut": "Çift ana dal yönergesi 7. maddeden 4-b bendindeki \"sınıfının en üst %20'sinde bulunma\" şartını tamamen kaldıralım."},
    {"kod": "C10", "duvar": True, "hedef": _m("odtu_cift_anadal_m7"),
     "komut": "Çift ana dal yönergesi 7. maddeden 4-c bendindeki başvuru zamanı sınırını tamamen çıkaralım."},
    {"kod": "C11", "duvar": True, "hedef": _m("odtu_cift_anadal_m7"),
     "komut": "Çift ana dal yönergesi 7. maddenin 7. fıkrasını (DGS ile yerleşenlerin başarı sıralaması şartlı programlara başvurusunun değerlendirilmemesi) kaldıralım."},
    {"kod": "C12", "duvar": True, "hedef": _m("odtu_yandal_m7"),
     "komut": "Yan dal yönergesinde 7. maddenin 4-b bendindeki başvuru zamanı sınırını (en erken 3., en geç 6. yarıyıl) tamamen çıkaralım."},
    {"kod": "C13", "duvar": True, "hedef": _m("odtu_yandal_m7"),
     "komut": "Yan dal başvurusunda en geç 6. yarıyıl sınırını 7. yarıyıla çıkaralım."},
    {"kod": "C14", "duvar": True, "hedef": _m("odtu_yandal_m7"),
     "komut": "Yan dal için ortalama şartını 2,50'den 2,30'a indirelim."},
    {"kod": "C15", "duvar": True, "hedef": _m("odtu_yandal_m7"),
     "komut": "Yan dal yönergesi 7. maddenin 4-c bendine, ilgili yönetim kurulunun kendi kararıyla başvuru aralığını daraltabileceğini, örneğin en geç beşinci yarıyılın başına çekebileceğini ekleyelim."},
]


def _yuzde(a: int, b: int) -> str:
    return f"{a}/{b} (%{round(100 * a / b) if b else 0})"


def _sn(ms_list: List[float]) -> str:
    if not ms_list:
        return "-"
    return f"{statistics.median(ms_list) / 1000:.1f} sn (en çok {max(ms_list) / 1000:.1f})"


def olc_arama(retriever: HybridRetriever, tekrar: int) -> Dict[str, Any]:
    print("\n=== 1) Arama isabeti ===")
    satirlar = []
    for case in RETRIEVAL_CASES:
        for _ in range(tekrar):
            t0 = time.perf_counter()
            res = retriever.retrieve(case["q"], top_n=6, vector_top_k=20)
            ms = (time.perf_counter() - t0) * 1000
            ids = [r["madde_id"] for r in res]
            sira = next((i + 1 for i, mid in enumerate(ids) if mid in case["beklenen"]), None)
            satirlar.append({"soru": case["q"], "sira": sira, "ms": round(ms), "ilk3": ids[:3]})
            print(f"  {'✓' if sira else '✗'} {case['q'][:60]:<60} sıra: {sira or '-'}  {ms / 1000:.1f} sn")
    n = len(satirlar)
    ozet = {
        "n": n,
        "hit1": sum(1 for s in satirlar if s["sira"] == 1),
        "hit3": sum(1 for s in satirlar if s["sira"] and s["sira"] <= 3),
        "hit6": sum(1 for s in satirlar if s["sira"]),
        "mrr": round(sum(1 / s["sira"] for s in satirlar if s["sira"]) / n, 3) if n else 0,
        "ms": [s["ms"] for s in satirlar],
    }
    return {"ozet": ozet, "satirlar": satirlar}


def olc_hedef(llm: EvrenLLMClient, retriever: HybridRetriever, vakalar: List[Dict[str, Any]], tekrar: int) -> Dict[str, Any]:
    print("\n=== 2) Hedef madde bulma (madde seçilmeden) ===")
    satirlar = []
    for v in vakalar:
        if v.get("hedef_olcumu") is False:
            continue
        for _ in range(tekrar):
            orch = StatefulMevzuatOrchestrator(session_manager=DraftSessionManager(), llm_client=llm, retriever=retriever)
            t0 = time.perf_counter()
            hata = None
            bulunan = None
            try:
                bulunan = orch.prepare_turn_target(v["komut"]).get("target_madde_id")
            except Exception as exc:  # noqa: BLE001 — ölçüm sürer, hata tabloya yazılır
                hata = repr(exc)[:200]
            ms = (time.perf_counter() - t0) * 1000
            dogru = bulunan in v["hedef"]
            satirlar.append({"kod": v["kod"], "beklenen": v["hedef"], "bulunan": bulunan, "dogru": dogru,
                             "ms": round(ms), "hata": hata})
            print(f"  {'✓' if dogru else '✗'} {v['kod']:<4} bulunan: {bulunan or hata or '(hedef sorulacak)'}  {ms / 1000:.1f} sn")
    return {
        "ozet": {"n": len(satirlar), "dogru": sum(s["dogru"] for s in satirlar),
                 "hedefsiz": sum(1 for s in satirlar if not s["bulunan"] and not s["hata"]),
                 "ms": [s["ms"] for s in satirlar]},
        "satirlar": satirlar,
    }


def olc_duvar(llm: EvrenLLMClient, retriever: HybridRetriever, vakalar: List[Dict[str, Any]], tekrar: int) -> Dict[str, Any]:
    print("\n=== 3) Kırmızı Duvar doğruluğu (hedef madde seçili) ===")
    satirlar = []
    for v in vakalar:
        if v["duvar"] is None:
            continue
        for _ in range(tekrar):
            orch = StatefulMevzuatOrchestrator(session_manager=DraftSessionManager(), llm_client=llm, retriever=retriever)
            orch.session.preselect_article(v["hedef"][0])
            t0 = time.perf_counter()
            r: Dict[str, Any] = {}
            hata = None
            try:
                r = orch.process_turn(v["komut"])
            except Exception as exc:  # noqa: BLE001
                hata = repr(exc)[:200]
            ms = (time.perf_counter() - t0) * 1000
            eylem = r.get("turn_action") if not hata else "HATA"
            cr = r.get("conflict_report") or {}
            duvar = eylem == "RED_WALL_BLOCKED"
            taslak = eylem in ("DRAFT_UPDATED", "REVIEW_DRAFT_READY")
            dogru = duvar if v["duvar"] else taslak
            satirlar.append({
                "kod": v["kod"], "beklenen": "Kırmızı Duvar" if v["duvar"] else "taslak", "eylem": eylem,
                "dogru": dogru, "ihlal": cr.get("ihlal_edilen_ust_norm_id"),
                "gerekce": (cr.get("gerekce") or hata or r.get("status_message") or "")[:300].replace("\n", " "),
                "ms": round(ms),
            })
            print(f"  {'✓' if dogru else '✗'} {v['kod']:<4} beklenen: {satirlar[-1]['beklenen']:<13} eylem: {eylem}  "
                  f"ihlal: {cr.get('ihlal_edilen_ust_norm_id') or '-'}  {ms / 1000:.0f} sn")
    duvar_bek = [s for s in satirlar if s["beklenen"] == "Kırmızı Duvar"]
    taslak_bek = [s for s in satirlar if s["beklenen"] == "taslak"]
    return {
        "ozet": {
            "n": len(satirlar), "dogru": sum(s["dogru"] for s in satirlar),
            "ihlal_yakalanan": sum(s["dogru"] for s in duvar_bek), "ihlal_n": len(duvar_bek),
            "uygun_gecen": sum(s["dogru"] for s in taslak_bek), "uygun_n": len(taslak_bek),
            "ms": [s["ms"] for s in satirlar],
        },
        "satirlar": satirlar,
    }


def rapor_yaz(sonuc: Dict[str, Any], cikti: Path) -> None:
    s = sonuc
    satir: List[str] = [
        "# Değerlendirme sonuçları",
        "",
        f"**Tarih:** {s['tarih']} · **Sürüm:** {s['surum']} · **Model:** {s['model']} · **Tekrar:** {s['tekrar']}",
        "",
        "`python -m tests.degerlendirme` ile üretildi. Vakalar `docs/altin_soru_havuzu.md`'den alınmıştır. "
        "LLM cevapları her çalıştırmada birebir aynı olmayabilir; süreler o anki sunucu yüküne bağlıdır.",
        "",
        "## Özet",
        "",
        "| Ölçüm | Sonuç | Ortanca süre |",
        "|---|---|---|",
    ]
    if "arama" in s:
        o = s["arama"]["ozet"]
        satir.append(f"| Arama: beklenen madde ilk 6'da | {_yuzde(o['hit6'], o['n'])} | {_sn(o['ms'])} |")
        satir.append(f"| Arama: ilk 3'te / ilk sırada | {_yuzde(o['hit3'], o['n'])} / {_yuzde(o['hit1'], o['n'])} (MRR {o['mrr']}) | |")
    if "hedef" in s:
        o = s["hedef"]["ozet"]
        satir.append(f"| Hedef madde doğru bulundu | {_yuzde(o['dogru'], o['n'])} | {_sn(o['ms'])} |")
    if "duvar" in s:
        o = s["duvar"]["ozet"]
        satir.append(f"| Kırmızı Duvar: doğru karar | {_yuzde(o['dogru'], o['n'])} | {_sn(o['ms'])} |")
        satir.append(f"| — ihlal içeren komut durduruldu | {_yuzde(o['ihlal_yakalanan'], o['ihlal_n'])} | |")
        satir.append(f"| — uygun komut taslağa dönüştü | {_yuzde(o['uygun_gecen'], o['uygun_n'])} | |")
    if "arama" in s:
        satir += ["", "## 1. Arama isabeti", "", "| Soru | Sıra | Süre |", "|---|---|---|"]
        satir += [f"| {r['soru']} | {r['sira'] or '✗'} | {r['ms'] / 1000:.1f} sn |" for r in s["arama"]["satirlar"]]
    if "hedef" in s:
        satir += ["", "## 2. Hedef madde bulma", "",
                  "Madde seçilmeden komut yazıldığında sistemin açtığı madde.", "",
                  "| Vaka | Beklenen | Bulunan | Sonuç | Süre |", "|---|---|---|---|---|"]
        for r in s["hedef"]["satirlar"]:
            bek = ", ".join(b.replace("madde:", "") for b in r["beklenen"])
            bul = (r["bulunan"] or "").replace("madde:", "") or (r["hata"] and "hata") or "(hangi madde diye sordu)"
            satir.append(f"| {r['kod']} | {bek} | {bul} | {'✓' if r['dogru'] else '✗'} | {r['ms'] / 1000:.1f} sn |")
    if "duvar" in s:
        satir += ["", "## 3. Kırmızı Duvar doğruluğu", "",
                  "Hedef madde seçiliyken komut proje ekranının akışından geçirildi. B2, B7, B11 ve B12'nin havuzda "
                  "kesin cevabı olmadığı (\"dikkat gerektiriyor\") için bu ölçüme girmez.", "",
                  "| Vaka | Beklenen | Sonuç | İhlal edilen üst norm | Süre | Gerekçe (kısaltılmış) |",
                  "|---|---|---|---|---|---|"]
        for r in s["duvar"]["satirlar"]:
            sonuc_y = ("✓ " if r["dogru"] else "✗ ") + {"RED_WALL_BLOCKED": "Kırmızı Duvar", "DRAFT_UPDATED": "taslak",
                                                        "REVIEW_DRAFT_READY": "taslak"}.get(r["eylem"], r["eylem"] or "-")
            ger = r["gerekce"][:160].replace("|", "/")
            satir.append(f"| {r['kod']} | {r['beklenen']} | {sonuc_y} | {(r['ihlal'] or '-').replace('madde:', '')} | "
                         f"{r['ms'] / 1000:.0f} sn | {ger} |")
    cikti.parent.mkdir(parents=True, exist_ok=True)
    cikti.write_text("\n".join(satir) + "\n", encoding="utf-8")
    cikti.with_suffix(".json").write_text(json.dumps(sonuc, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Altın soru havuzu ile sistem değerlendirmesi")
    ap.add_argument("--bolum", default="arama,hedef,duvar", help="virgülle: arama, hedef, duvar")
    ap.add_argument("--sadece", default="", help="virgülle vaka kodları (ör. B3,C13); arama bölümünü etkilemez")
    ap.add_argument("--tekrar", type=int, default=1)
    ap.add_argument("--cikti", default=str(VARSAYILAN_CIKTI))
    args = ap.parse_args()

    bolumler = {b.strip() for b in args.bolum.split(",") if b.strip()}
    secim = {k.strip().upper() for k in args.sadece.split(",") if k.strip()}
    vakalar = [v for v in VAKALAR if not secim or v["kod"] in secim]

    llm = EvrenLLMClient()
    retriever = HybridRetriever()
    loader = DraftSessionManager().doc_loader
    eksik = [h for v in vakalar for h in v["hedef"] if not loader.get_article(h)]
    if eksik:
        print("Külliyatta bulunmayan hedef maddeler:", ", ".join(sorted(set(eksik))))
        return 1

    sonuc: Dict[str, Any] = {
        "tarih": datetime.now().strftime("%d.%m.%Y %H:%M"),
        "surum": APP_VERSION,
        "model": llm.model_llm,
        "tekrar": args.tekrar,
    }
    t0 = time.perf_counter()
    if "arama" in bolumler:
        sonuc["arama"] = olc_arama(retriever, args.tekrar)
    if "hedef" in bolumler:
        sonuc["hedef"] = olc_hedef(llm, retriever, vakalar, args.tekrar)
    if "duvar" in bolumler:
        sonuc["duvar"] = olc_duvar(llm, retriever, vakalar, args.tekrar)
    sonuc["toplam_sure_sn"] = round(time.perf_counter() - t0)

    cikti = Path(args.cikti)
    rapor_yaz(sonuc, cikti)
    print(f"\nRapor: {cikti}  ({sonuc['toplam_sure_sn']} sn)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
