"""Collect and replay OpenRouter bidders on the original five cases for each mechanism."""

import fcntl
import importlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from backend.auction_sim.sequential_api import _unique_fields
from experiments.deepseek_pilot import save
from experiments.mechanism_study import episode, prepare, request_for
from experiments.unified_client import CAP


def ledger_path(out: Path, model: str) -> Path:
    if not re.fullmatch(r"[\w.-]+/[\w.:~-]+", model):
        raise ValueError("Expected a full OpenRouter model ID")
    return out / "mechanisms" / (model.replace("/", "--") + ".jsonl")


def _request(model, prompt, max_tokens=CAP):
    return {"model": model, "max_tokens": max_tokens,
            "messages": request_for("deepseek", prompt)["messages"]}


def _action(reply):
    if reply["finish_reason"] != "stop":
        raise ValueError(f"Incomplete decision ({reply['finish_reason']})")
    action = json.loads(reply["text"], object_pairs_hook=_unique_fields)
    if (not isinstance(action, dict) or set(action) != {"type", "payload"}
            or not isinstance(action["type"], str) or not isinstance(action["payload"], dict)):
        raise ValueError("Expected one JSON action with type and payload")
    return action


def _recorded(turn, request):
    if turn["request"] != request or turn["status"] != "answered":
        raise RuntimeError("Stored request differs from the reconstructed turn")
    if _action(turn["reply"]) != turn["action"]:
        raise RuntimeError("Stored action differs from the provider reply")
    return turn["action"]


def _collect(row, send, persist):
    cursor = 0

    def decision(prompt):
        nonlocal cursor
        request = _request(row["requested_model"], prompt,
                           row.get("request_settings", {}).get("max_tokens", CAP))
        turns = row["turns"]
        if cursor < len(turns):
            action = _recorded(turns[cursor], request)
            cursor += 1
            return action
        if cursor >= 24:
            raise RuntimeError("Episode exceeded the original study decision bound")
        turn = {"request": request, "status": "in_flight",
                "started_at": datetime.now(UTC).isoformat()}
        turns.append(turn)
        persist()
        try:
            reply = send(**request)
        except Exception as exc:
            # Keep this call terminal even when the upstream request outcome is unknown.
            status = getattr(exc, "status", None)
            turn.update(status="missing", http_status=status,
                        finished_at=datetime.now(UTC).isoformat())
            row.update(status="missing", failure=str(exc))
            persist()
            raise
        turn.update(reply=reply, finished_at=datetime.now(UTC).isoformat())
        try:
            action = _action(reply)
        except (ValueError, TypeError, KeyError) as exc:
            turn.update(status="missing", failure=str(exc))
            raise ValueError(str(exc)) from exc
        turn.update(status="answered", action=action)
        cursor += 1
        persist()
        return action

    try:
        result = episode(row["mechanism"], row["scenario_index"], decision)
    except (ValueError, TypeError, KeyError) as exc:
        if row["status"] == "missing":  # Dispatch failure already recorded. Stop this model run.
            raise
        row.update(status="missing", failure=str(exc))
    else:
        if cursor != len(row["turns"]):
            raise RuntimeError("Saved trajectory has extra decisions after settlement")
        row.update(status="completed", result=result)
    persist()


def _rows(path, model):
    rows = prepare(path, "openrouter")
    for row in rows.values():
        if path.exists() and row.get("requested_model") != model:
            raise ValueError("Stored ledger has a different requested model")
        row["requested_model"] = model
    return rows


def run_model(model: str, out: Path, *, client=None, max_tokens=CAP):
    if client is None:
        client = importlib.import_module("experiments.router_client")

    path = ledger_path(out, model)
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rows = _rows(path, model)
        parameters = client.settings(model, max_tokens)
        for row in rows.values():
            if row.get("request_settings", parameters) != parameters:
                raise ValueError("OpenRouter request settings changed within this ledger")
            row["request_settings"] = parameters
        save(path, rows)
        for row in rows.values():
            if row["status"] == "pending":
                _collect(row, client.decide, lambda: save(path, rows))
                print(model, row["mechanism"], row["scenario_index"], row["status"], flush=True)
    return path


def replay(path, model):
    if not path.is_file():
        raise FileNotFoundError(path)
    rows = _rows(path, model)
    for row in rows.values():
        if row["status"] != "completed":
            continue
        turns = iter(row["turns"])

        def decision(prompt):
            return _recorded(next(turns), _request(
                model, prompt, row.get("request_settings", {}).get("max_tokens", CAP)
            ))

        result = episode(row["mechanism"], row["scenario_index"], decision)
        if json.loads(json.dumps(result)) != row["result"] or next(turns, None) is not None:
            raise ValueError("Replayed settlement differs from the stored result")
        gap = result["optimal_utility"] - result["utility"]
        if gap < 0 or gap != result["best_response_gap"]:
            raise ValueError("Replayed utility is inconsistent with the theoretical benchmark")
    return {(r["mechanism"], r["scenario_index"]): r for r in rows.values()}
