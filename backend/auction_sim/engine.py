"""Mechanism-independent rule entry points and event reducer.

No HTTP, database or model-provider calls. The rules for each auction format live in
``mechanisms.py``; these functions dispatch on the run's configured mechanism.
"""

from copy import deepcopy

from .mechanisms import InvalidAction, mechanism_for
from .models import DYNAMIC_MECHANISMS, Message

__all__ = [
    "InvalidAction",
    "next_actor",
    "public_event",
    "public_view",
    "reduce_event",
    "settle",
    "validate_action",
]


def next_actor(state: dict) -> str | None:
    return mechanism_for(state).next_actor(state)


def settle(state: dict) -> dict:
    return mechanism_for(state).settle(state)


def validate_action(state: dict, message: Message) -> tuple[str, dict, str]:
    return mechanism_for(state).validate_action(state, message)


def reduce_event(state: dict | None, event: dict) -> dict:
    """Reconstruct state using only the event prefix, never a future database snapshot."""
    kind, payload = event["type"], event["payload"]
    if kind == "auction_created":
        state = {
            **deepcopy(payload["config"]),
            "id": payload["session_id"],
            "status": "created",
            "round": 1,
            "responded": [],
            "bids": {},
            "results": None,
            "created_at": event["created_at"],
            "updated_at": event["created_at"],
            "event_count": 0,
        }
    elif state is None:
        raise ValueError("Event stream must start with auction_created")
    else:
        state = deepcopy(state)
        mechanism_for(state).apply(state, kind, payload)
    state["event_count"] = event["seq"]
    state["updated_at"] = event["created_at"]
    state.setdefault("mechanism", "first_price_sealed_bid")
    return state


def public_view(state: dict, *, reveal_sealed_bids: bool = False) -> dict:
    view = deepcopy(state)
    view.pop("dynamic", None)
    is_sealed = state.get("mechanism") not in DYNAMIC_MECHANISMS
    if is_sealed and view["status"] != "settled" and not reveal_sealed_bids:
        view["bids"] = None
        if "package_bids" in view:
            view["package_bids"] = None
    view.setdefault("mechanism", "first_price_sealed_bid")
    view["next_actor"] = next_actor(state)
    return view


def public_event(event: dict) -> dict:
    view = deepcopy(event)
    view.pop("decision_note", None)
    if view["visibility"] == "private":
        view["payload"] = {"bidder_id": view["actor"], "redacted": True}
    return view
