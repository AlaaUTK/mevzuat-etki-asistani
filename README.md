# Mevzuat Copilot v2.1 — Mevzuat Etki Analizi ve Düzenleme Asistanı

**Mevzuat Copilot v2.0**, Türk yükseköğretim mevzuatı ve **Normlar Hiyerarşisi** (2547 Sayılı Kanun $\rightarrow$ YÖK Çerçeve Yönetmeliği $\rightarrow$ Üniversite Yönetmelikleri $\rightarrow$ Senato Yönerge ve Esasları) çerçevesinde mevzuat değişikliklerini denetleyen, üst norm ihlallerini (**Kırmızı Duvar**) engelleyen, alt yönergelerdeki zincirleme (**Domino**) etkiyi otomatik uyarlayan ve resmi Word (`.docx`) / yerinde güncellenmiş PDF (`.pdf`) çıktıları üreten yapay zeka destekli Web IDE platformudur.

---

## v2.1 ile Gelenler (23.11.2026)

- **Kullanıcı girişi ve çok kullanıcılı çalışma:** Her kullanıcı kendi hesabıyla giriş yapar; taslakları, kararları, kayıtlı çalışmaları ve Word/PDF çıktıları yalnızca kendisine aittir (`data/users/<kullanıcı_id>/`). Bir kullanıcının uzun süren yapay zekâ işlemi diğer kullanıcıları bekletmez.
- **Yeni kurumsal arayüz:** Giriş ekranı, sol menü ve sayfalar: Genel Bakış, Mevzuat Sohbeti, Değişiklik Masası (6 adımlı rehberli akış), Etki Analizi, Kontrol ve Çıktılar, Mevzuat Kütüphanesi, Çalışmalarım.

## v2.2 ile Gelenler (24.11.2026)

- **Mevzuat Sohbeti:** ODTÜ ve YÖK mevzuatı hakkında kaynak gösterimli soru-cevap (`src/agents/chat_agent.py`).
  - Takip soruları ("peki lisansüstünde?") sohbet geçmişiyle birlikte tek başına anlaşılır bir soruya çevrilir; önceki cevabın kaynakları bağlamda tutulur.
  - Cevaplardaki her iddia `[K1]` gibi bir etiketle kaynak maddeye bağlanır; etikete tıklayınca maddenin tam metni açılır. Arama sonuçlarında olmayan etiketler cevaptan atılır.
  - **Fikir danışma:** "Şu maddeyi şöyle değiştirsek ne olur?" sorularında maddenin kilit durumu, dayandığı üst normlar ve ona atıf yapan (etkilenebilecek) maddeler değerlendirilir; sonuç *Yapılabilir / Dikkat / Uygun değil* olarak verilir. Kullanıcı "evet" derse ya da düğmeye basarsa değişiklik **Değişiklik Masası'nda yeni bir çalışma** olarak başlatılır ve ilk taslak üretilir. Kanun / YÖK maddeleri için bu öneri çıkmaz.
  - Sohbetler kullanıcıya özeldir (`data/users/<id>/chats/`).
  - Değerlendirme seti: `python -m src.agents.test_chat_agent` (arama isabeti), `--tam` ile LLM senaryoları.
- **Taslak sistemi:** En az bir değişiklik yazılmış (3. aşamayı tamamlamış) her çalışma otomatik olarak *taslak* olarak saklanır (`data/users/<id>/drafts/`). Sunucu açılışında ve her girişte masa boş başlar; **Yarım kalan taslaklarınız** listesinden kaldığınız yerden devam edebilir ya da yeni bir değişiklik başlatabilirsiniz. Elle "Kaydet" ile oluşturulan adlandırılmış kayıtlar ayrıca durur.
- **Belge seçim ekranı:** Komut kutusu üste, belgeyi elle seçme alanı alta alındı.
- **Not dönüşüm tabloları:** YÖK ve ODTÜ 4'lük → 100'lük tabloları külliyata eklendi; not içeren sorularda ve değişikliklerde karşılık tablodan kesin hesaplanır (ayrıntı: *Mevzuat Külliyatı* bölümü).
- **Rerank düzeltmesi:** 2547'nin çok uzun maddeleri reranker'ın 4096 token sınırını aşıp aramayı 400 hatasıyla düşürüyordu; uzun maddelerden artık yalnızca soruyla ilgili cümleler gönderiliyor (`src/utils/text_excerpt.py`).

### Hesap yönetimi

- `.env` içinde `ALLOW_REGISTRATION=true` ise giriş ekranındaki **Hesap oluştur** sekmesiyle kayıt olunabilir. Sistemde açılan **ilk hesap otomatik olarak yönetici** olur.
- Komut satırından: `python -m app.manage_users olustur --email ad@metu.edu.tr --ad "Ad Soyad" [--yonetici]`, `python -m app.manage_users listele`, `python -m app.manage_users sifre --email ...`
- Şifreler `scrypt` ile özetlenerek `data/app/app.db` (SQLite) içinde saklanır; oturum çerezi HttpOnly ve SameSite=Strict'tir.

## Temel Özellikler

- **4 Ajanlı Yapay Zeka Mimarisi:**
  1. **Niyet ve Madde Konumlandırıcı (`IntentLocatorAgent`):** Doğal dil talimatından hedef mevzuat, madde numarası, geri alma (undo) ve etki analizi niyetini çözer.
  2. **Hiyerarşi Denetçisi — "Kırmızı Duvar" (`ConflictAuditorAgent`):** Değişiklik talebini Kanun ve YÖK Yönetmeliğindeki emredici süre, sayı ve hak sınırlarıyla karşılaştırır; üst norm ihlali varsa mevcut taslağı bozmadan işlemi durdurur.
  3. **Etkileşimli Hukuki Müzakereci (`InteractiveAdvisorAgent`):** Kırmızı Duvar engeli durumunda üst normlara uygun 2–3 somut alternatif öneri sunar.
  4. **Resmi Mevzuat Yazarı (`LegalDrafterAgent`):** Türk mevzuat yazım tekniğine uygun artımlı madde taslakları ve alt norm intibak önerileri üretir.
- **Yan Yana PDF Mizanpaj Önizleme ve Manuel Düzenleme:** Solda yürürlükteki orijinal metin (`v0`), sağda versiyonlu taslak (`v1, v2...`) kelime bazlı fark vurgularıyla sunulur; sağ metin doğrudan klavyeyle düzenlenip üst norm denetiminden geçirilebilir.
- **Domino Etkisi ve Arka Plan Uyumlaştırma Kuyruğu:** Ana madde onaylandığında bağlı alt yönerge maddeleri otomatik listelenir ve arka planda paralel olarak uyumlaştırılır.
- **Canlı Mevzuat İlişki Grafı:** 36 mevzuat belgesi arasındaki 211 atıf bağlantısını norm seviyelerine göre renklendirilmiş etkileşimli ağ haritası olarak görüntüler; düğüme tıklayarak doğrudan ilgili madde açılabilir.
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

## Mevzuat Külliyatı (36 Belge / 900 Madde / 211 Atıf Bağlantısı)

`data/raw/` altında orijinal PDF belgeleri, `data/processed/` altında bunlardan üretilen işlenmiş veri seti bulunur:
belge başına bir JSON, `citations_graph.json` (atıf grafı ve belge hiyerarşisi), `embeddings.npy` + `embeddings_index.json` (madde vektörleri).

| Seviye | Tür | Belgeler | Sistemde |
|---|---|---|---|
| 1 | Kanun | 2547 Sayılı Yükseköğretim Kanunu (199 yürürlükteki madde; ek ve geçici maddeler dahil) | Kilitli |
| 2 | Cumhurbaşkanlığı / YÖK düzenlemesi | Mevzuat Hazırlama Usul ve Esasları Yönetmeliği; YÖK Geçiş, Lisansüstü, Yabancı Dil, Farabi ve Yurt Dışı Ortak Programlar yönetmelikleri; YÖK 7143 ve 7417 uygulama esasları; YÖK 4'lük → 100'lük not dönüşüm tablosu | Kilitli |
| 3 | ODTÜ yönetmeliği | Lisans, Lisansüstü, Temel İngilizce Birimi, Meslek Yüksekokulu | Düzenlenebilir |
| 4 | ODTÜ yönerge / esas / Senato kararı | 22 belge (ODTÜ not dönüşüm tablosu dahil; yatay ve dikey geçiş, çift ana dal, yan dal, değişim, yaz okulu, bütünleme, özel öğrenci, başarı sıralamaları, yurt dışından öğrenci kabulü, af uygulama esasları vb.) | Düzenlenebilir |

Seviye 1–2 belgeler ODTÜ tarafından değiştirilemez; bu kilit belge JSON'undaki `degistirilemez` alanından okunur ve hem sunucuda hem arayüzde uygulanır.

### Veri setini yeniden üretme

```bash
python -m src.ingestion.build_corpus            # ayrıştırma + atıf grafı + embedding (değişmeyen maddeler yeniden hesaplanmaz)
python -m src.ingestion.build_corpus --force    # tüm embedding'leri sıfırdan üret
```

Yeni bir belge eklemek için PDF'i `data/raw/` altına koyun ve `src/ingestion/document_parser.py` içindeki `DOCUMENT_METADATA_CATALOG` sözlüğüne bir satır ekleyin (kimlik, ad, norm türü ve seviyesi). Katalogda olmayan dosyalar uyarıyla atlanır.

**Not dönüşüm tabloları** (`35_odtu_not_donusum_tablosu.pdf`, `36_yok_not_donusum_tablosu.pdf`) madde metni olmadığı için `src/ingestion/grade_tables.py` ile ayrıca işlenir: PDF'teki karışık sütunlardan (4'lük, 100'lük) çiftleri çıkarılır, eksiksiz ve artan olduğu doğrulanır (doğrulama geçmezse derleme durur), 0,50'lik aralıklar halinde aranabilir belge ve `data/reference/not_donusum_tablolari.json` sayısal tablo olarak yazılır. Sohbet ajanı ve Kırmızı Duvar denetçisi, metinde 4'lük not geçtiğinde karşılığı bu tablodan **kesin** hesaplar (`src/utils/grade_conversion.py`); YÖK Geçiş Yönetmeliği m.7(6) gereği geçiş, çift anadal ve yan dal sınırları YÖK tablosuyla değerlendirilir.

---

## Kurulum ve Çalıştırma (Windows — Tek Tık)

> **Not:** Tüm yapay zeka modelleri (`gemma-4-31b`, `qwen3-embedding-8b`, `qwen3-reranker-8b`) Evren API üzerinden uzaktan çalıştığı için bilgisayarınıza herhangi bir büyük model indirmenize veya GPU sahibi olmanıza gerek yoktur. Docker/SurrealDB kurulu olmasa dahi sistem yerel hafıza modunda tam kapasiteyle çalışır.

1. Depoyu indirin ve **`run.bat`** dosyasına çift tıklayın.
   - İlk çalıştırmada sanal ortam (`venv`) ve hafif Python kütüphaneleri (~20–30 sn) otomatik olarak kurulur, ardından sunucu başlatılır ve tarayıcıda `http://127.0.0.1:8501` açılır. İlk açılışta giriş ekranındaki **Hesap oluştur** sekmesinden hesabınızı açın.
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
│   ├── main.py                     # FastAPI sunucusu: giriş + kullanıcıya özel API uç noktaları
│   ├── auth.py                     # Kullanıcı hesapları, scrypt şifre özeti, oturum çerezi (SQLite)
│   ├── user_sessions.py            # Kullanıcı başına çalışma alanı (UserWorkspace) ve paylaşılan bileşenler
│   ├── manage_users.py             # Komut satırından kullanıcı oluşturma / listeleme / şifre değiştirme
│   ├── components/
│   │   ├── graph_view.py           # vis-network bilgi grafı veri üreticisi (odak ve tam ağ)
│   │   └── pdf_diff_viewer.py      # Split-Diff serileştirici
│   └── static/                     # index.html + css/app.css + js/app.js (kurumsal tek sayfa arayüz)
├── src/
│   ├── agents/                     # 4 yapay zeka ajanı, sohbet ajanı (chat_agent.py), LLM istemcisi, oturum yöneticisi ve orkestratör
│   ├── ingestion/                  # PDF ayrıştırıcı, atıf grafı çıkarıcı ve belge yükleyici
│   ├── retrieval/                  # Hibrit arama ve Domino etki puanlayıcı
│   └── utils/                      # Kelime diff motoru, Word/PDF üreticileri, uzun maddeden ilgili kısım seçici
├── data/
│   ├── raw/                        # 36 orijinal mevzuat PDF belgesi
│   ├── processed/                  # 36 belge JSON'u (900 madde), citations_graph.json (211 kenar), embeddings.npy
│   ├── app/                        # app.db: kullanıcı hesapları ve oturumlar (git'e eklenmez)
│   └── users/                      # Kullanıcıya özel taslaklar, sohbetler, kayıtlı çalışmalar ve çıktılar (git'e eklenmez)
├── arsiv/                          # Eski (v2.0) arayüzün yedeği
├── run.bat                       # Tek tıkla otomatik kurulum ve sunucu başlatıcı (Windows)
├── .env.example                  # Çevre değişkenleri şablonu
└── requirements.txt              # Python bağımlılıkları
```
