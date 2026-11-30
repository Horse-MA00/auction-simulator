"""Run local Qwen on the scenarios and private observations of an archived pilot."""

import argparse
import fcntl
import http.client
import json
from contextlib import closing
from pathlib import Path

from backend.auction_sim.external_agents import brief_summary
from backend.auction_sim.receiver import Receiver
from backend.auction_sim.storage import Store
from experiments.deepseek_pilot import MAX_RESPONSE, PilotError, messages, open_trial, save, settle
from experiments.sealed_bid import MECHANISMS

MODEL = "qwen3:8b"
OPTIONS = {"temperature": 0, "seed": 2601, "num_predict": 2048}
DESIGN_FIELDS = ("seed", "scenario_index", "mechanism", "observation", "valuations", "bidder_order")


def ollama(path, payload=None):
    # Connect directly to the local daemon. There are no credentials, redirects or proxies.
    with closing(http.client.HTTPConnection("127.0.0.1", 11434, timeout=180)) as connection:
        body = json.dumps(payload).encode() if payload is not None else None
        connection.request(
            "POST" if body else "GET", path, body, {"Content-Type": "application/json"}
        )
        response = connection.getresponse()
        if response.status != 200:
            raise PilotError(f"Ollama {path} returned HTTP {response.status}")
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise PilotError("Ollama response exceeded the size limit")
    return json.loads(raw)


def local_settings():
    installed = next((m for m in ollama("/api/tags")["models"] if m["name"] == MODEL), None)
    if not installed or not installed.get("digest") or installed.get("remote_host"):
        raise PilotError(f"Install local weights for {MODEL} before running")
    return {
        "origin": "http://127.0.0.1:11434",
        "model": MODEL,
        "digest": installed["digest"],
        "quantization": installed["details"]["quantization_level"],
        "ollama_version": ollama("/api/version")["version"],
        "format": "json",
        "stream": False,
        "think": False,
        "options": OPTIONS,
    }


def collect(row):
    settings = row["request_settings"]
    body = {k: settings[k] for k in ("model", "think", "stream", "format", "options")}
    reply = ollama("/api/chat", {**body, "messages": row["prompt"]})
    row.update(
        returned_model=reply.get("model"),
        finish_reason=reply.get("done_reason"),
        usage={k: reply.get(k) for k in ("prompt_eval_count", "eval_count", "total_duration")},
    )
    if reply.get("model") != MODEL or not reply.get("done") or row["finish_reason"] != "stop":
        raise PilotError("Ollama did not complete a decision with the requested model")
    answer = json.loads(reply["message"]["content"])
    if not isinstance(answer, dict) or not isinstance(answer.get("decision"), dict):
        raise PilotError("Expected a decision in the model response")
    note = brief_summary(answer.get("summary"))
    row["decision_note"] = {"source": "model", "text": note} if note else None
    row["action"] = answer["decision"]


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def run(receiver, reference, path, limit):
    cases = [r for r in read_rows(reference) if r["arm"] == "deepseek"]
    if (
        {(r["scenario_index"], r["mechanism"]) for r in cases}
        != {(i, mechanism) for i in range(10) for mechanism in MECHANISMS}
        or len(cases) != 30
        or len({r["seed"] for r in cases}) != 1
    ):
        raise PilotError("Expected the 30 distinct scenarios of one reference pilot")
    settings = local_settings()
    existing = read_rows(path) if path.exists() else []
    rows = {r["run_id"]: r for r in existing}
    observations = {}
    for ref in cases:
        row, obs = open_trial(
            receiver, "qwen", ref["mechanism"], ref["scenario_index"], ref["seed"]
        )
        if any(row[k] != ref[k] for k in DESIGN_FIELDS):
            raise PilotError("Generated scenario differs from archived pilot")
        row.update(prompt=messages(row["observation"], with_summary=True), decision_note=None)
        saved = rows.setdefault(row["run_id"], row)
        if any(saved[k] != row[k] for k in (*DESIGN_FIELDS, "arm", "prompt")) or (
            saved["request_settings"] is not None and saved["request_settings"] != settings
        ):
            raise PilotError("Model, prompt or settings changed; use a new output directory")
        observations[row["run_id"]] = obs
    if len(rows) != len(cases) or len({r["run_id"] for r in existing}) != len(existing):
        raise PilotError("Unexpected or duplicate records in output")
    save(path, rows)
    calls = 0
    for identity, row in rows.items():
        if row["status"] == "dispatched":
            row.update(status="unknown", failure_reason="Interrupted after dispatch")
            save(path, rows)
        if row["status"] == "pending" and calls < limit:
            calls += 1
            row.update(status="dispatched", request_settings=settings)
            save(path, rows)
            try:
                collect(row)
                row["status"] = "received"
            except (OSError, http.client.HTTPException) as exc:
                row.update(
                    status="unknown", failure_reason=f"Ollama connection: {type(exc).__name__}"
                )
                save(path, rows)
                raise PilotError(
                    "Ollama connection interrupted; remaining cases are pending"
                ) from exc
            except (KeyError, TypeError, ValueError) as exc:
                row.update(status="failed", failure_reason=str(exc))
            save(path, rows)
        if row["status"] == "received":
            try:
                settle(receiver, observations[identity], row)
            except PilotError as exc:
                row.update(status="failed", failure_reason=str(exc))
            save(path, rows)
        if row["status"] in ("completed", "failed"):
            print(row["scenario_index"], row["mechanism"], row["status"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path, help="Archived DeepSeek rows.jsonl")
    parser.add_argument("directory", type=Path, help="Dedicated local Qwen output directory")
    parser.add_argument("--limit", type=int, default=30, help="Maximum new model calls")
    args = parser.parse_args()
    if not 0 <= args.limit <= 30:
        parser.error("--limit must be in 0–30")
    args.directory.mkdir(parents=True, exist_ok=True)
    with (
        (args.directory / ".pilot.lock").open("a") as lock,
        closing(Store("sqlite:///:memory:")) as store,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        store.initialize()
        run(Receiver(store), args.reference, args.directory / "rows.jsonl", args.limit)


if __name__ == "__main__":
    main()
