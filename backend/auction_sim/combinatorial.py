"""A sealed package auction with at most one winning bundle per bidder."""

from copy import deepcopy

from .errors import InvalidAction
from .models import Message, PackageBidsPayload
from .sealed import SealedBidMechanism


def winning_packages(
    item_ids: list[str],
    bidder_ids: list[str],
    bids: dict[str, list[dict]],
    reserve: int,
) -> dict[str, dict]:
    """Maximize accepted bid value with disjoint items and XOR choices.

    At each step the occupied-item mask captures everything that limits the
    remaining choices. Among equal totals, prefer serving earlier bidders
    and then their lexicographically earlier packages in configured item order.
    """
    item_index = {item: index for index, item in enumerate(item_ids)}
    minimum_offer = max(1, reserve)
    options = [
        sorted(
            (offer for offer in bids.get(bidder, []) if offer["amount"] >= minimum_offer),
            key=lambda offer: tuple(sorted(item_index[item] for item in offer["item_ids"])),
        )
        for bidder in bidder_ids
    ]
    states: dict[int, tuple[int, tuple[int, ...]]] = {0: (0, ())}
    for packages in options:
        # "Skip" sorts after all this bidder's ranked packages in a tie.
        choices = [
            (sum(1 << item_index[item] for item in offer["item_ids"]), offer["amount"])
            for offer in packages
        ]
        choices.append((0, 0))
        updated: dict[int, tuple[int, tuple[int, ...]]] = {}
        for used, (revenue, ranks) in states.items():
            for rank, (mask, amount) in enumerate(choices):
                if used & mask:
                    continue
                combined = used | mask
                candidate = (revenue + amount, (*ranks, rank))
                incumbent = updated.get(combined)
                if (
                    incumbent is None
                    or candidate[0] > incumbent[0]
                    or (candidate[0] == incumbent[0] and candidate[1] < incumbent[1])
                ):
                    updated[combined] = candidate
        states = updated

    _, best = min(states.values(), key=lambda result: (-result[0], result[1]))
    return {
        bidder: packages[rank]
        for bidder, packages, rank in zip(bidder_ids, options, best, strict=True)
        if rank < len(packages)
    }


class CombinatorialAuction(SealedBidMechanism):
    """A bidder can submit alternatives, with first-price payment for the one accepted."""

    name = "xor_combinatorial"

    def validate_action(self, state: dict, message: Message) -> tuple[str, dict, str]:
        if message.type in {"open", "close", "settle", "abstain"}:
            return super().validate_action(state, message)
        if message.type != "package_bids":
            raise InvalidAction("This auction accepts only package bids or abstention")
        self.validate_turn(state, message)
        if state["status"] != "collecting" or message.sender == "auctioneer":
            raise InvalidAction("Bidder responses are only accepted during collection")

        bidder = next(b for b in state["bidders"] if b["id"] == message.sender)
        item_order = [item["id"] for item in state["items"]]
        payload = PackageBidsPayload.model_validate(message.payload)
        seen: set[frozenset[str]] = set()
        bids = []
        for offer in payload.bids:
            items = frozenset(offer.item_ids)
            if len(items) != len(offer.item_ids) or not items.issubset(item_order):
                raise InvalidAction("A package must contain unique, known item IDs")
            if items in seen:
                raise InvalidAction("A bidder may submit only one bid for each package")
            if offer.amount > bidder["budget"]:
                raise InvalidAction("Package bid exceeds the bidder's available budget")
            seen.add(items)
            bids.append(
                {"item_ids": [item for item in item_order if item in items], "amount": offer.amount}
            )
        return "package_bids_submitted", {"bidder_id": message.sender, "bids": bids}, "private"

    def apply(self, state: dict, kind: str, payload: dict) -> None:
        if kind == "package_bids_submitted":
            bidder = payload["bidder_id"]
            state["responded"].append(bidder)
            state["package_bids"][bidder] = deepcopy(payload["bids"])
            return
        super().apply(state, kind, payload)
        if kind == "auction_opened":
            state["package_bids"] = {}

    def settle(self, state: dict) -> dict:
        bidders = state["bidders"]
        chosen = winning_packages(
            [item["id"] for item in state["items"]],
            [bidder["id"] for bidder in bidders],
            state.get("package_bids", {}),
            state["reserve_price"],
        )
        allocations = []
        outcomes = []
        for bidder in bidders:
            bidder_id = bidder["id"]
            selected = chosen.get(bidder_id)
            items = selected["item_ids"] if selected else []
            payment = selected["amount"] if selected else 0
            value = 0
            if selected is not None:
                item_set = set(items)
                value = next(
                    (
                        entry["amount"]
                        for entry in (bidder.get("bundle_values") or [])
                        if item_set == set(entry["item_ids"])
                    ),
                    0,
                )
                allocations.append({"bidder_id": bidder_id, "item_ids": items.copy()})
            outcomes.append(
                {
                    "bidder_id": bidder_id,
                    "allocated_items": items.copy(),
                    "valuation": value,
                    "bid": payment if selected else None,
                    "payment": payment,
                    "utility": value - payment,
                    "won": selected is not None,
                }
            )
        return {
            "winner_id": None,
            "winning_bid": None,
            "revenue": sum(offer["amount"] for offer in chosen.values()),
            "outcomes": outcomes,
            "allocations": allocations,
        }

    def revenue_visible(self, results: dict, owned: set[str], bidder_ids: list[str]) -> bool:
        return set(bidder_ids) <= owned
