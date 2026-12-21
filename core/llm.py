"""Thin wrapper around the Google Gen AI SDK (google-genai) for generation and embeddings."""
from __future__ import annotations

import time
from dataclasses import dataclass

from core.config import Settings


@dataclass
class LLMResult:
    text: str
    latency_s: float
    input_tokens: int
    output_tokens: int


class GeminiClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.model = settings.gemini_model
        self._client = None
        if settings.gemini_api_key:
            from google import genai
            self._client = genai.Client(api_key=settings.gemini_api_key)

    @property
    def available(self) -> bool:
        return self._client is not None

    def _require(self):  # noqa: ANN202
        if self._client is None:
            raise RuntimeError("GEMINI_API_KEY is not set. Copy .env.example to .env and add your key.")
        return self._client

    def generate(self, system: str, prompt: str, model: str | None = None) -> LLMResult:
        from google.genai import types

        client = self._require()
        cfg: dict = {"system_instruction": system}
        if self.settings.gemini_temperature is not None:
            cfg["temperature"] = self.settings.gemini_temperature
        if self.settings.gemini_thinking_level:
            cfg["thinking_config"] = types.ThinkingConfig(thinking_level=self.settings.gemini_thinking_level)
        config = types.GenerateContentConfig(**cfg)

        start = time.perf_counter()
        resp = _with_retries(lambda: client.models.generate_content(
            model=model or self.model, contents=prompt, config=config))
        usage = resp.usage_metadata
        return LLMResult(
            text=resp.text or "",
            latency_s=time.perf_counter() - start,
            input_tokens=(usage.prompt_token_count or 0) if usage else 0,
            output_tokens=((usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)) if usage else 0,
        )

    def embed(self, texts: list[str], task_type: str = "RETRIEVAL_DOCUMENT") -> list[list[float]]:
        from google.genai import types

        client = self._require()
        resp = _with_retries(lambda: client.models.embed_content(
            model=self.settings.gemini_embedding_model, contents=texts,
            config=types.EmbedContentConfig(task_type=task_type)))
        return [list(e.values) for e in resp.embeddings]


def _with_retries(fn, attempts: int = 4):  # noqa: ANN001, ANN202
    """Retry transient API failures (rate limits, 5xx) with exponential backoff."""
    from google.genai import errors

    for i in range(attempts):
        try:
            return fn()
        except errors.APIError as e:
            code = getattr(e, "code", None)
            if code not in (429, 500, 502, 503, 504) or i == attempts - 1:
                raise
            time.sleep(2 ** i * 1.5)
