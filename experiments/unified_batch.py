"""Collect four-model experiments under one completion limit."""

import argparse
import fcntl
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from pathlib import Path

from experiments import router_mechanisms, router_sealed, router_threshold
from experiments import unified_client as client

OUT = Path("output/openrouter-unified-4096")
PHASES = ("v2", "sealed", "mechanisms", "v1", "trajectories")


def validate_saved_requests(out, model, phase):
    if phase in ("v1", "trajectories"):
        from experiments import unified_sequential

        paths = [
            (unified_sequential.v1_path if phase == "v1" else unified_sequential.trajectory_path)(
                out, model
            )
        ]
    elif phase == "v2":
        directory = router_threshold.model_directory(out, model)
        paths = [directory / name for name in ("bids.jsonl", "rationales.jsonl")]
    elif phase == "sealed":
        paths = [router_sealed.model_directory(out, model) / "rows.jsonl"]
    else:
        paths = [router_mechanisms.ledger_path(out, model)]
    expected = client.settings(model)
    for path in paths:
        if not path.exists():
            continue
        for line in path.read_bytes().splitlines():
            row = json.loads(line)
            replies = [row, *(turn["reply"] for turn in row.get("turns", []) if turn.get("reply"))]
            for reply in replies:
                if reply.get("request_settings") is not None or (
                    reply.get("id") or reply.get("response_id")
                ):
                    if reply.get("request_settings") != expected:
                        raise ValueError(f"The archived request settings differ at {path}")


def run(model, out, phase):
    validate_saved_requests(out, model, phase)
    if phase == "v2":
        router_threshold.run_model(model, out, send=client.decide)
        router_threshold.run_rationales(model, out, send=client.decide)
    elif phase == "sealed":
        router_sealed.run_model(model, out, client=client, max_tokens=client.CAP)
    elif phase == "mechanisms":
        router_mechanisms.run_model(model, out, client=client, max_tokens=client.CAP)
    else:
        from experiments import unified_sequential

        fn = unified_sequential.run_v1 if phase == "v1" else unified_sequential.run_trajectories
        fn(model, out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUT)
    parser.add_argument("--phase", action="append", choices=PHASES)
    parser.add_argument("--model", action="append", choices=client.MODELS)
    args = parser.parse_args()
    models = list(dict.fromkeys(args.model or client.MODELS))
    phases = list(dict.fromkeys(args.phase or PHASES))
    args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
    with ExitStack() as stack:
        for model in sorted(models):
            for phase in sorted(phases):
                lock_path = args.output / (model.replace("/", "_") + "-" + phase + ".lock")
                lock = stack.enter_context(lock_path.open("a"))
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        client.authenticate(models)
        print("Study credentials accepted; collecting 4096-token decisions.", flush=True)
        failed = []
        # Independent auction episodes run concurrently; each single trajectory stays ordered.
        with ThreadPoolExecutor(max_workers=10) as pool:
            jobs = {pool.submit(run, m, args.output, ph): (m, ph) for ph in phases for m in models}
            for future in as_completed(jobs):
                model, phase = jobs[future]
                try:
                    future.result()
                    print(model, phase, "finished", flush=True)
                except Exception as exc:
                    failed.append((model, phase))
                    print(model, phase, "stopped:", type(exc).__name__, str(exc), flush=True)
        if failed:
            raise SystemExit("Incomplete phases: " + json.dumps(failed))


if __name__ == "__main__":
    main()
