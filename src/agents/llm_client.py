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
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Type, TypeVar

import httpx
from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")

T = TypeVar("T", bound=BaseModel)

# Geçici ağ/sunucu hatalarında (bağlantı kopması, zaman aşımı, 429, 5xx) en fazla bu kadar ek deneme
MAX_NETWORK_RETRIES = 1
NETWORK_RETRY_WAIT_SEC = 2.0


def _is_transient(exc: httpx.HTTPError) -> bool:
    """Yeniden denemeye değer hata mı? 4xx (429 hariç) istek hatasıdır; tekrar denemek düzeltmez."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return code == 429 or code >= 500
    if isinstance(exc, httpx.ReadTimeout):
        return False  # model 180 sn içinde yanıt vermediyse aynı isteği tekrar beklemek kullanıcıyı bekletir
    return isinstance(exc, httpx.TransportError)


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
        # H15: metrikler iş parçacığına özeldir; paralel çağrılar (örn. arka planda üretilen domino
        # taslağı ile ön plandaki denetim) birbirinin gecikme ölçümünün üzerine yazmaz.
        self._metrics_local = threading.local()

    @property
    def last_call_metrics(self) -> Dict[str, Any]:
        return getattr(self._metrics_local, "value", {})

    @last_call_metrics.setter
    def last_call_metrics(self, value: Dict[str, Any]) -> None:
        self._metrics_local.value = value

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

    @staticmethod
    def _build_messages(system_prompt: str, user_prompt: str, response_model: Type[BaseModel]) -> List[Dict[str, str]]:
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
        return [
            {"role": "system", "content": enriched_system_prompt},
            {"role": "user", "content": user_prompt},
        ]

    def _payload(self, messages: List[Dict[str, str]], temperature: float, thinking: bool, stream: bool = False) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": self.model_llm,
            "messages": messages,
            "temperature": temperature,
        }
        if not thinking:
            # Gemma-4 (vLLM) sohbet şablonu: düşünme (reasoning) aşamasını kapatır.
            # Ölçüm (26.11.2026): kısa bir soruda 35 sn → 3,6 sn; basit sınıflandırma adımlarında kalite kaybı yok.
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        if stream:
            payload["stream"] = True
        return payload

    def generate_structured_output(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Type[T],
        max_retries: int = 3,
        temperature: float = 0.1,
        thinking: bool = True,
        _messages: Optional[List[Dict[str, str]]] = None,
    ) -> T:
        """
        /v1/chat/completions uç noktasına temperature=0.1 ile istek atar,
        yanıtı temizleyip response_model.model_validate_json() ile doğrular.
        Hata durumunda hatayı prompta ekleyip max_retries defaya kadar yeniden dener.
        thinking=False: modelin düşünme aşaması kapatılır (çok daha hızlı; basit adımlar için).
        """
        messages = _messages or self._build_messages(system_prompt, user_prompt, response_model)

        t_start = time.perf_counter()
        last_error: Optional[Exception] = None
        cleaning_notes: List[str] = []
        network_retries_left = MAX_NETWORK_RETRIES

        for attempt in range(1, max_retries + 1):
            raw_content = ""
            try:
                payload = self._payload(messages, temperature, thinking)
                resp = self.client.post(
                    f"{self.base_url}/chat/completions",
                    headers=self._headers(),
                    json=payload,
                )
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                # 07.12.2026: Ağ / sunucu hataları şema hatası gibi 3 kez denenmez. Eskiden 180 sn'lik
                # zaman aşımı üç kez tekrarlanıyor (≈9 dk, masa kilidi altında), 401/400 gibi hiç
                # düzelmeyecek hatalar da yeniden deneniyordu. Artık yalnızca geçici hatalarda
                # (bağlantı kopması, 429, 5xx) bir kez, kısa bir beklemeden sonra denenir.
                if network_retries_left <= 0 or not _is_transient(exc):
                    raise
                network_retries_left -= 1
                last_error = exc
                cleaning_notes.append(f"Deneme {attempt}: geçici servis hatası ({type(exc).__name__}), yeniden deneniyor.")
                time.sleep(NETWORK_RETRY_WAIT_SEC)
                continue
            try:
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
                    "thinking": thinking,
                }
                return validated_obj

            except (ValidationError, json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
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

    # ------------------------------------------------------------------
    # Akışlı (streaming) yapısal çıktı
    # ------------------------------------------------------------------
    def stream_structured_output(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: Type[T],
        stream_field: str,
        on_delta: Callable[[str], None],
        on_reasoning: Optional[Callable[[], None]] = None,
        max_retries: int = 3,
        temperature: float = 0.1,
        thinking: bool = True,
    ) -> T:
        """
        Yanıtı SSE ile parça parça alır; JSON nesnesindeki `stream_field` (ör. "cevap") metin alanını
        geldikçe çözüp yalnızca yeni eklenen kısmı `on_delta`'ya verir. Akış bitince tüm yanıt
        generate_structured_output ile aynı şekilde temizlenip Pydantic ile doğrulanır.
        Doğrulama başarısız olursa (veya akış koparsa) hata mesajı konuşmaya eklenerek akışsız
        retry yoluna geçilir; bu durumda on_delta("") ÇAĞRILMAZ, çağıran taraf nihai sonucu kullanır.
        on_reasoning: model düşünme (reasoning) parçası ürettikçe çağrılır (arayüzde "düşünüyor" göstermek için).
        """
        messages = self._build_messages(system_prompt, user_prompt, response_model)
        t_start = time.perf_counter()
        raw_content = ""
        first_token_ms: Optional[float] = None
        try:
            payload = self._payload(messages, temperature, thinking, stream=True)
            emitted = 0
            with self.client.stream(
                "POST", f"{self.base_url}/chat/completions", headers=self._headers(), json=payload
            ) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == "[DONE]":
                        continue
                    chunk = json.loads(data_str)
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue  # son parça yalnızca usage taşır
                    delta = choices[0].get("delta") or {}
                    if (delta.get("reasoning") or delta.get("reasoning_content")) and on_reasoning:
                        on_reasoning()
                    piece = delta.get("content") or ""
                    if not piece:
                        continue
                    if first_token_ms is None:
                        first_token_ms = round((time.perf_counter() - t_start) * 1000, 2)
                    raw_content += piece
                    partial = partial_json_string_field(raw_content, stream_field)
                    if partial is not None and len(partial) > emitted:
                        on_delta(partial[emitted:])
                        emitted = len(partial)

            validated_obj = response_model.model_validate_json(self._clean_json_text(raw_content))
            self.last_call_metrics = {
                "model": self.model_llm,
                "attempts_used": 1,
                "llm_latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
                "first_token_ms": first_token_ms,
                "had_markdown_fences": "```" in raw_content,
                "cleaning_notes": [],
                "thinking": thinking,
                "streamed": True,
            }
            return validated_obj
        except (ValidationError, json.JSONDecodeError, KeyError, httpx.HTTPError) as exc:
            # Akışsız retry: modelin hatalı çıktısı ve hata mesajı geçmişe eklenir
            if raw_content:
                messages.append({"role": "assistant", "content": raw_content})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Ürettiğin yanıt JSON ayrıştırma veya Pydantic şema doğrulamasından geçemedi.\n"
                            f"Hata detayı:\n{str(exc)[:600]}\n\n"
                            "Lütfen tüm zorunlu alanları ve enum değerlerini şemaya birebir uygun şekilde "
                            "doldurarak SADECE geçerli JSON nesnesi döndür."
                        ),
                    }
                )
            result = self.generate_structured_output(
                system_prompt, user_prompt, response_model,
                max_retries=max(1, max_retries - 1), temperature=temperature, thinking=thinking,
                _messages=messages,
            )
            metrics = dict(self.last_call_metrics)
            metrics["llm_latency_ms"] = round((time.perf_counter() - t_start) * 1000, 2)
            metrics["streamed"] = False
            metrics["stream_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
            self.last_call_metrics = metrics
            return result


_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


def partial_json_string_field(buffer: str, field: str) -> Optional[str]:
    """
    Henüz tamamlanmamış bir JSON metninde `"field": "...` string değerinin şu ana kadar gelen
    kısmını çözer (kaçış dizileri dahil). Alan henüz başlamadıysa None döner.
    Yarım kalmış bir kaçış dizisi (ör. sonda tek '\\' veya eksik \\uXXXX) bir sonraki parçaya bırakılır.
    """
    m = re.search(r'"' + re.escape(field) + r'"\s*:\s*"', buffer)
    if not m:
        return None
    out: List[str] = []
    i = m.end()
    n = len(buffer)
    while i < n:
        ch = buffer[i]
        if ch == '"':
            break  # alan tamamlandı
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        if i + 1 >= n:
            break  # yarım kaçış: sonraki parçayı bekle
        esc = buffer[i + 1]
        if esc == "u":
            hex_part = buffer[i + 2 : i + 6]
            if len(hex_part) < 4:
                break
            try:
                code = int(hex_part, 16)
            except ValueError:
                i += 2
                continue
            # UTF-16 vekil çifti (surrogate pair)
            if 0xD800 <= code <= 0xDBFF:
                if buffer[i + 6 : i + 8] != "\\u" or len(buffer[i + 8 : i + 12]) < 4:
                    break
                try:
                    low = int(buffer[i + 8 : i + 12], 16)
                    out.append(chr(0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)))
                except ValueError:
                    pass
                i += 12
                continue
            out.append(chr(code))
            i += 6
            continue
        out.append(_ESCAPES.get(esc, esc))
        i += 2
    return "".join(out)
