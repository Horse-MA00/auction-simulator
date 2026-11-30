import json

import pytest

from experiments import router_mechanisms, router_threshold, unified_batch
from experiments import unified_client as client


def test_resume_rejects_previous_cap_before_reusing_a_checkpoint(tmp_path):
    model = client.MODELS[2]
    directory = router_threshold.model_directory(tmp_path, model)
    directory.mkdir(parents=True)
    actual = client.settings(model)
    row = {"response_id": "original", "request_settings": actual | {"max_tokens": 96}}
    path = directory / "bids.jsonl"
    path.write_text(json.dumps(row) + "\n")
    with pytest.raises(ValueError, match="archived request settings differ"):
        unified_batch.validate_saved_requests(tmp_path, model, "v2")
    row["request_settings"] = actual
    path.write_text(json.dumps(row) + "\n")
    unified_batch.validate_saved_requests(tmp_path, model, "v2")


def test_replay_clock_checks_actual_new_completion_ceiling(tmp_path):
    model = client.MODELS[0]
    path = router_mechanisms.ledger_path(tmp_path, model)
    path.parent.mkdir()
    rows = router_mechanisms._rows(path, model)
    row = rows[1]
    row["request_settings"] = client.settings(model)

    def send(model, messages, *, max_tokens):
        assert max_tokens == 4096
        return {"id": "example", "finish_reason": "stop",
                "text": '{"type":"wait","payload":{}}', "request_settings": client.settings(model)}

    router_mechanisms._collect(row, send, lambda: router_mechanisms.save(path, rows))
    verified = router_mechanisms.replay(path, model)
    assert verified["dutch_auction", 0]["result"] == row["result"]


def test_fresh_replication_replays_from_its_own_ledgers(tmp_path, monkeypatch):
    from experiments import unified_exports

    model = client.MODELS[0]
    calls = []

    def decide(model, messages, *, max_tokens):
        assert max_tokens == 4096
        public = json.loads(messages[1]["content"])
        if "locked_bid" in public:
            action = {"summary": "I saved the balance."}
        elif "mechanism" in public and "rounds_remaining" in public:
            action = {"bid": None}
        else:
            action = {"type": "abstain", "payload": {"reason": "fixture"}}
        calls.append(messages)
        return {"model": model, "provider": "fixture", "id": str(len(calls)),
                "usage": {}, "finish_reason": "stop", "text": json.dumps(action),
                "request_settings": client.settings(model)}

    monkeypatch.setattr(client, "decide", decide)
    for phase in unified_batch.PHASES:
        unified_batch.run(model, tmp_path, phase)
    bids, auctions, campaigns = unified_exports.performance_rows(tmp_path, [model])
    assert len(bids) == 50 and all(row["action"] == "save" for row in bids)
    assert sum(row["post_hoc_summary"] is not None for row in bids) == 25
    assert len([row for row in auctions if row["mechanism"].endswith("sealed_bid")]) == 30
    assert len(campaigns) == 16  # Four model paths and twelve programmed controls.
    usage, coverage = unified_exports.collect_usage(tmp_path, [model])
    assert usage["unique_responses"] == len(calls)
    assert len(coverage) == 6
    for phase in unified_batch.PHASES:
        unified_batch.run(model, tmp_path, phase)
    assert usage["unique_responses"] == len(calls)
