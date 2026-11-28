"""Registry of auction rules used by both live execution and replay."""

from typing import get_args

from .combinatorial import CombinatorialAuction
from .dynamic import DutchAuction, DynamicAuction, EnglishAuction, JapaneseAuction
from .errors import InvalidAction
from .models import MechanismName
from .sealed import (
    AllPaySealedBid,
    FirstPriceSealedBid,
    SealedBidMechanism,
    SecondPriceSealedBid,
)

__all__ = ["MECHANISMS", "InvalidAction", "mechanism_for"]

MECHANISMS: dict[str, SealedBidMechanism | DynamicAuction] = {
    rule.name: rule
    for rule in (
        FirstPriceSealedBid(),
        SecondPriceSealedBid(),
        AllPaySealedBid(),
        EnglishAuction(),
        DutchAuction(),
        JapaneseAuction(),
        CombinatorialAuction(),
    )
}
assert set(MECHANISMS) == set(get_args(MechanismName)), "Mechanism registry and schema differ"


def mechanism_for(state: dict) -> SealedBidMechanism | DynamicAuction:
    return MECHANISMS[state.get("mechanism", FirstPriceSealedBid.name)]
