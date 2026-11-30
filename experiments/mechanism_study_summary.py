"""Replay paired model decisions, check settlement and summarize utility gaps."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from statistics import mean

from experiments.mechanism_study import DIRECTORY, MECHANISMS, PROMPT, episode, request_for

PROVIDERS = ("deepseek", "qwen")


def audit(directory):
    runs, digests = {}, {}
    for provider in PROVIDERS:
        raw = (directory / f"{provider}.jsonl").read_bytes()
        digests[provider] = sha256(raw).hexdigest()
        rows = [json.loads(line) for line in raw.splitlines() if line]
        expected = {(m, n) for m in MECHANISMS for n in range(5)}
        if len(rows) != len(expected):
            raise ValueError("Expected 20 cases per provider")
        for row in rows:
            mechanism, idx = row["mechanism"], row["scenario_index"]
            expected.remove((mechanism, idx))
            if row["provider"] != provider or row["prompt_version"] != PROMPT:
                raise ValueError("Provider or prompt version mismatch")
            if row["status"] not in ("completed", "missing"):
                raise ValueError("Study has unfinished cases")
            if row["status"] == "completed":
                turns = iter(row["turns"])

                def replay(prompt):
                    turn = next(turns)
                    if request_for(provider, prompt) != turn["request"]:
                        raise ValueError("Replayed observation differs from dispatched observation")
                    if turn["status"] != "answered":
                        raise ValueError("Missing decision in completed episode")
                    if json.loads(turn["response_content"]) != turn["action"]:
                        raise ValueError("Stored action differs from the model reply")
                    return turn["action"]

                result = episode(mechanism, idx, replay)
                if json.loads(json.dumps(result)) != row["result"] or next(turns, None) is not None:
                    raise ValueError("Replay differs from the stored settlement")
                gap = result["optimal_utility"] - result["utility"]
                if gap < 0 or result["best_response_gap"] != gap:
                    raise ValueError("Inconsistent theoretical optimum")
            runs[mechanism, idx, provider] = row
    return runs, digests


def summarize(directory):
    runs, digests = audit(directory)
    groups = {}
    for mechanism in MECHANISMS:
        pairs = [[runs[mechanism, idx, provider] for provider in PROVIDERS] for idx in range(5)]
        for a, b in pairs:
            if a["turns"][0]["request"]["messages"] != b["turns"][0]["request"]["messages"]:
                raise ValueError("The two models received different initial prompts")
        completed = [pair for pair in pairs if all(r["status"] == "completed" for r in pair)]
        for a, b in completed:
            if a["result"]["optimal_utility"] != b["result"]["optimal_utility"]:
                raise ValueError("Unmatched theoretical benchmarks")
        group = {"matched_cases": len(completed)}
        for j, provider in enumerate(PROVIDERS):
            results = [pair[j]["result"] for pair in completed]
            all_rows = [pair[j] for pair in pairs]
            group[provider] = {
                "completed": sum(r["status"] == "completed" for r in all_rows),
                "requests": sum(len(r["turns"]) for r in all_rows),
                "optimal_count": sum(r["best_response_gap"] == 0 for r in results),
                "mean_utility": mean(r["utility"] for r in results) if results else None,
                "mean_optimum": mean(r["optimal_utility"] for r in results) if results else None,
                "mean_gap": mean(r["best_response_gap"] for r in results) if results else None,
            }
        groups[mechanism] = group
    return {"ledger_sha256": digests, "mechanisms": groups}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=DIRECTORY)
    args = parser.parse_args()
    summary = summarize(args.directory)
    (args.directory / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
