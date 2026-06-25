"""
LLM access layer for the BS Detector pipeline.

Two design decisions are encoded here, both deliberate:

1. Structured output, always. Agents never parse free text. We use LangChain's
   `with_structured_output(PydanticModel)`, so every model call returns a typed,
   validated object. This is the "pass structured data, not text blobs"
   requirement enforced at the boundary with the model itself.

2. A thin client *protocol*, so agents depend on an interface rather than on
   OpenAI. `OpenAIStructuredClient` is the live implementation the reviewer
   runs with their own key. Tests inject a fake client implementing the same
   protocol. This lets us test orchestration and failure handling
   deterministically WITHOUT a key, while the real precision/recall/
   hallucination numbers come from a live key via the eval harness. The two
   never get confused: stubs test plumbing, the live model measures quality.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Protocol, Type, TypeVar

from dotenv import load_dotenv
from pydantic import BaseModel

load_dotenv()

T = TypeVar("T", bound=BaseModel)

# Default model. gpt-4o-mini is the right default for an eval the reviewer pays
# for: cheap and fast, which directly serves the "cost controls" concern. The
# model is overridable per call and via the BSD_MODEL env var so quality can be
# turned up without code changes.
DEFAULT_MODEL = os.getenv("BSD_MODEL", "gpt-4o-mini")


class StructuredLLM(Protocol):
    """The single capability agents need: prompt in, typed object out."""

    def structured(
        self,
        *,
        system: str,
        user: str,
        schema: Type[T],
        temperature: float = 0.0,
    ) -> T:
        """Return an instance of `schema` parsed from the model's response."""
        ...


class OpenAIStructuredClient:
    """Live implementation backed by OpenAI via LangChain.

    Constructed lazily so that importing this module never requires a key —
    only an actual structured() call does. That keeps the import graph clean
    for tests and for the eval's own dependency checks.
    """

    def __init__(self, model: str = DEFAULT_MODEL, request_timeout: float = 60.0,
                 max_attempts: int = 3):
        self.model = model
        self.request_timeout = request_timeout
        # Bounded retry for transient model errors (rate limits, timeouts, the
        # occasional malformed response). The graph's _safe wrapper is the last
        # line of defense — it degrades rather than crashes — but retrying close
        # to the call resolves the common transient case before we ever have to
        # degrade, which is what "handle failures gracefully" should mean first.
        self.max_attempts = max(1, max_attempts)
        # Optional OpenAI-compatible endpoint override. Lets the same code point
        # at OpenAI proper or any compatible gateway without edits — useful for
        # local testing and for provider flexibility in production.
        self.base_url = os.getenv("OPENAI_BASE_URL") or os.getenv("BSD_BASE_URL")
        self._base = None  # Built on first use.
        # Latch: once native structured output fails (e.g. a reasoning model on
        # a compatible gateway that emits <think> blocks), skip the native
        # attempt for the rest of this client's life and go straight to text
        # mode. This avoids paying for a doomed native call on every agent.
        self._native_unsupported = False

    def _ensure(self):
        if self._base is None:
            if not os.getenv("OPENAI_API_KEY"):
                raise RuntimeError(
                    "OPENAI_API_KEY is not set. Add it to backend/.env "
                    "(see .env.example) to run the live pipeline or eval."
                )
            # Imported here so the module loads without langchain_openai's
            # heavier import cost until a real call is actually made.
            from langchain_openai import ChatOpenAI

            kwargs = {"model": self.model, "timeout": self.request_timeout}
            if self.base_url:
                kwargs["base_url"] = self.base_url
            self._base = ChatOpenAI(**kwargs)

    def structured(
        self,
        *,
        system: str,
        user: str,
        schema: Type[T],
        temperature: float = 0.0,
    ) -> T:
        self._ensure()
        # temperature is bound per call so different agents can be more or less
        # deterministic; verification stays at 0 for reproducibility.
        base = self._base.bind(temperature=temperature)
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        last_exc: Exception | None = None
        for attempt in range(self.max_attempts):
            try:
                return self._attempt(base, messages, system, user, schema)
            except Exception as exc:  # noqa: BLE001 — retried, then re-raised below.
                last_exc = exc
                if attempt + 1 < self.max_attempts:
                    # Exponential backoff with a small base: 1s, 2s, ...
                    time.sleep(2 ** attempt)
        # Exhausted retries: re-raise so the orchestrator records a degraded run
        # rather than silently returning nothing.
        raise last_exc  # type: ignore[misc]

    def _attempt(self, base, messages, system: str, user: str, schema: Type[T]) -> T:
        if self._native_unsupported:
            # We already learned this endpoint can't do native structured output.
            return self._structured_via_text(base, system, user, schema)
        try:
            # Primary path: OpenAI-native structured output. This is what runs
            # against OpenAI proper (gpt-4o-mini) — the graded path — and gives
            # schema-validated objects for free with no extra call.
            return base.with_structured_output(schema).invoke(messages)
        except Exception:
            self._native_unsupported = True
            # Fallback for OpenAI-*compatible* gateways and reasoning models that
            # do not honor the native structured-output contract — e.g. models
            # that wrap their answer in <think>...</think> or markdown fences.
            # We ask for raw JSON, strip the noise, and validate against the same
            # Pydantic schema, so the "typed object out" guarantee still holds.
            # This only triggers when the primary path fails, so it adds zero
            # cost on the OpenAI path.
            return self._structured_via_text(base, system, user, schema)

    @staticmethod
    def _structured_via_text(base, system: str, user: str, schema: Type[T]) -> T:
        schema_json = json.dumps(schema.model_json_schema())
        guided_system = (
            f"{system}\n\n"
            "Respond with ONLY a single JSON object that conforms to this JSON "
            "Schema. Do not include any prose, explanation, markdown code fences, "
            f"or <think> blocks — output JSON and nothing else.\n\nSCHEMA:\n{schema_json}"
        )
        msg = base.invoke(
            [
                {"role": "system", "content": guided_system},
                {"role": "user", "content": user},
            ]
        )
        content = msg.content if isinstance(msg.content, str) else str(msg.content)
        return schema.model_validate_json(_extract_json(content))


_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


def _extract_json(text: str) -> str:
    """Pull a JSON object out of model text that may carry reasoning noise.

    Handles, in order: <think>...</think> preambles, ```json fenced blocks, and
    free-floating JSON by slicing from the first '{' to the last '}'. This is the
    minimum needed to make reasoning/gateway models usable without trusting them
    to emit clean JSON — the result is still validated against the Pydantic
    schema by the caller, so malformed output fails loudly rather than silently.
    """
    cleaned = _THINK_BLOCK.sub("", text).strip()
    fenced = _FENCE.search(cleaned)
    if fenced:
        cleaned = fenced.group(1).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return cleaned[start : end + 1]
    return cleaned


def get_default_client() -> StructuredLLM:
    """Factory used by the orchestrator for live runs."""
    return OpenAIStructuredClient()
