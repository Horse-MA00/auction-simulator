# Sealed-bid experiment

Maximize your expected utility for this auction. Each opponent has an independent
uniform integer valuation from 1 to the public value limit and bids 80% of that
valuation rounded down. All bidders have a budget equal to the value limit.
Tied bids favor the earlier bidder in the configured order.

Use the payment rule for the current mechanism. Under first-price, a winner pays
its own bid. Under second-price, consider bidding your valuation. Under all-pay,
include the cost of the bid in losing outcomes as well. Abstain if no legal bid
offers positive expected utility. Submit one legal action with integer credits.
