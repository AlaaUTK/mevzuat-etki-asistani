# Mevzuat Copilot v2.0 — Mevzuat Etki Analizi ve Düzenleme Asistanı

**Mevzuat Copilot v2.0**, Türk yükseköğretim mevzuatı ve **Normlar Hiyerarşisi** (2547 Sayılı Kanun $\rightarrow$ YÖK Çerçeve Yönetmeliği $\rightarrow$ Üniversite Yönetmelikleri $\rightarrow$ Senato Yönerge ve Esasları) çerçevesinde mevzuat değişikliklerini denetleyen, üst norm ihlallerini (**Kırmızı Duvar**) engelleyen, alt yönergelerdeki zincirleme (**Domino**) etkiyi otomatik uyarlayan ve resmi Word (`.docx`) / yerinde güncellenmiş PDF (`.pdf`) çıktıları üreten yapay zeka destekli Web IDE platformudur.

---

## Temel Özellikler

- **4 Ajanlı Yapay Zeka Mimarisi:**
  1. **Niyet ve Madde Konumlandırıcı (`IntentLocatorAgent`):** Doğal dil talimatından hedef mevzuat, madde numarası, geri alma (undo) ve etki analizi niyetini çözer.
  2. **Hiyerarşi Denetçisi — "Kırmızı Duvar" (`ConflictAuditorAgent`):** Değişiklik talebini Kanun ve YÖK Yönetmeliğindeki emredici süre, sayı ve hak sınırlarıyla karşılaştırır; üst norm ihlali varsa mevcut taslağı bozmadan işlemi durdurur.
  3. **Etkileşimli Hukuki Müzakereci (`InteractiveAdvisorAgent`):** Kırmızı Duvar engeli durumunda üst normlara uygun 2–3 somut alternatif öneri sunar.
  4. **Resmi Mevzuat Yazarı (`LegalDrafterAgent`):** Türk mevzuat yazım tekniğine uygun artımlı madde taslakları ve alt norm intibak önerileri üretir.
- **Yan Yana PDF Mizanpaj Önizleme ve Manuel Düzenleme:** Solda yürürlükteki orijinal metin (`v0`), sağda versiyonlu taslak (`v1, v2...`) kelime bazlı fark vurgularıyla sunulur; sağ metin doğrudan klavyeyle düzenlenip üst norm denetiminden geçirilebilir.
- **Domino Etkisi ve Arka Plan Uyumlaştırma Kuyruğu:** Ana madde onaylandığında bağlı alt yönerge maddeleri otomatik listelenir ve arka planda paralel olarak uyumlaştırılır.
- **104 Bağlantılık Canlı Mevzuat İlişki Grafı:** 15 mevzuat belgesi arasındaki 104 hiyerarşik bağlantıyı norm seviyelerine göre renklendirilmiş etkileşimli ağ haritası olarak görüntüler; düğüme tıklayarak doğrudan ilgili madde açılabilir.
- **4 Sekmeli Bütün Mevzuat Kontrolü:**
  1. *Çapraz Mevzuat ve Hiyerarşi Denetimi* (yan yana alt-üst norm uyumsuzluk tespiti ve tek tıkla uyumlaştırma)
  2. *Değişikliklerin İşlendiği Tam Belge Son Hali* (A4 tam belge önizlemesi)
  3. *Geçici Madde (İntibak Hükmü) Önerisi* (kazanılmış hakların korunması)
  4. *Resmi Senato Sunum Özeti ve Genel Gerekçe*
- **Resmi Çıktılar ve Çalışma Kaydetme:**
  - 3 sütunlu Resmi Karşılaştırma Cetveli (`.docx`)
  - Değişiklikler işlenmiş Tam Belge Word (`.docx`)
  - Orijinal PDF mizanpajını koruyarak yerinde güncellenmiş PDF (`.pdf` - Beta)
  - Oturum çalışmalarını isim vererek kaydetme ve kaldığınız yerden geri yükleme.

---

## Mevzuat Külliyatı (15 Belge / 390 Madde / 104 Bağlantı)

Sistem `data/raw/` altında orijinal PDF belgelerini ve `data/processed/` altında ayrıştırılmış JSON külliyatı ile `citations_graph.json` atıf grafını hazır olarak içerir:
- **Seviye 1 (Kanun):** 2547 Sayılı Yükseköğretim Kanunu (73 madde)
- **Seviye 2 (YÖK):** YÖK Geçiş, Çift Anadal, Yan Dal ve Kredi Transferi Yönetmeliği (33 madde)
- **Seviye 3 (Yönetmelikler):** ODTÜ Lisans (49 md.), Lisansüstü (59 md.), Temel İngilizce Birimi (19 md.) Yönetmelikleri
- **Seviye 4 (Yönerge ve Esaslar):** Azami Süreler, Sağlık Raporları, Yatay Geçiş, Çift Ana Dal, Yan Dal, Değişim Programları, Ders Sayımı, Yaz Okulu, Bütünleme Sınavları ve Çevrim İçi Sınav Esasları.

---

## Kurulum ve Çalıştırma (Windows — Tek Tık)

> **Not:** Tüm yapay zeka modelleri (`gemma-4-31b`, `qwen3-embedding-8b`, `qwen3-reranker-8b`) Evren API üzerinden uzaktan çalıştığı için bilgisayarınıza herhangi bir büyük model indirmenize veya GPU sahibi olmanıza gerek yoktur. Docker/SurrealDB kurulu olmasa dahi sistem yerel hafıza modunda tam kapasiteyle çalışır.

1. Depoyu indirin ve **`run.bat`** dosyasına çift tıklayın.
   - İlk çalıştırmada sanal ortam (`venv`) ve hafif Python kütüphaneleri (~20–30 sn) otomatik olarak kurulur, ardından sunucu başlatılır ve tarayıcıda `http://127.0.0.1:8501` açılır.
   - Kapatmak için terminal penceresinde `Ctrl+C` tuşlarına basmanız veya pencereyi kapatmanız yeterlidir.

### Manuel Kurulum (Linux / macOS / Terminal)
```bash
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env      # EVREN_API_KEY değerini girin
python -m uvicorn app.main:app --host 127.0.0.1 --port 8501 --reload
```

---

## Proje Dizin Yapısı

```text
mevzuat-etki-asistani/
├── app/
│   ├── main.py                     # FastAPI Web IDE sunucusu ve API uç noktaları
│   ├── components/
│   │   ├── graph_view.py           # vis-network bilgi grafı veri üreticisi (odak & 104 bağlantılı tam ağ)
│   │   └── pdf_diff_viewer.py      # Split-Diff serileştirici
│   └── static/index.html           # Tek sayfa Web IDE arayüzü
├── src/
│   ├── agents/                     # 4 yapay zeka ajanı, LLM istemcisi, oturum yöneticisi ve orkestratör
│   ├── ingestion/                  # PDF ayrıştırıcı, atıf grafı çıkarıcı ve belge yükleyici
│   ├── retrieval/                  # Hibrit arama ve Domino etki puanlayıcı
│   └── utils/                      # Kelime diff motoru, Word (.docx) ve yerinde PDF (.pdf) üreticileri
├── data/
│   ├── raw/                        # 15 orijinal mevzuat PDF belgesi
│   └── processed/                  # 390 ayrıştırılmış madde JSON'ları ve citations_graph.json (104 kenar)
├── run.bat                       # Tek tıkla otomatik kurulum ve sunucu başlatıcı (Windows)
├── .env.example                  # Çevre değişkenleri şablonu
└── requirements.txt              # Python bağımlılıkları
```
