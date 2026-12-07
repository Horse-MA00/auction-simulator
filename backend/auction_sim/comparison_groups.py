"""Account-owned comparison plans. Outcomes come from the individual auction ledgers."""

import json
from typing import Annotated, Literal
from uuid import UUID, uuid5

from pydantic import Field, StrictBool

from . import lab
from .access import require_access, require_admin
from .comparison import FocalMechanism, trial_result
from .models import AgentId, ModelName, ProviderName, StrictModel
from .sequential import LowPriceChance
from .sequential_api import campaign_view
from .storage import Store, timestamp

Kind = Literal["sequential", "sealed"]
Seed = Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)]


class SequentialArm(StrictModel):
    policy: Literal["fixed_80", "pacing", "dp", "deepseek"]
    chance: LowPriceChance
    request_id: UUID


class SequentialGroup(StrictModel):
    id: UUID
    kind: Literal["sequential"]
    seed: Seed
    checkpoint: StrictBool
    arms: list[SequentialArm] = Field(min_length=3, max_length=20)


class SealedGroup(StrictModel):
    id: UUID
    kind: Literal["sealed"]
    seed: Seed
    mechanism: FocalMechanism
    count: Annotated[int, Field(strict=True, ge=1, le=10)]
    agent_ids: list[AgentId] = Field(min_length=1, max_length=2)
    provider: ProviderName | None = None
    model: ModelName | None = None


GroupRequest = Annotated[SequentialGroup | SealedGroup, Field(discriminator="kind")]


def _sequential_plan(form: SequentialGroup):
    policies = {"fixed_80", "pacing", "dp"}
    if any(arm.policy == "deepseek" for arm in form.arms):
        policies.add("deepseek")
    chances = {arm.chance for arm in form.arms}
    pairs = {(arm.policy, arm.chance) for arm in form.arms}
    if (pairs != {(policy, chance) for policy in policies for chance in chances}
            or len(pairs) != len(form.arms)
            or len({arm.request_id for arm in form.arms}) != len(form.arms)):
        raise ValueError("Each selected policy and chance needs one distinct trial")
    settings = {"seed": form.seed, "checkpoint": form.checkpoint}
    slots = []
    for arm in form.arms:
        slot = {"policy": arm.policy, "chance": arm.chance}
        slots.append((str(arm.request_id), slot, {**settings, **slot}))
    return settings, slots


def _sealed_plan(conn, owner: str, form: SealedGroup):
    if len(set(form.agent_ids)) != len(form.agent_ids):
        raise ValueError("Select each strategy once")
    arms = [{"id": None, "label": "Fixed 80%", "markdown": False}]
    for asset_id in form.agent_ids:
        asset = conn.execute(
            "SELECT name,version,kind FROM lab_strategies WHERE owner_id=? AND id=?",
            (owner, asset_id),
        ).fetchone()
        if not asset:
            raise ValueError("Choose a strategy from your library")
        arms.append({"id": asset_id, "label": f"{asset['name']} v{asset['version']}",
                     "markdown": asset["kind"] == "markdown"})
    has_markdown = any(arm["markdown"] for arm in arms)
    if form.provider is not None and not has_markdown:
        raise ValueError("Selecting a provider requires a Markdown bidder")
    provider = (form.provider or "openai") if has_markdown else None
    model = (form.model or lab.DEFAULT_MODELS[provider]) if provider else None
    settings = {"seed": form.seed, "mechanism": form.mechanism, "count": form.count,
                "provider": provider, "model": model, "arms": arms}
    slots = []
    for index in range(form.count):
        for arm in arms:
            request_id = str(uuid5(form.id, f"{index}/{arm['id'] or 'baseline'}"))
            slot = {"scenario_index": index, "agent_id": arm["id"]}
            design = {**slot, "seed": form.seed, "mechanism": form.mechanism,
                      "provider": provider if arm["markdown"] else None,
                      "model": model if arm["markdown"] else None}
            slots.append((request_id, slot, design))
    return settings, slots


def create(store: Store, viewer: dict, form: GroupRequest) -> dict:
    require_admin(viewer)
    owner = viewer["id"]
    key = lab.scoped_id("group", owner, form.id)
    digest = lab.design_digest(form.model_dump(mode="json", exclude={"id"}))
    with store.transaction() as conn:
        lab.lock_account(conn, owner)
        if isinstance(form, SequentialGroup):
            settings, slots = _sequential_plan(form)
            run_kind = "sequential"
        else:
            settings, slots = _sealed_plan(conn, owner, form)
            run_kind = "trial"
        inserted = conn.execute(
            "INSERT INTO comparison_groups"
            "(group_key,id,owner_id,kind,created_at,settings,request_digest,total) "
            "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(group_key) DO NOTHING",
            (key, str(form.id), owner, form.kind, timestamp(), json.dumps(settings),
             digest, len(slots)),
        )
        if not inserted.rowcount:
            if _group(conn, owner, form.id)["request_digest"] != digest:
                raise lab.TurnConflict("This comparison ID is bound to a different plan")
        else:
            for index, (request_id, slot, design) in enumerate(slots):
                run_id = lab.scoped_id(run_kind, owner, request_id)
                saved = conn.execute(
                    "INSERT INTO comparison_members"
                    "(group_key,position,request_id,run_id,settings,design_digest) "
                    "VALUES(?,?,?,?,?,?) ON CONFLICT(run_id) DO NOTHING",
                    (key, index, request_id, run_id, json.dumps(slot), lab.design_digest(design)),
                )
                if not saved.rowcount:
                    raise lab.TurnConflict("A trial already belongs to another comparison")
        # Validate any previous tab's runs before committing the adoption.
        return _detail(conn, viewer, _group(conn, owner, form.id))


def _group(conn, owner: str, group_id: UUID):
    row = conn.execute(
        "SELECT * FROM comparison_groups WHERE id=? AND owner_id=?", (str(group_id), owner),
    ).fetchone()
    if row is None:
        raise KeyError(str(group_id))
    return row


def _summary(row):
    settings = json.loads(row["settings"])
    if row["kind"] == "sealed":
        settings.setdefault("provider", "openai" if settings.get("model") else None)
    settings.pop("arms", None)
    return {**settings, "id": row["id"], "kind": row["kind"], "created_at": row["created_at"],
            "total": row["total"]}


def list_groups(store: Store, viewer: dict, kind: Kind) -> dict:
    require_admin(viewer)
    with store.reader() as conn:
        rows = conn.execute(
            "SELECT * FROM comparison_groups WHERE owner_id=? AND kind=? "
            "ORDER BY created_at DESC,id DESC", (viewer["id"], kind),
        )
        return {"groups": [_summary(row) for row in rows]}


def get(store: Store, viewer: dict, group_id: UUID) -> dict:
    require_admin(viewer)
    with store.reader() as conn:
        return _detail(conn, viewer, _group(conn, viewer["id"], group_id))


def _detail(conn, viewer, group):
    detail = _summary(group)
    if group["kind"] == "sequential":
        detail.update(arms=[], runs=[])
        members = conn.execute(
            "SELECT m.*,s.state FROM comparison_members m LEFT JOIN sequential_runs s "
            "ON s.id=m.run_id AND s.owner_id=? WHERE m.group_key=? ORDER BY m.position",
            (viewer["id"], group["group_key"]),
        )
        for member in members:
            slot = {**json.loads(member["settings"]), "request_id": member["request_id"]}
            if member["state"]:
                state = json.loads(member["state"])
                design = {k: state[k] for k in ("seed", "checkpoint", "policy", "chance")}
                if lab.design_digest(design) != member["design_digest"]:
                    raise lab.TurnConflict("Saved campaign does not match the comparison")
                slot["id"] = member["run_id"]
                detail["runs"].append(campaign_view(member["run_id"], state))
            detail["arms"].append(slot)
    else:
        detail.update(arms=json.loads(group["settings"])["arms"], slots=[], rows=[])
        members = conn.execute(
            "SELECT m.*,r.state FROM comparison_members m LEFT JOIN runs r ON r.id=m.run_id "
            "WHERE m.group_key=? ORDER BY m.position", (group["group_key"],),
        )
        for member in members:
            detail["slots"].append({**json.loads(member["settings"]),
                                    "request_id": member["request_id"]})
            if member["state"]:
                state = json.loads(member["state"])
                require_access(state, viewer)
                if state.get("trial", {}).get("request_digest") != member["design_digest"]:
                    raise lab.TurnConflict("Saved auction does not match the comparison")
                if state["results"]:
                    detail["rows"].append(trial_result(state))
                elif member["error"]:
                    detail["rows"].append(trial_result(state, member["error"]))
    return detail
