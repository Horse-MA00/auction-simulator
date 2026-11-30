import json
import sys
from types import SimpleNamespace

import pytest

from experiments import router_threshold as study


def read(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def test_threshold_bids_are_immutable_and_notes_receive_only_original_inputs(
    tmp_path, monkeypatch,
):
    class RouterError(Exception):
        status = 429

    model = "example/checkpoint-model"
    batch = study.model_directory(tmp_path, model)
    path = batch / "bids.jsonl"
    originals = study.planned_rows("deepseek", study.VERSION)
    calls = []

    def decide(requested, messages, *, max_tokens):
        assert requested == model
        bids = read(path)
        assert max_tokens == 4096
        if messages[0]["content"] != study.NOTE_INSTRUCTIONS:
            order = next(r["order"] for r in bids if r["status"] == "in_flight")
            assert messages == originals[order]["request"]["messages"]
            calls.append(("bid", order))
            if order == 2:
                raise RouterError("rate-limited")
            text = '{"bid":51}' if order % 2 else '{"bid":null}'
            if order == 3:
                text = '{"bid":true}'
        else:
            assert all(r["status"] in {"valid", "missing"} for r in bids)
            assert path.read_bytes() == locked
            note = next(r for r in read(batch / "rationales.jsonl") if r["status"] == "in_flight")
            order = note["order"]
            assert messages[0] == {"role": "system", "content": study.NOTE_INSTRUCTIONS}
            inputs = json.loads(messages[1]["content"])
            original_prompt = originals[order]["request"]["messages"]
            assert inputs == {
                "original_bidder_instructions": original_prompt[0]["content"],
                "original_observation": json.loads(original_prompt[1]["content"]),
                "locked_bid": {"bid": bids[order - 1]["bid"]},
            }
            calls.append(("note", order))
            text = '{"summary":"The announced price determines the payment."}'
        return {"text": text, "provider": "fixture", "model": model, "id": "fixture",
                "finish_reason": "stop", "usage": {"total_tokens": 2},
                "reasoning_details": "DO_NOT_RECORD"}

    monkeypatch.setitem(
        sys.modules, "experiments.router_client",
        SimpleNamespace(decide=decide, RouterError=RouterError),
    )
    with pytest.raises(RouterError):
        study.run_model(model, tmp_path)
    first = read(path)
    assert [r["status"] for r in first[:3]] == ["valid", "missing", "pending"]
    assert first[1]["http_status"] == 429
    with pytest.raises(ValueError, match="Complete the bid phase"):
        study.run_rationales(model, tmp_path)
    study.run_model(model, tmp_path)
    locked = path.read_bytes()
    notes = study.run_rationales(model, tmp_path)
    study.run_rationales(model, tmp_path)
    assert [o for phase, o in calls if phase == "bid"] == list(range(1, 26))
    assert [o for phase, o in calls if phase == "note"] == [1, *range(4, 26)]
    assert [row["status"] for row in read(notes)[:4]] == ["valid", "skipped", "skipped", "valid"]
    assert b"DO_NOT_RECORD" not in locked and b"DO_NOT_RECORD" not in notes.read_bytes()
    for row in read(path):
        if row["status"] == "valid":
            wait = .5 * row["q"]
            attained = 30 if row["action"] == "buy" else wait
            assert row["expected_regret"] == max(30, wait) - attained


@pytest.mark.parametrize(("status", "message"), [
    (0, "OpenRouter 0: transport failed: gaierror"),
    (429, "OpenRouter 429: Rate limit exceeded: new-account-rpm/model"),
])
def test_retry_only_confirmed_preinference_failure(tmp_path, monkeypatch, status, message):
    model = "example/checkpoint-model"
    rows = {1: study.bid_plan(model)[1]}
    rows[1].update(status="missing", http_status=status, failure_reason=message, started_at="first")
    reply = {"text": '{"bid":51}', "provider":"fixture", "model":model, "id":"answer",
             "finish_reason":"stop", "usage":{}}
    monkeypatch.setitem(sys.modules, "experiments.router_client",
                        SimpleNamespace(decide=lambda *a, **kw: reply, RouterError=RuntimeError))
    path = tmp_path / "bids.jsonl"
    study.collect(path, rows, study.bid_result)
    saved = read(path)[0]
    assert saved["status"] == "valid" and saved["bid"] == 51
    assert saved["preinference_failures"][0]["failure_reason"] == message


@pytest.mark.parametrize("model,effort", [
    ("anthropic/claude-sonnet-4.5", "none"), ("google/gemini-3.1-pro-preview", "low"),
])
def test_registered_reasoning_and_common_cap(model, effort):
    from experiments.unified_client import settings

    assert settings(model) == {
        "model": model, "max_tokens": 4096, "temperature": 0,
        "reasoning": {"effort": effort, "exclude": True},
        "response_format": {"type": "json_object"},
    }
    with pytest.raises(ValueError):
        settings(model, 96)
