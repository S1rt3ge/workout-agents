"""Experiment H: the G replay talks to a local Ollama server (a fake one here; no network)."""

import json
from types import SimpleNamespace

import httpx

from experiments import longchat_g


async def test_longchat_g_sends_its_calls_to_the_configured_ollama_server(tmp_path, monkeypatch):
    requests = []
    real_client = httpx.AsyncClient

    def handler(request):
        requests.append(request)
        if request.url.path != "/api/chat":
            return httpx.Response(404)
        # Not JSON: every role takes its deterministic fallback, as on a broken model answer.
        return httpx.Response(
            200,
            json={"message": {"content": "no answer"}, "prompt_eval_count": 10,
                  "eval_count": 5, "done_reason": "stop"},
        )

    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda *a, **kw: real_client(*a, transport=httpx.MockTransport(handler), **kw),
    )
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    args = SimpleNamespace(
        deterministic=False, weeks=0, cap=0.0, reserve=1.0, model="medgemma-27b-q6k",
        provider="ollama", base_url="http://gpu-box:11500", num_ctx=16384,
    )

    await longchat_g.run_scenario(
        "P2", longchat_g.scenarios()["P2"], args, tmp_path, {"spent": 0.0, "inflight": 0}
    )

    assert requests
    assert {str(r.url).rsplit("/api/", 1)[0] for r in requests} == {"http://gpu-box:11500"}
    body = json.loads(requests[0].content)
    assert body["model"] == "medgemma-27b-q6k"
    assert body["format"] == "json"
    assert body["options"]["num_ctx"] == 16384
    assert body["options"]["seed"] == 20261202
    lines = (tmp_path / "P2" / "plans.jsonl").read_text().splitlines()
    (row,) = (json.loads(line) for line in lines)
    # No API bill and no cap for a local model (cap 0 would stop an Anthropic run at once).
    assert row["cost_usd_est"] == 0.0
    assert row["inference"]["http_calls"] == len(requests)
    assert (tmp_path / "P2" / "raw.jsonl").exists()
