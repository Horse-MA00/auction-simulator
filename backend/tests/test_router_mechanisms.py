import json

import pytest

from experiments import router_mechanisms as study
from experiments.deepseek_pilot import save


def test_mid_clock_resume_and_verify_raw_reply(tmp_path):
    path = study.ledger_path(tmp_path, "fixture/test")
    path.parent.mkdir()
    rows = study._rows(path, "fixture/test")
    row = rows[1]  # Dutch case 0 runs through three price ticks with this policy.
    issued = []

    def fake(model, messages, *, max_tokens):
        context = json.loads(messages[1]["content"])
        issued.append(context["observation"]["current_price"])
        return {
            "model": model, "provider": "fixture", "id": str(len(issued)), "finish_reason": "stop",
            "usage": {"completion_tokens": 9}, "text": '{"type":"wait","payload":{}}',
        }

    class Interrupted(BaseException):
        pass

    def checkpoint():
        save(path, rows)
        if len(issued) == 1 and row["turns"][0]["status"] == "answered":
            raise Interrupted

    with pytest.raises(Interrupted):
        study._collect(row, fake, checkpoint)
    rows = study._rows(path, "fixture/test")
    study._collect(rows[1], fake, lambda: save(path, rows))
    assert issued == [65, 45, 25]
    verified = study.replay(path, "fixture/test")
    assert verified["dutch_auction", 0]["result"]["utility"] == 0
    rows[1]["turns"][0]["reply"]["text"] = '{"type":"accept","payload":{}}'
    save(path, rows)
    with pytest.raises(RuntimeError, match="differs from the provider reply"):
        study.replay(path, "fixture/test")


def test_interrupted_dispatch_not_reissued(tmp_path):
    path = study.ledger_path(tmp_path, "fixture/test")
    path.parent.mkdir()
    rows = study._rows(path, "fixture/test")
    row = rows[0]

    def kill_worker(**_):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        study._collect(row, kill_worker, lambda: save(path, rows))
    recovered = study._rows(path, "fixture/test")
    assert recovered[0]["status"] == "missing"
    assert recovered[0]["turns"][0]["status"] == "missing"
    assert recovered[1]["status"] == "pending"
