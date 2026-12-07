"""Owner-scoped sequential auction runs and their fixed-origin DeepSeek bidder."""

import http.client
import json
import time
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import Field, SecretStr, StrictBool

from . import lab, sequential
from .access import require_admin
from .lab import LEASE_SECONDS, TurnConflict
from .models import StrictModel
from .storage import Store

DEEPSEEK_MODEL = "deepseek-flash"
LEGACY_PROMPT_VERSION = "sequential-bid-v1"
PROMPT_VERSION = "sequential-bid-v2"
SYSTEM_PROMPTS = {
    LEGACY_PROMPT_VERSION: (
        "You are the focal bidder. Choose one action for the current round based on "
        "your observation. Return exactly one JSON object with one field named bid. "
        "Its value must be an integer from zero to your remaining balance inclusive, "
        "or null to abstain."
    ),
    PROMPT_VERSION: Path(__file__).with_name("sequential-bid-v2.md").read_text(
        encoding="utf-8"
    ).strip(),
}
MAX_RESPONSE_BYTES = 65_536


class StartRequest(StrictModel):
    request_id: UUID
    policy: Literal["fixed_80", "pacing", "dp", "deepseek"]
    chance: sequential.LowPriceChance
    seed: Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)]
    checkpoint: StrictBool


class AdvanceRequest(StrictModel):
    expected_round: Annotated[int, Field(strict=True, ge=1, le=11)]
    api_key: SecretStr | None = Field(default=None, max_length=1024)


def deepseek_request(observation: dict, prompt_version: str = PROMPT_VERSION) -> dict:
    """Build the exact credential-free provider request for this bidder observation."""
    if prompt_version not in SYSTEM_PROMPTS:
        raise ValueError("Unrecognized sequential bidder prompt version")
    public = {key: observation[key] for key in (
        "objective", "mechanism", "rival_rule", "payment_rule", "tie_rule", "initial_budget",
        "round",
        "total_rounds", "rounds_remaining", "balance", "valuation", "total_utility", "history",
    )}
    forecast = []
    for stage in observation["forecast"]:
        outcomes = " or ".join(
            f"{outcome['amount']} credits with a {outcome['probability_pct']}% chance"
            for outcome in stage["highest_rival_bid_distribution"]
        )
        forecast.append(
            f"Round {stage['round']}: your valuation is {stage['valuation']} credits. "
            f"The highest rival bid is {outcomes}."
        )
    public["forecast"] = forecast
    return {
        "model": DEEPSEEK_MODEL,
        "thinking": {"type": "disabled"},
        "temperature": 0,
        "max_tokens": 96,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPTS[prompt_version]},
            {"role": "user", "content": json.dumps(public, sort_keys=True)},
        ],
    }


def _validate_key(key: str):
    if not key or len(key) > 1024 or not all(33 <= ord(ch) <= 126 for ch in key):
        raise ValueError("Enter a valid DeepSeek API key for this decision")


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate decision fields")
    return fields


def call_deepseek(
    observation: dict, api_key: str, prompt_version: str = PROMPT_VERSION,
) -> int | None:
    """Make one HTTPS request and return one validated bid. Never follow redirects."""
    _validate_key(api_key)
    body = json.dumps(deepseek_request(observation, prompt_version)).encode()
    connection = http.client.HTTPSConnection("api.deepseek.com", timeout=25)
    try:
        connection.request(
            "POST", "/chat/completions", body=body,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        )
        response = connection.getresponse()
        if response.status in (401, 403):
            raise ValueError("DeepSeek rejected the API key or its permissions")
        if response.status == 429:
            raise ValueError("DeepSeek rate limit reached")
        if response.status != 200:
            raise ValueError(f"DeepSeek request failed (HTTP {response.status})")
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("DeepSeek response exceeded the size limit")
    except (OSError, http.client.HTTPException):
        raise ValueError("DeepSeek connection failed or timed out") from None
    finally:
        connection.close()
    try:
        choices = json.loads(raw)["choices"]
        if len(choices) != 1 or choices[0]["finish_reason"] != "stop":
            raise ValueError
        action = json.loads(choices[0]["message"]["content"], object_pairs_hook=_unique_fields)
        if not isinstance(action, dict) or set(action) != {"bid"}:
            raise ValueError
        bid = action["bid"]
        if bid is not None and (type(bid) is not int or not 0 <= bid <= observation["balance"]):
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError, IndexError):
        raise ValueError("DeepSeek returned an invalid or incomplete bid") from None
    return bid


def _run_row(conn, run_id: str, owner: str):
    lock = " FOR UPDATE" if conn.writing and conn.dialect == "postgresql" else ""
    row = conn.execute(
        "SELECT state, claim_id, claimed_at FROM sequential_runs WHERE id=? AND owner_id=?" + lock,
        (run_id, owner),
    ).fetchone()
    if row is None:
        raise KeyError(run_id)
    return row


def campaign_view(run_id: str, state: dict) -> dict:
    return {
        **sequential.observe(state), "id": run_id, "policy": state["policy"],
        "checkpoint": state["checkpoint"], "seed": state["seed"],
        "model": state.get("model"), "prompt_version": (
            state.get("prompt_version", LEGACY_PROMPT_VERSION) if state["policy"] == "deepseek"
            else None
        ),
    }


def create_run(store: Store, viewer: dict, form: StartRequest) -> dict:
    require_admin(viewer)
    owner = viewer["id"]
    run_id = lab.scoped_id("sequential", owner, form.request_id)
    design = form.model_dump(exclude={"request_id"})
    state = sequential.start(**design)
    if form.policy == "deepseek":
        state.update(model=DEEPSEEK_MODEL, prompt_version=PROMPT_VERSION)
    with store.transaction() as conn:
        lab.lock_account(conn, owner)
        lab.check_planned_run(conn, run_id, lab.design_digest(design))
        inserted = conn.execute(
            "INSERT INTO sequential_runs(id, owner_id, state) VALUES(?,?,?) "
            "ON CONFLICT(id) DO NOTHING", (run_id, owner, json.dumps(state)),
        )
        if not inserted.rowcount:
            state = json.loads(_run_row(conn, run_id, owner)["state"])
            if any(state[key] != value for key, value in design.items()):
                raise TurnConflict("This request ID is already bound to a different experiment")
    return campaign_view(run_id, state)


def get_run(store: Store, viewer: dict, run_id: str) -> dict:
    require_admin(viewer)
    with store.reader() as conn:
        state = json.loads(_run_row(conn, run_id, viewer["id"])["state"])
    return campaign_view(run_id, state)


def _save(conn, run_id: str, state: dict):
    # The snapshot includes the ordered round history. Commit both with claim release.
    conn.execute(
        "UPDATE sequential_runs SET state=?, claim_id=NULL, claimed_at=NULL WHERE id=?",
        (json.dumps(state), run_id),
    )


def advance_run(store: Store, viewer: dict, run_id: str, form: AdvanceRequest) -> dict:
    require_admin(viewer)
    owner = viewer["id"]
    with store.transaction() as conn:
        row = _run_row(conn, run_id, owner)
        state = json.loads(row["state"])
        if form.expected_round != state["round"] or state["round"] > 10:
            raise TurnConflict("This round has already finished. Refresh the experiment.")
        if state["policy"] != "deepseek":
            state = sequential.advance(state, sequential.programmed_bid(state))
            _save(conn, run_id, state)
            return campaign_view(run_id, state)
        key = form.api_key.get_secret_value() if form.api_key else ""
        _validate_key(key)
        now = int(time.time())
        if row["claim_id"] and row["claimed_at"] > now - LEASE_SECONDS:
            raise TurnConflict("A DeepSeek decision is already in progress for this round")
        claim = uuid4().hex
        conn.execute(
            "UPDATE sequential_runs SET claim_id=?, claimed_at=? WHERE id=?",
            (claim, now, run_id),
        )

    try:
        version = state.get("prompt_version", LEGACY_PROMPT_VERSION)
        bid = call_deepseek(sequential.observe(state), key, version)
        with store.transaction() as conn:
            row = _run_row(conn, run_id, owner)
            current = json.loads(row["state"])
            if row["claim_id"] != claim or current["round"] != form.expected_round:
                raise TurnConflict("The DeepSeek decision claim has expired. Refresh the run.")
            state = sequential.advance(current, bid)
            _save(conn, run_id, state)
    except Exception:
        with store.transaction() as conn:
            conn.execute(
                "UPDATE sequential_runs SET claim_id=NULL, claimed_at=NULL "
                "WHERE id=? AND claim_id=?", (run_id, claim),
            )
        raise
    return campaign_view(run_id, state)
