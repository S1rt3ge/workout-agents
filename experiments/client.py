"""Ollama and Anthropic instrumentation with durable raw request/response logs."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path

from workout_agent.services.anthropic_client import (
    ANTHROPIC_MESSAGES_PATH,
    anthropic_headers,
    messages_payload,
    response_text,
)
from workout_agent.services.ollama_client import OllamaClient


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

    async def chat_json(self, *, model, system_prompt, user_payload, temperature=0.2):
        # Identical compact JSON transport in both arms; semantic payload is unchanged.
        prompt = (
            "Return ONLY valid JSON matching the requested schema. "
            "Do not include markdown fences or commentary.\n\nInput:\n"
            + json.dumps(user_payload, ensure_ascii=True, separators=(",", ":"))
        )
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

    def _payload(self, model, system_prompt, user_prompt):
        # Force identical sampling configuration in both arms. Existing workflow stage
        # defaults must not silently override the registered experiment settings.
        return {
            "model": model,
            "stream": False,
            "format": "json",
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

    async def chat(self, *, model, system_prompt, user_prompt, temperature=0.2):
        payload = self._payload(model, system_prompt, user_prompt)
        call = {
            "call_index": len(self.calls) + 1,
            "stage": self.stage,
            "started_at": datetime.now(UTC).isoformat(),
        }
        self.calls.append(call)
        append_jsonl(self.raw_path, {**call, "event": "request", "request": payload})
        started = time.perf_counter()
        try:
            response = await self._client.post(self.chat_path, json=payload)
            call["http_status"] = response.status_code
            response.raise_for_status()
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

    def _payload(self, model, system_prompt, user_prompt):
        return messages_payload(
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=self.num_predict,
            effort=self.effort,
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
