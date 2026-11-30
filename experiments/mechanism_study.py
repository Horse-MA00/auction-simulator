"""Run matched English, Dutch, Japanese and XOR auctions with local, resumable ledgers."""

import argparse
import fcntl
import getpass
import http.client
import json
import os
import warnings
from datetime import UTC, datetime
from pathlib import Path

from backend.auction_sim.sequential_api import DEEPSEEK_MODEL, _unique_fields, _validate_key
from experiments.deepseek_pilot import PilotError, save, token_counts
from experiments.ollama_pilot import MODEL as QWEN_MODEL
from experiments.ollama_pilot import local_settings, ollama
from experiments.sequential_threshold import official_reply

DIRECTORY = Path(__file__).resolve().parents[1] / "output" / "mechanism-study-v2"
MECHANISMS = ("english_auction", "dutch_auction", "japanese_auction", "xor_combinatorial")
PROMPT = "mechanism-bid-v2-adapted-1"
OBJECTIVE = (
    "You are the focal bidder in a single auction with a hard budget in integer credits. "
    "Maximize your own expected utility. It is the value to you of what you receive "
    "minus the payment charged under the rules. An unsuccessful bidder pays zero. "
    "Use the public rules, announced rival behavior and your observation to assess "
    "which outcomes are reachable and how each action affects your payment. "
    "Each case is separate. Return one legal action as a JSON object for this turn."
)


def request_for(provider, prompt):
    rules = {k: prompt[k] for k in ("rules", "response_format")}
    observation = {k: v for k, v in prompt.items() if k not in rules}
    messages = [
        {"role": "system", "content": OBJECTIVE + "\n" + json.dumps(rules, sort_keys=True)},
        {"role": "user", "content": json.dumps(observation, sort_keys=True)},
    ]
    if provider == "deepseek":
        return {
            "model": DEEPSEEK_MODEL, "temperature": 0, "thinking": {"type": "disabled"},
            "response_format": {"type": "json_object"}, "max_tokens": 384, "messages": messages,
        }
    return {
        "model": QWEN_MODEL, "options": {"temperature": 0, "num_predict": 384},
        "format": "json", "think": False, "stream": False, "messages": messages,
    }


def extract_action(provider, reply, turn):
    turn["returned_model"] = reply.get("model")
    if provider == "deepseek":
        choice, = reply["choices"]
        turn["finish_reason"] = choice.get("finish_reason")
        turn["usage"] = token_counts(reply.get("usage", {}))
    else:
        choice = reply
        turn["finish_reason"] = reply.get("done_reason") if reply.get("done") else None
        turn["usage"] = {k: reply[k] for k in ("prompt_eval_count", "eval_count") if k in reply}
    if turn["returned_model"] != turn["request"]["model"]:
        raise ValueError("Mismatched returned model")
    turn["response_content"] = choice["message"]["content"]
    if turn["finish_reason"] != "stop":
        raise ValueError("Incomplete provider decision")
    action = json.loads(turn["response_content"], object_pairs_hook=_unique_fields)
    if (not isinstance(action, dict) or set(action) != {"type", "payload"}
            or not isinstance(action["type"], str) or not isinstance(action["payload"], dict)):
        raise ValueError("Expected one action with type and payload")
    return action


def episode(mechanism, index, decide):
    if mechanism == "xor_combinatorial":
        from experiments.xor_study import run_episode
    else:
        from experiments.clock_study import run_episode
    return run_episode(mechanism, index, decide)


def prepare(path, provider):
    rows = {}
    for index in range(5):
        for mechanism in MECHANISMS:
            rows[len(rows)] = {
                "mechanism": mechanism, "scenario_index": index, "provider": provider,
                "prompt_version": PROMPT, "status": "pending", "turns": [],
            }
    if path.exists():
        saved = [json.loads(line) for line in path.read_text().splitlines()]
        for (i, plan), row in zip(rows.items(), saved, strict=True):
            if any(plan[k] != row[k] for k in ("mechanism", "scenario_index", "provider",
                                               "prompt_version")):
                raise ValueError("Incompatible study ledger")
            if row["turns"] and row["turns"][-1]["status"] == "in_flight":
                row["status"] = row["turns"][-1]["status"] = "missing"
                row["failure"] = "Previous process stopped during provider dispatch"
            rows[i] = row
    return rows


def collect_episode(row, send, persist):
    cursor = 0

    def decide(prompt):
        nonlocal cursor
        turns = row["turns"]
        request = request_for(row["provider"], prompt)
        if cursor < len(turns):
            recorded = turns[cursor]
            if request != recorded["request"] or recorded["status"] != "answered":
                raise RuntimeError("Recorded decision no longer matches the experiment")
            cursor += 1
            return recorded["action"]
        if cursor >= 24:
            raise RuntimeError("Episode exceeded its configured decision bound")
        turn = {"request": request, "status": "in_flight",
                "started_at": datetime.now(UTC).isoformat()}
        turns.append(turn)
        persist()
        try:
            reply = send(request)
            action = extract_action(row["provider"], reply, turn)
        except (ValueError, TypeError, KeyError, IndexError, OSError, http.client.HTTPException):
            turn["status"] = "missing"
            raise
        turn.update(status="answered", action=action)
        cursor += 1
        persist()
        return action

    try:
        result = episode(row["mechanism"], row["scenario_index"], decide)
    except (ValueError, TypeError, KeyError, IndexError, OSError, http.client.HTTPException) as exc:
        row.update(status="missing", failure=str(exc))
        persist()
        if isinstance(exc, (OSError, http.client.HTTPException)) or "HTTP " in str(exc):
            raise
    else:
        row.update(status="completed", result=result)
        persist()


def run(path, provider):
    rows = prepare(path, provider)
    save(path, rows)
    pending = [row for row in rows.values() if row["status"] == "pending"]
    if not pending:
        return
    if provider == "deepseek":
        key = os.environ.get("DEEPSEEK_API_KEY")
        if not key:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                key = getpass.getpass("DeepSeek API key: ")
        _validate_key(key)
        info = {"origin": "https://api.deepseek.com", "model": DEEPSEEK_MODEL}

        def send(request):
            return official_reply(request, key)
    else:
        settings = local_settings()
        info = {k: settings[k] for k in ("model", "origin", "digest", "quantization",
                                         "ollama_version")}

        def send(request):
            return ollama("/api/chat", request)

    if any(row.get("provider_info", info) != info for row in rows.values()):
        raise PilotError("Provider metadata changed during the study")
    for row in pending:
        row["provider_info"] = info
        collect_episode(row, send, lambda: save(path, rows))
        print(provider, row["mechanism"], row["scenario_index"], row["status"],
              len(row["turns"]), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("deepseek", "qwen"), required=True)
    parser.add_argument("--output", type=Path, default=DIRECTORY)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    path = args.output / f"{args.provider}.jsonl"
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(path, args.provider)


if __name__ == "__main__":
    main()
