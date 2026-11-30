import json

import pytest

from experiments import mechanism_study as study
from experiments import mechanism_study_summary as summary


def scripted_reply(request):
    obs = json.loads(request["messages"][1]["content"])
    action = {
        "english_auction": {"type": "pass", "payload": {}},
        "dutch_auction": {"type": "wait", "payload": {}},
        "japanese_auction": {"type": "drop_out", "payload": {}},
        "xor_combinatorial": {"type": "abstain", "payload": {"reason": "pass"}},
    }[obs["mechanism"]]
    message = {"content": json.dumps(action)}
    if request["model"] == study.DEEPSEEK_MODEL:
        return {"model": request["model"], "choices": [{"finish_reason": "stop",
                                                        "message": message}]}
    return {"model": request["model"], "done_reason": "stop", "done": True, "message": message}


def test_replay_whole_study_without_provider(tmp_path):
    for provider in summary.PROVIDERS:
        path = tmp_path / f"{provider}.jsonl"
        rows = study.prepare(path, provider)
        for row in rows.values():
            study.collect_episode(row, scripted_reply, lambda: None)
            assert row["status"] == "completed"
        study.save(path, rows)
    stats = summary.summarize(tmp_path)
    assert all(g["matched_cases"] == 5 for g in stats["mechanisms"].values())
    # A stored action must still match the exact provider response.
    rows[0]["turns"][0]["response_content"] = '{"type":"bid","payload":{"amount":40}}'
    study.save(path, rows)
    with pytest.raises(ValueError, match="differs from the model reply"):
        summary.audit(tmp_path)


def test_illegal_move_remains_missing_without_settlement(tmp_path):
    row = study.prepare(tmp_path / "qwen.jsonl", "qwen")[0]

    def invalid(request):
        reply = scripted_reply(request)
        reply["message"]["content"] = '{"type":"raise","payload":{}}'
        return reply

    study.collect_episode(row, invalid, lambda: None)
    assert row["status"] == "missing" and "result" not in row
    assert len(row["turns"]) == 1 and row["turns"][0]["action"]["type"] == "raise"
