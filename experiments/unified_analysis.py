"""Offline analysis of four bidders tested with the same 4,096-token response limit."""

import argparse
import hashlib
import json
import shutil
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

from backend.auction_sim.receiver import Receiver
from backend.auction_sim.storage import Store
from experiments import router_mechanisms as clocks
from experiments import router_sealed as sealed
from experiments import router_threshold as checkpoint
from experiments.mechanism_study import MECHANISMS as CLOCK_AND_XOR
from experiments.sequential_threshold_design import PROBABILITIES, STUDIES
from experiments.unified_client import CAP, DEEPSEEK, MODELS, settings

FORMATS = dict(zip((*sealed.MECHANISMS, *CLOCK_AND_XOR), (
    "First-price", "Second-price", "All-pay", "English", "Dutch", "Japanese", "XOR packages",
), strict=True))

DEFAULT = Path("output/openrouter-unified-4096")
NAMES = {
    DEEPSEEK: ("DeepSeek Flash", "DeepSeek"),
    "openai/gpt-4o-2024-11-20": ("GPT-4o", "GPT-4o"),
    "anthropic/claude-sonnet-4.5": ("Claude Sonnet 4.5", "Sonnet"),
    "google/gemini-3.1-pro-preview": ("Gemini 3.1 Pro Preview", "Gemini Pro"),
}
LABELS = {m: NAMES[m][0] for m in MODELS}
SHORT = tuple(NAMES[m][1] for m in MODELS)


def threshold_dir(out, version, model):
    folder = checkpoint.model_directory(out, model)
    return folder if version == "v2" else out / "threshold-v1" / folder.name


def ledger_paths(out, model):
    for version in ("v1", "v2"):
        directory = threshold_dir(out, version, model)
        yield directory / "rationales.jsonl"
        yield directory / "bids.jsonl"
    yield sealed.model_directory(out, model) / "rows.jsonl"
    yield clocks.ledger_path(out, model)


def snapshot(out, target):
    hashes = {}
    for model in LABELS:
        for path in ledger_paths(out, model):
            if path.is_file():
                relative = path.relative_to(out)
                dest = target / relative
                dest.parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(path, dest)
                hashes[str(relative)] = hashlib.sha256(dest.read_bytes()).hexdigest()
    return hashes


def verify_settings(recorded, model):
    if recorded != settings(model):
        raise ValueError(f"Unexpected provider settings for {model}")


def read_checkpoint(path, plan, model):
    rows = checkpoint.read_ledger(path, plan)
    for row in rows.values():
        if row.get("response_id") or row["status"] == "valid":
            verify_settings(row["request_settings"], model)
        if row["status"] == "valid" and row["finish_reason"] != "stop":
            raise ValueError("A validated decision has an incomplete response")
    return rows


def checkpoint_rows(out, version, model):
    folder = threshold_dir(out, version, model)
    path = folder / "bids.jsonl"
    if not path.exists():
        return {}
    bids = read_checkpoint(path, checkpoint.bid_plan(model, STUDIES[version][0]), model)
    valid = {}
    for order, row in bids.items():
        if row["status"] == "valid":
            result = checkpoint.bid_result(row)
            if any(row[k] != value for k, value in result.items()):
                raise ValueError(f"Saved score differs from the raw checkpoint bid at {order}")
            valid[order] = {**result, "order": order, "block": row["block"], "q": row["q"]}
    notes = folder / "rationales.jsonl"
    if notes.exists():
        plans = checkpoint.rationale_plan(bids)
        for order, row in read_checkpoint(notes, plans, model).items():
            if row["status"] == "valid":
                parsed = checkpoint.rationale_result(row)["summary"]
                if parsed != row["summary"]:
                    raise ValueError("Explanation differs from the recorded response")
                valid[order]["summary"] = parsed
    return valid


def checkpoint_cell(rows):
    return {
        "valid": len(rows), "buy": sum(r["action"] == "buy" for r in rows),
        "save": sum(r["action"] == "save" for r in rows),
        "optimal": sum(r["expected_regret"] == 0 for r in rows),
        "mean_gap": mean(r["expected_regret"] for r in rows) if rows else None,
        "mean_expected_utility": mean(r["expected_utility"] for r in rows) if rows else None,
    }


def switch_counts(rows):
    by_condition = {(r["block"], r["q"]): r["action"] for r in rows if r["status"] == "valid"}
    pairs = [(by_condition[block, 50], by_condition[block, 70]) for block in range(1, 6)
             if (block, 50) in by_condition and (block, 70) in by_condition]
    return {
        "valid_pairs": len(pairs), "buy_then_save": pairs.count(("buy", "save")),
        "save_then_buy": pairs.count(("save", "buy")), "buy_both": pairs.count(("buy", "buy")),
        "save_both": pairs.count(("save", "save")),
    }


def checkpoint_stats(records):
    common = sorted(set.intersection(*(set(rows) for rows in records.values())))
    stats = {}
    for model, by_order in records.items():
        rows = list(by_order.values())
        matched = [by_order[order] for order in common]
        notes = [r for r in rows if r.get("summary")]
        example = next((r for r in notes if r["q"] == 70), notes[0] if notes else None)
        stats[model] = {
            "all_valid": checkpoint_cell(rows), "matched": checkpoint_cell(matched),
            "note_count": len(notes), "example": example,
            "switch": switch_counts([{**r, "status": "valid"} for r in rows]),
            "by_q": {q: checkpoint_cell([r for r in rows if r["q"] == q]) for q in PROBABILITIES},
            "matched_by_q": {q: checkpoint_cell([r for r in matched if r["q"] == q])
                             for q in PROBABILITIES},
        }
    return {"matched_orders": common, "models": stats}


def paired_prompts(v1, v2):
    stats = {}
    for model in LABELS:
        orders = sorted(v1[model].keys() & v2[model].keys())
        a = [v1[model][k] for k in orders]
        b = [v2[model][k] for k in orders]
        if any((x["block"], x["q"]) != (y["block"], y["q"]) for x, y in zip(a, b, strict=True)):
            raise ValueError("Mismatched condition in the paired prompt comparison")
        differences = [y["expected_regret"] - x["expected_regret"] for x, y in zip(a, b)]
        stats[model] = {
            "orders": orders, "matched": len(orders), "v1": checkpoint_cell(a),
            "v2": checkpoint_cell(b),
            "changed_action": sum(x["action"] != y["action"] for x, y in zip(a, b)),
            "mean_gap_change_v2_minus_v1": mean(differences) if differences else None,
            "by_q": {q: {"v1": checkpoint_cell([r for r in a if r["q"] == q]),
                         "v2": checkpoint_cell([r for r in b if r["q"] == q])}
                     for q in PROBABILITIES},
            "v1_switch": switch_counts([{**r, "status": "valid"} for r in a]),
            "v2_switch": switch_counts([{**r, "status": "valid"} for r in b]),
        }
    return stats


def auction_rows(out, model):
    rows = {mechanism: {} for mechanism in FORMATS}
    path = sealed.model_directory(out, model) / "rows.jsonl"
    if path.is_file():
        # Build the original observations again and settle the saved actions through the receiver.
        with closing(Store("sqlite:///:memory:")) as store:
            store.initialize()
            receiver = Receiver(store)
            ledger, observations = sealed.prepare(receiver, path, model)
            for identity, row in ledger.items():
                if row["status"] != "completed":
                    continue
                verify_settings(row["request_settings"], model)
                replayed = row.copy()
                sealed.resolve(receiver, observations[identity], replayed)
                fields = ("status", "action", "result", "utility", "score")
                if any(replayed[k] != row[k] for k in fields):
                    raise ValueError("Sealed-bid settlement differs from replay")
                score = replayed["score"]
                attainable = (score["expected_regret_numerator"]
                              + score["expected_utility_numerator"])
                rows[row["mechanism"]][row["scenario_index"]] = {
                    "utility": replayed["utility"], "gap": score["expected_regret"],
                    "optimal_utility": attainable / score["rival_profiles"],
                }
    path = clocks.ledger_path(out, model)
    if path.is_file():
        for (mechanism, index), row in clocks.replay(path, model).items():
            if row["status"] != "completed":
                continue
            verify_settings(row["request_settings"], model)
            for turn in row["turns"]:
                params = turn["reply"].get("request_settings", row["request_settings"])
                verify_settings(params, model)
            result = row["result"]
            rows[mechanism][index] = {
                "utility": result["utility"], "gap": result["best_response_gap"],
                "optimal_utility": result["optimal_utility"],
            }
    return rows


def auction_cell(rows):
    return {
        "valid": len(rows), "mean_gap": mean(r["gap"] for r in rows) if rows else None,
        "mean_utility": mean(r["utility"] for r in rows) if rows else None,
        "mean_optimal_utility": mean(r["optimal_utility"] for r in rows) if rows else None,
        "optimal": sum(r["gap"] == 0 for r in rows),
    }


def assemble(out, hashes):
    bids = {v: {m: checkpoint_rows(out, v, m) for m in LABELS} for v in ("v1", "v2")}
    auctions = {m: auction_rows(out, m) for m in LABELS}
    formats = {}
    for mechanism in FORMATS:
        indices = sorted(set.intersection(*(set(r[mechanism]) for r in auctions.values())))
        formats[mechanism] = {"matched_indices": indices, "models": {}}
        for model, groups in auctions.items():
            rows = groups[mechanism]
            formats[mechanism]["models"][model] = {
                "all_valid": auction_cell(list(rows.values())),
                "matched": auction_cell([rows[i] for i in indices]),
            }
    return {
        "models": LABELS, "max_output_tokens": CAP, "source_sha256": hashes, "formats": formats,
        "thresholds": {v: checkpoint_stats(rows) for v, rows in bids.items()},
        "paired_prompts": paired_prompts(bids["v1"], bids["v2"]),
    }


def fmt(value):
    if value is None:
        return "--"
    if 0 < abs(value) < 0.005:
        return format(Decimal(f"{value:.2g}"), "f")
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def tex(text):
    escapes = {"\\": r"\textbackslash{}", "_": r"\_", "%": r"\%", "#": r"\#",
               "$": r"\$", "&": r"\&", "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}",
               "^": r"\textasciicircum{}"}
    return "".join(escapes.get(char, char) for char in text)


def table(caption, headers, rows):
    return "\n".join((
        r"\begin{table}[htbp]\centering\small", r"\caption{" + caption + "}",
        r"\begin{tabular}{@{}l" + "r" * (len(headers) - 1) + r"@{}}\toprule",
        " & ".join(headers) + r" \\ \midrule",
        *(" & ".join(str(x) for x in row) + r" \\" for row in rows),
        r"\bottomrule\end{tabular}\end{table}",
    ))


def ratio(hit, total):
    return f"{hit}/{total}" if total else "--"


def render(data):
    versions = data["thresholds"]
    current = versions["v2"]["models"]
    paired = data["paired_prompts"]
    groups = data["formats"]
    lines = [
        r"\section{Four bidders at a common 4,096-token limit}\label{sec:unified-models}",
        "DeepSeek Flash used the official DeepSeek API. GPT-4o, Claude Sonnet 4.5 and "
        "Gemini 3.1 Pro Preview used OpenRouter. The experiment used the same 4,096-token "
        "response allowance for every model decision and post-bid explanation.",
        r"\subsection{The ninth-round budget decision}",
        "The bidder has 100 credits and values the current item at 80. A bid above 50 buys "
        "at a price of 50, earning 30 and leaving too little to win the final item. A bid "
        "of 50 loses the tie. Saving the entire balance earns 50 if the terminal rival bid "
        "is 70 and zero if it is 110, under the optimal continuation. At low-price "
        r"probability \(q\), the expected payoff from saving is \(50q\). Buying is optimal "
        r"below 60\%, saving is optimal above 60\%, and either action is optimal at 60\%. "
        "The five blocks repeat the same conditions in shuffled order.",
    ]
    rows = []
    for q in PROBABILITIES:
        cells = [s["matched_by_q"][q] for s in current.values()]
        if cells[0]["valid"]:
            rows.append([rf"{q}\%", cells[0]["valid"], *(
                f"{c['buy']} ({fmt(c['mean_gap'])})" for c in cells
            )])
    if rows:
        lines.append(table(
            "V2 purchases and expected losses on the same valid calls for all four models. "
            "Each entry gives the number of purchases, with mean loss in parentheses (credits). "
            "The block count gives the denominator in every model column.",
            ["Low-price probability", "Blocks", *SHORT], rows,
        ))
    rows = []
    for m, s in current.items():
        n = s["all_valid"]["valid"]
        if n:
            sw = s["switch"]
            rows.append([LABELS[m], n, ratio(s["all_valid"]["optimal"], n),
                         fmt(s["all_valid"]["mean_gap"]),
                         ratio(sw["buy_then_save"], sw["valid_pairs"]), f"{s['note_count']}/{n}"])
    if rows:
        lines.append(table(
            "V2 results on each model's valid decisions. A switch counts a block in which "
            r"the bidder bought at 50\% and saved at 70\%, with valid responses at both. "
            "Notes give validated post-bid explanations per valid bid.",
            ["Bidder", "Valid", "Optimal", "Mean loss", "Switches", "Notes"], rows,
        ))
    rows = []
    for m, p in paired.items():
        if p["matched"]:
            rows.append([LABELS[m], p["matched"], p["changed_action"],
                         fmt(p["v1"]["mean_gap"]), fmt(p["v2"]["mean_gap"]),
                         fmt(p["mean_gap_change_v2_minus_v1"])])
    if rows:
        lines.extend([
            r"\subsection{Paired comparison of the two prompts}",
            "The first prompt supplied the rules and a bid format. The second also described "
            "how payments, remaining cash and later bids affect utility. For each bidder, "
            "the analysis pairs the two prompts by probability and block. An action change "
            "means a switch between buying and saving. Distinct numerical bids can produce "
            "the same purchase action.",
            table(
                "Expected loss under the original (v1) and expanded (v2) prompt, with an "
                "identical set of paired decisions in both columns for each model. The final "
                "column is the mean paired change in credits, computed as v2 less v1.",
                ["Bidder", "Pairs", "Actions changed", "V1 loss", "V2 loss", "Change"], rows,
            ),
        ])
        switches = []
        for model, p in paired.items():
            before, after = p["v1_switch"], p["v2_switch"]
            if before["valid_pairs"] and after["valid_pairs"]:
                a = ratio(before["buy_then_save"], before["valid_pairs"])
                b = ratio(after["buy_then_save"], after["valid_pairs"])
                switches.append(f"{LABELS[model]} {a} and {b}")
        if switches:
            lines.append(r"On blocks with paired 50\% and 70\% responses under both prompts, "
                         "the optimal switch counts under v1 and v2 respectively were "
                         + ", ".join(switches) + ".")
    lines.append(r"\ifdefined\checkpointComparisonFigure\checkpointComparisonFigure\fi")
    examples = [(m, stats["example"]) for m, stats in current.items() if stats["example"]]
    if examples:
        lines.extend([
            r"\subsection{What the bidders said about their v2 decisions}",
            "Each explanation was collected after the bid was locked in a separate request "
            r"that included the original instructions, observation and bid. At \(q=0.70\), "
            "saving returns 35 credits in expectation and buying returns 30. The examples "
            "use the earliest validated explanation at this probability for each model, "
            "or its earliest validated explanation if that condition had none.",
            r"\begin{itemize}",
        ])
        for model, row in examples:
            action = "abstained" if row["bid"] is None else f"bid {row['bid']}"
            choice = "bought" if row["action"] == "buy" else "saved"
            words = row["summary"].split()
            quote = row["summary"] if len(words) <= 45 else " ".join(words[:40]) + " ..."
            lines.append(rf"\item {LABELS[model]}, block {row['block']}, \(q={row['q']}\%\). "
                         f"It {action} and {choice}, for an expected loss of "
                         f"{fmt(row['expected_regret'])} credits. "
                         + r"``" + tex(quote) + "''")
        lines.append(r"\end{itemize}")
    lines.extend([
        r"\subsection{Utility and best-response gaps across seven formats}",
        "The three sealed formats each use ten seed-2601 valuation profiles. Both rivals "
        r"bid 80\% of their independent integer valuations, rounded down. Given the focal "
        r"valuation and tie priority, expected regret averages over all \(1{,}500^2\) "
        "rival valuation pairs. Realised utility uses the two rival values actually drawn "
        "for that profile. In the English, Dutch and Japanese clocks and XOR auction, the "
        "five fixed cases per format announce a deterministic rival policy. Here the "
        "shortfall is the best attainable utility less the settled focal utility. Each "
        "clock is one episode even when the bidder needs to act on several updated prices.",
    ])
    matched = [(name, groups[k]) for k, name in FORMATS.items() if groups[k]["matched_indices"]]
    if matched:
        for measure, caption in (
            ("mean_gap", "Mean best-response gap in credits. The three sealed "
             "formats use expected regret and the clocks and XOR use attainable settlement "
             "utility. Zero is optimal."),
            ("mean_utility", "Mean realised utility on the same four-model matched cases. "
             "The realised payoff in a sealed auction uses the sampled rivals."),
        ):
            rows = [[name, len(g["matched_indices"]), *(
                fmt(s["matched"][measure]) for s in g["models"].values()
            )] for name, g in matched]
            lines.append(table(caption + " The case count is common to all four bidders.",
                               ["Format", "Cases", *SHORT], rows))
    rows = []
    for mech, name in FORMATS.items():
        entries = [s["all_valid"] for s in groups[mech]["models"].values()]
        if any(e["valid"] for e in entries):
            rows.append([name, *(
                f"{fmt(e['mean_gap'])} ({e['valid']})" if e["valid"] else "--" for e in entries
            )])
    if rows:
        lines.append(table(
            "Mean gap on each bidder's own valid episodes, with the number of settled cases "
            "in parentheses. These case sets may differ across bidders.",
            ["Format", *SHORT], rows,
        ))
    without_match = [name for k, name in FORMATS.items() if not groups[k]["matched_indices"]
                     and any(s["all_valid"]["valid"] for s in groups[k]["models"].values())]
    if without_match:
        lines.append("The available-case table reports " + ", ".join(without_match)
                     + " results by bidder because the four bidders share no settled case "
                     "in those formats.")
    lines.append("Each comparison describes these valuations, priorities and rival policies. "
                 "The four matched columns use the same initial cases. Later observations on "
                 "a clock follow the public state reached by the individual bidder's actions.")
    return "\n\n".join(lines) + "\n"


def heatmap(path, title, labels, columns, cells, footnote, separator=None):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import LinearSegmentedColormap
    from matplotlib.patches import Rectangle

    fig, ax = plt.subplots(figsize=(8.1, 1.55 + .42 * len(labels)), layout="constrained")
    colors = LinearSegmentedColormap.from_list("shares", ["#e5edf1", "#709a9e", "#15575b"])
    for y, row in enumerate(cells):
        for x, (hit, total) in enumerate(row):
            share = hit / total if total else None
            ax.add_patch(Rectangle((x - .49, y - .47), .98, .94, linewidth=0,
                                   facecolor=colors(share) if total else "#f1f2ef"))
            ax.text(x, y, ratio(hit, total), va="center", ha="center",
                    color="white" if total and share > .55 else "#192c33", fontsize=10)
    if separator is not None and 0 < separator < len(labels):
        ax.axhline(separator - .5, color="#4f656b", lw=1.2)
    ax.set(xlim=(-.5, len(columns) - .5), ylim=(len(labels) - .5, -.5))
    ax.set_xticks(range(len(columns)), columns)
    ax.set_yticks(range(len(labels)), labels)
    ax.xaxis.tick_top()
    ax.tick_params(length=0, pad=6)
    for spine in ax.spines.values():
        spine.set_visible(False)
    ax.set_title(title, weight="bold", fontsize=14, loc="left", pad=14)
    fig.text(.015, .015, footnote, fontsize=8, color="#374951")
    fig.get_layout_engine().set(rect=(0, .08, 1, .92))
    fig.savefig(path, dpi=180, facecolor="white")
    plt.close(fig)


def figures(out, data):
    written = []
    groups = data["formats"]
    matched = [k for k in FORMATS if groups[k]["matched_indices"]]
    available_only = [k for k in FORMATS if k not in matched
                      and any(s["all_valid"]["valid"] for s in groups[k]["models"].values())]
    if matched or available_only:
        cells, labels = [], []
        for key in matched + available_only:
            field = "matched" if key in matched else "all_valid"
            entries = [s[field] for s in groups[key]["models"].values()]
            cells.append([(s["optimal"], s["valid"]) for s in entries])
            labels.append(FORMATS[key] if key in matched else f"{FORMATS[key]} (own cases)")
        name = "optimal-actions.png"
        heatmap(out / name, "Best responses by auction format", labels, SHORT, cells,
                "Optimal actions / valid cases. Unmarked rows use four-way matches. "
                "Own cases use each bidder's valid settlements.", separator=len(matched))
        written.append(name)
    prompt_rows = []
    paired = data["paired_prompts"]
    for m in LABELS:
        p = paired[m]
        if p["matched"]:
            for v in ("v1", "v2"):
                cells = [(p["by_q"][q][v]["buy"], p["by_q"][q][v]["valid"]) for q in PROBABILITIES]
                prompt_rows.append((f"{LABELS[m]} · {v}", cells))
    if prompt_rows:
        name = "checkpoint-comparison.png"
        heatmap(out / name, "Round-nine purchases under the two prompts",
                [s[0] for s in prompt_rows], [f"{q}%" for q in PROBABILITIES],
                [s[1] for s in prompt_rows],
                "Columns give the low-price probability. Cells give purchases / paired valid bids.")
        written.append(name)
    return written


def generate(out, with_figure=True):
    with TemporaryDirectory() as temp:
        snap = Path(temp)
        hashes = snapshot(out, snap)
        if not hashes:
            raise ValueError(f"No unified model ledgers in {out}. "
                             "Use experiments.analyze_public_results for the published CSVs.")
        data = assemble(snap, hashes)
        (snap / "comparison.tex").write_text(render(data), encoding="utf-8")
        (snap / "comparison.json").write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
        outputs = ["comparison.tex", "comparison.json"]
        if with_figure:
            outputs += figures(snap, data)
        for name in outputs:
            dest = out / name
            tmp = dest.with_suffix(dest.suffix + ".tmp")
            shutil.copyfile(snap / name, tmp)
            tmp.replace(dest)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT)
    parser.add_argument("--no-figure", action="store_true")
    args = parser.parse_args()
    generate(args.output, not args.no_figure)
    print(args.output / "comparison.tex")


if __name__ == "__main__":
    main()
