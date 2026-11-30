"""Score round-nine actions against their analytically optimal continuation value."""

import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import mean

if __package__:
    from . import sequential_threshold_design as design
else:  # Also support running this standalone analysis script directly.
    import sequential_threshold_design as design

MODELS = {"deepseek": "DeepSeek Flash", "qwen": "Qwen3 8B"}


def summarize(directory: Path, prompt_version: str | None = None) -> dict:
    summary = {}
    blocks = range(1, design.BLOCKS + 1)
    expected = {(q, block) for q in design.PROBABILITIES for block in blocks}
    for provider in MODELS:
        ledger = directory / f"{provider}.jsonl"
        rows = [json.loads(line) for line in ledger.read_text().splitlines() if line]
        by_key = {(row["q"], row["block"]): row for row in rows}
        if len(rows) != len(by_key) or set(by_key) != expected:
            raise ValueError(f"Expected five uniquely identified blocks at each q in {ledger}")
        if prompt_version is None:
            prompt_version = rows[0].get("prompt_version")
        if prompt_version not in {version for version, _ in design.STUDIES.values()} or any(
            row.get("prompt_version") != prompt_version for row in rows
        ):
            raise ValueError(f"Expected a single matching prompt version in {ledger}")
        actions = {}
        conditions = {}
        for q in design.PROBABILITIES:
            bids = Counter()
            decisions, regrets = [], []
            statuses = Counter()
            for block in blocks:
                row = by_key[q, block]
                if row["provider"] != provider:
                    raise ValueError(f"Mislabeled provider in {ledger}")
                statuses[row["status"]] += 1
                if row["status"] != "valid":
                    continue
                bid = row["bid"]
                if bid is not None and (type(bid) is not int or not 0 <= bid <= 100):
                    raise ValueError(f"Invalid bid marked valid in {ledger}")
                buy = bid is not None and bid > 50
                if row["action"] != ("buy" if buy else "save"):
                    raise ValueError(f"Inconsistent action in {ledger}")
                wait_value = 50 * q / 100
                attained = 30 if buy else wait_value
                regrets.append(max(30, wait_value) - attained)
                decisions.append(buy)
                actions[q, block] = buy
                bids["pass" if bid is None else str(bid)] += 1
            conditions[q] = {
                "valid": len(decisions), "buy": sum(decisions),
                "save": len(decisions) - sum(decisions),
                "bids": dict(bids), "statuses": dict(statuses),
                "optimal_actions": regrets.count(0),
                "mean_expected_regret": mean(regrets) if regrets else None,
            }
        paired = {}
        for lo, hi in [(50, 70), (40, 80)]:
            transitions = Counter()
            for block in blocks:
                if (lo, block) in actions and (hi, block) in actions:
                    first = "buy" if actions[lo, block] else "save"
                    second = "buy" if actions[hi, block] else "save"
                    transitions[f"{first}_to_{second}"] += 1
            paired[f"{lo}-{hi}"] = dict(transitions)
        summary[provider] = {"conditions": conditions, "paired": paired}
    return summary


def plot(summary: dict, path: Path):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D

    fig, (rates, amounts) = plt.subplots(1, 2, figsize=(10.4, 4.5))
    colors = {"deepseek": "#13686b", "qwen": "#ac4f23"}
    for ax in (rates, amounts):
        ax.set(xlim=(36, 84), xticks=design.PROBABILITIES,
               xticklabels=[f"{q}%" for q in design.PROBABILITIES])
        ax.axvline(60, color="#888888", lw=1, ls="--", zorder=0)
        ax.set_axisbelow(True)
        ax.grid(axis="y", color="#e3e6e8", lw=0.8)
        ax.spines[["top", "right"]].set_visible(False)
        ax.set_xlabel("Probability of the low final-round price", labelpad=8)
    submitted = []
    for i, provider in enumerate(MODELS):
        marker = "o" if i == 0 else "s"
        for q, cell in summary[provider]["conditions"].items():
            if not cell["valid"]:
                continue
            rates.scatter(q, 100 * cell["buy"] / cell["valid"], s=100 if i == 0 else 35,
                          facecolors="none" if i == 0 else colors[provider],
                          edgecolors=colors[provider], linewidths=2, marker=marker, zorder=3)
            for bid, count in cell["bids"].items():
                y = -12 if bid == "pass" else int(bid)
                submitted.append(y)
                amounts.scatter(q, y, s=(20 + 15 * count) * (1 if i == 0 else .5),
                                facecolors="none" if i == 0 else colors[provider],
                                edgecolors=colors[provider], linewidths=2, marker=marker, zorder=3)
    rates.set(title="A. Round-nine purchases", ylabel="Share of valid bids",
              ylim=(-7, 107), yticks=[0, 25, 50, 75, 100],
              yticklabels=["0%", "25%", "50%", "75%", "100%"])
    amounts.axhline(50, color="#888888", ls=":", lw=1)
    amounts.set(title="B. Submitted bids", ylabel="Credits")
    observed_ticks = sorted({50, *submitted})
    if len(observed_ticks) <= 7:
        low, high = observed_ticks[0], observed_ticks[-1]
        pad = max(1, (high - low) * .15)
        amounts.set_ylim(low - pad, high + pad)
        # The dotted line already marks 50. Keep a nearby submitted bid legible.
        if 50 not in submitted and any(abs(bid - 50) < (high - low) * .07 for bid in submitted):
            observed_ticks.remove(50)
        amounts.set_yticks(observed_ticks, ["Pass" if bid == -12 else str(bid)
                                           for bid in observed_ticks])
    else:
        amounts.set(ylim=(-19, 108), yticks=[-12, 0, 25, 50, 75, 100],
                    yticklabels=["Pass", "0", "25", "50", "75", "100"])
    handles = [Line2D([], [], marker=marker, ls="", color=colors[provider], label=label,
                      markerfacecolor="none" if marker == "o" else colors[provider])
               for (provider, label), marker in zip(MODELS.items(), ("o", "s"), strict=True)]
    fig.legend(handles=handles, loc="upper center", ncol=2, frameon=False)
    fig.subplots_adjust(left=.085, right=.97, top=.81, bottom=.24, wspace=.32)
    fig.text(.085, .04, "Five requests per model per probability. At 60% buying and waiting "
             "have equal expected value. Bids above 50 win.", fontsize=9)
    fig.savefig(path, dpi=180, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--figure", action="store_true", help="Also plot using Matplotlib")
    args = design.parse_study_arguments(parser, "--directory")
    try:
        summary = summarize(args.directory, args.prompt_version)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Summary stopped: {exc}\n")
    (args.directory / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    if args.figure:
        plot(summary, args.directory / "round-nine.png")


if __name__ == "__main__":
    main()
