"""Shared helpers for agent modules."""

from __future__ import annotations

import re
from typing import Any, TypeVar

from pydantic import BaseModel

from workout_agent.core.state import AgentState, append_error

_ModelT = TypeVar("_ModelT", bound=BaseModel)


class ModelAnswerError(RuntimeError):
    """Strict mode: a role has no usable model answer, so the attempt fails."""


def strict_llm(state: AgentState) -> bool:
    """Roles use only model answers: no deterministic fallback, repair or risk retry."""

    return bool(getattr(state["runtime"]["settings"], "strict_llm", False))


def protocol_version(state: AgentState) -> str:
    """'1.2' (default, reproduces earlier runs) or '2.0' (knowledge/constraint changes)."""

    return str(getattr(state["runtime"]["settings"], "protocol_version", "1.2"))


def constraint_mapping(state: AgentState) -> str:
    """'exact' alias lookup, or 'catalog': the model maps limitations to record ids."""

    configured = getattr(state["runtime"]["settings"], "constraint_mapping", None)
    return configured or ("catalog" if protocol_version(state) == "2.0" else "exact")


def drop_unknown_keys(items: object, model: type[BaseModel]) -> object:
    """Items of a role answer without keys the model does not define.

    Model answers add keys of their own (exercise_id, reps_note); with extra="forbid" one such
    key discarded the whole answer. Values of defined keys are still validated.
    """

    if not isinstance(items, list):
        return items
    return [
        {key: value for key, value in item.items() if key in model.model_fields}
        if isinstance(item, dict)
        else item
        for item in items
    ]


def unique_preserve_order(values: list[str]) -> list[str]:
    """Return de-duplicated list preserving first appearance order."""

    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        normalized = value.strip()
        if not normalized:
            continue
        lowered = normalized.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        result.append(normalized)
    return result


def normalize_free_text(value: str) -> str:
    """Normalize free text for simple matching and keyword lookup."""

    lowered = value.strip().lower()
    lowered = re.sub(r"[^a-z0-9\s]+", " ", lowered)
    return re.sub(r"\s+", " ", lowered).strip()


def resolve_model(state: AgentState) -> str:
    """Resolve Ollama model for current request mode."""

    settings = state["runtime"]["settings"]
    if getattr(settings, "llm_provider", "ollama") == "anthropic":
        return settings.anthropic_model
    return settings.ollama_eval_model if state["use_eval_model"] else settings.ollama_dev_model


async def log_agent_event(
    state: AgentState,
    *,
    agent: str,
    event: str,
    payload: dict[str, Any] | None = None,
) -> None:
    """Write agent event to session log, collecting logging errors in state.errors."""

    logger = state["runtime"]["session_log_repository"]
    try:
        await logger.log_event(
            request_id=state["request_id"],
            agent=agent,
            event=event,
            payload=payload,
        )
    except Exception as exc:  # pragma: no cover - logging should never break flow
        append_error(
            state,
            agent=agent,
            message="Failed to persist session log event",
            details=str(exc),
        )


async def call_structured_llm(
    state: AgentState,
    *,
    agent: str,
    system_prompt: str,
    payload: dict[str, Any],
    output_model: type[_ModelT],
    temperature: float = 0.2,
    record_error_on_failure: bool = True,
) -> _ModelT | None:
    """Call Ollama for structured JSON and validate into output_model."""

    runtime = state["runtime"]
    ollama_client = runtime["ollama_client"]
    model = resolve_model(state)
    settings = runtime["settings"]

    if settings.disable_llm_calls:
        await log_agent_event(
            state,
            agent=agent,
            event="llm_skipped",
            payload={"reason": "DISABLE_LLM_CALLS", "model": model},
        )
        return None

    try:
        response_payload = await ollama_client.chat_json(
            model=model,
            system_prompt=system_prompt,
            user_payload=payload,
            temperature=temperature,
        )
        return output_model.model_validate(response_payload)
    except Exception as exc:
        if record_error_on_failure:
            append_error(
                state,
                agent=agent,
                message="LLM output parsing failed",
                details=str(exc),
            )
        await log_agent_event(
            state,
            agent=agent,
            event="llm_failure",
            payload={"error": str(exc), "model": model},
        )
        if strict_llm(state):
            raise ModelAnswerError(f"{agent}: {exc}") from exc
        return None
