# Auction experiment data

These UTF-8 CSV files record decisions and settlements from two simulator experiments. All amounts are in simulation credits. `aster`, `birch` and `cedar` are synthetic bidders.

| Experiment | Unit | Available / planned |
| --- | --- | ---: |
| Four-model round-nine checkpoint | Bid in one prompt, block and probability condition | 200 / 200 |
| Post-bid explanation, v2 only | Separate response about a previously submitted bid | 86 / 100 |
| Four-model sealed-bid auctions | Settled episode | 117 / 120 |
| Four-model clock and package auctions | Settled episode | 74 / 80 |
| Sequential campaigns, seed 11 | Completed model trajectory | 11 / 16 |
| Sequential campaigns, seed 11 | Completed programmed trajectory | 12 / 12 |
| Programmed sealed-bid controls, seed 2601 | Settled auction | 12,024 / 12,024 |

## Reproduce the summaries

From the repository root, run the following with Python 3.11 or later. It reads the committed CSVs, recalculates checkpoint regret and paired control utility effects, checks auction gaps and reconciles the available model records against the coverage table. All three derived tables use only the Python standard library.

```sh
python3 -m experiments.analyze_public_results --output output/public-analysis
```

The command writes `checkpoint-scores.csv` (buy and optimal-action counts by model, prompt and probability), `auction-scores.csv` (available-case and four-model common-case scores per mechanism) and `control-gains.csv` (paired utility effects and intervals). Omit `--output` to print the headline counts without writing files. The saved model decisions are the inputs for the offline analysis. [Analysis code](../experiments/analyze_public_results.py)

To regenerate the programmed controls through the simulator, choose a **new** output directory and run the following after installing the project's locked dependencies. The extractor produces `outcomes.csv` and `paired_effects.csv` (published here as `paired-effects.csv`). Compare parsed CSV values, since the public copies use LF line endings.

```sh
uv sync --frozen
uv run python -m experiments.sealed_bid output/reproduced-controls --samples 1002 --seed 2601
uv run python -m experiments.sealed_bid_effects output/reproduced-controls
```

## Four-model study

The November 2026 study used the following requested model IDs. Each decision and post-bid explanation had a 4,096-token output cap, temperature 0 and a JSON-object response format. Sonnet and Gemini v2 checkpoint bids and explanations came from a preceding run with the same inputs and actual token cap. They appear once in this dataset. [Study settings](../experiments/unified_client.py) · [Provider settings](../experiments/router_client.py)

| `model` in CSV | Inference service | Requested reasoning setting |
| --- | --- | --- |
| `deepseek/deepseek-flash` | Official DeepSeek API, model field `deepseek-flash` | Thinking disabled |
| `anthropic/claude-sonnet-4.5` | OpenRouter | None, excluded from response |
| `openai/gpt-4o-2024-11-20` | OpenRouter | Provider default |
| `google/gemini-3.1-pro-preview` | OpenRouter | Low, excluded from response |

### Round-nine checkpoint

[checkpoint-decisions.csv](unified-4096/checkpoint-decisions.csv) contains one validated decision per `model`, `prompt` and `order`. Each model received the same five blocks for each prompt. Each block contained all five final-round low-price probabilities, shuffled with seed 2601. These are repeated decisions on five conditions. The 25 rows per prompt share the same simulated history. [Prompt construction and v1 wording](../backend/auction_sim/sequential_api.py) · [V2 wording](../backend/auction_sim/sequential-bid-v2.md)

At the common checkpoint the budget is 100, the current item value is 80, and the rival bids 50. A bid above 50 buys at 50 for a gain of 30 and leaves 50. Saving allows the bidder to win the final item worth 120 when the rival bids 70. The other possible rival bid, 110, exceeds the available budget. With optimal final-round bidding, saving earns 50 times the probability of the low price. Either action is optimal at 60%.

| Column(s) | Meaning |
| --- | --- |
| `model`, `prompt` | Model identifier above and sequential prompt version (`v1` or `v2`). |
| `order`, `block` | One-based presentation order (1–25) and repetition block (1–5) within model and version. |
| `low_price_probability_percent`, `token_cap` | Chance that the final rival bid is 70, in percent, and maximum completion length. |
| `bid`, `action` | Submitted integer or `abstain`. A bid over 50 means `buy`. A lower bid, tied bid or abstention means `save`. |
| `buy_ev`, `save_ev` | Expected remaining utility of the two actions, assuming optimal continuation. |
| `expected_utility`, `optimal_expected_utility`, `expected_regret` | Expected utility of the chosen action, maximum of the two action values, and their difference (optimum minus chosen). |
| `post_hoc_summary` | Verbatim validated explanation from a separate request after locking the v2 bid. A blank means no explanation was requested (all 100 v1 bids) or the submitted explanation failed validation (14 Sonnet v2 bids). Statements, including arithmetic errors, are model outputs. |

### Auctions

[auction-outcomes.csv](unified-4096/auction-outcomes.csv) contains one settled episode per `model`, `mechanism` and one-based `case`. For each model the design includes ten cases in each of three sealed mechanisms and five in each of four other mechanisms. A missing model–mechanism–case row denotes an unscored episode. It contributes to coverage and receives no utility or optimality score.

| Column(s) | Meaning |
| --- | --- |
| `model`, `mechanism`, `case` | Model ID, auction format and design index within that format. All four models were assigned the same cases. For sealed formats, case 1–10 corresponds to scenario 000001–000010 in the programmed controls. |
| `focal_actions_json` | JSON list of validated focal actions in turn order. Each action contains its type and payload, including bid amounts, package bids or abstention text as applicable. |
| `realised_utility` | Focal bidder's utility in this specific settlement. |
| `benchmark_basis` | Sealed auctions average over both rival valuations. Clock and package auctions use the realised fixed-rival scenario. |
| `evaluated_utility`, `best_response_utility`, `utility_gap` | Focal action utility and maximum attainable utility on the indicated basis, followed by optimum minus attained. A zero gap identifies an optimal action or sequence. |

For the sealed score, both rivals use Fixed 80% and independently draw integer valuations from 1–1,500. The expected score averages over 2,250,000 rival profiles, with ties resolved by bidder order. A realised win or loss in the sampled profile can differ from the expected result. The English, Dutch and Japanese cases have two bidders with an announced rival threshold. The XOR cases use mutually exclusive package bids. [Sealed scoring](../experiments/pilot_regret.py) · [Clock cases](../experiments/clock_study.py) · [XOR cases](../experiments/xor_study.py)

| Mechanism | Settled / planned | Case IDs present for every model |
| --- | ---: | --- |
| First-price sealed bid | 39 / 40 | 1–8, 10 |
| Second-price sealed bid | 40 / 40 | 1–10 |
| All-pay sealed bid | 38 / 40 | 2, 4–10 |
| English | 19 / 20 | 2–5 |
| Dutch | 20 / 20 | 1–5 |
| Japanese | 20 / 20 | 1–5 |
| XOR combinatorial | 15 / 20 | None |

Sonnet's nine unscored episodes failed action validation. The other three models settled all 50 episodes each. A four-model comparison within a mechanism uses the intersection of its case IDs. XOR supports available-case comparisons among the other three models.

### Sequential campaigns

[campaign-outcomes.csv](unified-4096/campaign-outcomes.csv) records completed paths under the v1 prompt for models and the same simulated environment for programmed controls. Four configurations cross two starts with two low-price probabilities, all with seed 11. The checkpoint start inherits eight rounds of Fixed 80% bids. The full start has each policy act from round one with 500 credits. The paired final-round draw is the low price at 80% and the high price at 40%. This is one draw per condition. [Sequential rules and policies](../backend/auction_sim/sequential.py)

| Column(s) | Meaning |
| --- | --- |
| `model`, `checkpoint`, `chance`, `seed` | Model ID or programmed policy, start flag, probability of the low final price in percent, and terminal draw seed. Together they identify a trajectory. |
| `status`, `valid_decisions`, `expected_decisions` | Settlement status and counts of valid and planned policy decisions, excluding inherited actions. Checkpoint starts have two decisions, full starts ten. |
| `round9_balance`, `round9_bid`, `round9_status` | Balance before round nine, focal bid, and action status. A blank bid with status `valid` denotes abstention. |
| `realized_total_utility`, `final_balance` | Utility over all ten rounds, including inherited rounds on checkpoint starts, and credits remaining after settlement. |

All four paths completed for Sonnet and Gemini. DeepSeek's 80% checkpoint path and all four GPT-4o paths failed bid validation. Completed programmed paths comprise four each for `fixed_80` (80% of value), `pacing` (adjustment based on spending and budget) and `dp` (dynamic programming).

### Coverage

[coverage.csv](unified-4096/coverage.csv) contains one row per `model` and `phase`. The phases count 25 v1 bids, 25 v2 bids, 25 v2 explanations, 30 sealed episodes, 20 other auction episodes and four campaigns per model. `planned` counts assigned units, `valid` counts validated bids or notes or fully settled episodes or paths, and `unscored = planned − valid`. `skipped` is the subset of unscored units skipped before dispatch and is zero throughout this release.

## Programmed sealed-bid controls

The simulator drew 1,002 independent three-bidder valuation profiles, uniformly over integers 1–1,500, with seed 2601. The bidder order rotates across scenarios and breaks top-bid ties. All budgets are 1,500 and the reserve is zero. Every scenario runs under each of the three sealed mechanisms and each of the four arms, yielding 1,002 × 3 × 4 = 12,024 settlements. [Simulator driver](../experiments/sealed_bid.py) · [Settlement checks and paired-effects calculation](../experiments/sealed_bid_effects.py)

| Arm | Focal bidder (`aster`) | Rivals (`birch`, `cedar`) |
| --- | --- | --- |
| `fixed_80` | Floor of 80% of value | Fixed 80% |
| `equilibrium` | Mechanism-specific symmetric equilibrium formula rounded down | Fixed 80% |
| `best_response` | Discrete expected-utility best response to Fixed 80% | Fixed 80% |
| `all_equilibrium` | Mechanism-specific equilibrium formula | Same formula |

- [scenarios.csv](sealed-bid-controls/scenarios.csv) has one row per six-digit `scenario`. `seed` and `value_max` give the random seed and upper valuation bound. `bidder_order` lists tie priority from highest to lowest, separated by slashes. `aster`, `birch` and `cedar` contain their valuations.
- [outcomes.csv](sealed-bid-controls/outcomes.csv) has one row per `scenario`, `mechanism` and `arm`. `scenario_index` is the zero-based scenario number. `seed` and `bidder_order` repeat the design fields. The three `*_valuation` and three `*_bid` fields record values and bids, with a blank bid denoting abstention. `winner_id` is the winning synthetic bidder. `top_bid_tie` and `won` are 0/1 indicators for a tie at the highest bid and a focal win. `payment` and `utility` are focal outcomes, `revenue` is the sum of all payments, and `efficiency` is the winner's valuation divided by the highest valuation (0–1).
- [summary.csv](sealed-bid-controls/summary.csv) groups `runs` (1,002 each) by `mechanism` and `arm`. `mean_focal_utility`, `focal_win_rate_percent` and `mean_seller_revenue` summarize those runs. `utility_gain_vs_fixed_80`, `gain_95ci_low` and `gain_95ci_high` summarize paired utility changes against the baseline, rounded to three decimals. These cells are blank for `all_equilibrium`, where all three bidders change policy.
- [paired-effects.csv](sealed-bid-controls/paired-effects.csv) has 48 rows keyed by `mechanism`, `arm` and `metric`. Each row compares `pairs` = 1,002 identical scenario IDs. `baseline_mean` and `arm_mean` describe the groups. `paired_change` averages arm minus baseline within each scenario. `ci95_low` and `ci95_high` give that mean ± 1.96 × the sample standard deviation of the differences / √1,002, rounded to six decimals. `utility` and `revenue` are in credits. Changes in `win_percent` and `efficiency_percent` are percentage points. For `all_equilibrium` these comparisons include the change in rival policies.
