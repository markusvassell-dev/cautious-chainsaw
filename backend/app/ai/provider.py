"""The model call, and nothing else.

Everything that touches Anthropic's SDK lives behind `BookkeepingModel`. That boundary
buys two specific things:

**Tests never call the API.** `app/ai/engine.py` takes a model object; the suite passes a
stub. If the engine imported the SDK directly, either the tests would need network and a
key, or someone would monkeypatch a module global and the mock would drift from the real
call signature.

**One place knows the wire format.** Retries, timeouts, token limits and the JSON
contract are here. When a request fails at three in the morning, there is one file to
read.

The response contract is JSON, requested through a tool schema rather than by asking for
JSON in prose. Asking a model to "reply with JSON only" works most of the time, and
most of the time is not good enough when the failure mode is a bookkeeping run that
produces nothing and cannot say why.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.config import get_settings

logger = logging.getLogger(__name__)


class AIError(RuntimeError):
    """The model call failed, or returned something unusable."""


class AINotConfigured(AIError):
    """No API key. A configuration problem, not a failure — distinct on purpose."""


@dataclass(slots=True)
class ModelResult:
    """What came back, plus what it cost."""

    payload: dict[str, Any]
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    stop_reason: str = ""
    warnings: list[str] = field(default_factory=list)


class BookkeepingModel(Protocol):
    """What the engine needs. Implemented by `AnthropicModel` and by test stubs."""

    @property
    def configured(self) -> bool: ...

    @property
    def model_name(self) -> str: ...

    def complete(self, *, system: str, prompt: str, schema: dict[str, Any]) -> ModelResult: ...


# The engine asks for one structured object back. Declaring it as a tool means the SDK
# validates the shape before we ever see it.
RESULT_TOOL_NAME = "record_bookkeeping"


class AnthropicModel:
    """Claude, via the official SDK."""

    def __init__(self, api_key: str = "", model: str = "") -> None:
        settings = get_settings()
        self._api_key = api_key or settings.anthropic_api_key
        self._model = model or settings.ai_model
        self._max_tokens = settings.ai_max_output_tokens
        self._timeout = settings.ai_timeout_seconds
        self._client: Any = None

    @property
    def configured(self) -> bool:
        return bool(self._api_key)

    @property
    def model_name(self) -> str:
        return self._model

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            import anthropic
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise AINotConfigured(
                "The anthropic package is not installed. Install the 'ai' extra."
            ) from exc
        self._client = anthropic.Anthropic(api_key=self._api_key, timeout=float(self._timeout))
        return self._client

    def complete(self, *, system: str, prompt: str, schema: dict[str, Any]) -> ModelResult:
        if not self.configured:
            raise AINotConfigured(
                "ANTHROPIC_API_KEY is not set, so the bookkeeping engine cannot run."
            )

        client = self._get_client()
        try:
            import anthropic
        except ImportError as exc:  # pragma: no cover - checked above
            raise AINotConfigured("The anthropic package is not installed.") from exc

        try:
            response = client.messages.create(
                model=self._model,
                max_tokens=self._max_tokens,
                system=system,
                messages=[{"role": "user", "content": prompt}],
                tools=[
                    {
                        "name": RESULT_TOOL_NAME,
                        "description": (
                            "Record the completed bookkeeping analysis. Call this exactly "
                            "once with the full result."
                        ),
                        "input_schema": schema,
                    }
                ],
                tool_choice={"type": "tool", "name": RESULT_TOOL_NAME},
            )
        except anthropic.APIStatusError as exc:
            raise AIError(f"The model returned HTTP {exc.status_code}.") from exc
        except anthropic.APIError as exc:
            raise AIError(f"The model call failed: {exc}") from exc

        payload = _first_tool_input(response)
        if payload is None:
            raise AIError("The model did not return a structured result.")

        usage = getattr(response, "usage", None)
        warnings: list[str] = []
        stop_reason = getattr(response, "stop_reason", "") or ""
        if stop_reason == "max_tokens":
            # The result is real but cut short. Callers surface this as a flag rather
            # than treating a truncated analysis as a complete one.
            warnings.append(
                "The model hit its output limit, so the analysis may be incomplete."
            )

        return ModelResult(
            payload=payload,
            model=getattr(response, "model", self._model),
            input_tokens=getattr(usage, "input_tokens", 0) if usage else 0,
            output_tokens=getattr(usage, "output_tokens", 0) if usage else 0,
            stop_reason=stop_reason,
            warnings=warnings,
        )


def _first_tool_input(response: Any) -> dict[str, Any] | None:
    """Pull the tool call's arguments out of the response.

    Falls back to parsing a JSON text block, because a model that answers in prose
    despite a forced tool choice should still produce a usable run rather than an error.
    """
    for block in getattr(response, "content", []) or []:
        if getattr(block, "type", "") == "tool_use":
            payload = getattr(block, "input", None)
            if isinstance(payload, dict):
                return payload

    for block in getattr(response, "content", []) or []:
        if getattr(block, "type", "") == "text":
            text = (getattr(block, "text", "") or "").strip()
            if text.startswith("{"):
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    logger.warning("Model answered with a text block rather than a tool call.")
                    return parsed
    return None


def get_model() -> BookkeepingModel:
    return AnthropicModel()
