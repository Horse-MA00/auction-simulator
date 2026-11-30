import json
import sys
from types import ModuleType

import pytest

from experiments import router_sealed as sealed
from experiments.ollama_pilot import read_rows
from experiments.sealed_bid import SECOND


def test_sealed_run_resumes_without_repeating_paid_or_invalid_decisions(tmp_path, monkeypatch):
    monkeypatch.setattr(sealed, "CASES", tuple((i, SECOND) for i in range(3)))

    class ExampleError(Exception):
        status = 402

    calls = []
    model = "example/fixture"

    def decide(requested, prompt, *, max_tokens):
        assert requested == model and max_tokens == sealed.CAP
        obs = json.loads(prompt[1]["content"])
        calls.append(obs["valuation"])
        if len(calls) == 1:
            raise ExampleError("HTTP 402")
        bid = obs["budget"] + 1 if len(calls) == 2 else obs["valuation"]
        return {
            "text": json.dumps({"type": "bid", "payload": {"amount": bid}}),
            "model": requested,
            "id": f"offline-{len(calls)}",
            "finish_reason": "stop",
            "provider": "fixture",
            "usage": {"total_tokens": 21, "cost": 0},
        }

    client = ModuleType("experiments.router_client")
    client.RouterError, client.decide = ExampleError, decide
    client.settings = lambda model, max_tokens: {"model": model, "max_tokens": max_tokens}
    monkeypatch.setitem(sys.modules, client.__name__, client)

    with pytest.raises(ExampleError):
        sealed.run_model(model, tmp_path)
    assert len(calls) == 1
    directory = sealed.model_directory(tmp_path, model)
    assert [r["status"] for r in read_rows(directory / "rows.jsonl")] == [
        "provider_error",
        "pending",
        "pending",
    ]
    summary = sealed.run_model(model, tmp_path)
    assert len(calls) == len(set(calls)) == 3
    assert sealed.run_model(model, tmp_path) == summary
    assert len(calls) == 3
    rows = read_rows(directory / "rows.jsonl")
    assert [r["status"] for r in rows] == ["provider_error", "invalid", "completed"]
    assert rows[0]["http_status"] == 402
    assert rows[1]["response_id"] == "offline-2" and rows[1]["result"] is None
    assert rows[2]["score"]["rival_profiles"] == 1500**2
    assert rows[2]["score"]["expected_regret"] == 0
