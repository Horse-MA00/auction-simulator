# HAN2601 Auction Simulator

Experiment Lab is a research platform for comparing programmed and language-model bidders. A researcher chooses the auction rules, values, budgets and strategies. Each bidder receives its own observation, and the simulator records the actions, calculates payments and replays the auction. All prices and utilities are expressed in integer credits.

## Published experiments

Sign in to Experiment Lab and open **Published experiments**. Choose a study and a results table to browse its rows or download the full CSV. The application ships the same eight files as the GitHub release, so the published results remain available after a redeploy. Operator-created runs are stored in the application database. The [dataset guide](datasets/README.md) explains the columns, scoring rules and missing observations.

| Study | Design | Results |
| --- | --- | --- |
| Round-nine budget decision | DeepSeek Flash, Claude Sonnet 4.5, GPT-4o and Gemini 3.1 Pro Preview. Two prompts, five final-round price probabilities and five repetitions per condition. All models had a 4,096-token output limit. | [200 validated decisions](datasets/unified-4096/checkpoint-decisions.csv) |
| Seven auction mechanisms | Ten valuation profiles per model for each sealed format and five cases per model for each clock or package format. Each row contains a settled auction. | [191 settlements from 200 planned episodes](datasets/unified-4096/auction-outcomes.csv) |
| Ten-round budget trajectories | The same budget carries across successive second-price auctions. Bidders start in round one or inherit the same first eight rounds. | [11 completed model paths and 12 programmed controls](datasets/unified-4096/campaign-outcomes.csv) |
| Programmed bidding strategies | 1,002 valuation profiles crossed with three sealed payment rules and four strategy assignments. | [12,024 settlements and paired effects](datasets/sealed-bid-controls/) |

At the round-nine checkpoint, buying earns 30 credits. Saving has expected value `50 × q`, where `q` is the probability that the last item is affordable. Claude and Gemini bought at 40%, 50% and 60% and saved at 70% and 80%. DeepSeek and GPT-4o bought at every probability. Switching from the first prompt to the more explicit second prompt left the buy-or-save decision unchanged in all 100 paired trials. For mechanism comparisons, the coverage file gives the number of usable observations per model and study. [Experiment methods](experiments/README.md) · [Coverage](datasets/unified-4096/coverage.csv)

To verify the published records and print the summaries from a fresh clone, run this command with Python 3.11 or newer. It uses the standard library.

```sh
python3 -m experiments.analyze_public_results
```

## Run the lab locally

With Docker running, start the app and its local development PostgreSQL database from the repository root.

```sh
docker compose -f compose.dev.yaml up --build
```

Open [Experiment Lab](http://127.0.0.1:8000/) and sign in with username `admin` and password `admin` on a fresh development volume. This Compose configuration binds to loopback. Set `AUCTION_PORT=8400` to use a different host port. Accounts and runs persist in the named volume across rebuilds and `docker compose down`.

### Run the backend and frontend separately

Use Python 3.11 or newer, uv, and Node.js 22.12 or newer in the 22.x series. The backend defaults to SQLite. Create the lab administrator once, then start FastAPI.

```sh
uv sync --frozen
uv run python -m backend.auction_sim.admin create admin
uv run uvicorn backend.auction_sim.main:app --host 127.0.0.1 --port 8000 --reload
```

In a second terminal, start the frontend. Vite proxies API and WebSocket traffic to the backend.

```sh
npm --prefix frontend ci
npm --prefix frontend run dev -- --host 127.0.0.1
```

Open the [development frontend](http://127.0.0.1:5173/). For a single-service build, run `npm --prefix frontend run build` and open the [FastAPI service](http://127.0.0.1:8000/). The [interactive API reference](http://127.0.0.1:8000/docs) is available in either configuration.

## Design an experiment

1. **Create a run.** Choose a mechanism, values, budgets and strategies for each bidder. Advance one action at a time or execute the run. Replay uses the recorded events, including bid acceptance and settlement.
2. **Add a bidder.** In the strategy library, upload a Python class implementing `Strategy.act(self, observation)` or a Markdown file describing an LLM bidder. Python runs in a Monty sandbox. For a Markdown bidder, choose **OpenAI** or **OpenRouter** and enter a model for that provider. OpenRouter uses identifiers such as `openai/gpt-4o-mini`. Enter the selected provider’s API key when advancing or executing the run. Runs retain the selected strategy version. [Python strategy](examples/sealed_strategy.py) · [Markdown bidder prompt](examples/Agent.md)
3. **Compare strategies.** Hold the rivals, valuation profiles, tie order and random seed fixed and replace the focal bidder. For a Markdown comparison, choose the provider and model before creating the comparison. Reopen a saved comparison with a key for the same provider to resume it. The comparison view reports results on common settled cases and exports per-auction records.
4. **Study budget allocation.** In **Sequential auctions**, choose a full ten-round run or the matched round-nine checkpoint. Compare fixed 80% bidding, adaptive budget pacing, dynamic programming or a DeepSeek bidder. The batch experiments also evaluate the other three hosted models. [Round-nine bidder instructions](backend/auction_sim/sequential-bid-v2.md)

| Mechanism | Allocation and payment |
| --- | --- |
| First-price sealed bid | The highest qualifying bidder wins and pays its bid. |
| Second-price sealed bid | The winner pays the greater of the reserve and the highest competing bid. |
| All-pay sealed bid | Every bidder pays its submitted amount, including losing bids. |
| English | Bidders may raise or pass. The standing high bidder pays the final bid. |
| Dutch | The price falls by ticks. The first accepted price settles the auction, with priority resolving simultaneous acceptances. |
| Japanese | The price rises and exits are final. Settlement follows the surviving bidders, the clock and the published priority rule. |
| XOR packages | Each bidder may win one bundle. The engine selects a feasible allocation that maximizes the sum of accepted bids and charges each winner its bundle bid. |

The receiver checks the sender, round and action before changing state. The engine owns allocation and payments. A bidder's utility is the value of its allocation less its payment. The research interface provides event history, agent attempts, auction replays and JSON exports. [Architecture](docs/architecture.md) · [Message and API protocol](docs/protocol.md)

## Storage and deployment

The account database holds the saved comparison lists for **Compare strategies** and **Sequential auctions** together with their individual runs. Sign in with the same account on another device to reopen a comparison. Downloadable CSV and JSON files remain available for offline analysis.

For a single Render Docker instance using SQLite, mount a persistent disk at `/app/data`. Before attaching a disk to an existing service, take a consistent SQLite backup off the instance and verify it. Attaching the disk triggers a deployment. Restore the backup onto the new volume to preserve the original account IDs and their runs.

| Setting | Purpose |
| --- | --- |
| `AUCTION_DB_PATH` | SQLite database file, default `data/auction.sqlite3`. |
| `AUCTION_DATABASE_URL` | SQLAlchemy database URL. Takes precedence over the SQLite path. |
| `AUCTION_FRONTEND_DIR` | Frontend build served by FastAPI, default `frontend/dist`. |
| `AUCTION_ALLOWED_ORIGINS` | Additional trusted origins for the web client. Configure the full HTTPS origin for a custom domain. |
| `AUCTION_COOKIE_SECURE` | Set to `true` for an HTTPS deployment. |
| `AUCTION_PORT` | Local host port used by Docker Compose, default `8000`. |

For SQLite in a persistent Docker volume, use `docker compose up --build`. For PostgreSQL with your own credentials, set `POSTGRES_PASSWORD` and use `compose.postgres.yaml`. In both configurations, create the application administrator using the CLI inside the simulator container. The Render Blueprint deploys a Docker web service with a private PostgreSQL database. [Database setup](docs/database.md) · [Render deployment](docs/render.md) · [Environment template](.env.example)

## Development

The backend uses Python, FastAPI, Pydantic and SQLAlchemy with SQLite or PostgreSQL. The frontend uses React, TypeScript and Vite. The research scripts live in `experiments/`, and the shareable datasets live in `datasets/`.

```sh
uv run ruff check backend
uv run pytest
npm --prefix frontend test
npm --prefix frontend run build
```

Set `AUCTION_TEST_DATABASE_URL` to a dedicated PostgreSQL test database to run the database integration suite. The GitHub Actions workflow also runs these tests against a disposable PostgreSQL instance. [CI workflow](.github/workflows/ci.yml)
