"""One receiver serializes both auctioneer control messages and bidder responses."""

import json
from uuid import uuid4

from pydantic import ValidationError

from .access import (
    account_event,
    account_view,
    can_access,
    owned_bidders,
    require_access,
    require_admin,
)
from .agents import ScriptedAuctioneer, ScriptedBidder, observe
from .engine import (
    InvalidAction,
    next_actor,
    public_view,
    reduce_event,
    validate_action,
)
from .models import DYNAMIC_MECHANISMS, BidderAction, Message, RunConfig
from .storage import Store, timestamp


class Receiver:
    def __init__(self, store: Store):
        self.store = store
        self.bidder = ScriptedBidder()
        self.auctioneer = ScriptedAuctioneer()

    def create(
        self, config: RunConfig, viewer: dict | None = None, *, hosted: bool = False
    ) -> dict:
        saved_config = config.model_dump(exclude_none=True)
        if hosted:
            if viewer is None or viewer["role"] != "auctioneer":
                raise PermissionError("Auctioneer access required")
            saved_config.update(kind="hosted", host_id=viewer["id"])
        else:
            require_admin(viewer)
        run_id = str(uuid4())
        with self.store.transaction() as conn:
            conn.execute(
                "INSERT INTO runs(id, created_at, state) VALUES (?, ?, ?)",
                (run_id, timestamp(), "{}"),
            )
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
            return account_view(state, viewer)

    def get(self, run_id: str, viewer: dict | None = None) -> dict:
        with self.store.reader() as conn:
            return account_view(self.store.state(conn, run_id), viewer)

    def list_runs(self, viewer: dict | None = None) -> list[dict]:
        with self.store.reader() as conn:
            rows = conn.execute("SELECT state FROM runs ORDER BY created_at DESC")
            visible = []
            for row in rows:
                state = json.loads(row["state"])
                if can_access(state, viewer):
                    visible.append(account_view(state, viewer))
                    if len(visible) == 100:
                        break
            return visible

    def _receive(self, conn, run_id: str, raw: dict, actor: str) -> dict:
        state = self.store.state(conn, run_id)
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
                "state": public_view(state),
            }
        try:
            if old:
                raise InvalidAction("Message ID was already used for a different action")
            message = Message.model_validate(raw)
            if message.sender != actor:
                raise InvalidAction("Message sender does not match the bound actor")
            kind, payload, visibility = validate_action(state, message)
            state = self.store.append(
                conn, run_id, state, kind, actor, payload, visibility, message.message_id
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
            "state": public_view(state),
        }

    def receive(self, run_id: str, raw: dict, *, actor: str) -> dict:
        """Internal participant boundary; not exposed as an unauthenticated HTTP endpoint."""
        with self.store.transaction() as conn:
            return self._receive(conn, run_id, raw, actor)

    def advance(self, run_id: str, viewer: dict | None = None) -> dict:
        if viewer is not None and viewer["role"] not in {"admin", "auctioneer"}:
            raise PermissionError("Auction operator access required")
        # Choosing the actor, processing its message and updating the log are atomic.
        with self.store.transaction() as conn:
            state = self.store.state(conn, run_id)
            require_access(state, viewer)
            actor = next_actor(state)
            if actor is None:
                return account_view(state, viewer)
            if state.get("kind") == "hosted" and actor != "auctioneer":
                raise InvalidAction("Waiting for the assigned bidder to act")
            agent = self.auctioneer if actor == "auctioneer" else self.bidder
            message = agent.act(observe(state, actor))
            receipt = self._receive(conn, run_id, message.model_dump(), actor)
            if not receipt["accepted"]:
                raise RuntimeError(f"Built-in agent returned an invalid action: {receipt['error']}")
            return account_view(self.store.state(conn, run_id), viewer)

    def bidder_action(self, run_id: str, action: BidderAction, viewer: dict) -> dict:
        if viewer["role"] != "user":
            raise PermissionError("Bidder access required")
        with self.store.transaction() as conn:
            state = self.store.state(conn, run_id)
            require_access(state, viewer)
            if state.get("kind") != "hosted":
                raise PermissionError("Experiment bidders are controlled by their strategies")
            if action.bidder_id not in owned_bidders(state, viewer):
                raise PermissionError("This bidder is assigned to a different account")
            message = Message(
                message_id=f"human:{action.bidder_id}:{action.action_id}",
                session_id=run_id,
                sender=action.bidder_id,
                round=action.round,
                type=action.type,
                payload=action.payload,
            )
            receipt = self._receive(conn, run_id, message.model_dump(), action.bidder_id)
            view = account_view(self.store.state(conn, run_id), viewer)
        if not receipt["accepted"]:
            raise InvalidAction(receipt["error"])
        return view

    def execute(self, run_id: str, viewer: dict | None = None) -> dict:
        require_admin(viewer)
        initial = self.get(run_id, viewer)
        if initial.get("kind") == "hosted":
            raise PermissionError("Hosted auctions require their assigned bidders to act")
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
            state = self.advance(run_id, viewer)
            if state["status"] == "settled":
                return state
        raise RuntimeError("Run exceeded the selected mechanism's step bound")

    def events(self, run_id: str, after: int = 0, viewer: dict | None = None) -> list[dict]:
        with self.store.reader() as conn:
            state = self.store.state(conn, run_id)
            require_access(state, viewer)
            return [account_event(e, state, viewer) for e in self.store.events(conn, run_id, after)]

    def replay(self, run_id: str, through: int | None = None, viewer: dict | None = None) -> dict:
        with self.store.reader() as conn:
            current = self.store.state(conn, run_id)
            require_access(current, viewer)
            if through is not None and not 1 <= through <= current["event_count"]:
                raise ValueError("Replay position must be between 1 and the final event sequence")
            events = self.store.events(conn, run_id, through=through)
        state = None
        for event in events:
            state = reduce_event(state, event)
        return account_view(state, viewer)

    def export(self, run_id: str, viewer: dict | None = None) -> dict:
        with self.store.reader() as conn:
            state = self.store.state(conn, run_id)
            require_access(state, viewer)
            if state["status"] != "settled":
                raise ValueError("Full audit export is available after settlement")
            return {
                "schema_version": 2,
                "run": account_view(state, viewer),
                "events": [
                    account_event(e, state, viewer) if viewer is not None else e
                    for e in self.store.events(conn, run_id)
                ],
            }
