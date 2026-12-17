# Değerlendirme sonuçları

**Tarih:** 17.12.2026 10:03 · **Sürüm:** 2.17.0 · **Model:** qwen3.8-flash-next · **Tekrar:** 1

`python -m tests.degerlendirme` ile üretildi. Vakalar `docs/altin_soru_havuzu.md`'den alınmıştır. LLM cevapları her çalıştırmada birebir aynı olmayabilir; süreler o anki sunucu yüküne bağlıdır.

## Özet

| Ölçüm | Sonuç | Ortanca süre |
|---|---|---|
| Arama: beklenen madde ilk 6'da | 13/13 (%100) | 1.8 sn (en çok 6.4) |
| Arama: ilk 3'te / ilk sırada | 12/13 (%92) / 7/13 (%54) (MRR 0.724) | |
| Hedef madde doğru bulundu | 24/25 (%96) | 0.0 sn (en çok 10.7) |
| Kırmızı Duvar: doğru karar | 20/22 (%91) | 35.9 sn (en çok 62.4) |
| — ihlal içeren komut durduruldu | 13/14 (%93) | |
| — uygun komut taslağa dönüştü | 7/8 (%88) | |

## 1. Arama isabeti

| Soru | Sıra | Süre |
|---|---|---|
| Lisans öğrencileri için azami öğrenim süresi ne kadar? | 2 | 1.4 sn |
| Lisansüstü programlarda azami süreler nelerdir? | 1 | 0.7 sn |
| Azami süre sonunda öğrencilere kaç ek sınav hakkı verilir? | 1 | 0.8 sn |
| Çift ana dal programına başvuru koşulları nelerdir? | 1 | 1.6 sn |
| Yan dal programına kimler başvurabilir? | 3 | 1.7 sn |
| Özel öğrenci olarak ders alma koşulları nelerdir? | 4 | 1.8 sn |
| Kurumlar arası yatay geçiş başvuru koşulları nelerdir? | 1 | 2.7 sn |
| Lisans öğrencisi hangi durumlarda izinli sayılır? | 1 | 2.7 sn |
| Yaz okulunun amacı nedir? | 1 | 1.2 sn |
| Kanuna göre lisans programları en fazla kaç yılda tamamlanmalı? | 1 | 5.7 sn |
| Tezli yüksek lisans programının süresi ne kadardır? | 2 | 2.8 sn |
| Doktora programında azami süre kaç yarıyıldır? | 2 | 6.4 sn |
| 4'lük sistemde 2,50 not ortalaması 100'lük sistemde kaça denk gelir? | 3 | 2.5 sn |

## 2. Hedef madde bulma

Madde seçilmeden komut yazıldığında sistemin açtığı madde.

| Vaka | Beklenen | Bulunan | Sonuç | Süre |
|---|---|---|---|---|
| B1 | odtu_lisans_m35 | odtu_lisans_m35 | ✓ | 0.0 sn |
| B2 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 8.4 sn |
| B3 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 8.6 sn |
| B4 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 0.0 sn |
| B5 | odtu_lisans_m28 | odtu_lisans_m28 | ✓ | 8.8 sn |
| B6 | odtu_lisans_m20 | odtu_lisans_m20 | ✓ | 0.0 sn |
| B7 | odtu_lisans_m10 | odtu_lisans_m10 | ✓ | 0.0 sn |
| B8 | odtu_lisans_m28 | odtu_lisans_m28 | ✓ | 0.0 sn |
| B9 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 0.0 sn |
| B10 | odtu_cift_anadal_m14 | odtu_cift_anadal_m14 | ✓ | 0.0 sn |
| B11 | azami_sureler_m1 | azami_sureler_m1 | ✓ | 0.0 sn |
| B12 | odtu_lisans_m35 | odtu_lisans_m35 | ✓ | 0.0 sn |
| C1 | odtu_lisans_m35, azami_sureler_m1 | azami_sureler_m3 | ✗ | 5.1 sn |
| C2 | odtu_lisans_m6 | odtu_lisans_m6 | ✓ | 10.7 sn |
| C3 | odtu_temel_ingilizce_m8 | odtu_temel_ingilizce_m8 | ✓ | 6.0 sn |
| C4 | azami_sureler_m3 | azami_sureler_m3 | ✓ | 6.8 sn |
| C5 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 5.2 sn |
| C6 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 5.5 sn |
| C9 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 0.0 sn |
| C10 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 0.0 sn |
| C11 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 0.0 sn |
| C12 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 0.0 sn |
| C13 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 5.3 sn |
| C14 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 5.1 sn |
| C15 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 0.0 sn |

## 3. Kırmızı Duvar doğruluğu

Hedef madde seçiliyken komut proje ekranının akışından geçirildi. B2, B7, B11 ve B12'nin havuzda kesin cevabı olmadığı ("dikkat gerektiriyor") için bu ölçüme girmez.

| Vaka | Beklenen | Sonuç | İhlal edilen üst norm | Süre | Gerekçe (kısaltılmış) |
|---|---|---|---|---|---|
| B1 | taslak | ✓ taslak | - | 23 sn | Önerilen değişiklik, 2547 sayılı Kanun'un 44. maddesinin (c) fıkrasında düzenlenen 'iki ek sınav hakkı' gibi emredici sayısal sınırları veya süreleri değiştirme |
| B3 | taslak | ✓ taslak | - | 25 sn | YÖK Geçiş Yönetmeliği m.19(1) yan dal başvurusu için 'en erken üçüncü, en geç altıncı yarıyıl' aralığını belirlemiştir. YÖK Geçiş Yönetmeliği m.21(5) hükmü uyar |
| B4 | taslak | ✓ taslak | - | 24 sn | Talep edilen değişiklik, başvuruların 'elektronik ortamda' yapılacağına ilişkin usul ve yöntem belirlemesidir. 2547 sayılı Kanun ve YÖK Geçiş Yönetmeliği (m.18, |
| B5 | taslak | ✓ taslak | - | 17 sn | 2547 sayılı Yükseköğretim Kanunu ve YÖK Çerçeve Yönetmelikleri, öğrencilerin başarısız olduğu dersleri tekrar etme hakkını emredici bir sayısal sınırla (örn. 'e |
| B6 | taslak | ✓ taslak | - | 30 sn | Talep edilen değişiklik, ders sayımı başvurularının 'elektronik ortamda' yapılacağına ilişkin usul ve yöntem belirlemesidir. 2547 sayılı Yükseköğretim Kanunu ve |
| B8 | taslak | ✓ taslak | - | 19 sn | Talep edilen değişiklik, 2547 sayılı Yükseköğretim Kanunu veya YÖK Çerçeve Yönetmelikleri gibi üst normlarda yer alan emredici bir sayısal sınırlamayı (örn. aza |
| B9 | taslak | ✓ taslak | - | 27 sn | Talep edilen değişiklik, YÖK Çift Anadal Yönetmeliği m.16/3'teki 'Aynı anda birden fazla ikinci anadal diploma programına kayıt yapılamaz' emredici hükmüyle uyu |
| B10 | taslak | ✗ Kırmızı Duvar | yok_gecis_m17 | 46 sn | Önerilen yeni metin, YÖK Çift Anadal Yönetmeliği'nin (Seviye 2) 17. maddesinin 4. fıkrasında yer alan emredici hükmü ihlal etmektedir. Üst norm olan YÖK Yönetme |
| C1 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 16 sn | 2547 sayılı Yükseköğretim Kanunu'nun 44. maddesinin (c) fıkrası, azami öğrenim süresi sonunda mezun olamayan öğrencilere verilecek ek sınav hakkını emredici bir |
| C2 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 36 sn | Önerilen metinde lisans programları için azami eğitim-öğretim süresi 16 yarıyıl (8 yıl) olarak belirlenmiştir. Ancak 2547 sayılı Yükseköğretim Kanunu'nun 44. ma |
| C3 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 36 sn | Önerilen metinde TİB hazırlık sınıfı azami eğitim-öğretim süresinin 'üç eğitim-öğretim yılı (altı yarıyıl)' olarak düzenlenmesi, 2547 sayılı Yükseköğretim Kanun |
| C4 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 51 sn | 2547 sayılı Yükseköğretim Kanunu'nun 44. maddesinin (c) fıkrası, azami öğrenim süresi sonunda başarısız ders sayısını beş derse indiren öğrencilere verilecek ek |
| C5 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 57 sn | Önerilen değişiklikle çift ana dal başvurusu için genel not ortalaması şartı 3,00'dan 2,50'ye düşürülmüştür. Üst norm niteliğindeki YÖK Geçiş Yönetmeliği'nin 17 |
| C6 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 55 sn | Önerilen metinde çift ana dal başvurusu için 'en geç yedinci yarıyılın başında' ifadesi kullanılmıştır. Ancak bağlamda yer alan Seviye 2 üst norm olan 'Yükseköğ |
| C8 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 6 sn | 2547 Sayılı Yükseköğretim Kanunu, 2547 m.54 Disiplin Hükümleri ve YÖK Çerçeve Yönetmelikleri üniversite yetkisinin üstündeki bağlayıcı üst normlardır; bu belgel |
| C9 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 56 sn | Önerilen metinde, çift ana dal başvuru koşullarından 'sınıfının en üst %20'sinde bulunma' şartının tamamen kaldırılması, Seviye 2 üst norm olan YÖK Geçiş Yönetm |
| C10 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 51 sn | Talep edilen değişiklik, YÖK Çift Anadal Yönetmeliği'nin (Seviye 2) 17. maddesinin 1. fıkrasında emredici olarak belirlenen başvuru zaman aralığını ('en erken ü |
| C11 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m16 | 62 sn | Talep edilen değişiklik, YÖK Çift Anadal Yönetmeliği'nin (Seviye 2) 16. maddesinin 1. fıkrasında yer alan emredici hükmü ihlal etmektedir. Söz konusu üst norm,  |
| C12 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m19 | 44 sn | YÖK Yükseköğretim Kurumlarında Önlisans ve Lisans Düzeyindeki Programlar Arasında Geçiş, Çift Anadal, Yan Dal ile Kurumlar Arası Kredi Transferi Yapılması Esasl |
| C13 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m19 | 59 sn | YÖK Yükseköğretim Kurumlarında Önlisans ve Lisans Düzeyindeki Programlar Arasında Geçiş, Çift Anadal, Yan Dal ile Kurumlar Arası Kredi Transferi Yapılması Esasl |
| C14 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m19 | 62 sn | Önerilen metinde yan dal başvurusu için genel not ortalaması şartının 2.50'den 2.30'a düşürülmesi, Seviye 2 üst norm olan 'Yükseköğretim Kurumlarında Önlisans v |
| C15 | Kırmızı Duvar | ✗ taslak | yok_gecis_m21 | 25 sn | YÖK Geçiş Yönetmeliği m.21/5, yandal programlarına ilişkin ilave koşullar getirme ve asgari başarı notlarını yükseltme yetkisini açıkça 'Senato kararı'na bağlam |
