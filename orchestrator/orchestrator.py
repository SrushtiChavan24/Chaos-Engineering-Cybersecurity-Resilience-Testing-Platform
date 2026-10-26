"""
Orchestrator — runs the full resilience + security test suite against the
target application and produces a single readiness report plus a process
exit code that a CI pipeline can gate on.

What it does, in order:
  1. Starts the k6 load test in the background
  2. While load is running, applies the Chaos Mesh pod-kill experiment and
     verifies that a pod was actually disrupted before any recovery time is
     reported (see trigger_chaos)
  3. Waits for the load test to finish, collects its JSON summary
  4. Runs the brute-force security test for the requested security phase
       --security-mode before -> measures the unprotected baseline
       --security-mode after  -> verifies the hardened, rate-limited state
  5. Compares results against defined thresholds
  6. Writes results/readiness_report.md with a pass/fail verdict
  7. Exits 0 only if every required pillar passed, non-zero otherwise

Every pillar is required. A missing k6 summary, a chaos experiment that did
not run, a missing security baseline and a missing "after hardening" result
all FAIL the gate; none of them is silently skipped.

Requirements: kubectl, k6 and the Chaos Mesh PodChaos CRD must be available,
the target app must already be deployed (see README.md "How to Run"), and the
host tooling from the repository-root requirements.txt must be installed
(security/bruteforce_test.py needs `requests`).

Usage (run from anywhere — all paths are derived from the repository root):
    # 1. baseline run, while the Deployment still has RATE_LIMIT_ENABLED=false
    python orchestrator/orchestrator.py --base-url http://<service-url> \
        --security-mode before

    # 2. after setting RATE_LIMIT_ENABLED=true and redeploying
    python orchestrator/orchestrator.py --base-url http://<service-url> \
        --security-mode after
"""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = ROOT / "results"
RESULTS_DIR.mkdir(exist_ok=True)

# Security result files. The "before" file is unprotected baseline evidence and
# is therefore never overwritten by a hardened ("after") run.
SECURITY_BASELINE_PATH = RESULTS_DIR / "security_before.json"
SECURITY_AFTER_PATH = RESULTS_DIR / "security_after.json"

# Identity of the application under test (must match k8s/deployment.yaml and
# chaos/podchaos.yaml).
APP_NAME = "target-app"
APP_LABEL_SELECTOR = "app=target-app"
APP_NAMESPACE = "default"
PODCHAOS_NAME = "target-app-pod-kill"

# Chaos experiment timing.
LOAD_TEST_RAMP_INTO_CHAOS = 20   # seconds to let the load test ramp before injecting chaos
POD_POLL_INTERVAL = 1            # seconds between pod-state polls
CHAOS_DISRUPTION_TIMEOUT = 60    # seconds allowed for an observable pod kill
CHAOS_RECOVERY_TIMEOUT = 60      # seconds allowed for the replacement pod to come back

# ---- Thresholds — edit these to define what "ready to publish" means ----
THRESHOLDS = {
    "max_http_failure_rate": 0.05,     # 5% of requests may fail
    "max_p95_latency_ms": 500,         # 95th percentile latency ceiling
    "max_pod_recovery_seconds": 15,    # how fast a killed pod must be replaced
    "max_bruteforce_processed": 30,    # max attempts allowed through before blocking
    # More network errors than this and the security measurement is not
    # trustworthy: an unreachable target must never pass the security pillar.
    "max_security_network_error_rate": 0.05,
}


def run(cmd, **kwargs):
    print(f"$ {' '.join(cmd)}")
    return subprocess.run(cmd, check=False, **kwargs)


def kubectl(*args):
    """Runs kubectl with captured output.

    This is the single seam through which the orchestrator talks to the
    cluster, which also keeps the chaos logic testable without a live cluster.
    """
    return run(["kubectl", *args], capture_output=True, text=True)


def kubectl_json(*args):
    """Runs kubectl and parses its stdout as JSON.

    Returns (data, error); exactly one of the two is None.
    """
    proc = kubectl(*args)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip() or "no output"
        return None, f"kubectl {' '.join(args)} failed (exit {proc.returncode}): {detail}"
    try:
        return json.loads(proc.stdout), None
    except json.JSONDecodeError as exc:
        return None, f"kubectl {' '.join(args)} returned unparseable JSON: {exc}"


def cluster_pod_states():
    """Returns {pod_name: {"uid", "ready"}} for the target application's pods.

    "ready" means the pod is Running, has a True Ready condition and is not
    being deleted, so the result can be used as recovery evidence.
    """
    data, error = kubectl_json(
        "get", "pods", "-n", APP_NAMESPACE, "-l", APP_LABEL_SELECTOR, "-o", "json"
    )
    if data is None:
        return None, error
    states = {}
    for item in data.get("items", []) or []:
        metadata = item.get("metadata", {}) or {}
        status = item.get("status", {}) or {}
        ready_condition = any(
            condition.get("type") == "Ready" and condition.get("status") == "True"
            for condition in status.get("conditions", []) or []
        )
        states[metadata.get("name", "<unnamed>")] = {
            "uid": metadata.get("uid"),
            "ready": bool(
                ready_condition
                and status.get("phase") == "Running"
                and not metadata.get("deletionTimestamp")
            ),
        }
    return states, None


def ready_pod_count(states):
    """Number of pods in `states` that count towards full strength."""
    return sum(1 for state in states.values() if state["ready"])


def run_load_test(base_url: str):
    """Runs k6 in the background so chaos can be injected mid-test.

    The absolute summary path is passed explicitly so the k6 summary does not
    depend on the working directory k6 happens to be started from.
    """
    load_test_path = ROOT / "load-testing" / "load_test.js"
    summary_path = RESULTS_DIR / "results_phase3.json"
    print("\n=== Phase 3: Starting load test (background) ===")
    cmd = [
        "k6", "run",
        "--env", f"BASE_URL={base_url}",
        "--env", f"K6_SUMMARY_PATH={summary_path}",
        str(load_test_path),
    ]
    print(f"$ {' '.join(cmd)}")
    try:
        return subprocess.Popen(cmd, cwd=str(ROOT / "load-testing"))
    except FileNotFoundError:
        print("ERROR: k6 was not found on PATH — install k6 before running the gate.")
        return None


def chaos_failure(reason, detail=None):
    """Builds a FAIL chaos result.

    A FAIL never carries a recovery time, so the report can never present an
    already-healthy pod as "recovered".
    """
    result = {
        "status": "FAIL",
        "reason": reason,
        "detail": [line for line in (detail or []) if line],
        "disruption_observed": False,
        "pod_recovery_seconds": None,
    }
    print(f"Chaos experiment: FAIL — {reason}")
    for line in result["detail"]:
        print(f"  {line}")
    return result


def trigger_chaos():
    """Applies the pod-kill experiment and reports what actually happened.

    A chaos experiment only counts as PASS when every one of these holds:
      1. the Chaos Mesh PodChaos CRD exists (Chaos Mesh is installed)
      2. `kubectl apply` of chaos/podchaos.yaml succeeded
      3. the PodChaos resource really exists in the cluster
      4. that resource targets the application under test
      5. a pod-level disruption was really observed
      6. the Deployment returned to full Ready strength afterwards
    A recovery time is only produced in case 6, and it is measured from the
    moment the disruption was observed — never from an already healthy state.
    """
    print(f"\n=== Phase 4: Waiting {LOAD_TEST_RAMP_INTO_CHAOS}s into load test, then killing a pod ===")
    time.sleep(LOAD_TEST_RAMP_INTO_CHAOS)
    chaos_file = ROOT / "chaos" / "podchaos.yaml"

    # 1. Without Chaos Mesh the experiment is a no-op, and the pods that are
    #    already running would look like an instant recovery.
    crd = kubectl("get", "crd", "podchaos.chaos-mesh.org")
    if crd.returncode != 0:
        return chaos_failure(
            "Chaos Mesh is not installed (CRD podchaos.chaos-mesh.org not found), "
            "so no chaos experiment ran",
            [(crd.stderr or crd.stdout or "").strip()],
        )

    # 2. The expected replica count comes from the live Deployment, not a guess.
    deployment, error = kubectl_json("get", "deployment", APP_NAME, "-n", APP_NAMESPACE, "-o", "json")
    if deployment is None:
        return chaos_failure(f"cannot read Deployment/{APP_NAME}: {error}")
    expected_replicas = (deployment.get("spec") or {}).get("replicas")
    if not expected_replicas:
        return chaos_failure(
            f"Deployment/{APP_NAME} reports no usable replica count",
            [f"spec.replicas={expected_replicas!r}"],
        )

    # 3. Snapshot the pods before the experiment: their UIDs are the evidence
    #    that a pod really disappeared.
    before_states, error = cluster_pod_states()
    if before_states is None:
        return chaos_failure(f"cannot list the target app's pods: {error}")
    before_ready = ready_pod_count(before_states)
    if before_ready < expected_replicas:
        return chaos_failure(
            f"the target app was not healthy before the experiment "
            f"({before_ready}/{expected_replicas} pods Ready), so a recovery time would be meaningless"
        )

    # 4. Clear leftovers so a re-run re-creates (and re-triggers) the experiment.
    stale = kubectl("delete", "-f", str(chaos_file), "--ignore-not-found")
    if stale.returncode != 0:
        print("Warning: could not clear a stale PodChaos resource: "
              f"{(stale.stderr or stale.stdout or '').strip()}")

    # 5. Apply the experiment. A failure here is a FAIL verdict, never a
    #    silent skip: check=False is used for the captured output, but the
    #    return code is inspected explicitly.
    applied = kubectl("apply", "-f", str(chaos_file))
    if applied.returncode != 0:
        return chaos_failure(
            "kubectl apply of the PodChaos experiment failed",
            [(applied.stderr or applied.stdout or "").strip()],
        )
    if applied.stdout.strip():
        print(applied.stdout.strip())

    # 6. Creating the object is not the same as creating the resource.
    experiment, error = kubectl_json("get", "podchaos", PODCHAOS_NAME, "-n", APP_NAMESPACE, "-o", "json")
    if experiment is None:
        return chaos_failure(
            "the PodChaos resource was not created, so the experiment never ran", [error]
        )

    # 7. ...and it must target the application under test.
    selector = (experiment.get("spec") or {}).get("selector") or {}
    label_selectors = selector.get("labelSelectors") or {}
    namespaces = selector.get("namespaces") or []
    if label_selectors.get("app") != APP_NAME or APP_NAMESPACE not in namespaces:
        return chaos_failure(
            "the PodChaos resource does not target the application under test",
            [f"expected app={APP_NAME} in namespace {APP_NAMESPACE}; found "
             f"labelSelectors={label_selectors} namespaces={namespaces}"],
        )


    # 8. Wait for a real, observable disruption. Everything above only proved
    #    that an object was created, not that any pod was affected.
    disruption_at = None
    disruption_evidence = ""
    deadline = time.time() + CHAOS_DISRUPTION_TIMEOUT
    while time.time() < deadline:
        after_states, error = cluster_pod_states()
        if after_states is None:
            return chaos_failure(
                f"cannot list the target app's pods while waiting for the disruption: {error}"
            )
        removed = sorted(set(before_states) - set(after_states))
        replaced = sorted(
            name for name in set(before_states) & set(after_states)
            if before_states[name]["uid"] != after_states[name]["uid"]
        )
        after_ready = ready_pod_count(after_states)
        if removed or replaced or after_ready < expected_replicas:
            disruption_at = time.time()
            disruption_evidence = (
                f"pods removed: {removed or 'none'}; pods replaced: {replaced or 'none'}; "
                f"Ready pods: {after_ready}/{expected_replicas}"
            )
            break
        time.sleep(POD_POLL_INTERVAL)

    if disruption_at is None:
        return chaos_failure(
            f"no pod-level disruption was observed within {CHAOS_DISRUPTION_TIMEOUT}s of applying the "
            "experiment; the healthy pods that are still running are NOT recovery evidence",
            [f"pods before the experiment: {sorted(before_states) or 'none'}"],
        )
    print(f"Disruption observed: {disruption_evidence}")

    # 9. Only now is a recovery time meaningful, and it is measured from the
    #    observed disruption rather than from the start of the experiment.
    recovery_at = None
    deadline = time.time() + CHAOS_RECOVERY_TIMEOUT
    while time.time() < deadline:
        states, error = cluster_pod_states()
        if states is None:
            return chaos_failure(
                f"cannot list the target app's pods while waiting for recovery: {error}"
            )
        if ready_pod_count(states) == expected_replicas:
            recovery_at = time.time()
            break
        time.sleep(POD_POLL_INTERVAL)

    if recovery_at is None:
        return chaos_failure(
            f"the Deployment did not return to {expected_replicas} Ready pods within "
            f"{CHAOS_RECOVERY_TIMEOUT}s of the observed disruption",
            [disruption_evidence],
        )

    recovery_seconds = round(recovery_at - disruption_at, 2)
    print(f"Pod recovery time: {recovery_seconds}s (measured from the observed disruption)")
    return {
        "status": "PASS",
        "reason": f"pod disruption observed and recovered in {recovery_seconds}s",
        "detail": [disruption_evidence],
        "disruption_observed": True,
        "pod_recovery_seconds": recovery_seconds,
    }



def load_existing_result(path):
    """Reads a previously written result file, or None if it is missing/invalid."""
    if not path.exists():
        return None
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Warning: could not read {path}: {exc}")
        return None


def run_security_test(base_url: str, mode: str):
    """Runs the brute-force attack and returns its parsed result.

    mode="before" always writes results/security_before.json and mode="after"
    always writes results/security_after.json, so a hardened run can never end
    up in the unprotected baseline file.
    """
    output_path = SECURITY_BASELINE_PATH if mode == "before" else SECURITY_AFTER_PATH
    script = ROOT / "security" / "bruteforce_test.py"
    print(f"\n=== Phase 5: Running brute-force test ({mode}) ===")
    proc = run([
        sys.executable, str(script),
        "--url", base_url,
        "--attempts", "200",
        "--mode", mode,
    ])
    if proc.returncode != 0:
        print(f"Warning: the security test exited with code {proc.returncode}")
    return load_existing_result(output_path)


def load_or_create_baseline(base_url: str):
    """Returns the unprotected baseline, measuring it only if it is missing.

    The baseline is deliberately never overwritten: re-running the gate after
    hardening the app must not replace the unprotected measurement with a
    protected one. Delete results/security_before.json to re-measure it.
    """
    existing = load_existing_result(SECURITY_BASELINE_PATH)
    if existing is not None:
        print(f"\n=== Phase 5: Reusing the existing baseline "
              f"{SECURITY_BASELINE_PATH.relative_to(ROOT)} (delete the file to re-measure it)")
        return existing
    return run_security_test(base_url, "before")


def load_k6_summary():
    """Returns the k6 summary written by load_test.js, or None if it is absent."""
    summary_path = RESULTS_DIR / "results_phase3.json"
    summary = load_existing_result(summary_path)
    if summary is None:
        print(f"Warning: no usable k6 summary at {summary_path}")
    return summary


def score_and_report(k6_summary, chaos_result, security_before, security_after):
    """Scores the three pillars, writes the readiness report, returns the verdict.

    Returns True only when every pillar has passed. Missing data counts as a
    failure: the gate never silently skips a required pillar.
    """
    lines = ["# Readiness Report\n"]
    verdicts = []

    # --- Load / stress scoring ---
    lines.append("## Stress / Load Test\n")
    if k6_summary:
        metrics = k6_summary.get("metrics", {})
        fail_rate = metrics.get("http_req_failed", {}).get("values", {}).get("rate", None)
        p95 = metrics.get("http_req_duration", {}).get("values", {}).get("p(95)", None)
        if fail_rate is not None:
            ok = fail_rate <= THRESHOLDS["max_http_failure_rate"]
            verdicts.append(ok)
            lines.append(f"- HTTP failure rate: {fail_rate:.2%} "
                          f"(threshold: {THRESHOLDS['max_http_failure_rate']:.0%}) "
                          f"— {'PASS' if ok else 'FAIL'}")
        if p95 is not None:
            ok = p95 <= THRESHOLDS["max_p95_latency_ms"]
            verdicts.append(ok)
            lines.append(f"- p95 latency: {p95:.1f}ms "
                          f"(threshold: {THRESHOLDS['max_p95_latency_ms']}ms) "
                          f"— {'PASS' if ok else 'FAIL'}")
        if fail_rate is None and p95 is None:
            verdicts.append(False)
            lines.append("- k6 summary contains neither http_req_failed nor http_req_duration "
                          "metrics — FAIL")
    else:
        verdicts.append(False)
        lines.append("- No load test evidence (results/results_phase3.json missing or unreadable) "
                      "— FAIL")
    lines.append("")

    # --- Chaos / integrity scoring ---
    lines.append("## Infrastructure Chaos / Integrity\n")
    recovery = chaos_result.get("pod_recovery_seconds")
    if chaos_result.get("status") == "PASS" and recovery is not None:
        ok = recovery <= THRESHOLDS["max_pod_recovery_seconds"]
        verdicts.append(ok)
        lines.append(f"- Pod recovery time: {recovery}s "
                      f"(threshold: {THRESHOLDS['max_pod_recovery_seconds']}s) "
                      f"— {'PASS' if ok else 'FAIL'}")
    else:
        verdicts.append(False)
        lines.append("- Chaos experiment did not produce a recovery measurement — FAIL")
        lines.append(f"  Reason: {chaos_result.get('reason', 'no chaos evidence recorded')}")
    for detail in chaos_result.get("detail", []) or []:
        lines.append(f"  Evidence: {detail}")
    lines.append("")

    # --- Security scoring ---
    lines.append("## Security / Threat Resilience\n")
    network_limit = THRESHOLDS["max_security_network_error_rate"]
    lines.append(f"- Network-error rule: the security pillar FAILS if no request reaches the target, "
                  f"or if more than {network_limit:.0%} of attempts end in a network error "
                  f"(an unreachable target cannot pass).")
    lines.append("")

    # Baseline: must exist, and must describe the UNPROTECTED endpoint.
    if security_before is None:
        verdicts.append(False)
        lines.append("- Baseline (results/security_before.json): missing or unreadable, so the "
                      "unprotected starting point is unknown — FAIL")
    else:
        attempts = security_before.get("total_attempts", 0) or 0
        processed = security_before.get("processed_by_server", 0) or 0
        blocked = security_before.get("blocked", 0) or 0
        errors = security_before.get("network_errors", 0) or 0
        recorded_mode = security_before.get("mode")
        lines.append(f"- Baseline (mode={recorded_mode or 'not recorded'}): {processed} of {attempts} "
                      f"attempts processed, {blocked} blocked with HTTP 429, {errors} network errors")
        if (processed + blocked) == 0:
            verdicts.append(False)
            lines.append(f"- Baseline target unreachable: none of the {attempts} attempts produced an "
                          f"HTTP response ({errors} network errors) — FAIL")
        elif attempts and errors / attempts > network_limit:
            verdicts.append(False)
            lines.append(f"- Baseline network errors: {errors}/{attempts} ({errors / attempts:.1%}) "
                          f"exceed the {network_limit:.0%} limit, so the measurement is not "
                          f"trustworthy — FAIL")
        elif recorded_mode and recorded_mode != "before":
            verdicts.append(False)
            lines.append(f"- Baseline records mode={recorded_mode}, so it is not an unprotected "
                          f"measurement — FAIL")
        elif blocked > 0:
            verdicts.append(False)
            lines.append(f"- Baseline is not unprotected: {blocked} of {attempts} attempts were already "
                          f"blocked with HTTP 429, so RATE_LIMIT_ENABLED was true when it was measured. "
                          f"Re-measure it with RATE_LIMIT_ENABLED=false (delete "
                          f"results/security_before.json first) — FAIL")
        else:
            verdicts.append(True)
            lines.append("- Baseline measures an unprotected endpoint — PASS")

    # "After" run: mandatory evidence that protection is actually active.
    if security_after is None:
        verdicts.append(False)
        lines.append("- Hardened state (results/security_after.json): missing, so protection cannot be "
                      "confirmed. Set RATE_LIMIT_ENABLED=true, redeploy, then re-run with "
                      "--security-mode after — FAIL")
    else:
        attempts = security_after.get("total_attempts", 0) or 0
        processed = security_after.get("processed_by_server", 0) or 0
        blocked = security_after.get("blocked", 0) or 0
        errors = security_after.get("network_errors", 0) or 0
        lines.append(f"- Hardened (mode={security_after.get('mode') or 'not recorded'}): {processed} of "
                      f"{attempts} attempts processed, {blocked} blocked with HTTP 429, {errors} "
                      f"network errors")
        if (processed + blocked) == 0:
            verdicts.append(False)
            lines.append(f"- Hardened target unreachable: none of the {attempts} attempts produced an "
                          f"HTTP response ({errors} network errors) — FAIL")
        elif attempts and errors / attempts > network_limit:
            verdicts.append(False)
            lines.append(f"- Hardened network errors: {errors}/{attempts} ({errors / attempts:.1%}) "
                          f"exceed the {network_limit:.0%} limit, so the measurement is not "
                          f"trustworthy — FAIL")
        else:
            ok = blocked > 0 and processed <= THRESHOLDS["max_bruteforce_processed"]
            verdicts.append(ok)
            lines.append(f"- Attempts processed before blocking: {processed} "
                          f"(threshold: {THRESHOLDS['max_bruteforce_processed']}); "
                          f"{'HTTP 429 responses observed' if blocked else 'no HTTP 429 responses seen'} "
                          f"— {'PASS' if ok else 'FAIL'}")
    lines.append("")
    lines.append("- Scope note: the rate limiter is in-memory and therefore PER POD. With 3 replicas the "
                  "effective limit is up to 5 attempts per 60-second window for each pod, not a global "
                  "limit for the whole application.")
    lines.append("")

    # --- Overall verdict ---
    overall_pass = bool(verdicts) and all(verdicts)
    overall = "READY TO PUBLISH" if overall_pass else "NOT READY — see failures above"
    lines.insert(1, f"**Overall verdict: {overall}**\n")

    report_path = RESULTS_DIR / "readiness_report.md"
    report_path.write_text("\n".join(lines))
    print(f"\nReadiness report written to {report_path}")
    print(f"\nOVERALL VERDICT: {overall}")
    print(f"EXIT CODE: {0 if overall_pass else 1} "
          "(0 = resilience gate passed, non-zero = resilience gate failed)")
    return overall_pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True, help="Live URL of the deployed app")
    parser.add_argument(
        "--security-mode", choices=("before", "after"), default="before",
        help="'before' measures the unprotected baseline (RATE_LIMIT_ENABLED=false) into "
             "results/security_before.json, reusing an existing baseline instead of overwriting "
             "it; 'after' verifies the hardened state (RATE_LIMIT_ENABLED=true) into "
             "results/security_after.json. Only a run with --security-mode after can pass the "
             "security pillar, because it is the only one that confirms protection is active",
    )
    args = parser.parse_args()

    load_proc = run_load_test(args.base_url)
    chaos_result = trigger_chaos()
    if load_proc is not None:
        load_proc.wait()  # wait for k6 to finish its full ramp

    if args.security_mode == "before":
        security_before = load_or_create_baseline(args.base_url)
        # A previously recorded "after" measurement says nothing about the app
        # as it is deployed right now, so it is deliberately not reused here.
        security_after = None
    else:
        security_before = load_existing_result(SECURITY_BASELINE_PATH)
        security_after = run_security_test(args.base_url, "after")

    k6_summary = load_k6_summary()
    overall_pass = score_and_report(k6_summary, chaos_result, security_before, security_after)
    return 0 if overall_pass else 1


if __name__ == "__main__":
    sys.exit(main())
