"""Private, immutable bidder strategies and recorded external decision attempts."""

import hashlib
import json
import time
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from .access import require_access
from .errors import InvalidAction
from .external_agents import provider_name, validate_provider_key, validate_source
from .models import ExecutionOptions, ProviderName, StrategyUpload
from .storage import timestamp

PUBLIC_COLUMNS = "id, name, kind, version, sha256, created_at"
DEFAULT_MODEL = "gpt-5.4-mini-2026-03-17"
DEFAULT_MODELS = {"openai": DEFAULT_MODEL, "openrouter": "openai/gpt-4o-mini"}
# Both runtimes have a shorter deadline. After worker loss the same turn can be retried.
LEASE_SECONDS = 120
# Every library starts with this Agent Markdown so an LLM bidder is available without an upload.
STARTER_NAME = "Sealed-bid LLM bidder"
STARTER_SOURCE = Path(__file__).with_name("starter-agent.md").read_text(encoding="utf-8")
STARTER_SHA256 = hashlib.sha256(STARTER_SOURCE.encode()).hexdigest()


class TurnConflict(ValueError):
    pass


def selected_model(provider: ProviderName, model: str | None) -> str:
    if model is None:
        return DEFAULT_MODELS[provider]
    if provider == "openrouter" and "/" not in model:
        raise ValueError("Enter a full OpenRouter model ID, such as openai/gpt-4o-mini")
    if provider == "openai" and "/" in model:
        raise ValueError("Choose OpenRouter for a provider/model ID, or enter an OpenAI model ID")
    return model


def scoped_id(kind: str, owner: str, request_id) -> str:
    return str(uuid5(NAMESPACE_URL, f"auctionlab/{kind}/{owner}/{request_id}"))


def design_digest(fields: dict) -> str:
    # Omission and explicit OpenAI must still match the hashes of existing comparison plans.
    if "provider" in fields and fields["provider"] in (None, "openai"):
        fields = {key: value for key, value in fields.items() if key != "provider"}
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def lock_account(conn, owner: str):
    # SQLite already serializes writes. On PostgreSQL the same account row protects
    # strategy version allocation, comparison registration and run creation.
    if conn.dialect == "postgresql":
        conn.execute("SELECT id FROM users WHERE id=? FOR UPDATE", (owner,)).fetchone()


def check_planned_run(conn, run_id: str, digest: str) -> str | None:
    slot = conn.execute(
        "SELECT design_digest,group_key FROM comparison_members WHERE run_id=?", (run_id,),
    ).fetchone()
    if slot and slot["design_digest"] != digest:
        raise TurnConflict("This request ID is reserved for a different comparison trial")
    return slot["group_key"] if slot else None


def _insert_strategy(conn, owner, name, kind, version, source, digest) -> dict:
    asset_id = uuid4().hex
    created = timestamp()
    conn.execute(
        "INSERT INTO lab_strategies(id,name,kind,version,sha256,created_at,owner_id,source) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (asset_id, name, kind, version, digest, created, owner, source),
    )
    return {
        "id": asset_id, "name": name, "kind": kind, "version": version,
        "sha256": digest, "created_at": created,
    }


def _missing_starter_name(conn, owner: str) -> str | None:
    """Find a free Markdown history, or return None if a candidate already has the starter."""
    name = STARTER_NAME
    number = 0
    while True:
        has_starter = conn.execute(
            "SELECT MAX(CASE WHEN sha256=? THEN 1 ELSE 0 END) AS has_starter "
            "FROM lab_strategies WHERE owner_id=? AND kind='markdown' AND name=?",
            (STARTER_SHA256, owner, name),
        ).fetchone()["has_starter"]
        if has_starter is None:
            return name
        if has_starter:
            return None
        # This history belongs to the user. Preserve its latest version and all run pins.
        number += 1
        suffix = "built-in" if number == 1 else f"built-in {number}"
        name = f"{STARTER_NAME} ({suffix})"


def ensure_starter(store, owner: str):
    with store.reader() as conn:
        if _missing_starter_name(conn, owner) is None:
            return
    with store.transaction() as conn:
        lock_account(conn, owner)
        name = _missing_starter_name(conn, owner)
        if name is not None:
            _insert_strategy(conn, owner, name, "markdown", 1, STARTER_SOURCE, STARTER_SHA256)


def strategies(store, owner: str) -> list[dict]:
    ensure_starter(store, owner)
    with store.reader() as conn:
        rows = conn.execute(
            f"SELECT {PUBLIC_COLUMNS} FROM lab_strategies WHERE owner_id=? "
            "ORDER BY name, kind, version DESC",
            (owner,),
        )
        return [dict(row) for row in rows]


def strategy_source(store, owner: str, asset_id: str) -> dict:
    """Return one stored version with its exact text. Other accounts see a missing strategy."""
    with store.reader() as conn:
        row = conn.execute(
            f"SELECT {PUBLIC_COLUMNS}, source FROM lab_strategies WHERE owner_id=? AND id=?",
            (owner, asset_id),
        ).fetchone()
    if row is None:
        raise LookupError("Strategy not found")
    return dict(row)


def upload(store, owner: str, form: StrategyUpload) -> dict:
    name = form.name.strip()
    if not name:
        raise ValueError("Enter a strategy name")
    validate_source(form.kind, form.source)
    digest = hashlib.sha256(form.source.encode()).hexdigest()
    with store.transaction() as conn:
        lock_account(conn, owner)
        previous = conn.execute(
            f"SELECT {PUBLIC_COLUMNS} FROM lab_strategies WHERE owner_id=? AND name=? "
            "AND kind=? ORDER BY version DESC LIMIT 1",
            (owner, name, form.kind),
        ).fetchone()
        if previous is None and name == STARTER_NAME and form.kind == "markdown":
            previous = _insert_strategy(
                conn, owner, name, "markdown", 1, STARTER_SOURCE, STARTER_SHA256,
            )
        if previous and previous["sha256"] == digest:
            return dict(previous)
        version = previous["version"] + 1 if previous else 1
        return _insert_strategy(conn, owner, name, form.kind, version, form.source, digest)


def bind_strategies(conn, config: dict, viewer: dict | None):
    has_model = False
    for seat in config["bidders"]:
        if not seat.get("agent_id"):
            continue
        if viewer is None or viewer["role"] != "admin":
            raise PermissionError("Uploaded agents require an administrator experiment")
        row = conn.execute(
            f"SELECT {PUBLIC_COLUMNS} FROM lab_strategies WHERE owner_id=? AND id=?",
            (viewer["id"], seat["agent_id"]),
        ).fetchone()
        if not row:
            raise ValueError("Choose an uploaded strategy from your own library")
        seat.update(
            agent_kind=row["kind"],
            agent_name=row["name"],
            agent_version=row["version"],
            agent_sha256=row["sha256"],
        )
        config["agent_owner"] = viewer["id"]
        if row["kind"] == "markdown":
            has_model = True
    if has_model:
        provider = config.setdefault("llm_provider", "openai")
        config["llm_model"] = selected_model(provider, config.get("llm_model"))
        config.setdefault("max_llm_calls", 25)
    elif {"llm_provider", "llm_model", "max_llm_calls"} & config.keys():
        raise ValueError("Model settings require a Markdown bidder")


def claim(conn, state: dict, seat: dict, options: ExecutionOptions) -> tuple[str, str]:
    started_ns = time.time_ns()
    now = started_ns // 1_000_000_000
    run_id = state["id"]
    conn.execute(
        "UPDATE agent_attempts SET status='expired' WHERE run_id=? AND status='running' "
        "AND started<=?",
        (run_id, now - LEASE_SECONDS),
    )
    if conn.execute(
        "SELECT id FROM agent_attempts WHERE run_id=? AND status='running'",
        (run_id,),
    ).fetchone():
        raise TurnConflict("An agent is already acting. Refresh the run before retrying.")
    model = None
    if seat["agent_kind"] == "markdown":
        provider = state.get("llm_provider", "openai")
        key = options.api_key.get_secret_value() if options.api_key else None
        validate_provider_key(provider, key)
        model = state["llm_model"]
        if options.model is not None and model != options.model:
            raise InvalidAction("The selected model must match the run configuration")
        calls = conn.execute(
            "SELECT COUNT(*) AS n FROM agent_attempts WHERE run_id=? AND model IS NOT NULL",
            (run_id,),
        ).fetchone()["n"]
        if calls >= state["max_llm_calls"]:
            raise InvalidAction(f"This run has reached its {provider_name(provider)} call limit")
    source = conn.execute(
        "SELECT source FROM lab_strategies WHERE id=? AND owner_id=?",
        (seat["agent_id"], state["agent_owner"]),
    ).fetchone()["source"]
    # IDs order retries within the same timestamp second and retain a random suffix.
    attempt = f"{started_ns:016x}{uuid4().hex[:16]}"
    conn.execute(
        "INSERT INTO agent_attempts(id,run_id,actor,round,revision,agent_id,model,started,status) "
        "VALUES(?,?,?,?,?,?,?,?,'running')",
        (
            attempt,
            run_id,
            seat["id"],
            state["round"],
            state["event_count"],
            seat["agent_id"],
            model,
            now,
        ),
    )
    return attempt, source


def finish(conn, attempt: str, status: str, elapsed: int, usage: dict):
    return conn.execute(
        "UPDATE agent_attempts SET status=?,duration_ms=?,input_tokens=?,output_tokens=? "
        "WHERE id=? AND status='running'",
        (status, elapsed, usage.get("input_tokens"), usage.get("output_tokens"), attempt),
    ).rowcount


def _attempt_rows(rows, state: dict) -> list[dict]:
    # Every model attempt shares the provider pinned in the run creation event.
    provider = state.get("llm_provider", "openai")
    return [{**row, "provider": provider if row["model"] else None} for row in rows]


def attempts(conn, state: dict) -> list[dict]:
    rows = conn.execute(
        "SELECT actor,round,revision,agent_id,model,started,status,duration_ms,input_tokens,"
        "output_tokens FROM agent_attempts WHERE run_id=? ORDER BY revision,started,id",
        (state["id"],),
    )
    return _attempt_rows(rows, state)


def attempt_summary(store, run_id: str, viewer: dict) -> dict:
    with store.reader() as conn:
        state = store.state(conn, run_id)
        require_access(state, viewer)
        if state.get("agent_owner") != viewer["id"]:
            raise KeyError(run_id)
        counts = conn.execute(
            "SELECT COUNT(*) AS total, COUNT(model) AS calls_used "
            "FROM agent_attempts WHERE run_id=?",
            (run_id,),
        ).fetchone()
        rows = conn.execute(
            "SELECT id,actor,round,status,model,duration_ms,input_tokens,output_tokens "
            "FROM agent_attempts WHERE run_id=? "
            "ORDER BY revision DESC, started DESC, id DESC LIMIT 20",
            (run_id,),
        )
        limit = state.get("max_llm_calls")
        return {
            "total": counts["total"],
            "provider": state.get("llm_provider", "openai") if state.get("llm_model") else None,
            "model": state.get("llm_model"),
            "calls_used": counts["calls_used"],
            "max_calls": limit,
            "calls_remaining": limit - counts["calls_used"] if limit is not None else None,
            "attempts": _attempt_rows(rows, state),
        }
