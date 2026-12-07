"""Matched private-value trials. One request advances one focal strategy in one scenario."""

from random import Random
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, SecretStr

from . import lab
from .access import require_admin
from .external_agents import validate_provider_key
from .lab import TurnConflict
from .models import (
    AgentId,
    BidderConfig,
    ExecutionOptions,
    ModelName,
    ProviderName,
    RunConfig,
    StrictModel,
)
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
    provider: ProviderName | None = None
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
    provider = trial.provider or "openai"
    return RunConfig(
        item_name="GPU time allocation",
        bidders=bidders,
        value_max=VALUE_MAX,
        mechanism=trial.mechanism,
        llm_provider=provider if markdown else None,
        llm_model=(trial.model or lab.DEFAULT_MODELS[provider]) if markdown else None,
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
    if markdown:
        key = trial.api_key.get_secret_value() if trial.api_key else None
        validate_provider_key(trial.provider or "openai", key)
    elif trial.provider is not None:
        raise ValueError("Selecting a provider requires a Markdown bidder")
    config = trial_config(trial, markdown)
    # Scope transport retries to this account, then check that the settings match.
    run_id = lab.scoped_id("trial", viewer["id"], trial.request_id)
    design = trial.model_dump(exclude={"api_key", "request_id"})
    design["model"] = config.llm_model
    digest = lab.design_digest(design)
    state = receiver.create(
        config,
        viewer,
        run_id=run_id,
        trial={
            "seed": trial.seed,
            "scenario_index": trial.scenario_index,
            "request_digest": digest,
        },
    )
    if state["results"]:
        return trial_result(state)
    with receiver.store.reader() as conn:
        previous = conn.execute(
            "SELECT error FROM comparison_members WHERE run_id=?", (run_id,),
        ).fetchone()
    if previous and previous["error"]:
        return trial_result(state, previous["error"])
    try:
        state = receiver.execute(run_id, viewer, ExecutionOptions(api_key=trial.api_key))
    except TurnConflict:
        raise
    except ValueError as error:
        # The receiver and adapters emit controlled messages for invalid decisions and
        # provider failures. Keep failed rows out of paired means and retain the run ID.
        with receiver.store.transaction() as conn:
            state = receiver.store.state(conn, run_id)
            if state["results"]:
                return trial_result(state)
            conn.execute(
                "UPDATE comparison_members SET error=COALESCE(error,?) WHERE run_id=?",
                (str(error), run_id),
            )
            receipt = conn.execute(
                "SELECT error FROM comparison_members WHERE run_id=?", (run_id,),
            ).fetchone()
        return trial_result(state, receipt["error"] if receipt else str(error))
    return trial_result(state)


def trial_result(state: dict, error: str | None = None) -> dict:
    seat = next(bidder for bidder in state["bidders"] if bidder["id"] == "aster")
    provider = state.get("llm_provider", "openai") if seat.get("agent_kind") == "markdown" else None
    row = {
        "seed": state["trial"]["seed"],
        "scenario_index": state["trial"]["scenario_index"],
        "mechanism": state["mechanism"],
        "agent_id": seat.get("agent_id"),
        "version": seat.get("agent_version"),
        "provider": provider,
        "model": state.get("llm_model"),
        "run_id": state["id"],
    }
    if error:
        return {**row, "completed": False, "error": error, "utility": None,
                "revenue": None, "efficiency": None, "won": None}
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
        "efficiency": realized_value / max(bidder["valuation"] for bidder in state["bidders"]),
    }
