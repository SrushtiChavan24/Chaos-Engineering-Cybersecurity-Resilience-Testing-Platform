"""
Simulates a brute-force login attack against the target app.

Usage (--url is the BASE url; the script appends /login itself):

    # 1. baseline — measured while the app has RATE_LIMIT_ENABLED=false
    python security/bruteforce_test.py --url http://<service-url> \
        --attempts 200 --mode before

    # 2. verification — measured while the app has RATE_LIMIT_ENABLED=true
    python security/bruteforce_test.py --url http://<service-url> \
        --attempts 200 --mode after

--mode before writes results/security_before.json and refuses to overwrite an
existing baseline (pass --overwrite-baseline only when rate limiting has
deliberately been turned off again and you want to re-measure it). --mode after
writes results/security_after.json. Keeping the two files separate is what
makes the before/after comparison reproducible: a hardened run can never be
mistaken for the unprotected baseline.

Output paths are derived from the repository root, so the script can be run
from any directory. Scoring lives in the orchestrator, which reads these files.
"""

import argparse
import json
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = ROOT / "results"

# --mode -> output file. These are the file names the orchestrator reads.
MODE_OUTPUT_PATHS = {
    "before": RESULTS_DIR / "security_before.json",
    "after": RESULTS_DIR / "security_after.json",
}


def run_attack(base_url: str, attempts: int) -> dict:
    blocked = 0
    processed = 0
    errors = 0
    start = time.time()

    for i in range(attempts):
        try:
            resp = requests.post(
                f"{base_url}/login",
                json={"username": "admin", "password": f"guess{i}"},
                timeout=3,
            )
            if resp.status_code == 429:
                blocked += 1
            else:
                processed += 1
        except requests.exceptions.RequestException:
            errors += 1

    elapsed = time.time() - start
    result = {
        "total_attempts": attempts,
        "processed_by_server": processed,
        "blocked": blocked,
        "network_errors": errors,
        "elapsed_seconds": round(elapsed, 2),
    }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:5000",
                        help="BASE url of the app under test; this script appends /login")
    parser.add_argument("--attempts", type=int, default=200)
    parser.add_argument("--mode", choices=sorted(MODE_OUTPUT_PATHS), default="before",
                        help="which security phase this run measures: 'before' = unprotected "
                             "baseline (RATE_LIMIT_ENABLED=false), 'after' = hardened state "
                             "(RATE_LIMIT_ENABLED=true)")
    parser.add_argument("--output", default=None,
                        help="explicit output path, overriding the destination implied by --mode")
    parser.add_argument("--overwrite-baseline", action="store_true",
                        help="allow a 'before' run to replace an existing "
                             "results/security_before.json")
    args = parser.parse_args()

    output_path = Path(args.output) if args.output else MODE_OUTPUT_PATHS[args.mode]

    # The unprotected baseline is evidence, not scratch space: it is never
    # replaced unless that is explicitly requested.
    if (output_path.name == MODE_OUTPUT_PATHS["before"].name
            and output_path.exists()
            and not args.overwrite_baseline):
        print(f"Refusing to overwrite the existing baseline {output_path}.\n"
              "The 'before' file must keep describing the UNPROTECTED app "
              "(RATE_LIMIT_ENABLED=false).\n"
              "Delete it, or re-run with --overwrite-baseline once rate limiting has been "
              "disabled again, if you really want to re-measure it.")
        sys.exit(2)

    result = run_attack(args.url, args.attempts)
    result["mode"] = args.mode

    print("\n--- Brute-force simulation results ---")
    for key, value in result.items():
        print(f"{key}: {value}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w") as handle:
        json.dump(result, handle, indent=2)
    print(f"\nResult written to {output_path}")
