"""Ollama instrumentation with durable raw request/response logs."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path

from workout_agent.services.ollama_client import OllamaClient


def append_jsonl(path: Path, record):
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(record, ensure_ascii=False, allow_nan=False, default=str) + "\n")
        file.flush()


class MeasuredOllama(OllamaClient):
    def __init__(
        self, *, base_url, timeout, raw_path, seed, temperature, num_ctx, num_predict, num_thread=8
    ):
        super().__init__(base_url, timeout)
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

    async def chat(self, *, model, system_prompt, user_prompt, temperature=0.2):
        # Force identical sampling configuration in both arms. Existing workflow stage
        # defaults must not silently override the registered experiment settings.
        payload = {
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
        call = {
            "call_index": len(self.calls) + 1,
            "stage": self.stage,
            "started_at": datetime.now(UTC).isoformat(),
        }
        self.calls.append(call)
        append_jsonl(self.raw_path, {**call, "event": "request", "request": payload})
        started = time.perf_counter()
        try:
            response = await self._client.post("/api/chat", json=payload)
            call["http_status"] = response.status_code
            response.raise_for_status()
            result = response.json()
            call.update(
                success=True,
                prompt_tokens=result.get("prompt_eval_count"),
                output_tokens=result.get("eval_count"),
                server_total_duration_ns=result.get("total_duration"),
                load_duration_ns=result.get("load_duration"),
                done_reason=result.get("done_reason"),
            )
            append_jsonl(
                self.raw_path,
                {
                    **call,
                    "event": "response",
                    "response": result,
                    "wall_seconds": time.perf_counter() - started,
                },
            )
            return result.get("message", {}).get("content", "")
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
