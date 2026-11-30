"""Run a model bidder on the 30 sealed decisions of the seed-2601 pilot."""

import fcntl
import importlib
import re
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from backend.auction_sim.receiver import Receiver
from backend.auction_sim.storage import Store
from experiments.deepseek_pilot import PilotError, checked_json, messages, open_trial, save, settle
from experiments.ollama_pilot import DESIGN_FIELDS, read_rows
from experiments.pilot_regret import utility_scores
from experiments.sealed_bid import MECHANISMS
from experiments.unified_client import CAP

SEED = 2601
CASES = tuple((i, mechanism) for i in range(10) for mechanism in MECHANISMS)


def model_directory(out, model):
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9][A-Za-z0-9.:_-]*", model):
        raise ValueError("Expected provider/model OpenRouter model ID")
    return Path(out) / "sealed" / model.replace("/", "__")


def prepare(receiver, path, model):
    prior = read_rows(path) if path.is_file() else []
    rows = {row["run_id"]: row for row in prior}
    observations = {}
    for index, mechanism in CASES:
        template, obs = open_trial(receiver, model, mechanism, index, SEED)
        template.update(prompt=messages(template["observation"]), response_text=None,
                        response_id=None, provider=None)
        row = rows.setdefault(template["run_id"], template)
        if any(row[k] != template[k] for k in (*DESIGN_FIELDS, "arm", "prompt")):
            raise ValueError(f"Saved ledger differs from case {index}/{mechanism}")
        observations[row["run_id"]] = obs
    if path.is_file() and (set(r["run_id"] for r in prior) != observations.keys()
                           or len(prior) != len(observations)):
        raise ValueError("Unexpected or duplicate sealed row")
    return rows, observations


def score_action(row):
    obs = row["observation"]
    scores = utility_scores(
        row["mechanism"], obs["valuation"], obs["value_max"], obs["position"], obs["bidder_count"]
    )
    bid = row["action"]["payload"].get("amount")
    score = scores[bid] if bid is not None else 0
    denominator = obs["value_max"] ** (obs["bidder_count"] - 1)
    gap = max(0, max(scores)) - score
    return {
        "rival_profiles": denominator,
        "expected_utility_numerator": score,
        "expected_regret_numerator": gap,
        "expected_regret": gap / denominator,
    }


def resolve(receiver, observation, row):
    if row["finish_reason"] != "stop":
        row.update(status="invalid", failure_reason="Provider did not finish the decision normally")
        return
    try:
        row["action"] = checked_json(row["response_text"], ())
        settle(receiver, observation, row)
    except PilotError as error:
        row.update(status="invalid", failure_reason=str(error))
        return
    except (ValueError, RecursionError, TypeError):
        row.update(status="invalid", failure_reason="Invalid JSON model action")
        return
    row["score"] = score_action(row)


def run_model(model: str, out: Path, *, client=None, max_tokens=CAP):
    from experiments.router_client import RouterError

    if client is None:
        client = importlib.import_module("experiments.router_client")

    request_settings = client.settings(model, max_tokens)
    directory = model_directory(out, model)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "rows.jsonl"
    with (directory / ".lock").open("a") as lock, closing(Store("sqlite:///:memory:")) as store:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        store.initialize()
        receiver = Receiver(store)
        rows, observations = prepare(receiver, path, model)
        save(path, rows)
        for identity, row in rows.items():
            if row["status"] == "dispatched":
                row.update(status="unknown", failure_reason="Interrupted after dispatch")
                save(path, rows)
            if row["status"] == "pending":
                row.update(
                    status="dispatched",
                    dispatched_at=datetime.now(UTC).isoformat(),
                    request_settings=request_settings,
                )
                save(path, rows)
                try:
                    reply = client.decide(model, row["prompt"], max_tokens=max_tokens)
                except RouterError as error:
                    row.update(
                        status="provider_error" if error.status else "unknown",
                        finished_at=datetime.now(UTC).isoformat(),
                        http_status=error.status,
                        failure_reason=str(error),
                    )
                    save(path, rows)
                    raise
                row.update(
                    status="received",
                    finished_at=datetime.now(UTC).isoformat(),
                    response_text=reply["text"],
                    response_id=reply["id"],
                    provider=reply["provider"],
                    returned_model=reply["model"],
                    usage=reply["usage"],
                    finish_reason=reply["finish_reason"],
                )
                save(path, rows)
            if row["status"] == "received":
                resolve(receiver, observations[identity], row)
                save(path, rows)
        return path
