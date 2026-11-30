# Auction experiments

The final study compares DeepSeek Flash, Claude Sonnet 4.5, GPT-4o (2024-11-20) and Gemini 3.1 Pro Preview at a shared limit of 4,096 output tokens. A separate control experiment settles 12,024 auctions with programmed bidders. Both datasets are available as CSVs. Run the following command from the repository root with Python 3.11 or later to analyze the published observations offline.

```sh
python3 -m experiments.analyze_public_results
```

The data dictionary lists the files, units, case identifiers and coverage of each phase. [Published datasets](../datasets/README.md)

## Four-model experiment

| Task | Paired design | Outcome |
| --- | --- | --- |
| Round-nine checkpoint | Five shuffled blocks of 40%, 50%, 60%, 70% and 80% low-price probabilities for the final item, repeated under v1 and v2 | Buy or save, expected utility and regret. A separate request asks the model to explain its locked v2 bid. |
| Three sealed formats | Ten seed-2601 valuation profiles per format. Two rivals each bid 80% of their own valuation, rounded down. | Realized utility against the sampled rivals and expected regret over all 1,500² rival valuation pairs. |
| English, Dutch, Japanese and XOR | Five fixed cases per format, with announced deterministic rival policies | Realized utility and the gap to the best reachable settlement. All turns on one clock count as one episode. |
| Sequential campaigns | Seed 11, with 40% or 80% low-price probability, starting in round one or after eight shared Fixed 80% rounds | Final utility and balance for a completed campaign. Fixed 80%, pacing and dynamic programming each play all four conditions. |

At the common round-nine checkpoint the bidder has 100 credits. Buying requires a bid above 50, pays 50, and earns 30. Saving can earn 50 in the final round when the low price occurs. The two choices tie at 60%. The same model and case must have valid decisions under both prompts to enter a paired prompt comparison. For comparisons across four models, the matched set is the intersection of their valid cases. The coverage table also counts cases that failed validation.

### Recollect the model decisions

Install the simulator dependencies with `uv sync --frozen`. Collection uses POSIX file locks and runs on Linux, macOS or WSL. It sends paid model requests using `DEEPSEEK_API_KEY` for DeepSeek's official API and `OPENROUTER_API_KEY` for the other three models. Provider access to the specified model IDs is required. The runner generates the valuations, checkpoint schedule and starting states from this repository. Hosted models can give different responses on a later run.

```sh
uv run --offline python -m experiments.unified_batch --output output/replication
uv run --offline python -m experiments.unified_exports --directory output/replication
uv run --offline python -m experiments.unified_analysis --output output/replication --no-figure
```

The first command contacts the providers. `uv --offline` controls package resolution. Use `--model` or `--phase` to narrow acquisition, and run the collector again in the same directory to resume. The second command expects a finished four-model batch. It replays outcomes, writes the decision, auction, campaign and coverage CSVs, and totals usage reported by the providers. Model IDs, instructions and dispatched settings are recorded in the local ledgers. For the original study, 100 Sonnet and Gemini checkpoint responses came from a prior run with identical messages and settings. If both private batches are available, pass the earlier `high-token-checkpoint` directory to `unified_exports --reused-checkpoints` to reproduce the usage split by origin.

The third command generates the model comparison tables as JSON and LaTeX. To generate the accompanying PNGs, run `uv run --with matplotlib python -m experiments.unified_analysis --output output/replication`. Keep raw model ledgers and generated reports under `output/`, which Git ignores.

### Bidder instructions and observations

The links below point to the text and message builders used by the bidders. Each builder adds the information available to the bidder at the current decision.

| Task | Sources |
| --- | --- |
| Sealed action | [Agent strategy](../examples/Agent.md) and [action format and observation builder](deepseek_pilot.py) |
| Sealed action with an explanation, used by the local Qwen pilot | [Pilot message wrapper](deepseek_pilot.py) and [summary instruction](../backend/auction_sim/external_agents.py) |
| Sequential bid | [V1 instructions and shared forecast builder](../backend/auction_sim/sequential_api.py) and [v2 instructions](../backend/auction_sim/sequential-bid-v2.md) |
| Separate explanation of a locked bid | [Explanation prompt and input builder](router_threshold.py) |
| English, Dutch and Japanese decisions | [Bidder objective and message builder](mechanism_study.py) and [clock rules, legal actions and observations](clock_study.py) |
| XOR package decision | [Bidder objective and message builder](mechanism_study.py) and [XOR rules, case and response format](xor_study.py) |

## Programmed sealed-bid controls

The published run uses 1,002 independent valuation profiles at seed 2601, each repeated in three mechanisms and four strategy groups. Each bidder draws a uniform integer valuation from 1 to 1,500, has a budget of 1,500 and faces a reserve of zero. Tie priority rotates by profile. To regenerate the 12,024 settlements and their paired effects locally, choose a new output directory.

```sh
uv run --offline python -m experiments.sealed_bid output/controls --samples 1002 --seed 2601
uv run --offline python -m experiments.sealed_bid_effects output/controls
```

Fixed 80%, equilibrium and best response change only Aster's policy. Birch and Cedar bid 80% of their value, rounded down. The fourth group assigns all three bidders the equilibrium policy. The equilibrium bids for value `v` and upper bound `H` are `floor(2v/3)` in first-price, `v` in second-price and `floor(2v³/(3H²))` in all-pay. These are continuous-uniform benchmarks. The best response maximizes expected utility over the experiment's integer rival values and includes abstention. [Stanford auction lecture](https://theory.stanford.edu/~tim/f16/l/l14.pdf) · [MIT auction lecture](https://ocw.mit.edu/courses/14-271-industrial-organization-i-fall-2022/mit14_271_f22_lec22slides.pdf)

`sealed_bid` records the scenarios, zipped simulator exports and per-arm summaries. `sealed_bid_effects` independently checks the winner and payments, writes per-auction outcomes, and computes mean within-profile differences and approximate 95% intervals using 1.96 paired standard errors. The all-equilibrium comparison includes changes in the rival strategies. For a short simulation, use `--samples 6`. To resummarize an existing export, supply its directory to `sealed_bid --analyze-only`.

## Earlier DeepSeek and local Ollama pilots

The original pilot pairs the same 30 sealed cases with two programmed controls. An offline dry run settles the controls and prepares the model prompts. Fixture mode exercises model-action settlement with local inputs. Use separate directories for different prompts and for fixtures.

```sh
uv run --offline python -m experiments.deepseek_pilot --dry-run --output output/pilot --seed 2601
uv run --offline python -m experiments.deepseek_pilot --fixture --output output/fixture --seed 2601
```

For live collection, `deepseek_pilot --help` describes the explicit `--live` flag, HTTPS origin, model, credential environment variable and request limit. `--decision-summary` collects an explanation with the action. The Qwen pilot uses a local Ollama installation with `qwen3:8b` and can reuse the valuation design produced by the dry run. The paired Qwen/DeepSeek comparison requires completed live decisions from both models.

```sh
uv run --offline python -m experiments.ollama_pilot output/pilot/rows.jsonl output/qwen
uv run --offline python -m experiments.deepseek_pilot_summary output/pilot
uv run --offline python -m experiments.pilot_regret output/pilot
uv run --offline python -m experiments.ollama_pilot_summary output/qwen/rows.jsonl output/pilot/rows.jsonl output/pilot-comparison.md
```

`deepseek_pilot_summary` records paired outcomes, a sample decision trace and the ledger hash. `pilot_regret` scores expected regret against the fixed-rival strategy. To plot mean utility from valid model pairs, run `uv run --with matplotlib python -m experiments.deepseek_pilot_figure output/pilot`.

The earlier DeepSeek and local Qwen checkpoint and mechanism studies also have independent collectors. For each experiment run the collector once per provider, using `--provider deepseek` or `--provider qwen`. Then run the corresponding summary against the same output directory. The sequential collector and summary both accept `--prompt-version v1` or `--prompt-version v2`. Their default directories are version-specific.

```sh
uv run --offline python -m experiments.sequential_threshold --provider qwen --prompt-version v2
uv run --offline python -m experiments.sequential_threshold --provider deepseek --prompt-version v2
uv run --offline python -m experiments.sequential_threshold_summary --prompt-version v2
uv run --offline python -m experiments.mechanism_study --provider qwen
uv run --offline python -m experiments.mechanism_study --provider deepseek
uv run --offline python -m experiments.mechanism_study_summary
```
