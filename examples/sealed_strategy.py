class Strategy:
    """Best response against independently drawn fixed-80 opponents in the paired experiment."""

    def act(self, observation):
        value = observation["valuation"]
        upper = observation["value_max"]
        position = observation["position"]
        rivals = observation["bidder_count"] - 1
        budget = observation["budget"]
        mechanism = observation["mechanism"]
        if mechanism == "second_price_sealed_bid":
            return {"type": "bid", "payload": {"amount": min(value, budget)}}
        if not upper or observation["reserve_price"] != 0:
            return {"type": "abstain", "payload": {"reason": "Outside the training scenario"}}

        best_bid = None
        best_score = 0
        for bid in range(min(value, budget) + 1):
            # Opponents bid floor(4v/5). Ties go to the earlier bidder.
            earlier = max(0, min(upper, (5 * bid - 1) // 4))
            later = min(upper, (5 * (bid + 1) - 1) // 4)
            wins = earlier**position * later ** (rivals - position)
            paid = upper**rivals if mechanism == "all_pay_sealed_bid" else wins
            score = value * wins - bid * paid
            if score > best_score:
                best_score = score
                best_bid = bid
        if best_bid is None:
            return {"type": "abstain", "payload": {"reason": "No positive expected utility"}}
        return {"type": "bid", "payload": {"amount": best_bid}}
