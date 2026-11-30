import io
import json

from experiments import deepseek_pilot as pilot


def test_pilot_records_only_the_final_summary_in_summary_mode(monkeypatch):
    action = {"type": "bid", "payload": {"amount": 51}}
    answer = {"decision": action, "summary": "My bid is within my budget."}
    response = {
        "choices": [
            {
                "finish_reason": "stop",
                "message": {
                    "content": json.dumps(answer),
                    "reasoning_content": "discard this field",
                },
            }
        ],
    }

    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, method, path, body, headers):
            assert "summary" in json.loads(body)["messages"][0]["content"]

        def getresponse(self):
            stream = io.BytesIO(json.dumps(response).encode())
            stream.status = 200
            return stream

        def close(self):
            pass

    monkeypatch.setattr(pilot.http.client, "HTTPSConnection", Connection)
    settings = {
        "model": "fixture",
        "temperature": 0,
        "max_tokens": 512,
        "response_format": {"type": "json_object"},
        "path": "/chat/completions",
    }
    row = {"prompt": pilot.messages({}, with_summary=True), "decision_note": None}
    pilot.completion(("example.invalid",), {}, [], settings, row)
    assert row["action"] == action
    assert row["decision_note"] == {"source": "model", "text": answer["summary"]}
    assert "discard this field" not in json.dumps(row)
    assert pilot.messages({}) != row["prompt"]
