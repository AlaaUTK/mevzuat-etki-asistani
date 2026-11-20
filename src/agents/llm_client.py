"""
Faz 5 (Salı - Görev 2): Merkezi ve Hata Toleranslı LLM İstemcisi (EvrenLLMClient).

Bu modül, Evren API üzerindeki gemma-4-31b modelini çağırarak:
  - Markdown kod bloklarını (```json ... ```) ve düşünme (thinking) bloklarını temizler,
  - Yanıtı verilen Pydantic v2 şeması (response_model.model_validate_json) ile doğrular,
  - JSON ayrıştırma veya Pydantic doğrulama hatası durumunda hatayı geçmişe ekleyerek
    max_retries (varsayılan 3) defaya kadar kendi kendini düzelterek (self-correction) yeniden dener.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Type, TypeVar

import httpx
from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")

T = TypeVar("T", bound=BaseModel)


class EvrenLLMClient:
    """
    Evren API (/v1/chat/completions) üzerinde çalışan, Pydantic v2 yapısal JSON çıktısı
    garantili ve hata toleranslı (retry destekli) merkezi LLM istemcisi.
    """

    def __init__(self, timeout: float = 180.0) -> None:
        self.base_url = os.getenv(
            "EVREN_BASE_URL", "https://evren-llmapi.ssyz.org.tr/v1"
        ).rstrip("/")
        self.api_key = os.getenv("EVREN_API_KEY", "")
        self.model_llm = os.getenv("MODEL_LLM", "gemma-4-31b")
        self.client = httpx.Client(timeout=timeout)
        self.last_call_metrics: Dict[str, Any] = {}

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> "EvrenLLMClient":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _clean_json_text(raw_text: str) -> str:
        """
        Model yanıtındaki olası <think>...</think> bloklarını, ```json ... ``` markdown
        kod tırnaklarını ve JSON dışındaki açıklama metinlerini regex ile temizler.
        """
        text = raw_text.strip()

        # 1) <think>...</think> veya benzeri içsel düşünme bloklarını temizle
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()

        # 2) ```json ... ``` veya ``` ... ``` kod bloğu varsa içini al
        fenced_match = re.search(
            r"```(?:json)?\s*(\{.*\}|\[.*\])\s*```", text, flags=re.DOTALL | re.IGNORECASE
        )
        if fenced_match:
            return fenced_match.group(1).strip()

        # 3) Kod bloğu yoksa ilk '{' ile son '}' arasındaki JSON nesnesini yakala
        first_brace = text.find("{")
        last_brace = text.rfind("}")
        if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
            return text[first_brace : last_brace + 1].strip()

        return text

    def generate_structured_output(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Type[T],
        max_retries: int = 3,
        temperature: float = 0.1,
    ) -> T:
        """
        /v1/chat/completions uç noktasına temperature=0.1 ile istek atar,
        yanıtı temizleyip response_model.model_validate_json() ile doğrular.
        Hata durumunda hatayı prompta ekleyip max_retries defaya kadar yeniden dener.
        """
        schema_json = json.dumps(
            response_model.model_json_schema(), ensure_ascii=False, indent=2
        )
        enriched_system_prompt = (
            f"{system_prompt.strip()}\n\n"
            "DÜŞÜNME VE HIZ KURALI:\n"
            "İçsel düşünme (<think>) adımını gereksiz uzatma; en fazla 2-3 kısa cümleyle temel hukuki kontrolü yapıp doğrudan JSON çıktısına geç.\n\n"
            "ÇIKTI FORMATI KURALI:\n"
            "Yanıtını SADECE aşağıdaki JSON Şemasına (Pydantic modeline) tam uyumlu, "
            "geçerli bir JSON nesnesi olarak döndür. Kesinlikle açıklama veya markdown kod bloğu ekleme.\n"
            f"JSON Şeması:\n{schema_json}"
        )

        messages: List[Dict[str, str]] = [
            {"role": "system", "content": enriched_system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        t_start = time.perf_counter()
        last_error: Optional[Exception] = None
        cleaning_notes: List[str] = []

        for attempt in range(1, max_retries + 1):
            t_attempt = time.perf_counter()
            raw_content = ""
            try:
                payload = {
                    "model": self.model_llm,
                    "messages": messages,
                    "temperature": temperature,
                }
                resp = self.client.post(
                    f"{self.base_url}/chat/completions",
                    headers=self._headers(),
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()
                raw_content = data["choices"][0]["message"]["content"]

                if "```" in raw_content:
                    cleaning_notes.append(
                        f"Deneme {attempt}: Yanıttaki markdown ```json``` kod bloğu regex ile temizlendi."
                    )

                cleaned_json = self._clean_json_text(raw_content)
                validated_obj = response_model.model_validate_json(cleaned_json)

                total_ms = round((time.perf_counter() - t_start) * 1000, 2)
                self.last_call_metrics = {
                    "model": self.model_llm,
                    "attempts_used": attempt,
                    "llm_latency_ms": total_ms,
                    "had_markdown_fences": "```" in raw_content,
                    "cleaning_notes": cleaning_notes,
                }
                return validated_obj

            except (ValidationError, json.JSONDecodeError, KeyError, httpx.HTTPError) as exc:
                last_error = exc
                err_msg = str(exc)
                cleaning_notes.append(
                    f"Deneme {attempt} Hatası ({type(exc).__name__}): {err_msg[:240]}"
                )
                # Hatayı konuşma geçmişine ekleyerek modelin kendi çıktısını düzeltmesini sağla
                if raw_content:
                    messages.append({"role": "assistant", "content": raw_content})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"Ürettiğin yanıt JSON ayrıştırma veya Pydantic şema doğrulamasından geçemedi.\n"
                            f"Hata detayı:\n{err_msg}\n\n"
                            "Lütfen tüm zorunlu alanları ve enum değerlerini şemaya birebir uygun şekilde "
                            "doldurarak SADECE geçerli JSON nesnesi döndür."
                        ),
                    }
                )
                time.sleep(0.4)

        raise RuntimeError(
            f"EvrenLLMClient {max_retries} deneme sonunda geçerli bir {response_model.__name__} "
            f"üretebemedi. Son hata: {last_error}"
        )
