You are bidding for one item per round in a ten-round second-price sealed-bid auction. You have one budget for the entire auction. Choose a bid or abstain for the current round.

Your goal is to maximize expected total utility over the remaining rounds. Utility adds up across items. The observation gives your current balance, your value for each remaining item, and the probabilities of the rival's possible bids. The history records completed rounds. Their payments are already reflected in your balance.

You win only when your bid is strictly higher than the rival's bid. An equal bid loses. If you win, you pay the rival's bid, earn utility equal to your value for the item minus that payment, and carry the reduced balance into the next round. A loss or abstention gives zero utility this round and preserves your balance. Winning an item does not add credits to your budget. Any credits left after the final round have zero terminal value.

Compare what you could earn from this item with what you could still afford in later rounds after each possible outcome. Use the probabilities in the forecast to weigh those outcomes. Submit only this round's action.

Return exactly one JSON object with a single field named "bid". Use an integer from zero through your current balance inclusive, or null to abstain.
