"""Auction mechanisms: legal actions, state transitions, settlement and result disclosure.

Each mechanism is a pure object with no HTTP, database or model-provider calls. The engine
looks one up by the run's configured ``mechanism`` name, so the receiver, store and replay
reducer stay the same when a mechanism is added.
"""

from copy import deepcopy
from typing import ClassVar, get_args

from .models import AbstainPayload, BidPayload, EmptyPayload, MechanismName, Message


class InvalidAction(ValueError):
    """An action is structurally valid but illegal in the current state."""


class SealedBidMechanism:
    """Single-item, single-round sealed-bid auction.

    Lifecycle: ``created`` → (auctioneer opens) → ``collecting`` → every bidder bids or
    abstains → (auctioneer closes) → ``closed`` → (auctioneer settles) → ``settled``.

    Allocation is shared by every sealed-bid format: the highest bid at or above the reserve
    wins, and equal bids are resolved by the configured bidder order. Subclasses define only
    the payment rule and which settlement amounts an ordinary account may see.
    """

    name: ClassVar[str]

    # -- scheduling and validation -------------------------------------------------------

    def next_actor(self, state: dict) -> str | None:
        if state["status"] in {"created", "closed"}:
            return "auctioneer"
        if state["status"] == "collecting":
            for bidder in state["bidders"]:
                if bidder["id"] not in state["responded"]:
                    return bidder["id"]
            return "auctioneer"
        return None

    def validate_action(self, state: dict, message: Message) -> tuple[str, dict, str]:
        """Return ``(event type, event payload, visibility)`` or raise ``InvalidAction``."""
        if message.session_id != state["id"]:
            raise InvalidAction("Message belongs to another session")
        if message.round != state["round"]:
            raise InvalidAction("Stale or unexpected round")
        if state["status"] == "settled":
            raise InvalidAction("Auction is already settled")
        if message.sender != self.next_actor(state):
            raise InvalidAction("Sender is not the next scheduled actor")

        if message.type in {"open", "close", "settle"}:
            EmptyPayload.model_validate(message.payload)
            if message.sender != "auctioneer":
                raise InvalidAction("Only the auctioneer may control the auction")
            if message.type == "open" and state["status"] == "created":
                return "auction_opened", {"reserve_price": state["reserve_price"]}, "public"
            if message.type == "close" and state["status"] == "collecting":
                if len(state["responded"]) != len(state["bidders"]):
                    raise InvalidAction("Cannot close before every bidder responds")
                return "auction_closed", {}, "public"
            if message.type == "settle" and state["status"] == "closed":
                return "auction_settled", {"results": self.settle(state)}, "public"
            raise InvalidAction("Control message is invalid in the current phase")

        if state["status"] != "collecting" or message.sender == "auctioneer":
            raise InvalidAction("Bidder responses are only accepted during collection")
        bidder = next(b for b in state["bidders"] if b["id"] == message.sender)
        if message.type == "bid":
            bid = BidPayload.model_validate(message.payload)
            if bid.amount > bidder["budget"]:
                raise InvalidAction("Bid exceeds the bidder's available budget")
            # The mechanism does not enforce bid <= valuation: later strategies may overbid.
            return "bid_submitted", {"bidder_id": message.sender, "amount": bid.amount}, "private"
        abstention = AbstainPayload.model_validate(message.payload)
        return (
            "bidder_abstained",
            {"bidder_id": message.sender, "reason": abstention.reason},
            "private",
        )

    def apply(self, state: dict, kind: str, payload: dict) -> None:
        """Mutate a copied state for one recorded event after ``auction_created``."""
        if kind == "auction_opened":
            state["status"] = "collecting"
        elif kind in {"bid_submitted", "bidder_abstained"}:
            state["responded"].append(payload["bidder_id"])
            if kind == "bid_submitted":
                state["bids"][payload["bidder_id"]] = payload["amount"]
        elif kind == "auction_closed":
            state["status"] = "closed"
        elif kind == "auction_settled":
            state["status"] = "settled"
            state["results"] = deepcopy(payload["results"])
        elif kind != "message_rejected":
            raise ValueError(f"Unknown event type: {kind}")

    # -- settlement ----------------------------------------------------------------------

    def winner(self, state: dict) -> str | None:
        bids, reserve = state["bids"], state["reserve_price"]
        # Iteration order is the documented tie-break; message arrival time does not decide it.
        eligible = [
            b["id"] for b in state["bidders"] if b["id"] in bids and bids[b["id"]] >= reserve
        ]
        return max(eligible, key=lambda bidder_id: bids[bidder_id], default=None)

    def payments(self, state: dict, winner_id: str | None) -> dict[str, int]:
        """Nonzero payments by bidder ID. Bidders that are absent pay zero."""
        raise NotImplementedError

    def settle(self, state: dict) -> dict:
        winner_id = self.winner(state)
        payments = self.payments(state, winner_id)
        outcomes = []
        for bidder in state["bidders"]:
            won = bidder["id"] == winner_id
            payment = payments.get(bidder["id"], 0)
            outcomes.append(
                {
                    "bidder_id": bidder["id"],
                    "valuation": bidder["valuation"],
                    "bid": state["bids"].get(bidder["id"]),
                    "payment": payment,
                    # u_i = v_i * x_i - p_i; all-pay losers can have negative utility.
                    "utility": (bidder["valuation"] if won else 0) - payment,
                    "won": won,
                }
            )
        return {
            "winner_id": winner_id,
            "winning_bid": state["bids"][winner_id] if winner_id else None,
            "revenue": sum(payments.values()),
            "outcomes": outcomes,
        }

    # -- disclosure ----------------------------------------------------------------------

    def revenue_visible(self, results: dict, owned: set[str], bidder_ids: list[str]) -> bool:
        """Whether seller revenue reveals nothing beyond the viewer's own bidders' data."""
        # Only the winner pays, so revenue is the winner's payment.
        return results["winner_id"] is None or results["winner_id"] in owned

    def results_view(self, results: dict, owned: set[str], bidder_ids: list[str]) -> dict:
        """Settlement as seen by an ordinary account that owns the ``owned`` bidders."""
        view = deepcopy(results)
        view["outcomes"] = [r for r in view["outcomes"] if r["bidder_id"] in owned]
        if view["winner_id"] is not None and view["winner_id"] not in owned:
            view["winning_bid"] = None
        if not self.revenue_visible(results, owned, bidder_ids):
            view["revenue"] = None
        return view


class FirstPriceSealedBid(SealedBidMechanism):
    """The winner pays its own bid; first-price revenue therefore equals the winning bid."""

    name = "first_price_sealed_bid"

    def payments(self, state, winner_id):
        return {winner_id: state["bids"][winner_id]} if winner_id else {}


class SecondPriceSealedBid(SealedBidMechanism):
    """Vickrey auction with a reserve.

    The winner pays the larger of the reserve price and the highest other submitted bid.
    With a tie at the top, the price equals the tied bid. Revenue equals that price, which may
    disclose the runner-up's bid, so it is shown only to the winner's owner.
    """

    name = "second_price_sealed_bid"

    def payments(self, state, winner_id):
        if winner_id is None:
            return {}
        others = [amount for bidder_id, amount in state["bids"].items() if bidder_id != winner_id]
        return {winner_id: max([state["reserve_price"], *others])}


class AllPaySealedBid(SealedBidMechanism):
    """Every submitted bid is paid, whether or not it wins or meets the reserve.

    Abstaining bidders pay zero. If no bid meets the reserve there is no sale, but submitted
    bids are still paid. Revenue is the sum of all bids, so it is shown to an ordinary account
    only when that account owns every bidder.
    """

    name = "all_pay_sealed_bid"

    def payments(self, state, winner_id):
        return {bidder_id: amount for bidder_id, amount in state["bids"].items() if amount}

    def revenue_visible(self, results, owned, bidder_ids):
        return set(bidder_ids) <= owned


MECHANISMS: dict[str, SealedBidMechanism] = {
    mechanism.name: mechanism
    for mechanism in (FirstPriceSealedBid(), SecondPriceSealedBid(), AllPaySealedBid())
}
assert set(MECHANISMS) == set(get_args(MechanismName)), "Mechanism registry and schema differ"


def mechanism_for(state: dict) -> SealedBidMechanism:
    # Runs created before mechanisms were selectable stored the first-price default.
    return MECHANISMS[state.get("mechanism", FirstPriceSealedBid.name)]
