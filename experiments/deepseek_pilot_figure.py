"""Plot matched mean utility from a local pilot ledger."""

import argparse
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from experiments.deepseek_pilot_summary import ARMS, MECHANISMS, summarize

NAVY = "#122f43"
SLATE = "#496473"
TEAL = "#006b64"
GRID = "#d2dee3"
POLICIES = ("Fixed 80%", "Python best response", "DeepSeek")
FORMATS = ("First-price", "Second-price", "All-pay")
MARKERS = ("s", "D", "o")
COLORS = (SLATE, NAVY, TEAL)


def render(directory: Path, destination: Path):
    summary, _ = summarize((directory / "rows.jsonl").read_bytes())
    cases = summary["mechanisms"]
    if not summary["matched_cases"]:
        raise ValueError("No completed, matched model decisions to plot.")
    means = [
        arm["mean_utility"]
        for group in cases.values()
        if group["matched_cases"]
        for arm in group["arms"].values()
    ]
    low, high = min(0, *means), max(0, *means)
    padding = 0.10 * (high - low or 1)
    xlim = (low - padding, high + padding)

    fig = plt.figure(figsize=(16, 9), dpi=144, facecolor="white")
    write = fig.text
    write(0.04, 0.90, "How did DeepSeek compare with the programmed policies?", color=NAVY, size=31)
    write(
        0.04,
        0.835,
        "Mean utility for Aster in credits per auction, against two rivals bidding 80% of value.",
        color=SLATE,
        size=18,
    )

    # A common scale makes the three auction formats directly comparable.
    lefts = (0.237, 0.492, 0.747)
    width, bottom, height = 0.225, 0.265, 0.39
    write(0.04, 0.715, "Aster’s policy", color=NAVY, size=20)
    for left, mechanism, label in zip(lefts, MECHANISMS, FORMATS, strict=True):
        group = cases[mechanism]
        write(left, 0.715, label, color=NAVY, size=22)
        write(left, 0.670, f"{group['matched_cases']} matched profiles", color=SLATE, size=16)

        ax = fig.add_axes([left, bottom, width, height])
        ax.set(xlim=xlim, ylim=(-0.45, 2.45), yticks=[])
        ax.locator_params(axis="x", nbins=4)
        ax.set_axisbelow(True)
        ax.grid(axis="x", color=GRID, linewidth=1, linestyle=(0, (1.2, 3)))
        ax.axvline(0, lw=1.1, color="#aebfc7")
        ax.tick_params(axis="x", colors=SLATE, length=0, labelsize=14, pad=7)
        for spine in ax.spines.values():
            spine.set_visible(False)
        if not group["matched_cases"]:
            continue
        arm_means = [group["arms"][arm]["mean_utility"] for arm in ARMS]
        for y, value, color, marker in zip((2, 1, 0), arm_means, COLORS, MARKERS, strict=True):
            ax.plot([0, value], [y, y], color=color, lw=2.5, solid_capstyle="butt")
            ax.plot(value, y, marker=marker, color=color, ms=9)
            align_left = value < (low + high) / 2
            ax.annotate(
                f"{value:.1f}".replace("-", "−"),
                (value, y),
                xytext=(9 if align_left else -9, 6),
                textcoords="offset points",
                ha="left" if align_left else "right",
                va="bottom",
                color=color,
                size=17,
            )
    for y, label, color in zip((2, 1, 0), POLICIES, COLORS, strict=True):
        row_y = bottom + height * (y + 0.45) / 2.9
        write(0.04, row_y, label, va="center", color=color, size=17)

    write(
        0.04,
        0.149,
        "Policies faced identical valuations and rival bids within each matched profile.",
        color=SLATE,
        size=16,
    )
    fig.savefig(
        destination,
        format="png",
        facecolor="white",
        metadata={"Description": "Pilot ledger SHA-256 " + summary["ledger_sha256"]},
    )
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Directory with rows.jsonl")
    parser.add_argument(
        "--output", type=Path, help="Destination PNG (default: pilot-utility.png beside the ledger)"
    )
    args = parser.parse_args()
    try:
        render(args.directory, args.output or args.directory / "pilot-utility.png")
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
