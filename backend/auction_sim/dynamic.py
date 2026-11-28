"""Deterministic public bidding and ascending/descending auction clocks."""

from typing import ClassVar

from .errors import InvalidAction
from .models import BidPayload, EmptyPayload, Message

PUBLIC_DYNAMIC_FIELDS = {
    "auction_opened": ("reserve_price", "current_price", "active_bidders"),
    "bid_raised": ("bidder_id", "amount"),
    "bidder_passed": ("bidder_id",),
    "clock_tick_resolved": (
        "price",
        "next_price",
        "active_bidders",
        "dropped_out",
        "winner_id",
        "winning_price",
    ),
}


def _budget(state: dict, actor: str) -> int:
    return next(bidder["budget"] for bidder in state["bidders"] if bidder["id"] == actor)


class DynamicAuction:
    """Shared setup, turn checks and settlement for single-item open auctions."""

    name: ClassVar[str]

    def next_actor(self, state: dict) -> str | None:
        if state["status"] == "settled":
            return None
        if state["status"] == "collecting" and not state["dynamic"]["finished"]:
            return next(
                (
                    bidder
                    for bidder in state["active_bidders"]
                    if bidder not in state["responded"] and bidder != state["leader_id"]
                ),
                "auctioneer",
            )
        return "auctioneer"

    def _control(self, state: dict) -> str:
        return {"created": "open", "collecting": "close", "closed": "settle"}[state["status"]]

    def observe_fields(self, state: dict, actor: str) -> dict:
        control = None
        if actor == "auctioneer" and self.next_actor(state) == "auctioneer":
            control = self._control(state)
        history = state.get("dynamic", {}).get("history", ())
        return {
            "current_price": state.get("current_price"),
            "minimum_bid": None,
            "active_bidders": tuple(state.get("active_bidders", ())),
            "leader_id": state.get("leader_id"),
            "public_history": tuple(tuple(row) for row in history),
            "control_action": control,
        }

    def validate_action(self, state: dict, message: Message) -> tuple[str, dict, str]:
        if message.session_id != state["id"]:
            raise InvalidAction("Message belongs to another session")
        if message.round != state["round"]:
            raise InvalidAction("Stale or unexpected round")
        if state["status"] == "settled":
            raise InvalidAction("Auction is already settled")
        if message.sender != self.next_actor(state):
            raise InvalidAction("Sender is not the next scheduled actor")
        if message.sender != "auctioneer":
            return self._submit(state, message)
        EmptyPayload.model_validate(message.payload)
        control = self._control(state)
        if message.type != control:
            raise InvalidAction(f"Expected auctioneer action: {control}")
        if control == "open":
            return (
                "auction_opened",
                {
                    "reserve_price": state["reserve_price"],
                    "current_price": state.get("start_price") or state["reserve_price"],
                    "active_bidders": [bidder["id"] for bidder in state["bidders"]],
                },
                "public",
            )
        if control == "close":
            return "auction_closed", {}, "public"
        if control == "settle":
            return "auction_settled", {"results": self.settle(state)}, "public"
        return "clock_tick_resolved", self._resolve_tick(state), "public"

    def apply(self, state: dict, kind: str, payload: dict) -> None:
        if kind == "auction_opened":
            state.update(
                status="collecting",
                current_price=payload["current_price"],
                active_bidders=payload["active_bidders"],
                leader_id=None,
                dynamic={"finished": False, "sale_price": None, "last_price": None, "history": []},
            )
        elif kind == "auction_closed":
            state["status"] = "closed"
        elif kind == "auction_settled":
            state["status"] = "settled"
            state["results"] = payload["results"]
        elif kind != "message_rejected":
            self._apply_action(state, kind, payload)

    def settle(self, state: dict) -> dict:
        winner = state["leader_id"]
        price = state["dynamic"]["sale_price"]
        common_value = None
        if state.get("value_model") == "common_value_average":
            common_value = sum(bidder["signal"] for bidder in state["bidders"]) // 3
        outcomes = []
        for bidder in state["bidders"]:
            won = bidder["id"] == winner
            paid = price if won else 0
            valuation = bidder["valuation"] if common_value is None else common_value
            outcomes.append(
                {
                    "bidder_id": bidder["id"],
                    "valuation": valuation,
                    "bid": state["bids"].get(bidder["id"]),
                    "payment": paid,
                    "utility": valuation - paid if won else 0,
                    "won": won,
                }
            )
        return {
            "winner_id": winner,
            "winning_bid": price,
            "revenue": price or 0,
            "outcomes": outcomes,
        }

    def results_view(self, results: dict, owned: set[str], bidder_ids: list[str]) -> dict:
        return {
            **results,
            "outcomes": [row.copy() for row in results["outcomes"] if row["bidder_id"] in owned],
        }

    @staticmethod
    def public_event_payload(event: dict) -> dict | None:
        if event["visibility"] != "public" or event["type"] not in PUBLIC_DYNAMIC_FIELDS:
            return None
        return {field: event["payload"][field] for field in PUBLIC_DYNAMIC_FIELDS[event["type"]]}


class EnglishAuction(DynamicAuction):
    """Public, bidder-driven price raises. A pass lasts until the next raise."""

    name = "english_auction"

    def _minimum_bid(self, state: dict) -> int | None:
        price = state.get("current_price")
        if price is None:
            return None
        if state["leader_id"] is None:
            return price
        return price + state["price_step"]

    def observe_fields(self, state: dict, actor: str) -> dict:
        return {**super().observe_fields(state, actor), "minimum_bid": self._minimum_bid(state)}

    def _submit(self, state: dict, message: Message) -> tuple[str, dict, str]:
        if message.type == "bid":
            amount = BidPayload.model_validate(message.payload).amount
            if amount < self._minimum_bid(state):
                raise InvalidAction("Raise is below the minimum legal bid")
            if amount > state["max_price"]:
                raise InvalidAction("Raise exceeds the configured maximum price")
            if amount > _budget(state, message.sender):
                raise InvalidAction("Bid exceeds the bidder's available budget")
            return "bid_raised", {"bidder_id": message.sender, "amount": amount}, "public"
        if message.type != "pass":
            raise InvalidAction("English auctions accept only a raise or a pass")
        EmptyPayload.model_validate(message.payload)
        return "bidder_passed", {"bidder_id": message.sender}, "public"

    def _apply_action(self, state: dict, kind: str, payload: dict) -> None:
        bidder = payload["bidder_id"]
        if kind == "bidder_passed":
            state["responded"].append(bidder)
        elif kind == "bid_raised":
            amount = payload["amount"]
            state["bids"][bidder] = amount
            state.update(
                current_price=amount,
                leader_id=bidder,
                responded=[],
                round=state["round"] + 1,
            )
            state["dynamic"]["sale_price"] = amount
        else:
            raise ValueError(f"Unknown English auction event: {kind}")


class ClockAuction(DynamicAuction):
    """Collect every response at a price before publishing the tick outcome."""

    positive: ClassVar[str]
    negative: ClassVar[str]

    def _control(self, state: dict) -> str:
        if state["status"] == "collecting" and not state["dynamic"]["finished"]:
            return "tick"
        return super()._control(state)

    def apply(self, state: dict, kind: str, payload: dict) -> None:
        super().apply(state, kind, payload)
        if kind == "auction_opened":
            state["dynamic"]["responses"] = {}

    def _submit(self, state: dict, message: Message) -> tuple[str, dict, str]:
        if message.type not in (self.positive, self.negative):
            raise InvalidAction(f"Expected {self.positive} or {self.negative} at this price")
        EmptyPayload.model_validate(message.payload)
        if (
            message.type == self.positive
            and _budget(state, message.sender) < state["current_price"]
        ):
            raise InvalidAction("Clock price exceeds the bidder's available budget")
        return (
            "clock_response",
            {"bidder_id": message.sender, "decision": message.type},
            "private",
        )

    def _apply_action(self, state: dict, kind: str, payload: dict) -> None:
        data = state["dynamic"]
        if kind == "clock_response":
            bidder = payload["bidder_id"]
            data["responses"][bidder] = payload["decision"]
            state["responded"].append(bidder)
            return
        if kind != "clock_tick_resolved":
            raise ValueError(f"Unknown clock auction event: {kind}")
        price = payload["price"]
        data["history"].extend([bidder, price] for bidder in payload["dropped_out"])
        winner = payload["winner_id"]
        state["active_bidders"] = payload["active_bidders"]
        data["responses"] = {}
        state["responded"] = []
        if payload["next_price"] is None:
            data["finished"] = True
            data["sale_price"] = payload["winning_price"]
            state["leader_id"] = winner
            if winner is not None:
                state["bids"][winner] = payload["winning_price"]
        else:
            data["last_price"] = price
            state["current_price"] = payload["next_price"]
            state["round"] += 1

    def _resolve_tick(self, state: dict) -> dict:
        price = state["current_price"]
        active = state["active_bidders"]
        responses = state["dynamic"]["responses"]
        positive = [bidder for bidder in active if responses[bidder] == self.positive]
        next_price, remaining, dropped, winner, winning_price = self._at_price(
            state, price, active, positive
        )
        return {
            "price": price,
            "next_price": next_price,
            "active_bidders": remaining,
            "dropped_out": dropped,
            "winner_id": winner,
            "winning_price": winning_price,
        }


class DutchAuction(ClockAuction):
    """Descending clock that evaluates the floor and breaks simultaneous ties by bidder order."""

    name = "dutch_auction"
    positive = "accept"
    negative = "wait"

    def _at_price(self, state, price, active, positive):
        if positive:
            return None, active, [], positive[0], price
        reserve = state["reserve_price"]
        next_price = max(reserve, price - state["price_step"]) if price > reserve else None
        return next_price, active, [], None, None


class JapaneseAuction(ClockAuction):
    """Ascending clock with irrevocable exits and public exit prices."""

    name = "japanese_auction"
    positive = "stay"
    negative = "drop_out"

    def _at_price(self, state, price, active, positive):
        dropped = [bidder for bidder in active if bidder not in positive]
        if not positive:
            previous = state["dynamic"]["last_price"]
            winner = active[0] if previous is not None else None
            return None, positive, dropped, winner, previous
        if len(positive) == 1 or price == state["max_price"]:
            return None, positive, dropped, positive[0], price
        next_price = min(state["max_price"], price + state["price_step"])
        return next_price, positive, dropped, None, None
