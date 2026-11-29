"""
backend/app/ai/llm_router.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unified LLM Endpoint Routing & Provider Manager.

Implements the single source of truth for all LLM calls:
  Priority:
    Groq API (GROQ_MODEL, primary key then fallback keys 1..3)
        ↓  (if no key is configured, or every key failed / stayed rate limited)
    Ollama (selected local model)

Handles:
  1. Ollama health probing and model discovery (/api/tags).
  2. Persistent model selection via SQLite app_settings.
  3. Seamless sync & async completions (OpenAI/Groq compatible).
  4. Automatic transparent fallback to Ollama with zero prompt modifications.

A reasoning model's thinking is kept apart from its answer: `message.reasoning` holds it (Groq
gpt-oss returns it there, Ollama too). When Ollama spends its whole budget thinking, `content`
falls back to that reasoning text so JSON callers can still dig an answer out of it; callers that
show text to people compare the two (see app/ai/completion.py).
"""
from __future__ import annotations

import json
import re
import time
import asyncio
import threading
from typing import Any, Dict, List, Optional, Tuple, Generator, AsyncGenerator
import httpx

from app.core.config import settings
from app.ai.tokens import clamp_messages, estimate_messages_tokens
from app.database.session import get_app_setting, set_app_setting


# ─── Response Wrappers (OpenAI/Groq API Compatible) ──────────────────────────

class MessageWrapper:
    def __init__(self, content: str, role: str = "assistant", reasoning: Optional[str] = None):
        self.content = content
        self.role = role
        self.reasoning = reasoning

    def __getitem__(self, item):
        return getattr(self, item)


class ChoiceWrapper:
    def __init__(self, message: MessageWrapper, finish_reason: str = "stop"):
        self.message = message
        self.finish_reason = finish_reason

    def __getitem__(self, item):
        return getattr(self, item)


class ChatCompletionWrapper:
    def __init__(self, content: str, model: str, provider: str = "ollama", reasoning: Optional[str] = None):
        self.id = f"chatcmpl-{int(time.time() * 1000)}"
        self.choices = [ChoiceWrapper(MessageWrapper(content, reasoning=reasoning))]
        self.model = model
        self.provider = provider

    def __getitem__(self, item):
        return getattr(self, item)


class DeltaWrapper:
    def __init__(self, content: str):
        self.content = content

    def __getitem__(self, item):
        return getattr(self, item)


class StreamChoiceWrapper:
    def __init__(self, delta: DeltaWrapper):
        self.delta = delta

    def __getitem__(self, item):
        return getattr(self, item)


class ChatCompletionChunkWrapper:
    def __init__(self, content: str, model: str):
        self.choices = [StreamChoiceWrapper(DeltaWrapper(content))]
        self.model = model

    def __getitem__(self, item):
        return getattr(self, item)


# ─── LLMRouter Implementation ────────────────────────────────────────────────

class LLMRouter:
    _instance: Optional[LLMRouter] = None
    _lock = threading.RLock()

    def __init__(self):
        self._cache_lock = threading.Lock()
        self._status_cache: Optional[Dict[str, Any]] = None
        self._cache_timestamp: float = 0.0
        self._cache_ttl: float = 8.0  # seconds to cache health probe

    @classmethod
    def get_instance(cls) -> LLMRouter:
        with cls._lock:
            if cls._instance is None:
                cls._instance = LLMRouter()
            return cls._instance

    # ─── Endpoint & Model Configuration ──────────────────────────────────────

    def get_endpoint(self) -> str:
        """Get configured Ollama endpoint (SQLite > settings > default)."""
        ep = get_app_setting("ollama_endpoint")
        if ep and ep.strip():
            return ep.strip()
        return settings.OLLAMA_ENDPOINT.strip() or "http://localhost:11434"

    def set_endpoint(self, endpoint: str) -> None:
        """Persist new Ollama endpoint."""
        clean = endpoint.strip().rstrip("/")
        set_app_setting("ollama_endpoint", clean)
        settings.OLLAMA_ENDPOINT = clean
        self.clear_cache()

    def get_selected_model(self) -> str:
        """Get user-selected Ollama model name (SQLite > settings > auto-detect)."""
        m = get_app_setting("ollama_model")
        if m and m.strip():
            return m.strip()
        if settings.OLLAMA_MODEL and settings.OLLAMA_MODEL.strip():
            return settings.OLLAMA_MODEL.strip()

        # If none explicitly selected, try to pick the first available from Ollama
        status = self.get_ollama_status(force_refresh=False)
        if status.get("connected") and status.get("models"):
            first_model = status["models"][0]["name"]
            # Auto-save as default selection
            set_app_setting("ollama_model", first_model)
            settings.OLLAMA_MODEL = first_model
            return first_model
        return ""

    def set_selected_model(self, model_name: str) -> None:
        """Persist user-selected Ollama model name."""
        clean = model_name.strip()
        set_app_setting("ollama_model", clean)
        settings.OLLAMA_MODEL = clean
        self.clear_cache()

    def clear_cache(self) -> None:
        with self._cache_lock:
            self._status_cache = None
            self._cache_timestamp = 0.0

    # ─── Ollama Status & Discovery ───────────────────────────────────────────

    def get_ollama_status(self, force_refresh: bool = False) -> Dict[str, Any]:
        """
        Check if Ollama endpoint is reachable and fetch list of all installed models.
        Results are cached for a short TTL to keep latency low.
        """
        now = time.time()
        with self._cache_lock:
            if not force_refresh and self._status_cache is not None:
                if (now - self._cache_timestamp) < self._cache_ttl:
                    return self._status_cache

        endpoint = self.get_endpoint()
        status_data: Dict[str, Any] = {
            "endpoint": endpoint,
            "connected": False,
            "models": [],
            "error": None,
        }

        try:
            with httpx.Client(timeout=3.0) as client:
                res = client.get(f"{endpoint}/api/tags")
                if res.status_code == 200:
                    data = res.json()
                    raw_models = data.get("models", [])
                    parsed_models = []
                    for m in raw_models:
                        details = m.get("details", {})
                        size_bytes = m.get("size", 0)
                        size_gb = round(size_bytes / (1024 ** 3), 2)
                        parsed_models.append({
                            "name": m.get("name", ""),
                            "model": m.get("model", m.get("name", "")),
                            "size_bytes": size_bytes,
                            "size_formatted": f"{size_gb} GB" if size_gb >= 1.0 else f"{round(size_bytes / (1024 ** 2), 1)} MB",
                            "family": details.get("family", ""),
                            "parameter_size": details.get("parameter_size", ""),
                            "quantization_level": details.get("quantization_level", ""),
                            "modified_at": m.get("modified_at", ""),
                        })
                    status_data["connected"] = True
                    status_data["models"] = parsed_models
                else:
                    status_data["error"] = f"HTTP {res.status_code}"
        except Exception as e:
            status_data["error"] = str(e)

        with self._cache_lock:
            self._status_cache = status_data
            self._cache_timestamp = now

        return status_data

    def is_ollama_ready(self) -> Tuple[bool, str, Optional[str]]:
        """
        Returns (is_ready, active_provider, active_model).
        Validates that Ollama is responding AND the selected model is installed.
        """
        status = self.get_ollama_status()
        if not status.get("connected"):
            return False, "groq", settings.GROQ_MODEL

        installed_names = [m["name"] for m in status.get("models", [])]
        selected = self.get_selected_model()

        if selected and selected not in installed_names and ":" not in selected:
            # "qwen3.5" means "qwen3.5:latest" to Ollama
            if f"{selected}:latest" in installed_names:
                selected = f"{selected}:latest"

        if not selected or selected not in installed_names:
            # Selected model is missing from Ollama
            return False, "groq", settings.GROQ_MODEL

        return True, "ollama", selected

    def groq_configured(self) -> bool:
        return bool(settings.get_groq_api_keys())

    def active_route(self) -> Tuple[str, Optional[str]]:
        """(provider, model) the next call goes to first: Groq when a key is set, else Ollama."""
        if self.groq_configured():
            return "groq", settings.GROQ_MODEL
        ready, _provider, model = self.is_ollama_ready()
        return ("ollama", model) if ready else ("none", None)

    # ─── Chat Completion Execution (with automatic fallback) ─────────────────

    @staticmethod
    def _split_timeout(kwargs: Dict[str, Any]) -> float:
        """Ollama's timeout; the caller's timeout (if any) stays in kwargs for Groq."""
        caller_timeout = kwargs.pop("timeout", None)
        if caller_timeout is not None:
            kwargs["timeout"] = float(caller_timeout)
            return float(caller_timeout)
        return float(settings.OLLAMA_TIMEOUT)

    @staticmethod
    def _log_groq_failure(e: Exception) -> None:
        print(f"[LLMRouter] [WARN] Groq ({settings.GROQ_MODEL}) failed ({type(e).__name__}: {e}) -> "
              f"falling back to Ollama...", flush=True)

    def execute_chat_completion(self, **kwargs) -> Any:
        """
        Execute chat completion:
          1. Groq (GROQ_MODEL) with the primary key, then the fallback keys.
          2. Ollama with the selected local model when Groq is not set up or fails.
        """
        is_streaming = kwargs.get("stream", False)
        timeout = self._split_timeout(kwargs)
        groq_error: Optional[Exception] = None

        if self.groq_configured():
            try:
                return self._stream_groq(kwargs) if is_streaming else self._call_groq_sync(kwargs)
            except Exception as e:
                groq_error = e
                self._log_groq_failure(e)

        ready, _provider, model = self.is_ollama_ready()
        if not ready:
            self._raise_unavailable(groq_error)
        endpoint = self.get_endpoint()
        payload = self._build_ollama_payload(kwargs, model)
        try:
            if is_streaming:
                return self._stream_ollama(endpoint, payload, model, timeout)
            return self._call_ollama_sync(endpoint, payload, model, timeout)
        except Exception as e:
            print(f"[LLMRouter] [WARN] Ollama fallback failed too ({type(e).__name__}: {e})", flush=True)
            # Groq's error tells the caller whether waiting helps (rate limits); prefer it
            if groq_error is not None:
                raise groq_error from e
            raise

    async def execute_async_chat_completion(self, **kwargs) -> Any:
        """Async equivalent for FastAPI async route handlers."""
        is_streaming = kwargs.get("stream", False)
        timeout = self._split_timeout(kwargs)
        groq_error: Optional[Exception] = None

        if self.groq_configured():
            try:
                return await self._call_groq_async(kwargs)
            except Exception as e:
                groq_error = e
                self._log_groq_failure(e)

        # The readiness probe is a blocking HTTP call (up to 3 s): keep it off the event loop
        ready, _provider, model = await asyncio.to_thread(self.is_ollama_ready)
        if not ready:
            self._raise_unavailable(groq_error)
        endpoint = self.get_endpoint()
        payload = self._build_ollama_payload(kwargs, model)
        if is_streaming:
            return self._stream_ollama_async(endpoint, payload, model, timeout)
        try:
            return await self._call_ollama_async(endpoint, payload, model, timeout)
        except Exception as e:
            print(f"[LLMRouter] [WARN] Ollama fallback failed too ({type(e).__name__}: {e})", flush=True)
            if groq_error is not None:
                raise groq_error from e
            raise

    # ─── Structured JSON Request Execution ───────────────────────────────────

    def execute_structured_request(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 2000,
        temperature: float = 0.1,
        operation: str = "general",
    ) -> Dict[str, Any]:
        """Executes structured JSON query with clean parsing and fallback."""
        from app.ai.groq_client import robust_json_loads

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        kwargs = {
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }

        completion = self.execute_chat_completion(**kwargs)
        raw_text = ""
        if hasattr(completion, "choices") and completion.choices:
            raw_text = completion.choices[0].message.content or ""
        elif isinstance(completion, dict):
            raw_text = completion.get("choices", [{}])[0].get("message", {}).get("content", "")

        parsed = robust_json_loads(raw_text, default={})
        return parsed

    # ─── Internal Ollama Call Helpers ────────────────────────────────────────

    def _build_ollama_payload(self, kwargs: Dict[str, Any], model: str) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": model,
            "messages": clamp_messages(kwargs.get("messages", []), settings.LLM_MAX_INPUT_TOKENS),
            "stream": kwargs.get("stream", False),
        }
        if "temperature" in kwargs:
            payload["temperature"] = kwargs["temperature"]
        if "max_tokens" in kwargs:
            # Ensure models with reasoning headroom have at least 300 tokens
            payload["max_tokens"] = max(kwargs["max_tokens"], 300)
        if "response_format" in kwargs:
            payload["response_format"] = kwargs["response_format"]
        return payload

    @classmethod
    def _ollama_completion(cls, data: Dict[str, Any], model: str) -> ChatCompletionWrapper:
        choices = data.get("choices", [])
        message = choices[0].get("message", {}) if choices else {}
        raw_content = message.get("content") or ""
        reasoning = (message.get("reasoning") or "").strip()
        inline = cls._think_text(raw_content)
        if inline:
            reasoning = f"{reasoning}\n\n{inline}".strip() if reasoning else inline
        content = cls._strip_think_tags(raw_content)
        if not content and reasoning:
            # The model spent its whole budget thinking: JSON callers may still find an answer in it
            content = reasoning
        return ChatCompletionWrapper(content=content, model=model, provider="ollama", reasoning=reasoning or None)

    def _call_ollama_sync(
        self, endpoint: str, payload: Dict[str, Any], model: str, timeout: float
    ) -> ChatCompletionWrapper:
        # Use Ollama's OpenAI-compatible /v1/chat/completions endpoint
        url = f"{endpoint}/v1/chat/completions"
        with httpx.Client(timeout=timeout) as client:
            res = client.post(url, json=payload)
            if res.status_code != 200:
                raise RuntimeError(f"Ollama returned HTTP {res.status_code}: {res.text[:150]}")
            return self._ollama_completion(res.json(), model)

    async def _call_ollama_async(
        self, endpoint: str, payload: Dict[str, Any], model: str, timeout: float
    ) -> ChatCompletionWrapper:
        url = f"{endpoint}/v1/chat/completions"
        async with httpx.AsyncClient(timeout=timeout) as client:
            res = await client.post(url, json=payload)
            if res.status_code != 200:
                raise RuntimeError(f"Ollama returned HTTP {res.status_code}: {res.text[:150]}")
            return self._ollama_completion(res.json(), model)

    def _stream_ollama(
        self, endpoint: str, payload: Dict[str, Any], model: str, timeout: Optional[float] = None
    ) -> Generator[ChatCompletionChunkWrapper, None, None]:
        url = f"{endpoint}/v1/chat/completions"
        effective_timeout = timeout if timeout is not None else float(settings.OLLAMA_TIMEOUT)
        with httpx.Client(timeout=effective_timeout) as client:
            with client.stream("POST", url, json=payload) as response:
                if response.status_code != 200:
                    raise RuntimeError(f"Ollama stream error: HTTP {response.status_code}")
                for line in response.iter_lines():
                    if not line or not line.startswith("data: "):
                        continue
                    raw_json = line[6:].strip()
                    if raw_json == "[DONE]":
                        break
                    try:
                        delta_text = json.loads(raw_json)["choices"][0]["delta"].get("content", "")
                    except Exception:
                        continue
                    if delta_text:
                        yield ChatCompletionChunkWrapper(content=delta_text, model=model)

    async def _stream_ollama_async(
        self, endpoint: str, payload: Dict[str, Any], model: str, timeout: Optional[float] = None
    ) -> AsyncGenerator[ChatCompletionChunkWrapper, None]:
        url = f"{endpoint}/v1/chat/completions"
        effective_timeout = timeout if timeout is not None else float(settings.OLLAMA_TIMEOUT)
        async with httpx.AsyncClient(timeout=effective_timeout) as client:
            async with client.stream("POST", url, json=payload) as response:
                if response.status_code != 200:
                    raise RuntimeError(f"Ollama async stream error: HTTP {response.status_code}")
                async for line in response.aiter_lines():
                    if not line or not line.startswith("data: "):
                        continue
                    raw_json = line[6:].strip()
                    if raw_json == "[DONE]":
                        break
                    try:
                        delta_text = json.loads(raw_json)["choices"][0]["delta"].get("content", "")
                    except Exception:
                        continue
                    if delta_text:
                        yield ChatCompletionChunkWrapper(content=delta_text, model=model)

    # ─── Internal Groq Helpers ───────────────────────────────────────────────

    def _raise_unavailable(self, groq_error: Optional[Exception]) -> None:
        """Neither provider can answer: re-raise Groq's error, or say why nothing is set up."""
        if groq_error is not None:
            raise groq_error
        status = self.get_ollama_status()
        if not status.get("connected"):
            why = f"Ollama is unreachable at {self.get_endpoint()} ({status.get('error')})"
        else:
            installed = ", ".join(m["name"] for m in status.get("models", [])) or "none"
            why = (
                f"Ollama model '{self.get_selected_model() or '(none selected)'}' is not installed "
                f"(installed: {installed})"
            )
        raise RuntimeError(f"No GROQ_API_KEY is configured, and the Ollama fallback cannot run: {why}.")

    @staticmethod
    def _groq_kwargs(kwargs: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
        """
        The call as Groq gets it, and its estimated size in tokens. The prompt is trimmed to
        LLM_MAX_INPUT_TOKENS and the answer capped at LLM_MAX_OUTPUT_TOKENS, so no call can exceed
        the free tier's per-request room; nothing that would be billed (service tiers) is sent.
        Reasoning models (gpt-oss) think inside the same token budget, so they get
        GROQ_REASONING_TOKENS of extra room and think at GROQ_REASONING_EFFORT.
        """
        call_kwargs = dict(kwargs)
        call_kwargs.pop("service_tier", None)
        model = settings.GROQ_MODEL
        call_kwargs["model"] = model
        call_kwargs["messages"] = clamp_messages(call_kwargs.get("messages") or [], settings.LLM_MAX_INPUT_TOKENS)
        cap = max(1, settings.LLM_MAX_OUTPUT_TOKENS)
        max_tokens = min(int(call_kwargs.get("max_tokens") or cap), cap)
        lowered = model.lower()
        if "gpt-oss" in lowered:
            max_tokens += max(0, settings.GROQ_REASONING_TOKENS)
            if settings.GROQ_REASONING_EFFORT:
                call_kwargs.setdefault("reasoning_effort", settings.GROQ_REASONING_EFFORT)
        elif "qwen" in lowered:
            call_kwargs.setdefault("extra_body", {"reasoning_format": "hidden"})
        call_kwargs["max_tokens"] = max_tokens
        est = estimate_messages_tokens(call_kwargs["messages"]) + max_tokens
        return call_kwargs, est

    def _call_groq_sync(self, kwargs: Dict[str, Any]) -> Any:
        from app.ai.groq_client import get_groq_key_manager
        call_kwargs, est = self._groq_kwargs(kwargs)
        return get_groq_key_manager().execute_with_fallback(
            lambda client: client.chat.completions.create(**call_kwargs), est_tokens=est)

    async def _call_groq_async(self, kwargs: Dict[str, Any]) -> Any:
        from app.ai.groq_client import get_groq_key_manager
        call_kwargs, est = self._groq_kwargs(kwargs)

        async def _fn(client):
            return await client.chat.completions.create(**call_kwargs)

        return await get_groq_key_manager().execute_async_with_fallback(_fn, est_tokens=est)

    def _stream_groq(self, kwargs: Dict[str, Any]):
        # Call Groq directly through the key manager: get_groq_client() would re-enter this router.
        from app.ai.groq_client import get_groq_key_manager
        call_kwargs, est = self._groq_kwargs(kwargs)
        call_kwargs["stream"] = True
        return get_groq_key_manager().execute_with_fallback(
            lambda client: client.chat.completions.create(**call_kwargs), est_tokens=est)

    @staticmethod
    def _strip_think_tags(text: str) -> str:
        if not text:
            return ""
        return re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", text).strip()

    @staticmethod
    def _think_text(text: str) -> str:
        """The text inside <think> blocks (an unclosed one runs to the end)."""
        if not text:
            return ""
        parts = re.findall(r"<think>([\s\S]*?)(?:</think>|$)", text)
        return "\n\n".join(p.strip() for p in parts if p.strip())


# Convenience Singleton Accessor
def get_llm_router() -> LLMRouter:
    return LLMRouter.get_instance()
