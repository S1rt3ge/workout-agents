"""Anthropic Messages API client with the same chat/chat_json contract as OllamaClient."""

from __future__ import annotations

import os
from typing import Any

from workout_agent.core.config import (
    ANTHROPIC_BASE_URL,
    ANTHROPIC_EFFORT,
    ANTHROPIC_MAX_TOKENS,
    ANTHROPIC_VERSION,
)
from workout_agent.services.ollama_client import OllamaClient

ANTHROPIC_MESSAGES_PATH = "/v1/messages"


def anthropic_api_key() -> str:
    """Read the key from the process environment only, never from files or settings."""

    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        raise RuntimeError("ANTHROPIC_API_KEY is not set in the environment")
    return key


def anthropic_headers(api_key: str, version: str) -> dict[str, str]:
    return {"x-api-key": api_key, "anthropic-version": version, "content-type": "application/json"}


def messages_payload(
    *,
    model: str,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int,
    effort: str,
    output_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Messages API body; JSON-only output is requested by the shared chat_json prompt.

    API version 2026-10-21 rejects a temperature field and thinking type "enabled"
    (probed 2026-11-27), so temperature is not settable for this provider. output_schema
    turns on structured output (output_config.format); forced tool use is not an option
    because the API refuses a forced tool_choice while thinking is on.
    """

    output_config: dict[str, Any] = {"effort": effort}
    if output_schema is not None:
        output_config["format"] = {"type": "json_schema", "schema": output_schema}
    return {
        "model": model,
        "max_tokens": max_tokens,
        "thinking": {"type": "adaptive"},
        "output_config": output_config,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_prompt}],
    }


# Structured output accepts a JSON Schema subset: no numeric or string-length bounds, no array
# bound beyond minItems 0 or 1, and every object closed (additionalProperties false). The caller
# still validates against the full model.
_UNSUPPORTED_SCHEMA_KEYS = {
    "maxItems",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "minLength",
    "maxLength",
}


def anthropic_output_schema(schema: Any) -> Any:
    """A copy of a Pydantic JSON schema reduced to what structured output accepts."""

    if isinstance(schema, list):
        return [anthropic_output_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    reduced = {
        key: anthropic_output_schema(value)
        for key, value in schema.items()
        if key not in _UNSUPPORTED_SCHEMA_KEYS
    }
    if reduced.get("type") == "object":
        # An open map (plan metadata) becomes an empty object; it is optional in the plan.
        reduced["additionalProperties"] = False
    return reduced


def response_text(result: dict[str, Any]) -> str:
    """Concatenate the text blocks of a Messages API response; thinking blocks are ignored."""

    return "".join(
        block.get("text", "") for block in result.get("content", []) if block.get("type") == "text"
    )


class AnthropicClient(OllamaClient):
    """Overrides only the transport; chat_json's three attempts and JSON parsing are inherited."""

    def __init__(
        self,
        base_url: str = ANTHROPIC_BASE_URL,
        timeout_seconds: float = 60.0,
        *,
        api_key: str,
        version: str = ANTHROPIC_VERSION,
        max_tokens: int = ANTHROPIC_MAX_TOKENS,
        effort: str = ANTHROPIC_EFFORT,
    ) -> None:
        super().__init__(base_url, timeout_seconds, headers=anthropic_headers(api_key, version))
        self._max_tokens = max_tokens
        self._effort = effort

    async def chat(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
    ) -> str:
        # temperature is accepted for contract compatibility but cannot be sent.
        print(f"[AnthropicClient] POST {self._base_url}{ANTHROPIC_MESSAGES_PATH} model={model}")
        response = await self._client.post(
            ANTHROPIC_MESSAGES_PATH,
            json=messages_payload(
                model=model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                max_tokens=self._max_tokens,
                effort=self._effort,
            ),
        )
        response.raise_for_status()
        return response_text(response.json())

    async def embed(self, *, model: str, text: str) -> list[float]:
        raise NotImplementedError("Anthropic has no embeddings endpoint; keep vector search off")
