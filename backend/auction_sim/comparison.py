"""Matched private-value trials. One request advances one focal strategy in one scenario."""

import hashlib
import json
from random import Random
from typing import Annotated, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import Field, SecretStr

from .access import require_admin
from .lab import DEFAULT_MODEL, TurnConflict
from .models import AgentId, BidderConfig, ExecutionOptions, ModelName, RunConfig, StrictModel
from .receiver import Receiver

FocalMechanism = Literal["first_price_sealed_bid", "second_price_sealed_bid", "all_pay_sealed_bid"]
BIDDERS = ("aster", "birch", "cedar")
VALUE_MAX = 1500


class TrialRequest(StrictModel):
    request_id: UUID
    seed: Annotated[int, Field(strict=True, ge=0, le=2147483647)] = 0
    scenario_index: Annotated[int, Field(strict=True, ge=0, lt=10)]
    mechanism: FocalMechanism
    agent_id: AgentId | None = None
    model: ModelName | None = None
    api_key: SecretStr | None = Field(default=None, max_length=1024)


def trial_config(trial: TrialRequest, markdown: bool) -> RunConfig:
    # Draw in stable bidder order and rotate the tie priority, as in the original FYP study.
    rng = Random(trial.seed)
    for _ in range(trial.scenario_index + 1):
        values = {bidder: rng.randint(1, VALUE_MAX) for bidder in BIDDERS}
    offset = trial.scenario_index % len(BIDDERS)
    bidders = []
    for name in BIDDERS[offset:] + BIDDERS[:offset]:
        agent_id = trial.agent_id if name == "aster" else None
        bidders.append(
            BidderConfig(
                id=name,
                name=name.title(),
                valuation=values[name],
                budget=VALUE_MAX,
                strategy=None if agent_id else "fixed_80",
                agent_id=agent_id,
            )
        )
    # The item description shown to bidders is independent of the experiment arm.
    return RunConfig(
        item_name="GPU time allocation",
        bidders=bidders,
        value_max=VALUE_MAX,
        mechanism=trial.mechanism,
        llm_model=(trial.model or DEFAULT_MODEL) if markdown else None,
        max_llm_calls=1 if markdown else None,
    )


def run_trial(receiver: Receiver, trial: TrialRequest, viewer: dict) -> dict:
    require_admin(viewer)
    asset = None
    if trial.agent_id:
        with receiver.store.reader() as conn:
            asset = conn.execute(
                "SELECT kind, version FROM lab_strategies WHERE owner_id=? AND id=?",
                (viewer["id"], trial.agent_id),
            ).fetchone()
        if asset is None:
            raise ValueError("Choose a strategy from your library")
    markdown = asset is not None and asset["kind"] == "markdown"
    if markdown and (not trial.api_key or not trial.api_key.get_secret_value().strip()):
        raise ValueError("Enter an OpenAI API key for the Markdown trial")
    config = trial_config(trial, markdown)
    # Scope transport retries to this account, then check that the settings match.
    run_id = str(uuid5(NAMESPACE_URL, f"auctionlab/trial/{viewer['id']}/{trial.request_id}"))
    design = trial.model_dump(exclude={"api_key", "request_id"})
    design["model"] = config.llm_model
    digest = hashlib.sha256(json.dumps(design, sort_keys=True).encode()).hexdigest()
    receiver.create(
        config,
        viewer,
        run_id=run_id,
        trial={
            "seed": trial.seed,
            "scenario_index": trial.scenario_index,
            "request_digest": digest,
        },
    )
    row = {
        "seed": trial.seed,
        "scenario_index": trial.scenario_index,
        "mechanism": trial.mechanism,
        "agent_id": trial.agent_id,
        "version": asset["version"] if asset else None,
        "model": config.llm_model,
        "run_id": run_id,
        "utility": None,
        "revenue": None,
        "efficiency": None,
        "won": None,
    }
    try:
        state = receiver.execute(run_id, viewer, ExecutionOptions(api_key=trial.api_key))
    except TurnConflict:
        raise
    except ValueError as error:
        # The receiver and adapters emit controlled messages for invalid decisions and
        # provider failures. Keep failed rows out of paired means and retain the run ID.
        return {**row, "completed": False, "error": str(error)}
    results = state["results"]
    focal = next(outcome for outcome in results["outcomes"] if outcome["bidder_id"] == "aster")
    realized_value = sum(outcome["valuation"] for outcome in results["outcomes"] if outcome["won"])
    return {
        **row,
        "completed": True,
        "error": None,
        "won": focal["won"],
        "utility": focal["utility"],
        "revenue": results["revenue"],
        "efficiency": realized_value / max(bidder.valuation for bidder in config.bidders),
    }
