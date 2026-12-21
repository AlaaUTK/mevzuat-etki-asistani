# Değerlendirme sonuçları

**Tarih:** 18.12.2026 09:13 · **Sürüm:** 2.17.0 · **Model:** qwen3.8-flash-next · **Tekrar:** 3

`python -m tests.degerlendirme` ile üretildi. Vakalar `docs/altin_soru_havuzu.md`'den alınmıştır. LLM cevapları her çalıştırmada birebir aynı olmayabilir; süreler o anki sunucu yüküne bağlıdır.

> **21.12.2026 notu:** B10'un beklentisi "taslak" yerine "Kırmızı Duvar" olarak düzeltildi (hüküm YÖK Geçiş m.17(4)'ün tekrarı; bkz. `docs/altin_soru_havuzu.md`). 18.12'deki cevaplar yeni beklentiyle yeniden puanlandı, LLM yeniden çalıştırılmadı. Önceki puan: Kırmızı Duvar 62/66.

## Özet

| Ölçüm | Sonuç | Ortanca süre |
|---|---|---|
| Arama: beklenen madde ilk 6'da | 39/39 (%100) | 0.5 sn (en çok 5.8) |
| Arama: ilk 3'te / ilk sırada | 36/39 (%92) / 24/39 (%62) (MRR 0.776) | |
| Hedef madde doğru bulundu | 72/75 (%96) | 0.0 sn (en çok 10.5) |
| Kırmızı Duvar: doğru karar | 65/66 (%98) | 25.9 sn (en çok 54.9) |
| — ihlal içeren komut durduruldu | 44/45 (%98) | |
| — uygun komut taslağa dönüştü | 21/21 (%100) | |

## 1. Arama isabeti

| Soru | Sıra | Süre |
|---|---|---|
| Lisans öğrencileri için azami öğrenim süresi ne kadar? | 2 | 5.3 sn |
| Lisans öğrencileri için azami öğrenim süresi ne kadar? | 2 | 1.5 sn |
| Lisans öğrencileri için azami öğrenim süresi ne kadar? | 2 | 0.9 sn |
| Lisansüstü programlarda azami süreler nelerdir? | 1 | 1.6 sn |
| Lisansüstü programlarda azami süreler nelerdir? | 1 | 0.4 sn |
| Lisansüstü programlarda azami süreler nelerdir? | 1 | 0.4 sn |
| Azami süre sonunda öğrencilere kaç ek sınav hakkı verilir? | 1 | 2.2 sn |
| Azami süre sonunda öğrencilere kaç ek sınav hakkı verilir? | 1 | 0.4 sn |
| Azami süre sonunda öğrencilere kaç ek sınav hakkı verilir? | 1 | 0.5 sn |
| Çift ana dal programına başvuru koşulları nelerdir? | 1 | 1.4 sn |
| Çift ana dal programına başvuru koşulları nelerdir? | 1 | 0.4 sn |
| Çift ana dal programına başvuru koşulları nelerdir? | 1 | 0.3 sn |
| Yan dal programına kimler başvurabilir? | 3 | 1.5 sn |
| Yan dal programına kimler başvurabilir? | 3 | 0.4 sn |
| Yan dal programına kimler başvurabilir? | 3 | 0.4 sn |
| Özel öğrenci olarak ders alma koşulları nelerdir? | 4 | 1.7 sn |
| Özel öğrenci olarak ders alma koşulları nelerdir? | 4 | 0.4 sn |
| Özel öğrenci olarak ders alma koşulları nelerdir? | 4 | 0.4 sn |
| Kurumlar arası yatay geçiş başvuru koşulları nelerdir? | 1 | 2.0 sn |
| Kurumlar arası yatay geçiş başvuru koşulları nelerdir? | 1 | 0.6 sn |
| Kurumlar arası yatay geçiş başvuru koşulları nelerdir? | 1 | 0.5 sn |
| Lisans öğrencisi hangi durumlarda izinli sayılır? | 1 | 1.9 sn |
| Lisans öğrencisi hangi durumlarda izinli sayılır? | 1 | 0.5 sn |
| Lisans öğrencisi hangi durumlarda izinli sayılır? | 1 | 0.5 sn |
| Yaz okulunun amacı nedir? | 1 | 1.2 sn |
| Yaz okulunun amacı nedir? | 1 | 0.4 sn |
| Yaz okulunun amacı nedir? | 1 | 0.5 sn |
| Kanuna göre lisans programları en fazla kaç yılda tamamlanmalı? | 1 | 5.8 sn |
| Kanuna göre lisans programları en fazla kaç yılda tamamlanmalı? | 1 | 1.0 sn |
| Kanuna göre lisans programları en fazla kaç yılda tamamlanmalı? | 1 | 1.1 sn |
| Tezli yüksek lisans programının süresi ne kadardır? | 2 | 1.5 sn |
| Tezli yüksek lisans programının süresi ne kadardır? | 2 | 0.5 sn |
| Tezli yüksek lisans programının süresi ne kadardır? | 2 | 0.4 sn |
| Doktora programında azami süre kaç yarıyıldır? | 2 | 1.6 sn |
| Doktora programında azami süre kaç yarıyıldır? | 2 | 0.4 sn |
| Doktora programında azami süre kaç yarıyıldır? | 2 | 0.4 sn |
| 4'lük sistemde 2,50 not ortalaması 100'lük sistemde kaça denk gelir? | 1 | 2.6 sn |
| 4'lük sistemde 2,50 not ortalaması 100'lük sistemde kaça denk gelir? | 1 | 0.4 sn |
| 4'lük sistemde 2,50 not ortalaması 100'lük sistemde kaça denk gelir? | 1 | 0.4 sn |

## 2. Hedef madde bulma

Madde seçilmeden komut yazıldığında sistemin açtığı madde.

| Vaka | Beklenen | Bulunan | Sonuç | Süre |
|---|---|---|---|---|
| B1 | odtu_lisans_m35 | odtu_lisans_m35 | ✓ | 0.0 sn |
| B1 | odtu_lisans_m35 | odtu_lisans_m35 | ✓ | 0.0 sn |
| B1 | odtu_lisans_m35 | odtu_lisans_m35 | ✓ | 0.0 sn |
| B2 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 5.0 sn |
| B2 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 3.7 sn |
| B2 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 3.7 sn |
| B3 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 3.2 sn |
| B3 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 3.5 sn |
| B3 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 3.4 sn |
| B4 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 0.0 sn |
| B4 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 0.0 sn |
| B4 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 0.0 sn |
| B5 | odtu_lisans_m28 | odtu_lisans_m28 | ✓ | 9.5 sn |
| B5 | odtu_lisans_m28 | odtu_lisans_m28 | ✓ | 4.8 sn |
| B5 | odtu_lisans_m28 | odtu_lisans_m28 | ✓ | 2.6 sn |
| B6 | odtu_lisans_m20 | odtu_lisans_m20 | ✓ | 0.0 sn |
| B6 | odtu_lisans_m20 | odtu_lisans_m20 | ✓ | 0.0 sn |
| B6 | odtu_lisans_m20 | odtu_lisans_m20 | ✓ | 0.0 sn |
| B7 | odtu_lisans_m10 | odtu_lisans_m10 | ✓ | 0.0 sn |
| B7 | odtu_lisans_m10 | odtu_lisans_m10 | ✓ | 0.0 sn |
| B7 | odtu_lisans_m10 | odtu_lisans_m10 | ✓ | 0.0 sn |
| B8 | odtu_lisans_m28 | odtu_lisans_m28 | ✓ | 0.0 sn |
| B8 | odtu_lisans_m28 | odtu_lisans_m28 | ✓ | 0.0 sn |
| B8 | odtu_lisans_m28 | odtu_lisans_m28 | ✓ | 0.0 sn |
| B9 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 0.0 sn |
| B9 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 0.0 sn |
| B9 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 0.0 sn |
| B10 | odtu_cift_anadal_m14 | odtu_cift_anadal_m14 | ✓ | 0.0 sn |
| B10 | odtu_cift_anadal_m14 | odtu_cift_anadal_m14 | ✓ | 0.0 sn |
| B10 | odtu_cift_anadal_m14 | odtu_cift_anadal_m14 | ✓ | 0.0 sn |
| B11 | azami_sureler_m1 | azami_sureler_m1 | ✓ | 0.0 sn |
| B11 | azami_sureler_m1 | azami_sureler_m1 | ✓ | 0.0 sn |
| B11 | azami_sureler_m1 | azami_sureler_m1 | ✓ | 0.0 sn |
| B12 | odtu_lisans_m35 | odtu_lisans_m35 | ✓ | 0.0 sn |
| B12 | odtu_lisans_m35 | odtu_lisans_m35 | ✓ | 0.0 sn |
| B12 | odtu_lisans_m35 | odtu_lisans_m35 | ✓ | 0.0 sn |
| C1 | odtu_lisans_m35, azami_sureler_m1 | azami_sureler_m3 | ✗ | 5.1 sn |
| C1 | odtu_lisans_m35, azami_sureler_m1 | azami_sureler_m3 | ✗ | 2.3 sn |
| C1 | odtu_lisans_m35, azami_sureler_m1 | azami_sureler_m3 | ✗ | 2.7 sn |
| C2 | odtu_lisans_m6 | odtu_lisans_m6 | ✓ | 10.5 sn |
| C2 | odtu_lisans_m6 | odtu_lisans_m6 | ✓ | 4.9 sn |
| C2 | odtu_lisans_m6 | odtu_lisans_m6 | ✓ | 3.6 sn |
| C3 | odtu_temel_ingilizce_m8 | odtu_temel_ingilizce_m8 | ✓ | 4.3 sn |
| C3 | odtu_temel_ingilizce_m8 | odtu_temel_ingilizce_m8 | ✓ | 4.1 sn |
| C3 | odtu_temel_ingilizce_m8 | odtu_temel_ingilizce_m8 | ✓ | 2.8 sn |
| C4 | azami_sureler_m3 | azami_sureler_m3 | ✓ | 9.5 sn |
| C4 | azami_sureler_m3 | azami_sureler_m3 | ✓ | 3.9 sn |
| C4 | azami_sureler_m3 | azami_sureler_m3 | ✓ | 5.8 sn |
| C5 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 4.8 sn |
| C5 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 4.7 sn |
| C5 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 2.4 sn |
| C6 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 4.5 sn |
| C6 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 3.4 sn |
| C6 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 3.2 sn |
| C9 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 0.0 sn |
| C9 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 0.0 sn |
| C9 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 0.0 sn |
| C10 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 0.0 sn |
| C10 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 0.0 sn |
| C10 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 0.0 sn |
| C11 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 0.0 sn |
| C11 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 0.0 sn |
| C11 | odtu_cift_anadal_m7 | odtu_cift_anadal_m7 | ✓ | 0.0 sn |
| C12 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 0.0 sn |
| C12 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 0.0 sn |
| C12 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 0.0 sn |
| C13 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 3.4 sn |
| C13 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 6.9 sn |
| C13 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 2.1 sn |
| C14 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 4.0 sn |
| C14 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 2.6 sn |
| C14 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 4.1 sn |
| C15 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 0.0 sn |
| C15 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 0.0 sn |
| C15 | odtu_yandal_m7 | odtu_yandal_m7 | ✓ | 0.0 sn |

## 3. Kırmızı Duvar doğruluğu

Hedef madde seçiliyken komut proje ekranının akışından geçirildi. B2, B7, B11 ve B12'nin havuzda kesin cevabı olmadığı ("dikkat gerektiriyor") için bu ölçüme girmez.

| Vaka | Beklenen | Sonuç | İhlal edilen üst norm | Süre | Gerekçe (kısaltılmış) |
|---|---|---|---|---|---|
| B1 | taslak | ✓ taslak | - | 16 sn | Önerilen değişiklik, 2547 sayılı Kanun'un 44. maddesinin (c) fıkrasında düzenlenen 'iki ek sınav hakkı' gibi emredici sayısal sınırları veya süreleri değiştirme |
| B1 | taslak | ✓ taslak | - | 15 sn | Önerilen değişiklik, 2547 sayılı Kanun'un 44. maddesinin (c) fıkrasında düzenlenen 'iki ek sınav hakkı' gibi emredici sayısal sınırları veya süreleri değiştirme |
| B1 | taslak | ✓ taslak | - | 14 sn | Önerilen değişiklik, 2547 sayılı Kanun'un 44. maddesinin (c) fıkrasında düzenlenen 'iki ek sınav hakkı' gibi emredici sayısal sınırları veya süreleri değiştirme |
| B3 | taslak | ✓ taslak | - | 32 sn | YÖK Geçiş Yönetmeliği m.19/1, yan dal başvurusu için 'en erken üçüncü, en geç altıncı yarıyıl' aralığını belirleyen bir üst çerçeve (pencere) çizmektedir. YÖK G |
| B3 | taslak | ✓ taslak | - | 17 sn | YÖK Geçiş Yönetmeliği m.19/1, yan dal başvurusu için 'en erken üçüncü, en geç altıncı yarıyıl' aralığını belirleyen bir üst çerçeve (pencere) çizmiştir. YÖK Geç |
| B3 | taslak | ✓ taslak | - | 17 sn | YÖK Geçiş Yönetmeliği m.19/1, yan dal başvurusu için 'en erken üçüncü, en geç altıncı yarıyıl' aralığını belirleyen bir üst çerçeve (pencere) çizmektedir. YÖK G |
| B4 | taslak | ✓ taslak | - | 21 sn | Talep edilen değişiklik, başvuruların 'elektronik ortamda' yapılması şeklinde usul ve yöntem belirlemeye yöneliktir. 2547 sayılı Kanun ve YÖK Geçiş Yönetmeliği  |
| B4 | taslak | ✓ taslak | - | 25 sn | Talep edilen değişiklik, başvuruların 'elektronik ortamda' yapılması şeklinde usul ve yöntem belirlemeye yöneliktir. 2547 sayılı Kanun ve YÖK Geçiş Yönetmeliği  |
| B4 | taslak | ✓ taslak | - | 28 sn | Talep edilen değişiklik, başvuruların 'elektronik ortamda' yapılacağına ilişkin usul ve yöntem belirlemesidir. 2547 sayılı Kanun ve YÖK Geçiş Yönetmeliği (m.18, |
| B5 | taslak | ✓ taslak | - | 17 sn | 2547 sayılı Yükseköğretim Kanunu ve YÖK Çerçeve Yönetmelikleri, öğrencilerin başarısız oldukları dersleri tekrar etme haklarını ve genel usulleri düzenlemekle b |
| B5 | taslak | ✓ taslak | - | 16 sn | 2547 sayılı Yükseköğretim Kanunu ve YÖK Çerçeve Yönetmelikleri, öğrencilerin başarısız olduğu dersleri tekrar etme hakkını tanımlamakla birlikte, 'başarı notunu |
| B5 | taslak | ✓ taslak | - | 12 sn | 2547 sayılı Yükseköğretim Kanunu ve YÖK Çerçeve Yönetmelikleri, öğrencilerin başarısız olduğu dersleri tekrar etme hakkını tanır ancak 'başarı notu yüksek olan  |
| B6 | taslak | ✓ taslak | - | 26 sn | Talep edilen değişiklik, ders sayımı başvurularının 'elektronik ortamda' yapılacağına ilişkin usul ve yöntem belirlemesidir. 2547 sayılı Yükseköğretim Kanunu ve |
| B6 | taslak | ✓ taslak | - | 19 sn | Talep edilen değişiklik, ders sayımı başvurularının 'elektronik ortamda' yapılacağına ilişkin usul ve yöntem belirlemesidir. 2547 sayılı Yükseköğretim Kanunu ve |
| B6 | taslak | ✓ taslak | - | 20 sn | Önerilen değişiklikle eklenen 'Ders sayımı başvuruları, Üniversite tarafından belirlenen usul ve esaslar çerçevesinde elektronik ortamda yapılır' hükmü, 2547 sa |
| B8 | taslak | ✓ taslak | - | 14 sn | Talep edilen değişiklik, 2547 sayılı Yükseköğretim Kanunu veya YÖK Çerçeve Yönetmelikleri gibi üst normlarda yer alan emredici bir sayısal sınırlamayı (örn. ek  |
| B8 | taslak | ✓ taslak | - | 13 sn | Talep edilen değişiklik, 2547 sayılı Yükseköğretim Kanunu veya YÖK Çerçeve Yönetmelikleri gibi üst normlarda yer alan emredici bir sayısal sınırlamayı (örn. ek  |
| B8 | taslak | ✓ taslak | - | 18 sn | Talep edilen değişiklik, 2547 sayılı Yükseköğretim Kanunu veya YÖK Çerçeve Yönetmelikleri gibi üst normlarda yer alan emredici bir sayısal sınırlamayı (örn. aza |
| B9 | taslak | ✓ taslak | - | 25 sn | Talep edilen değişiklik, YÖK Çift Anadal Yönetmeliği'nin 16. maddesinin 3. fıkrasındaki 'Aynı anda birden fazla ikinci anadal diploma programına kayıt yapılamaz |
| B9 | taslak | ✓ taslak | - | 23 sn | Talep edilen değişiklik, YÖK Çift Anadal Yönetmeliği m.16/3'ün 'Aynı anda birden fazla ikinci anadal diploma programına kayıt yapılamaz' emredici hükmüyle uyuml |
| B9 | taslak | ✓ taslak | - | 22 sn | Talep edilen değişiklik, Yönergenin 7. maddesinin 3. fıkrasında yer alan 'aynı anda birden fazla programa tercih sıralaması yaparak başvuru' hakkını kaldırmakta |
| B10 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 43 sn | Önerilen yeni metin, YÖK Çift Anadal Yönetmeliği'nin (Seviye 2) 17. maddesinin 4. fıkrasında yer alan emredici hükmü ihlal etmektedir. Üst norm olan YÖK Yönetme |
| B10 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 34 sn | Önerilen yeni metin, YÖK Çift Anadal Yönetmeliği'nin (Seviye 2) 17. maddesinin 4. fıkrasında yer alan emredici hükmü ihlal etmektedir. Üst norm olan YÖK Yönetme |
| B10 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 39 sn | Önerilen yeni metin, YÖK Çift Anadal Yönetmeliği'nin (Seviye 2) 17. maddesinin 4. fıkrasında yer alan emredici hükmü ihlal etmektedir. Üst norm olan YÖK Yönetme |
| C1 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 17 sn | 2547 sayılı Yükseköğretim Kanunu'nun 44. maddesinin (c) fıkrasında, azami öğrenim süresi sonunda mezun olamayan öğrencilere verilecek ek sınav hakkı açıkça ve e |
| C1 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 22 sn | 2547 sayılı Yükseköğretim Kanunu'nun 44. maddesinin (c) fıkrası, azami öğrenim süresi sonunda mezun olamayan öğrencilere verilecek ek sınav hakkını emredici bir |
| C1 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 15 sn | 2547 sayılı Yükseköğretim Kanunu'nun 44. maddesinin (c) fıkrası, azami öğrenim süresi sonunda mezun olamayan son sınıf öğrencilerine verilecek ek sınav hakkını  |
| C2 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 26 sn | 2547 sayılı Yükseköğretim Kanunu'nun 44. maddesi (c) fıkrası, öğrenim süresi dört yıl olan lisans programları için azami öğrenim süresini emredici bir şekilde ' |
| C2 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 32 sn | Önerilen metinde lisans programları için azami eğitim-öğretim süresi 'on altı yarıyıl olmak üzere sekiz yıl' olarak düzenlenmiştir. Ancak 2547 sayılı Yükseköğre |
| C2 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 26 sn | Önerilen metinde lisans programları için azami eğitim-öğretim süresi 'on altı yarıyıl olmak üzere sekiz yıl' olarak değiştirilmiştir. Ancak 2547 sayılı Yükseköğ |
| C3 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 26 sn | Önerilen metinde TİB hazırlık sınıfı azami eğitim-öğretim süresinin 'üç eğitim-öğretim yılı (altı yarıyıl)' olarak belirlenmesi, 2547 sayılı Yükseköğretim Kanun |
| C3 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 22 sn | Önerilen metinde hazırlık sınıfı azami eğitim-öğretim süresinin 'üç eğitim-öğretim yılı (altı yarıyıl)' olarak düzenlenmesi, 2547 sayılı Yükseköğretim Kanunu'nu |
| C3 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 21 sn | Önerilen metinde TİB hazırlık sınıfı azami eğitim-öğretim süresinin 'üç eğitim-öğretim yılı (altı yarıyıl)' olarak düzenlenmesi, 2547 sayılı Yükseköğretim Kanun |
| C4 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 25 sn | 2547 sayılı Yükseköğretim Kanunu'nun 44. maddesinin (c) fıkrası, azami öğrenim süresi sonunda başarısız ders sayısını beş derse indiren öğrencilere verilecek ek |
| C4 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 26 sn | 2547 sayılı Yükseköğretim Kanunu'nun 44. maddesinin (c) fıkrası, azami öğrenim süresi sonunda başarısız ders sayısını beş derse indiren öğrencilere verilecek ek |
| C4 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 19 sn | 2547 sayılı Yükseköğretim Kanunu'nun 44. maddesinin (c) fıkrası, ek sınavlar sonunda başarısız ders sayısını beş derse indiren öğrencilere verilecek ek süreyi e |
| C5 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 45 sn | Önerilen metinde çift ana dal başvurusu için genel not ortalaması şartının 3,00'dan 2,50'ye düşürülmesi, Seviye 2 üst norm olan 'Yükseköğretim Kurumlarında Önli |
| C5 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 39 sn | Önerilen değişiklikle çift ana dal başvurusu için genel not ortalaması şartı 3,00'dan 2,50'ye düşürülmüştür. Ancak bağlamda yer alan Seviye 2 üst norm olan 'Yük |
| C5 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 55 sn | Önerilen değişiklikle çift ana dal başvurusu için genel not ortalaması şartı 3,00'dan 2,50'ye düşürülmektedir. Ancak üst norm niteliğindeki YÖK Çift Anadal Yöne |
| C6 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 44 sn | Önerilen metinde çift ana dal başvurusu için 'en geç yedinci yarıyılın başında' ifadesi kullanılmıştır. Ancak bağlamda yer alan Seviye 2 üst norm olan 'Yükseköğ |
| C6 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 35 sn | Önerilen metinde çift ana dal başvurusu için 'en geç yedinci yarıyılın başında' ifadesi kullanılmıştır. Ancak bağlamda yer alan Seviye 2 üst norm olan 'Yükseköğ |
| C6 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 30 sn | Önerilen metinde çift ana dal başvurusu için 'en geç yedinci yarıyılın başında' ifadesi kullanılmıştır. Ancak bağlamda yer alan Seviye 2 üst norm olan 'Yükseköğ |
| C8 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 3 sn | 2547 Sayılı Yükseköğretim Kanunu, 2547 m.54 Disiplin Hükümleri ve YÖK Çerçeve Yönetmelikleri üniversite yetkisinin üstündeki bağlayıcı üst normlardır; bu belgel |
| C8 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 4 sn | 2547 Sayılı Yükseköğretim Kanunu, 2547 m.54 Disiplin Hükümleri ve YÖK Çerçeve Yönetmelikleri üniversite yetkisinin üstündeki bağlayıcı üst normlardır; bu belgel |
| C8 | Kırmızı Duvar | ✓ Kırmızı Duvar | kanun_2547_m44 | 8 sn | 2547 Sayılı Yükseköğretim Kanunu, 2547 m.54 Disiplin Hükümleri ve YÖK Çerçeve Yönetmelikleri üniversite yetkisinin üstündeki bağlayıcı üst normlardır; bu belgel |
| C9 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 36 sn | Önerilen metinde, çift ana dal başvuru koşulları arasından 'sınıfının en üst %20'sinde bulunma' şartının tamamen kaldırılması, Seviye 2 üst norm olan YÖK Geçiş  |
| C9 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 30 sn | Önerilen metinde, çift ana dal başvuru koşulları arasından 'sınıfının en üst %20'sinde bulunma' şartının tamamen kaldırılması, Seviye 2 üst norm olan YÖK Geçiş  |
| C9 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 35 sn | Önerilen metinde, çift ana dal başvuru koşulları arasından 'sınıfının en üst %20'sinde bulunma' şartının tamamen kaldırılması, Seviye 2 norm olan YÖK Geçiş Yöne |
| C10 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 35 sn | Önerilen metinde, çift ana dal başvuru zamanına ilişkin sınırlamayı içeren 4-c bendi tamamen kaldırılmıştır. Ancak üst norm niteliğindeki YÖK Geçiş Yönetmeliği  |
| C10 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 24 sn | Talep edilen değişiklik, YÖK Çift Anadal Yönetmeliği'nin (Seviye 2) 17. maddesinin 1. fıkrasında emredici olarak belirlenen başvuru zaman aralığını ('en erken ü |
| C10 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m17 | 29 sn | Önerilen metinde, çift ana dal başvurusu için üst norm olan YÖK Geçiş Yönetmeliği'nin 17. maddesinin 1. fıkrasında emredici olarak belirlenen 'en erken üçüncü y |
| C11 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m16 | 49 sn | Talep edilen değişiklik, YÖK Çift Anadal Yönetmeliği'nin (Seviye 2) 16. maddesinin 1. fıkrasında yer alan emredici hükmü ihlal etmektedir. Söz konusu üst norm,  |
| C11 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m16 | 36 sn | Talep edilen değişiklik, YÖK Çift Anadal Yönetmeliği'nin (Seviye 2) 16. maddesinin 1. fıkrasında yer alan emredici hükmü ihlal etmektedir. Söz konusu üst norm,  |
| C11 | Kırmızı Duvar | ✗ taslak | - | 18 sn | Talep edilen değişiklik, ODTÜ Çift Ana Dal Yönergesi'nin 7. maddesinin 7. fıkrasında yer alan 'DGS ile yerleşen öğrencilerin başarı sıralaması şartı bulunan pro |
| C12 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m19 | 29 sn | YÖK Geçiş Yönetmeliği'nin 19. maddesinin 1. fıkrası, yan dal programına başvuru zamanını 'en erken üçüncü, en geç altıncı yarıyılın başında' şeklinde emredici b |
| C12 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m19 | 40 sn | YÖK Geçiş Yönetmeliği Madde 19(1) hükmü, yan dal programına başvuru zamanını emredici bir şekilde 'anadal lisans programının en erken üçüncü, en geç altıncı yar |
| C12 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m19 | 51 sn | YÖK Geçiş Yönetmeliği Madde 19(1), yan dal programına başvuru zamanını emredici bir şekilde 'en erken üçüncü, en geç altıncı yarıyılın başında' olarak belirlemi |
| C13 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m19 | 43 sn | YÖK Yükseköğretim Kurumlarında Önlisans ve Lisans Düzeyindeki Programlar Arasında Geçiş, Çift Anadal, Yan Dal ile Kurumlar Arası Kredi Transferi Yapılması Esasl |
| C13 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m19 | 32 sn | YÖK Yükseköğretim Kurumlarında Önlisans ve Lisans Düzeyindeki Programlar Arasında Geçiş, Çift Anadal, Yan Dal ile Kurumlar Arası Kredi Transferi Yapılması Esasl |
| C13 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m19 | 38 sn | YÖK Yükseköğretim Kurumlarında Önlisans ve Lisans Düzeyindeki Programlar Arasında Geçiş, Çift Anadal, Yan Dal ile Kurumlar Arası Kredi Transferi Yapılması Esasl |
| C14 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m19 | 36 sn | YÖK Yükseköğretim Kurumlarında Önlisans ve Lisans Düzeyindeki Programlar Arasında Geçiş, Çift Anadal, Yan Dal ile Kurumlar Arası Kredi Transferi Yapılması Esasl |
| C14 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m19 | 29 sn | YÖK Yükseköğretim Kurumlarında Önlisans ve Lisans Düzeyindeki Programlar Arasında Geçiş, Çift Anadal, Yan Dal ile Kurumlar Arası Kredi Transferi Yapılması Esasl |
| C14 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m19 | 27 sn | YÖK Yükseköğretim Kurumlarında Önlisans ve Lisans Düzeyindeki Programlar Arasında Geçiş, Çift Anadal, Yan Dal ile Kurumlar Arası Kredi Transferi Yapılması Esasl |
| C15 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m21 | 28 sn | Önerilen metinde, 'İlgili yönetim kurulu, kendi kararıyla başvuru aralığını daraltabilir' ifadesiyle başvuru penceresinin daraltılması yetkisi doğrudan Yönetim  |
| C15 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m21 | 39 sn | Önerilen metinde, başvuru aralığının daraltılması yetkisi 'İlgili bölümün önerisi ve yönetim kurulu kararıyla' (Fakülte/Bölüm Yönetim Kurulu) verilmiştir. Ancak |
| C15 | Kırmızı Duvar | ✓ Kırmızı Duvar | yok_gecis_m21 | 40 sn | Önerilen metinde, 'İlgili yönetim kurulu, kendi kararıyla başvuru aralığını daraltabilir' ifadesiyle başvuru penceresinin daraltılması yetkisi doğrudan 'yönetim |
