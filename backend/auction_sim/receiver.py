"""One receiver serializes both auctioneer control messages and bidder responses."""

import json
import time
from uuid import uuid4

from pydantic import ValidationError

from . import lab
from .access import (
    account_view,
    can_access,
    experiment_event,
    require_access,
    require_admin,
)
from .agents import ScriptedAuctioneer, ScriptedBidder, observe
from .engine import (
    InvalidAction,
    next_actor,
    reduce_event,
    validate_action,
)
from .external_agents import AgentFailure, run_external
from .models import DYNAMIC_MECHANISMS, ExecutionOptions, Message, RunConfig
from .storage import NUMBERED_ITEM_NAMES, Store, timestamp


class Receiver:
    def __init__(self, store: Store):
        self.store = store
        self.bidder = ScriptedBidder()
        self.auctioneer = ScriptedAuctioneer()

    def _view(self, conn, state: dict, viewer: dict | None) -> dict:
        return account_view(state, viewer, self.store.experiment_number(conn, state))

    def create(
        self, config: RunConfig, viewer: dict | None = None, *,
        run_id: str | None = None, trial: dict | None = None,
    ) -> dict:
        saved_config = config.model_dump(exclude_none=True)
        require_admin(viewer)
        run_id = run_id or str(uuid4())
        with self.store.transaction() as conn:
            lab.bind_strategies(conn, saved_config, viewer)
            if trial:
                if viewer is not None:
                    lab.lock_account(conn, viewer["id"])
                    # Baseline trials also belong to the researcher, including
                    # when accessed directly by run ID.
                    saved_config["agent_owner"] = viewer["id"]
                group_key = lab.check_planned_run(conn, run_id, trial["request_digest"])
                if group_key is not None:
                    # Resuming a comparison must give bidders the same item description as before.
                    sibling = conn.execute(
                        "SELECT r.state FROM comparison_members m JOIN runs r ON r.id=m.run_id "
                        "WHERE m.group_key=? ORDER BY m.position LIMIT 1", (group_key,),
                    ).fetchone()
                    if sibling:
                        saved_config["item_name"] = json.loads(sibling["state"])["item_name"]
                saved_config["trial"] = trial
            inserted = conn.execute(
                "INSERT INTO runs(id, created_at, state) VALUES (?, ?, ?) "
                "ON CONFLICT(id) DO NOTHING",
                (run_id, timestamp(), "{}"),
            )
            if not inserted.rowcount:
                existing = self.store.state(conn, run_id)
                require_access(existing, viewer)
                if not trial or existing.get("trial") != trial:
                    raise lab.TurnConflict("The trial request ID is bound to another configuration")
                return self._view(conn, existing, viewer)
            if saved_config["item_name"] in NUMBERED_ITEM_NAMES:
                conn.execute("INSERT INTO experiment_numbers (run_id) VALUES (?)", (run_id,))
            state = self.store.append(
                conn,
                run_id,
                None,
                "auction_created",
                "system",
                {
                    "config": saved_config,
                    "session_id": run_id,
                },
            )
            return self._view(conn, state, viewer)

    def get(self, run_id: str, viewer: dict | None = None) -> dict:
        with self.store.reader() as conn:
            return self._view(conn, self.store.state(conn, run_id), viewer)

    def list_runs(self, viewer: dict | None = None) -> list[dict]:
        with self.store.reader() as conn:
            rows = conn.execute(
                "SELECT r.state, n.number FROM runs r "
                "LEFT JOIN experiment_numbers n ON n.run_id = r.id "
                "ORDER BY r.created_at DESC, r.id DESC"
            )
            visible = []
            for row in rows:
                state = json.loads(row["state"])
                if can_access(state, viewer):
                    visible.append(account_view(state, viewer, row["number"]))
                    if len(visible) == 100:
                        break
            return visible

    def _receive(self, conn, state: dict, raw: dict, actor: str, decision_note=None) -> dict:
        run_id = state["id"]
        # The actor is bound by our runner, never taken on trust from the message sender field.
        canonical = json.dumps(raw, sort_keys=True)
        message_id = raw.get("message_id")
        valid_id = isinstance(message_id, str) and 0 < len(message_id) <= 128
        old = (
            conn.execute(
                "SELECT * FROM messages WHERE run_id = ? AND message_id = ?",
                (run_id, message_id),
            ).fetchone()
            if valid_id
            else None
        )
        if old and old["body"] == canonical and old["actor"] == actor:
            return {
                "accepted": bool(old["accepted"]),
                "duplicate": True,
                "error": old["error"],
                "state": state,
            }
        try:
            if old:
                raise InvalidAction("Message ID was already used for a different action")
            message = Message.model_validate(raw)
            if message.sender != actor:
                raise InvalidAction("Message sender does not match the bound actor")
            kind, payload, visibility = validate_action(state, message)
            state = self.store.append(
                conn, run_id, state, kind, actor, payload, visibility,
                message.message_id, decision_note,
            )
            accepted, error = True, None
        except (ValidationError, InvalidAction) as exc:
            error = (
                str(exc) if isinstance(exc, InvalidAction) else "Invalid message or payload schema"
            )
            state = self.store.append(
                conn,
                run_id,
                state,
                "message_rejected",
                actor,
                {"reason": error, "message": raw},
                "private",
                message_id if valid_id else None,
            )
            accepted = False
        if valid_id and not old:
            conn.execute(
                "INSERT INTO messages(run_id, message_id, actor, body, accepted, error) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, message_id, actor, canonical, int(accepted), error),
            )
        return {
            "accepted": accepted,
            "duplicate": False,
            "error": error,
            "state": state,
        }

    def receive(self, run_id: str, raw: dict, *, actor: str) -> dict:
        """Internal participant boundary; not exposed as an unauthenticated HTTP endpoint."""
        with self.store.transaction() as conn:
            state = self.store.state(conn, run_id)
            require_access(state, None)
            receipt = self._receive(conn, state, raw, actor)
            return {**receipt, "state": self._view(conn, receipt["state"], None)}

    def advance(
        self, run_id: str, viewer: dict | None = None, options: ExecutionOptions | None = None,
    ) -> dict:
        require_admin(viewer)
        options = options or ExecutionOptions()
        with self.store.transaction() as conn:
            state = self.store.state(conn, run_id)
            require_access(state, viewer)
            if options.expected_event_count not in (None, state["event_count"]):
                raise lab.TurnConflict("The run changed. Refresh before advancing again.")
            actor = next_actor(state)
            if actor is None:
                return self._view(conn, state, viewer)
            observation = observe(state, actor)
            seat = next((b for b in state["bidders"] if b["id"] == actor), {})
            if not seat.get("agent_id"):
                agent = self.auctioneer if actor == "auctioneer" else self.bidder
                message = agent.act(observation)
                note = None
                if message._rule_summary:
                    note = {"source": "rule", "text": message._rule_summary}
                receipt = self._receive(conn, state, message.model_dump(), actor, note)
                if not receipt["accepted"]:
                    raise RuntimeError(f"Built-in agent action failed: {receipt['error']}")
                return self._view(conn, receipt["state"], viewer)
            attempt, source = lab.claim(conn, state, seat, options)

        # The claim is durable. Network latency and user code never hold the write lock.
        usage = {}
        started = time.monotonic()
        model = state.get("llm_model") if seat["agent_kind"] == "markdown" else None
        try:
            decision = run_external(
                seat["agent_kind"], source, observation,
                api_key=options.api_key.get_secret_value() if model and options.api_key else None,
                model=model, usage=usage, provider=state.get("llm_provider", "openai"),
            )
        except Exception as exc:
            status = exc.status if isinstance(exc, AgentFailure) else "failed"
            with self.store.transaction() as conn:
                lab.finish(conn, attempt, status, int((time.monotonic() - started) * 1000), usage)
            if isinstance(exc, ValueError):
                raise
            raise InvalidAction("Agent execution failed. You can retry the current turn.") from None

        with self.store.transaction() as conn:
            current = self.store.state(conn, run_id)
            require_access(current, viewer)
            elapsed = int((time.monotonic() - started) * 1000)
            if current["event_count"] != state["event_count"] or next_actor(current) != actor:
                lab.finish(conn, attempt, "superseded", elapsed, usage)
                error = "The agent response arrived after its turn changed"
            elif not lab.finish(conn, attempt, "accepted", elapsed, usage):
                error = "The agent execution claim has expired"
            else:
                envelope = {"type": decision["type"], "payload": decision["payload"],
                            "message_id": attempt, "session_id": run_id, "sender": actor,
                            "round": observation.round}
                note = None
                if decision.get("summary"):
                    note = {"source": "model" if model else "python", "text": decision["summary"]}
                receipt = self._receive(conn, current, envelope, actor, note)
                current = receipt["state"]
                error = receipt["error"]
                if not receipt["accepted"]:
                    conn.execute(
                        "UPDATE agent_attempts SET status='invalid' WHERE id=?", (attempt,)
                    )
            view = self._view(conn, current, viewer)
        if error:
            raise InvalidAction(error)
        return view

    def execute(
        self, run_id: str, viewer: dict | None = None, options: ExecutionOptions | None = None,
    ) -> dict:
        require_admin(viewer)
        initial = self.get(run_id, viewer)
        bidders = len(initial["bidders"])
        mechanism = initial["mechanism"]
        if mechanism in DYNAMIC_MECHANISMS:
            step = initial["price_step"]
            upper = initial["start_price"] if mechanism == "dutch_auction" else initial["max_price"]
            distance = upper - initial["reserve_price"]
            ticks = 1 + (distance + step - 1) // step
            limit = 3 + (ticks + 1) * (bidders + 1)
        else:
            limit = bidders + 3
        for _ in range(limit):
            state = self.advance(run_id, viewer, options)
            if state["status"] == "settled":
                return state
            if options:
                options = options.model_copy(update={"expected_event_count": state["event_count"]})
        raise RuntimeError("Run exceeded the selected mechanism's step bound")

    def events(self, run_id: str, after: int = 0, viewer: dict | None = None) -> list[dict]:
        with self.store.reader() as conn:
            state = self.store.state(conn, run_id)
            require_access(state, viewer)
            return [
                experiment_event(event, public=viewer is None)
                for event in self.store.events(conn, run_id, after)
            ]

    def replay(self, run_id: str, through: int | None = None, viewer: dict | None = None) -> dict:
        with self.store.reader() as conn:
            current = self.store.state(conn, run_id)
            require_access(current, viewer)
            if through is not None and not 1 <= through <= current["event_count"]:
                raise ValueError("Replay position must be between 1 and the final event sequence")
            events = self.store.events(conn, run_id, through=through)
            number = self.store.experiment_number(conn, current)
        state = None
        for event in events:
            state = reduce_event(state, event)
        return account_view(state, viewer, number)

    def export(self, run_id: str, viewer: dict | None = None) -> dict:
        with self.store.reader() as conn:
            state = self.store.state(conn, run_id)
            require_access(state, viewer)
            if state["status"] != "settled":
                raise ValueError("Full audit export is available after settlement")
            return {
                "schema_version": 2,
                "run": self._view(conn, state, viewer),
                **({"agent_attempts": lab.attempts(conn, state)}
                   if state.get("agent_owner") and viewer and viewer["role"] == "admin" else {}),
                "events": [
                    experiment_event(event) for event in self.store.events(conn, run_id)
                ],
            }
