"""Ollama and Anthropic instrumentation with durable raw request/response logs."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from workout_agent.services.anthropic_client import (
    ANTHROPIC_MESSAGES_PATH,
    anthropic_headers,
    anthropic_output_schema,
    messages_payload,
    response_text,
)
from workout_agent.services.ollama_client import OllamaClient

# 400 (Anthropic usage limit / invalid_request_error), 401, 403 and 404 repeat on every later
# call, so they end the run. 429 and 5xx (529 = overloaded) are retried, then end the run.
FATAL_STATUSES = {400, 401, 403, 404}
MAX_TRIES = 5
RETRY_BASE_SECONDS = 2.0
MAX_RETRY_WAIT_SECONDS = 300.0
# No answer at all (network outage, dropped connection, timeout): retried with a longer
# backoff (5, 10, 20, 40 s), then this call fails and the role takes its fallback, as before.
# Never retried: an answer that is not valid JSON or fails the schema.
TRANSIENT_TRANSPORT_ERRORS = (
    httpx.TimeoutException,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
)
TRANSPORT_RETRY_BASE_SECONDS = 5.0


class ProviderApiError(RuntimeError):
    """An HTTP error answer of the model provider, with its error body (never headers)."""

    def __init__(self, status: int, error: dict, *, fatal: bool):
        self.status = status
        self.error = error
        self.fatal = fatal
        request_id = f" (request_id {error['request_id']})" if error.get("request_id") else ""
        super().__init__(
            f"HTTP {status} {error.get('type') or 'error'}: {error.get('message')}{request_id}"
        )


def api_error_body(response) -> dict:
    """type, message and request_id of an error answer from Anthropic or Ollama."""

    try:
        body = response.json()
    except ValueError:
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):  # Anthropic: {"type": "error", "error": {type, message}, ...}
        kind, message = error.get("type"), error.get("message")
    else:  # Ollama: {"error": "message"}
        kind, message = None, error
    return {
        "type": kind,
        "message": str(message or response.text)[:2000],
        "request_id": body.get("request_id") if isinstance(body, dict) else None,
    }


def raise_for_api_status(response, *, fatal=True):
    if not response.is_success:
        raise ProviderApiError(response.status_code, api_error_body(response), fatal=fatal)


def retry_wait_seconds(response, attempt: int) -> float:
    try:
        wait = float(response.headers.get("retry-after", ""))
    except ValueError:
        wait = RETRY_BASE_SECONDS * 2 ** (attempt - 1)
    return min(max(wait, 0.0), MAX_RETRY_WAIT_SECONDS)


def append_jsonl(path: Path, record):
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(record, ensure_ascii=False, allow_nan=False, default=str) + "\n")
        file.flush()


class MeasuredOllama(OllamaClient):
    chat_path = "/api/chat"

    def __init__(
        self,
        *,
        base_url,
        timeout,
        raw_path,
        seed,
        temperature,
        num_ctx,
        num_predict,
        num_thread=8,
        headers=None,
    ):
        super().__init__(base_url, timeout, headers=headers)
        self.raw_path = Path(raw_path)
        self.seed = seed
        self.temperature = temperature
        self.num_ctx = num_ctx
        self.num_predict = num_predict
        self.num_thread = num_thread
        self.stage = "single_agent"
        self.calls = []
        # Set by the first fatal API error; every later call fails without an HTTP request.
        self.fatal_error: ProviderApiError | None = None
        self.sleep = asyncio.sleep

    @staticmethod
    def json_prompt(user_payload):
        # Identical compact JSON transport in both arms; semantic payload is unchanged.
        return (
            "Return ONLY valid JSON matching the requested schema. "
            "Do not include markdown fences or commentary.\n\nInput:\n"
            + json.dumps(user_payload, ensure_ascii=True, separators=(",", ":"))
        )

    async def chat_json(self, *, model, system_prompt, user_payload, temperature=0.2):
        prompt = self.json_prompt(user_payload)
        suffix = (
            "\n\nYou must respond with valid JSON only. No markdown, no explanation. Raw JSON only."
        )
        last_error = None
        for attempt in range(3):
            raw = await self.chat(
                model=model,
                system_prompt=system_prompt,
                user_prompt=prompt if attempt == 0 else prompt + suffix,
                temperature=temperature,
            )
            try:
                return self._parse_json_from_text(raw)
            except ValueError as exc:
                last_error = exc
        raise ValueError(f"Unable to parse JSON after 3 attempts: {last_error}")

    def _payload(self, model, system_prompt, user_prompt, response_schema=None):
        # Force identical sampling configuration in both arms. Existing workflow stage
        # defaults must not silently override the registered experiment settings.
        return {
            "model": model,
            "stream": False,
            # A JSON schema here constrains decoding to it (single_call_strict); else JSON mode.
            "format": response_schema or "json",
            "keep_alive": "30m",
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "options": {
                "temperature": self.temperature,
                "seed": self.seed,
                "num_ctx": self.num_ctx,
                "num_predict": self.num_predict,
                "num_thread": self.num_thread,
            },
        }

    @staticmethod
    def _usage(result):
        return {
            "prompt_tokens": result.get("prompt_eval_count"),
            "output_tokens": result.get("eval_count"),
            "server_total_duration_ns": result.get("total_duration"),
            "load_duration_ns": result.get("load_duration"),
            "done_reason": result.get("done_reason"),
        }

    @staticmethod
    def _content(result):
        return result.get("message", {}).get("content", "")

    async def _post(self, payload, call):
        """POST with retries on 429/5xx (honouring retry-after) and on transport errors;
        raise on any other error answer."""

        for attempt in range(1, MAX_TRIES + 1):
            try:
                response = await self._client.post(self.chat_path, json=payload)
            except TRANSIENT_TRANSPORT_ERRORS as exc:
                if attempt == MAX_TRIES:
                    raise
                wait = min(
                    TRANSPORT_RETRY_BASE_SECONDS * 2 ** (attempt - 1), MAX_RETRY_WAIT_SECONDS
                )
                error = f"{type(exc).__name__}: {exc}"
                await self._retry(call, {"attempt": attempt, "error": error, "wait_seconds": wait})
                continue
            call["http_status"] = response.status_code
            if response.is_success:
                return response
            retryable = response.status_code == 429 or response.status_code >= 500
            if not retryable or attempt == MAX_TRIES:
                raise_for_api_status(
                    response, fatal=retryable or response.status_code in FATAL_STATUSES
                )
            await self._retry(
                call,
                {
                    "attempt": attempt,
                    "http_status": response.status_code,
                    "api_error": api_error_body(response),
                    "wait_seconds": retry_wait_seconds(response, attempt),
                },
            )

    async def _retry(self, call, retry):
        call.setdefault("retries", []).append(retry)
        call["retry_wait_seconds"] = call.get("retry_wait_seconds", 0) + retry["wait_seconds"]
        append_jsonl(
            self.raw_path,
            {"call_index": call["call_index"], "stage": call["stage"], "event": "http_retry"}
            | retry,
        )
        await self.sleep(retry["wait_seconds"])

    async def chat(
        self, *, model, system_prompt, user_prompt, temperature=0.2, response_schema=None
    ):
        if self.fatal_error is not None:
            raise self.fatal_error
        payload = self._payload(model, system_prompt, user_prompt, response_schema)
        call = {
            "call_index": len(self.calls) + 1,
            "stage": self.stage,
            "started_at": datetime.now(UTC).isoformat(),
        }
        self.calls.append(call)
        append_jsonl(self.raw_path, {**call, "event": "request", "request": payload})
        started = time.perf_counter()
        try:
            response = await self._post(payload, call)
            result = response.json()
            call.update(success=True, **self._usage(result))
            append_jsonl(
                self.raw_path,
                {
                    **call,
                    "event": "response",
                    "response": result,
                    "wall_seconds": time.perf_counter() - started,
                },
            )
            return self._content(result)
        except Exception as exc:
            call.update(success=False, error=f"{type(exc).__name__}: {exc}")
            if isinstance(exc, ProviderApiError):
                call.update(api_error=exc.error, fatal=exc.fatal)
                if exc.fatal:
                    self.fatal_error = exc
            append_jsonl(
                self.raw_path,
                {**call, "event": "error", "wall_seconds": time.perf_counter() - started},
            )
            raise
        finally:
            call["wall_seconds"] = time.perf_counter() - started

    def summary(self):
        return {
            "http_calls": len(self.calls),
            "http_successes": sum(bool(row.get("success")) for row in self.calls),
            "http_failures": sum(not row.get("success") for row in self.calls),
            "http_retries": sum(len(row.get("retries", [])) for row in self.calls),
            "prompt_tokens": sum(row.get("prompt_tokens") or 0 for row in self.calls),
            "output_tokens": sum(row.get("output_tokens") or 0 for row in self.calls),
            "token_counts_complete": all(
                row.get("prompt_tokens") is not None and row.get("output_tokens") is not None
                for row in self.calls
            ),
            "generation_token_limit_hits": sum(
                row.get("done_reason") == "length" for row in self.calls
            ),
        }


class MeasuredAnthropic(MeasuredOllama):
    """Same logging, attempts and summary; only the Messages API transport differs.

    The API key travels in the client headers and is never part of a logged payload.
    temperature, seed, num_ctx and num_thread are not sent: the API rejects temperature
    and has no equivalent for the others. num_predict becomes max_tokens.
    """

    chat_path = ANTHROPIC_MESSAGES_PATH

    def __init__(self, *, api_key, version, effort, **kwargs):
        super().__init__(headers=anthropic_headers(api_key, version), **kwargs)
        self.effort = effort

    def _payload(self, model, system_prompt, user_prompt, response_schema=None):
        return messages_payload(
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=self.num_predict,
            effort=self.effort,
            output_schema=anthropic_output_schema(response_schema) if response_schema else None,
        )

    @staticmethod
    def _usage(result):
        usage = result.get("usage") or {}
        stop_reason = result.get("stop_reason")
        return {
            "prompt_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "thinking_tokens": (usage.get("output_tokens_details") or {}).get("thinking_tokens"),
            "stop_reason": stop_reason,
            # summary() counts done_reason == "length" as an output-ceiling hit.
            "done_reason": "length" if stop_reason == "max_tokens" else stop_reason,
        }

    _content = staticmethod(response_text)

    def summary(self):
        return {
            **super().summary(),
            "thinking_tokens": sum(row.get("thinking_tokens") or 0 for row in self.calls),
        }
