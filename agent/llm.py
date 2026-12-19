"""Shared LLM client for every LLM-based system (B1, B1-log, A2, E1).

DeepSeek exposes an OpenAI-compatible API, so the official ``openai`` SDK is used with
``base_url=https://api.deepseek.com``. Settings come from ``.env`` (see ``.env.example``)::

    DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, LLM_MODEL, LLM_THINKING, LLM_TEMPERATURE

Current DeepSeek models think by default and then silently ignore ``temperature``. Thinking is
therefore disabled unless ``LLM_THINKING=enabled``, so that ``temperature=0`` takes effect.

Retries with exponential backoff on rate limits, timeouts, connection errors and 5xx are done by
the SDK itself (``LLM_MAX_RETRIES``). Token usage is taken from the API response.

Systems depend on the small ``ChatClient`` protocol, so tests use a fake client and never call
the real API.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Protocol

from baselines.base import FatalSystemError
from tools.env import load_env

# Invalid key, no credit, forbidden, unknown endpoint: retrying other incidents cannot help.
FATAL_STATUS_CODES = frozenset({401, 402, 403, 404})


@dataclass
class LLMResponse:
    content: str
    prompt_tokens: int = 0
    completion_tokens: int = 0


class ChatClient(Protocol):
    model: str

    def complete(self, messages: list[dict[str, str]], json_mode: bool = True) -> LLMResponse:
        """Send a chat completion request and return the text plus token usage."""


@dataclass(frozen=True)
class LLMConfig:
    api_key: str
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-flash"
    thinking: str = "disabled"
    temperature: float = 0.0
    max_output_tokens: int = 4096
    timeout_sec: float = 120.0
    max_retries: int = 5

    @classmethod
    def from_env(cls) -> LLMConfig:
        load_env()
        api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        if not api_key or api_key.startswith("your_"):
            raise FatalSystemError(
                "DEEPSEEK_API_KEY is not set. Copy .env.example to .env and fill in your key."
            )
        thinking = os.getenv("LLM_THINKING", cls.thinking).strip().lower()
        if thinking not in ("enabled", "disabled"):
            raise FatalSystemError(f"LLM_THINKING must be enabled or disabled, got '{thinking}'")
        return cls(
            api_key=api_key,
            base_url=os.getenv("DEEPSEEK_BASE_URL", cls.base_url),
            model=os.getenv("LLM_MODEL", cls.model),
            thinking=thinking,
            temperature=float(os.getenv("LLM_TEMPERATURE", cls.temperature)),
            max_output_tokens=int(os.getenv("LLM_MAX_OUTPUT_TOKENS", cls.max_output_tokens)),
            timeout_sec=float(os.getenv("LLM_TIMEOUT_SEC", cls.timeout_sec)),
            max_retries=int(os.getenv("LLM_MAX_RETRIES", cls.max_retries)),
        )


class DeepSeekClient:
    """OpenAI-compatible chat client (DeepSeek by default)."""

    def __init__(self, config: LLMConfig) -> None:
        from openai import OpenAI

        self.config = config
        self.model = config.model
        self._client = OpenAI(
            api_key=config.api_key,
            base_url=config.base_url,
            timeout=config.timeout_sec,
            max_retries=config.max_retries,
        )

    @classmethod
    def from_env(cls) -> DeepSeekClient:
        return cls(LLMConfig.from_env())

    def complete(self, messages: list[dict[str, str]], json_mode: bool = True) -> LLMResponse:
        from openai import APIStatusError

        kwargs: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_output_tokens,
            "extra_body": {"thinking": {"type": self.config.thinking}},
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        try:
            response = self._client.chat.completions.create(**kwargs)
        except APIStatusError as exc:
            fatal = as_fatal_error(exc, self.model)
            if fatal:
                raise fatal from exc
            raise
        usage = response.usage
        return LLMResponse(
            content=response.choices[0].message.content or "",
            prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
        )


def as_fatal_error(exc: BaseException, model: str) -> FatalSystemError | None:
    """Turn an unrecoverable API error into ``FatalSystemError`` (``None`` if it is retryable).

    Shared by the plain client (B1) and the LangChain chat model (A2, E1).
    """
    status = getattr(exc, "status_code", None)
    unknown_model = status == 400 and "model not exist" in str(exc).lower()
    if status in FATAL_STATUS_CODES or unknown_model:
        return FatalSystemError(
            f"LLM API rejected the request (HTTP {status}, model '{model}'): {exc}"
        )
    return None


def make_chat_model(config: LLMConfig) -> Any:
    """LangChain ``ChatOpenAI`` with the same settings as ``DeepSeekClient`` (for LangGraph)."""
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=config.model,
        api_key=config.api_key,
        base_url=config.base_url,
        temperature=config.temperature,
        max_tokens=config.max_output_tokens,
        timeout=config.timeout_sec,
        max_retries=config.max_retries,
        extra_body={"thinking": {"type": config.thinking}},
    )


@lru_cache(maxsize=1)
def _encoding() -> Any:
    try:
        import tiktoken

        return tiktoken.get_encoding("cl100k_base")
    except Exception:  # noqa: BLE001 - offline or missing package: fall back to a heuristic
        return None


def count_tokens(text: str) -> int:
    """Approximate token count used to keep prompts within the context window.

    DeepSeek uses its own tokenizer, so ``cl100k_base`` only gives an estimate.
    The exact numbers reported in ``runtime_metrics`` always come from the API response.
    """
    enc = _encoding()
    if enc is None:
        return len(text) // 3 + 1
    return len(enc.encode(text, disallowed_special=()))
