"""Access to shared built-in experiments and owner-scoped uploaded agents."""

from copy import deepcopy

from .engine import public_event, public_view


def can_access(state: dict, viewer: dict | None) -> bool:
    # Archives can contain discontinued run types. Only experiments belong in the lab.
    if state.get("kind", "experiment") != "experiment":
        return False
    # No HTTP route uses None; it is reserved for trusted in-process callers.
    return viewer is None or (
        viewer["role"] == "admin" and state.get("agent_owner", viewer["id"]) == viewer["id"]
    )


def require_access(state: dict, viewer: dict | None):
    if not can_access(state, viewer):
        raise KeyError(state["id"])


def require_admin(viewer: dict | None):
    if viewer is not None and viewer["role"] != "admin":
        raise PermissionError("Administrator access required")


def _project_config(config: dict):
    # Historical experiment snapshots and creation events may contain retired assignments.
    config.pop("kind", None)
    config.pop("agent_owner", None)
    for bidder in config["bidders"]:
        bidder.pop("owner_user_id", None)
    # Markdown runs created before provider selection always used OpenAI.
    if config.get("llm_model"):
        config.setdefault("llm_provider", "openai")


def account_view(state: dict, viewer: dict | None, number: int | None) -> dict:
    require_access(state, viewer)
    view = public_view(state, reveal_sealed_bids=viewer is not None)
    view["experiment_name"] = f"experiment {number}" if number is not None else state["item_name"]
    _project_config(view)
    return view


def experiment_event(event: dict, *, public: bool = False) -> dict:
    view = public_event(event) if public else deepcopy(event)
    if view["type"] == "auction_created":
        _project_config(view["payload"]["config"])
    return view
