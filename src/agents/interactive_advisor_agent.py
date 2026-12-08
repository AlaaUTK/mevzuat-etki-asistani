"""
Faz 5 (Perşembe - Görev 1): Ajan 3 — Müzakereci Danışman Ajanı (InteractiveAdvisorAgent).

Kullanıcı "Kırmızı Duvar" engeline takıldığında (BLOKLAYICI_KIRMIZI_DUVAR) veya alt
düzenlemelerde risk oluştuğunda talebi sadece reddetmek yerine; üst normu (örn. 2547 sayılı
Kanun m.44/c) ihlal etmeden kullanıcının asıl idari/eğitsel amacına hizmet edebilecek en az
2 adet somut, yasal sınırlar içinde uygulanabilir hukuki alternatif sunan ajan.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from src.agents.llm_client import EvrenLLMClient, thinking_for
from src.agents.schemas import AdvisorResponse, HierarchyConflictReport


INTERACTIVE_ADVISOR_SYSTEM_PROMPT = """Sen deneyimli bir "Üniversite Hukuk Müşaviri ve Mevzuat Müzakere Danışmanı" (Interactive Legal Advisor) ajansın.

GÖREVİN:
Kullanıcının mevzuat değişiklik talebi Normlar Hiyerarşisi Denetçisi (Ajan 2) tarafından üst norma aykırı bulunup "Kırmızı Duvar" (`BLOKLAYICI_KIRMIZI_DUVAR`) engeline takıldığında veya alt düzenlemelerde risk oluştuğunda, kullanıcıya "bu işlem yapılamaz" deyip bırakmak yerine YAPICI ve HUKUKA UYGUN ALTERNATİF ÇÖZÜMLER üretmektir.

DANIŞMANLIK İLKELERİN:
1. `durum_ozeti`: Kullanıcının yapmak istediği işlemi ve neden üst norma (örneğin 2547 sayılı Kanun m.44/c hükmündeki "iki ek sınav hakkı verilir" emredici sınırına) takıldığını tek ve net bir cümleyle özetle.
2. `onerilen_alternatifler` (En az 2-3 somut, uygulanabilir alternatif):
   - Üst normun (2547 sayılı Kanun veya YÖK Çerçeve Yönetmeliği) değiştirmeye izin vermediği sayısal/emredici sınırı AŞMADAN, üniversite Senatosunun ve Yönetim Kurulunun kendi düzenleme yetkisi (Yönetmelik m.35, m.38, Senato Esasları veya Sağlık Raporları Yönergesi) içinde kalan yapıcı yollar öner.
   - Örneğin kullanıcı 2547 s. Kanun m.44/c'deki 2 ek sınav sayısını 3'e çıkarmak istediyse:
     * Alternatif 1: Ek sınav sayısını artırmak yerine, ODTÜ Lisans Yönetmeliği ve Senato Esasları kapsamında ek sınavlara geçerli mazereti (sağlık raporu vb.) nedeniyle giremeyen öğrenciler için "mazeret telafi sınavı" hakkını ve başvuru sürelerini esnetmek.
     * Alternatif 2: Senato Esasları (Madde 1 ve Madde 2) üzerinden ek sınavlar öncesinde öğrencilere akademik danışmanlık, yoğunlaştırılmış etüt/hazırlık programı veya uygulamalı derslerde proje telafi usulleri tanımlayarak sınav başarı oranını artırmak.
     * Alternatif 3: Ek sınav başvuru koşullarını, sınav takvimi aralığını ve ders seçimi esnekliğini Senato kararıyla öğrenci lehine kolaylaştırmak.
3. `hukuki_tavsiye`: Üniversite Hukuk Müşavirliği perspektifinden, üst kanun değişikliği gerektirmeden Senato veya Yönetmelik revizyonuyla hangi adımların hemen atılabileceğine dair nihai stratejik tavsiye notu yaz.
"""


class InteractiveAdvisorAgent:
    """
    Ajan 3: Kırmızı Duvar (BLOKLAYICI_KIRMIZI_DUVAR) veya hiyerarşik çelişki durumunda
    üst normu çiğnemeden uygulanabilecek alternatif hukuki çözümler üreten danışman ajan.
    """

    def __init__(self, llm_client: Optional[EvrenLLMClient] = None) -> None:
        self._owns_llm = llm_client is None
        self.llm_client = llm_client or EvrenLLMClient()
        self.last_advisor_metrics: Dict[str, Any] = {}

    def close(self) -> None:
        if self._owns_llm:
            self.llm_client.close()

    def __enter__(self) -> "InteractiveAdvisorAgent":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def advise(
        self,
        user_text: str,
        conflict_report: HierarchyConflictReport,
        context_maddeler: List[Dict[str, Any]],
    ) -> AdvisorResponse:
        """
        Kullanıcı talebini, Ajan 2'nin ürettiği HierarchyConflictReport'u ve
        bağlam maddelerini inceleyerek AdvisorResponse şemasında danışmanlık üretir.
        """
        context_summary_lines: List[str] = []
        for idx, c in enumerate(context_maddeler, start=1):
            context_summary_lines.append(
                f"[{idx}] {c.get('madde_id')} ({c.get('mevzuat_adi')} - {c.get('madde_no')}: {c.get('madde_basligi')}) "
                f"[Norm Seviyesi: {c.get('norm_seviyesi')}]\n"
                f"    Metin: {c.get('tam_metin')}"
            )

        user_prompt = (
            f"KULLANICININ ORİJİNAL TALEBİ:\n\"{user_text.strip()}\"\n\n"
            f"NORMLAR HİYERARŞİSİ DENETÇİSİ (AJAN 2) KARARI:\n"
            f"- Çelişki Durumu (`is_conflict`)      : {conflict_report.is_conflict}\n"
            f"- Çelişki Seviyesi (`conflict_level`) : {conflict_report.conflict_level.value}\n"
            f"- İhlal Edilen Üst Norm ID            : {conflict_report.ihlal_edilen_ust_norm_id}\n"
            f"- Denetçi Hukuki Gerekçesi            : {conflict_report.gerekce}\n\n"
            f"İLGİLİ MEVZUAT BAĞLAMI (ÜST VE ALT NORMLAR):\n"
            + "\n\n".join(context_summary_lines)
            + "\n\nYukarıdaki Kırmızı Duvar / çelişki engeline karşı, üst normu ihlal etmeden "
            "kullanıcının asıl amacına hizmet edecek uygulanabilir alternatifleri AdvisorResponse JSON şemasında üret."
        )

        response = self.llm_client.generate_structured_output(
            system_prompt=INTERACTIVE_ADVISOR_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_model=AdvisorResponse,
            max_retries=3,
            temperature=0.1,
            thinking=thinking_for("danisman"),
        )

        self.last_advisor_metrics = dict(self.llm_client.last_call_metrics)
        return response
