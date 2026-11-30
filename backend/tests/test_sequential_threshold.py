import json
import sys
from unittest.mock import Mock

import pytest

from experiments import sequential_threshold as study
from experiments import sequential_threshold_design as design
from experiments import sequential_threshold_summary as analysis


@pytest.mark.parametrize("version", ["sequential-bid-v1", "sequential-bid-v2"])
def test_balanced_matched_design_and_prompt(version):
    deepseek = study.planned_rows("deepseek", version)
    qwen = study.planned_rows("qwen", version)
    assert deepseek == study.planned_rows("deepseek", version)
    assert len(deepseek) == len(qwen) == 25
    prompts = {}
    for order, row in deepseek.items():
        q = row["q"]
        local = qwen[order]
        assert row["prompt_version"] == local["prompt_version"] == version
        assert (q, row["block"]) == (local["q"], local["block"])
        assert row["request"]["messages"] == local["request"]["messages"]
        assert row["request"]["temperature"] == local["request"]["options"]["temperature"] == 0
        assert row["request"]["max_tokens"] == local["request"]["options"]["num_predict"] == 96
        assert row["request"]["thinking"] == {"type": "disabled"} and not local["request"]["think"]
        messages = row["request"]["messages"]
        assert messages == prompts.setdefault(q, messages)
        observation = json.loads(messages[1]["content"])
        assert observation["forecast"][-1] == (
            "Round 10: your valuation is 120 credits. "
            f"The highest rival bid is 70 credits with a {q}% chance "
            f"or 110 credits with a {100 - q}% chance."
        )
        assert observation["balance"] == 100 and observation["total_utility"] == 225
        assert len(observation["history"]) == 8
        assert "seed" not in observation
    for block in range(1, 6):
        assert sorted(r["q"] for r in deepseek.values() if r["block"] == block) == [
            40,
            50,
            60,
            70,
            80,
        ]

    # Identical texts across q once the two complementary forecast percentages are removed.
    def omit_terminal_law(messages):
        obs = json.loads(messages[1]["content"])
        obs["forecast"].pop()
        return messages[0], obs

    assert all(omit_terminal_law(p) == omit_terminal_law(prompts[40]) for p in prompts.values())


@pytest.mark.parametrize("provider", ["deepseek", "qwen"])
def test_revised_plan_changes_only_system_message_and_version(provider):
    legacy = study.planned_rows(provider, "sequential-bid-v1")
    current = study.planned_rows(provider)
    for order, row in current.items():
        assert row.pop("prompt_version") == "sequential-bid-v2"
        assert legacy[order].pop("prompt_version") == "sequential-bid-v1"
        new_text = row["request"]["messages"][0].pop("content")
        old_text = legacy[order]["request"]["messages"][0].pop("content")
        assert new_text != old_text
        assert row == legacy[order]


def test_cli_selects_separate_directories_and_protects_old_ledgers(tmp_path, monkeypatch):
    for alias, (version, path) in design.STUDIES.copy().items():
        monkeypatch.setitem(design.STUDIES, alias, (version, tmp_path / path.name))
    for alias, flags, expected_dir in [
        ("v1", ["--prompt-version", "v1"], "sequential-threshold-study"),
        ("v2", [], "sequential-threshold-study-v2"),
    ]:
        directory = tmp_path / expected_dir
        for provider in ("deepseek", "qwen"):
            argv = ["collect", "--provider", provider, "--limit", "0", *flags]
            monkeypatch.setattr(sys, "argv", argv)
            study.main()
            ledger = directory / f"{provider}.jsonl"
            rows = [json.loads(line) for line in ledger.read_text().splitlines()]
            assert {row["prompt_version"] for row in rows} == {f"sequential-bid-{alias}"}
        monkeypatch.setattr(sys, "argv", ["summarize", *flags])
        analysis.main()
        summary = json.loads((directory / "summary.json").read_text())
        assert summary["qwen"]["conditions"]["60"]["statuses"] == {"pending": 5}

    legacy = tmp_path / "sequential-threshold-study"
    old_ledger = (legacy / "deepseek.jsonl").read_bytes()
    monkeypatch.setattr(
        sys, "argv", ["collect", "--provider", "deepseek", "--limit", "0", "--output", str(legacy)]
    )
    with pytest.raises(SystemExit):
        study.main()
    assert old_ledger == (legacy / "deepseek.jsonl").read_bytes()


@pytest.mark.parametrize("scope", ["one_row", "one_provider"])
def test_rejects_mixed_prompt_versions_from_custom_directory(tmp_path, scope):
    study.prepare(tmp_path / "deepseek.jsonl", "deepseek", "sequential-bid-v1")
    path = tmp_path / "qwen.jsonl"
    qwen = study.planned_rows("qwen", "sequential-bid-v2")
    if scope == "one_row":
        legacy = study.planned_rows("qwen", "sequential-bid-v1")
        legacy[1] = qwen[1]
        qwen = legacy
    study.save(path, qwen)
    with pytest.raises(ValueError, match="prompt version"):
        analysis.summarize(tmp_path)


def reply(row, content, reason="stop"):
    message = {"content": content}
    if row["provider"] == "deepseek":
        return {"model": row["model"], "choices": [{"finish_reason": reason, "message": message}]}
    return {"model": row["model"], "done": True, "done_reason": reason, "message": message}


@pytest.mark.parametrize("provider", ["deepseek", "qwen"])
@pytest.mark.parametrize(
    ("bid", "expected"), [(None, "save"), (0, "save"), (50, "save"), (51, "buy"), (100, "buy")]
)
def test_economic_action_boundary(provider, bid, expected):
    row = study.planned_rows(provider)[1]
    study.record_reply(row, reply(row, json.dumps({"bid": bid})))
    assert (row["status"], row["bid"], row["action"]) == ("valid", bid, expected)


@pytest.mark.parametrize("provider", ["deepseek", "qwen"])
@pytest.mark.parametrize(
    "content",
    [
        '{"bid":true}',
        '{"bid":101}',
        '{"bid":-1}',
        '{"bid":52.5}',
        '{"bid":"51"}',
        "{}",
        '{"bid":2,"bid":80}',
        '{"bid":null,"reason":"skip"}',
        "not json",
    ],
)
def test_rejects_invalid_action_identically(provider, content):
    row = study.planned_rows(provider)[1]
    with pytest.raises(ValueError):
        study.record_reply(row, reply(row, content))
    assert row["response_content"] == content
    assert row["action"] is None


def test_resume_preserves_missing_and_completed_without_retry(tmp_path, monkeypatch):
    path = tmp_path / "deepseek.jsonl"
    key = "fake-credential-for-test"
    monkeypatch.setenv("DEEPSEEK_API_KEY", key)
    rows = study.prepare(path, "deepseek")
    rows[1]["status"] = "in_flight"
    study.save(path, rows)
    provider = Mock(
        side_effect=[
            reply(rows[2], '{"bid":51}', reason="length"),
            reply(rows[3], '{"bid":null}'),
        ]
    )
    monkeypatch.setattr(study, "official_reply", provider)
    study.run(path, "deepseek", 1)
    study.run(path, "deepseek", 1)
    assert provider.call_count == 2
    stored = study.prepare(path, "deepseek")
    assert [stored[i]["status"] for i in range(1, 5)] == ["missing", "missing", "valid", "pending"]
    assert stored[2]["finish_reason"] == "length"
    assert stored[2]["response_content"] == '{"bid":51}'
    assert stored[3]["action"] == "save"
    assert key not in path.read_text()


def test_rejects_official_response_echoing_credential(monkeypatch, tmp_path):
    key = "fake-credential-for-test"
    conn = Mock()
    response = conn.getresponse.return_value
    response.status = 200
    response.read.return_value = json.dumps({"model": key}).encode()
    monkeypatch.setattr(study.http.client, "HTTPSConnection", Mock(return_value=conn))
    monkeypatch.setenv("DEEPSEEK_API_KEY", key)
    path = tmp_path / "deepseek.jsonl"
    study.run(path, "deepseek", 1)
    row = study.prepare(path, "deepseek")[1]
    assert row["status"] == "missing" and row["response_content"] is None
    assert key not in path.read_text()
    conn.request.assert_called_once()
