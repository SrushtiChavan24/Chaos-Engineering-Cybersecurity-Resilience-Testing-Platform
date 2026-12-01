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
import math
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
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
APP_READINESS_TIMEOUT_SECONDS = 60
APP_READINESS_POLL_INTERVAL_SECONDS = 2
K6_PROCESS_TIMEOUT_SECONDS = 240  # load script runs 120s; allow bounded shutdown overhead
K6_TERMINATE_TIMEOUT_SECONDS = 5
KUBECTL_TIMEOUT_SECONDS = 30
KUBECTL_TIMEOUT_RETURN_CODE = 124
KUBECTL_LAUNCH_ERROR_RETURN_CODE = 127
SECURITY_TEST_TIMEOUT_SECONDS = 660  # 200 attempts at 3s each plus orchestration overhead
SECURITY_TEST_ATTEMPTS = 200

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
    Timeouts and launch errors are returned as nonzero process results so
    callers cannot mistake missing command output for successful evidence.
    """
    command = ["kubectl", *args]
    try:
        return run(
            command,
            capture_output=True,
            text=True,
            timeout=KUBECTL_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            command,
            KUBECTL_TIMEOUT_RETURN_CODE,
            stdout="",
            stderr=f"kubectl timed out after {KUBECTL_TIMEOUT_SECONDS}s",
        )
    except OSError as exc:
        return subprocess.CompletedProcess(
            command,
            KUBECTL_LAUNCH_ERROR_RETURN_CODE,
            stdout="",
            stderr=f"could not start kubectl: {exc}",
        )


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


def collect_app_readiness_diagnostics():
    """Log the Kubernetes state needed to diagnose failed post-chaos recovery."""
    commands = (
        ("get", "pods", "-n", APP_NAMESPACE, "-l", APP_LABEL_SELECTOR, "-o", "wide"),
        ("get", "deployment", APP_NAME, "-n", APP_NAMESPACE, "-o", "yaml"),
        ("get", "service", "target-app-service", "-n", APP_NAMESPACE, "-o", "yaml"),
        ("get", "endpoints", "target-app-service", "-n", APP_NAMESPACE, "-o", "yaml"),
        ("get", "events", "-n", APP_NAMESPACE, "--sort-by=.lastTimestamp"),
    )
    for args in commands:
        try:
            result = kubectl(*args)
            output = (result.stdout or result.stderr or "").strip() or "no output"
            _safe_log(
                f"Readiness diagnostic: kubectl {' '.join(args)} "
                f"(exit {result.returncode})\n{output}"
            )
        except Exception as exc:
            _safe_log(
                f"Readiness diagnostic failed for kubectl {' '.join(args)}: "
                f"{type(exc).__name__}: {exc}"
            )


def wait_for_app_readiness(base_url: str, timeout=APP_READINESS_TIMEOUT_SECONDS):
    """Wait for all desired replicas to be Ready, a ready Service endpoint, and HTTP 200 from /health."""
    deadline = time.monotonic() + timeout
    last_problem = "application readiness has not yet been verified"
    while True:
        deployment, error = kubectl_json(
            "get", "deployment", APP_NAME, "-n", APP_NAMESPACE, "-o", "json"
        )
        if deployment is None:
            last_problem = error
        else:
            spec = deployment.get("spec") or {}
            status = deployment.get("status") or {}
            replicas = spec.get("replicas")
            ready = status.get("readyReplicas", 0)
            if replicas is None or replicas < 1 or ready != replicas:
                last_problem = f"Deployment/{APP_NAME} Ready replicas: {ready}/{replicas}"
            else:
                endpoints, error = kubectl_json(
                    "get", "endpoints", "target-app-service",
                    "-n", APP_NAMESPACE, "-o", "json",
                )
                if endpoints is None:
                    last_problem = error
                elif not any(
                    subset.get("addresses")
                    for subset in (endpoints.get("subsets") or [])
                ):
                    last_problem = "Service/target-app-service has no ready endpoints"
                else:
                    try:
                        with urllib.request.urlopen(
                            f"{base_url.rstrip('/')}/health", timeout=3
                        ) as response:
                            if response.status == 200:
                                return True
                            last_problem = f"/health returned HTTP {response.status}"
                    except (OSError, urllib.error.URLError) as exc:
                        last_problem = f"/health is not ready: {exc}"

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(APP_READINESS_POLL_INTERVAL_SECONDS, remaining))

    _safe_log(
        f"ERROR: application did not become ready within {timeout}s: {last_problem}"
    )
    collect_app_readiness_diagnostics()
    return False


def run_load_test(base_url: str):
    """Runs k6 in the background so chaos can be injected mid-test.

    Each run gets a fresh summary path so an old or partial result cannot be
    mistaken for evidence from this run. The absolute path is passed explicitly
    so the summary does not depend on k6's working directory.
    """
    load_test_path = ROOT / "load-testing" / "load_test.js"
    while True:
        summary_path = RESULTS_DIR / f"results_phase3_{uuid.uuid4().hex}.json"
        if not summary_path.exists():
            break
    print("\n=== Phase 3: Starting load test (background) ===")
    cmd = [
        "k6", "run",
        "--env", f"BASE_URL={base_url}",
        "--env", f"K6_SUMMARY_PATH={summary_path}",
        str(load_test_path),
    ]
    print(f"$ {' '.join(cmd)}")
    load_proc = None
    try:
        load_proc = subprocess.Popen(cmd, cwd=str(ROOT / "load-testing"))
        deadline = time.monotonic() + K6_PROCESS_TIMEOUT_SECONDS
        return load_proc, summary_path, deadline
    except (KeyboardInterrupt, SystemExit) as exc:
        if load_proc is not None:
            _reap_k6_during_interruption(load_proc, exc)
        raise
    except OSError as exc:
        if load_proc is None and isinstance(exc, FileNotFoundError):
            message = (
                "ERROR: k6 was not found on PATH — install k6 before running the gate."
            )
        elif load_proc is None:
            message = f"ERROR: could not start k6: {type(exc).__name__}: {exc}"
        else:
            _reap_k6_during_interruption(load_proc, exc)
            message = (
                "ERROR: k6 started but its timeout could not be initialized: "
                f"{type(exc).__name__}: {exc}"
            )
        _safe_log(message)
        return None, summary_path, None
    except Exception as exc:
        if load_proc is None:
            raise
        _reap_k6_during_interruption(load_proc, exc)
        message = (
            "ERROR: k6 started but its timeout could not be initialized: "
            f"{type(exc).__name__}: {exc}"
        )
        _safe_log(message)
        return None, summary_path, None


def _safe_log(message):
    """Log without allowing a closed output stream to interrupt cleanup."""
    try:
        print(message)
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
    return None


def wait_for_load_test(load_proc, summary_path, deadline):
    """Waits for k6 within a bound and reads only successful-run evidence."""
    remaining = max(0, deadline - time.monotonic())
    try:
        return_code = load_proc.wait(timeout=remaining)
    except subprocess.TimeoutExpired:
        wait_failure = (
            f"k6 exceeded {K6_PROCESS_TIMEOUT_SECONDS}s while waiting for the load test"
        )
    except Exception as exc:
        wait_failure = f"could not wait for k6: {type(exc).__name__}: {exc}"
    else:
        wait_failure = None

    if wait_failure is not None:
        try:
            reaped, reap_detail = terminate_and_reap_load_test(load_proc)
        except (KeyboardInterrupt, SystemExit) as exc:
            message = (
                f"ERROR: {wait_failure}; k6 cleanup was interrupted by "
                f"{type(exc).__name__}: {exc}; reaping is unconfirmed."
            )
            _safe_log(message)
            raise
        except Exception as exc:
            reaped = False
            reap_detail = f"reaper raised {type(exc).__name__}: {exc}"
        if reaped:
            message = f"ERROR: {wait_failure}; k6 was stopped and reaped."
            if reap_detail:
                message += f" Reaping details: {reap_detail}"
        else:
            message = (
                f"ERROR: {wait_failure}; k6 cleanup could not be confirmed: "
                f"{reap_detail or 'the process did not exit'}"
            )
        log_error = _safe_log(message)
        if log_error:
            return None
        return None

    if return_code != 0:
        print(f"ERROR: k6 exited with code {return_code}; its summary will not be used.")
        return None

    return load_k6_summary(summary_path)


def terminate_and_reap_load_test(load_proc):
    """Stop k6 and return whether a bounded wait confirmed it was reaped."""
    errors = []
    try:
        load_proc.terminate()
    except Exception as exc:
        errors.append(f"terminate failed: {type(exc).__name__}: {exc}")

    try:
        load_proc.wait(timeout=K6_TERMINATE_TIMEOUT_SECONDS)
        return True, "; ".join(errors) or None
    except subprocess.TimeoutExpired:
        errors.append("k6 did not exit after graceful termination")
    except Exception as exc:
        errors.append(f"wait after termination failed: {type(exc).__name__}: {exc}")

    try:
        load_proc.kill()
    except Exception as exc:
        errors.append(f"kill failed: {type(exc).__name__}: {exc}")

    try:
        load_proc.wait(timeout=K6_TERMINATE_TIMEOUT_SECONDS)
        return True, "; ".join(errors) or None
    except subprocess.TimeoutExpired:
        errors.append(
            f"final reap timed out after {K6_TERMINATE_TIMEOUT_SECONDS}s"
        )
    except Exception as exc:
        errors.append(f"final reap failed: {type(exc).__name__}: {exc}")
    return False, "; ".join(errors)


def _reap_k6_during_interruption(load_proc, interruption):
    """Make bounded k6 cleanup attempts without replacing an interruption."""
    try:
        reaped, detail = terminate_and_reap_load_test(load_proc)
    except (KeyboardInterrupt, SystemExit) as exc:
        reaped = False
        detail = f"reaper interrupted by {type(exc).__name__}: {exc}"
    except Exception as exc:
        reaped = False
        detail = f"reaper raised {type(exc).__name__}: {exc}"

    interruption_name = type(interruption).__name__
    if reaped:
        message = f"k6 was reaped while handling {interruption_name}"
        if detail:
            message += f"; reaping details: {detail}"
        _safe_log(message)
    else:
        _safe_log(
            f"k6 cleanup failed while handling {interruption_name}: "
            f"{detail or 'the process did not exit'}"
        )


def chaos_failure(reason, detail=None, disruption_observed=False):
    """Builds a FAIL chaos result while preserving actual disruption evidence.

    A failed recovery must not erase evidence that a pod was disrupted.
    Recovery time is only reported when recovery was successfully measured.
    """
    result = {
        "status": "FAIL",
        "reason": reason,
        "detail": [line for line in (detail or []) if line],
        "disruption_observed": disruption_observed,
        "pod_recovery_seconds": None,
        "cleanup_confirmed": None,
    }
    messages = [f"Chaos experiment: FAIL — {reason}"] + [
        f"  {line}" for line in result["detail"]
    ]
    logging_errors = []
    for message in messages:
        log_error = _safe_log(message)
        if log_error:
            logging_errors.append(f"chaos logging failed: {log_error}")
    result["detail"].extend(logging_errors)
    return result


def finish_chaos_result(result, chaos_file):
    """Delete the PodChaos resource without losing the experiment result."""
    cleanup_error = None
    cleanup_exception = False

    try:
        cleanup = kubectl(
            "delete", "-f", str(chaos_file), "--ignore-not-found"
        )
    except OSError as exc:
        cleanup_error = f"could not start kubectl delete: {exc}"
        cleanup_exception = True
    except Exception as exc:
        cleanup_error = (
            f"kubectl delete raised {type(exc).__name__}: {exc}"
        )
        cleanup_exception = True
    else:
        try:
            return_code = cleanup.returncode
            if return_code != 0:
                cleanup_error = (
                    cleanup.stderr or cleanup.stdout
                    or "kubectl returned a non-zero exit code without details"
                ).strip()
        except Exception as exc:
            cleanup_error = (
                "could not confirm cleanup from the kubectl result: "
                f"{type(exc).__name__}: {exc}"
            )
            cleanup_exception = True

    try:
        finished = dict(result)
        original_reason = finished.get("reason", "Chaos experiment failed")
        original_detail = list(finished.get("detail") or [])
    except Exception as exc:
        finished = {
            "status": "FAIL",
            "reason": "PodChaos cleanup failed",
            "detail": [],
            "disruption_observed": False,
            "pod_recovery_seconds": None,
        }
        original_reason = finished["reason"]
        original_detail = []
        cleanup_error = (
            "could not preserve the experiment result while finalizing: "
            f"{type(exc).__name__}: {exc}"
        )
        cleanup_exception = True

    finished["detail"] = original_detail
    finished["cleanup_confirmed"] = cleanup_error is None
    if cleanup_error is not None:
        finished["status"] = "FAIL"
        finished["reason"] = f"{original_reason}; PodChaos cleanup failed"
        finished["detail"].append(f"PodChaos cleanup error: {cleanup_error}")
        if cleanup_exception:
            finished["_unexpected_exception"] = True
        log_error = _safe_log(f"PodChaos cleanup: FAIL — {cleanup_error}")
        if log_error:
            finished["detail"].append(
                f"PodChaos cleanup logging failed: {log_error}"
            )
        return finished

    log_error = _safe_log("PodChaos cleanup: successful")
    if log_error:
        finished["detail"].append(
            f"PodChaos cleanup succeeded, but logging failed: {log_error}"
        )
    return finished


def _chaos_finalizer_failure(result, exc):
    """Report unconfirmed finalization without losing experiment evidence."""
    failure = dict(result)
    original_reason = failure.get("reason", "Chaos experiment failed")
    details = list(failure.get("detail") or [])
    failure["status"] = "FAIL"
    failure["reason"] = f"{original_reason}; PodChaos cleanup failed"
    failure["detail"] = details + [
        "PodChaos cleanup could not be confirmed because finalization raised "
        f"{type(exc).__name__}: {exc}"
    ]
    failure["cleanup_confirmed"] = False
    failure["_unexpected_exception"] = True
    log_error = _safe_log(
        "PodChaos cleanup: FAIL — finalizer raised "
        f"{type(exc).__name__}: {exc}"
    )
    if log_error:
        failure["detail"].append(
            f"PodChaos cleanup logging failed: {log_error}"
        )
    return failure


def _observe_applied_chaos(before_states, expected_replicas, evidence):
    """Observe the applied PodChaos and return its measured result."""
    experiment, error = kubectl_json(
        "get", "podchaos", PODCHAOS_NAME, "-n", APP_NAMESPACE, "-o", "json"
    )
    if experiment is None:
        return chaos_failure(
            "the PodChaos resource was not created, so the experiment never ran",
            [error],
        )

    selector = (experiment.get("spec") or {}).get("selector") or {}
    label_selectors = selector.get("labelSelectors") or {}
    namespaces = selector.get("namespaces") or []
    if label_selectors.get("app") != APP_NAME or APP_NAMESPACE not in namespaces:
        return chaos_failure(
            "the PodChaos resource does not target the application under test",
            [
                f"expected app={APP_NAME} in namespace {APP_NAMESPACE}; found "
                f"labelSelectors={label_selectors} namespaces={namespaces}"
            ],
        )

    disruption_at = None
    disruption_evidence = ""
    deadline = time.monotonic() + CHAOS_DISRUPTION_TIMEOUT
    while time.monotonic() < deadline:
        after_states, error = cluster_pod_states()
        if after_states is None:
            return chaos_failure(
                "cannot list the target app's pods while waiting for the disruption: "
                f"{error}"
            )
        removed = sorted(set(before_states) - set(after_states))
        replaced = sorted(
            name for name in set(before_states) & set(after_states)
            if before_states[name]["uid"] != after_states[name]["uid"]
        )
        after_ready = ready_pod_count(after_states)
        if removed or replaced or after_ready < expected_replicas:
            disruption_at = time.monotonic()
            disruption_evidence = (
                f"pods removed: {removed or 'none'}; pods replaced: "
                f"{replaced or 'none'}; Ready pods: {after_ready}/{expected_replicas}"
            )
            evidence["disruption_observed"] = True
            evidence["detail"] = [disruption_evidence]
            break
        time.sleep(POD_POLL_INTERVAL)

    if disruption_at is None:
        return chaos_failure(
            f"no pod-level disruption was observed within "
            f"{CHAOS_DISRUPTION_TIMEOUT}s of applying the experiment; the healthy "
            "pods that are still running are NOT recovery evidence",
            [f"pods before the experiment: {sorted(before_states) or 'none'}"],
        )
    print(f"Disruption observed: {disruption_evidence}")

    recovery_at = None
    deadline = time.monotonic() + CHAOS_RECOVERY_TIMEOUT
    while time.monotonic() < deadline:
        states, error = cluster_pod_states()
        if states is None:
            return chaos_failure(
                "cannot list the target app's pods while waiting for recovery: "
                f"{error}",
                [disruption_evidence],
                disruption_observed=True,
            )
        if ready_pod_count(states) == expected_replicas:
            recovery_at = time.monotonic()
            break
        time.sleep(POD_POLL_INTERVAL)

    if recovery_at is None:
        return chaos_failure(
            f"the Deployment did not return to {expected_replicas} Ready pods "
            f"within {CHAOS_RECOVERY_TIMEOUT}s of the observed disruption",
            [disruption_evidence],
            disruption_observed=True,
        )

    try:
        elapsed_recovery = recovery_at - disruption_at
        valid_recovery = (
            math.isfinite(elapsed_recovery) and elapsed_recovery >= 0
        )
    except (OverflowError, TypeError, ValueError):
        valid_recovery = False
        elapsed_recovery = None
    if not valid_recovery:
        return chaos_failure(
            "pod recovery time could not be measured as a finite, nonnegative duration",
            [disruption_evidence],
            disruption_observed=True,
        )

    recovery_seconds = round(elapsed_recovery, 2)
    if not math.isfinite(recovery_seconds) or recovery_seconds < 0:
        return chaos_failure(
            "pod recovery time could not be measured as a finite, nonnegative duration",
            [disruption_evidence],
            disruption_observed=True,
        )
    evidence["pod_recovery_seconds"] = recovery_seconds
    print(
        f"Pod recovery time: {recovery_seconds}s "
        "(measured from the observed disruption)"
    )
    return {
        "status": "PASS",
        "reason": f"pod disruption observed and recovered in {recovery_seconds}s",
        "detail": [disruption_evidence],
        "experiment_applied": True,
        "disruption_observed": True,
        "pod_recovery_seconds": recovery_seconds,
    }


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
            "could not verify the Chaos Mesh PodChaos CRD, so no chaos experiment ran",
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
        detail = (
            stale.stderr or stale.stdout
            or "kubectl returned a non-zero exit code without details"
        ).strip()
        return chaos_failure(
            "could not safely clear a stale PodChaos resource before applying",
            [detail],
        )

    # 5. Apply and observe the experiment. Every apply attempt is finalized
    #    exactly once, including exceptions and nonzero apply results.
    evidence = {
        "disruption_observed": False,
        "detail": [],
        "pod_recovery_seconds": None,
    }
    result = None
    pending_interrupt = None
    try:
        applied = kubectl("apply", "-f", str(chaos_file))
        if applied.returncode != 0:
            result = chaos_failure(
                "kubectl apply of the PodChaos experiment failed",
                [
                    (applied.stderr or applied.stdout or "").strip()
                    or "kubectl returned a non-zero exit code without details"
                ],
            )
        else:
            if applied.stdout.strip():
                print(applied.stdout.strip())
            result = _observe_applied_chaos(
                before_states, expected_replicas, evidence
            )
    except (KeyboardInterrupt, SystemExit) as exc:
        pending_interrupt = exc
        result = chaos_failure(
            "chaos experiment was interrupted",
            [f"{type(exc).__name__}: {exc}", *evidence["detail"]],
            disruption_observed=evidence["disruption_observed"],
        )
        result["pod_recovery_seconds"] = evidence["pod_recovery_seconds"]
        raise
    except Exception as exc:
        result = chaos_failure(
            "unexpected error while applying or observing the PodChaos experiment",
            [f"{type(exc).__name__}: {exc}"],
            disruption_observed=evidence["disruption_observed"],
        )
        result["detail"] = evidence["detail"] + result["detail"]
        result["pod_recovery_seconds"] = evidence["pod_recovery_seconds"]
        result["_unexpected_exception"] = True
    finally:
        if result is None:
            result = chaos_failure(
                "PodChaos lifecycle ended without a result",
                disruption_observed=evidence["disruption_observed"],
            )
            result["detail"] = list(evidence["detail"])
            result["pod_recovery_seconds"] = evidence["pod_recovery_seconds"]
        try:
            result = finish_chaos_result(result, chaos_file)
        except Exception as exc:
            result = _chaos_finalizer_failure(result, exc)
        except (KeyboardInterrupt, SystemExit) as exc:
            result = _chaos_finalizer_failure(result, exc)
            if pending_interrupt is None:
                raise

    return result



def load_existing_result(path):
    """Reads a previously written result file, or None if it is missing/invalid."""
    if not path.exists():
        return None
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        print(f"Warning: could not read {path}: {exc}")
        return None


def security_result_error(result, expected_mode):
    """Returns why a security result is incomplete or inconsistent."""
    if not isinstance(result, dict):
        return "result must be a JSON object"
    if result.get("mode") != expected_mode:
        return f"mode must be {expected_mode!r}"

    count_fields = (
        "total_attempts",
        "processed_by_server",
        "blocked",
        "network_errors",
    )
    for field in count_fields:
        value = result.get(field)
        if isinstance(value, bool) or not isinstance(value, int):
            return f"{field} must be an integer"
        if value < 0:
            return f"{field} must be nonnegative"

    attempts = result["total_attempts"]
    if attempts == 0:
        return "total_attempts must be positive"
    counted_attempts = (
        result["processed_by_server"] + result["blocked"] +
        result["network_errors"]
    )
    if counted_attempts != attempts:
        return "processed, blocked, and network error counts must sum to total_attempts"

    return None


def unique_security_output_path(mode):
    """Returns a fresh result path for one security-test process."""
    while True:
        output_path = RESULTS_DIR / f"security_{mode}_{uuid.uuid4().hex}.json"
        if not output_path.exists():
            return output_path


def preserve_security_result_if_missing(result, path):
    """Archive a valid run without replacing an existing historical result."""
    try:
        with path.open("x") as handle:
            json.dump(result, handle, indent=2)
    except FileExistsError:
        return
    except OSError as exc:
        print(f"Warning: could not preserve security result at {path}: {exc}")


def run_security_test(base_url: str, mode: str):
    """Runs one security check and returns only its fresh, validated result."""
    if mode not in ("before", "after"):
        print(f"ERROR: unsupported security test mode {mode!r}")
        return None

    output_path = unique_security_output_path(mode)
    script = ROOT / "security" / "bruteforce_test.py"
    print(f"\n=== Phase 5: Running brute-force test ({mode}) ===")
    try:
        proc = run([
            sys.executable, str(script),
            "--url", base_url,
            "--attempts", str(SECURITY_TEST_ATTEMPTS),
            "--mode", mode,
            "--output", str(output_path),
        ], timeout=SECURITY_TEST_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        print(
            f"ERROR: security test exceeded {SECURITY_TEST_TIMEOUT_SECONDS}s; "
            "its output will not be used."
        )
        return None
    except OSError as exc:
        print(f"ERROR: could not start the security test: {exc}")
        return None

    if proc.returncode != 0:
        print(f"ERROR: the security test exited with code {proc.returncode}; its output will not be used.")
        return None

    result = load_existing_result(output_path)
    error = security_result_error(result, mode)
    if error is not None:
        print(f"ERROR: invalid security test output at {output_path}: {error}")
        return None

    historical_path = (
        SECURITY_BASELINE_PATH if mode == "before" else SECURITY_AFTER_PATH
    )
    preserve_security_result_if_missing(result, historical_path)
    return result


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


def extract_k6_metrics(summary):
    """Return the validated HTTP failure rate and p95 from supported k6 schemas."""
    if not isinstance(summary, dict):
        raise ValueError("summary must be a JSON object")

    metrics = summary.get("metrics")
    if not isinstance(metrics, dict):
        raise ValueError("metrics must be a JSON object")

    required_metrics = (
        ("http_req_failed", "rate", "value", 0, 1),
        ("http_req_duration", "p(95)", "p(95)", 0, None),
    )
    extracted = []
    for metric_name, nested_name, flattened_name, minimum, maximum in required_metrics:
        metric = metrics.get(metric_name)
        if isinstance(metric, dict) and "values" in metric:
            values = metric.get("values")
            value = values.get(nested_name) if isinstance(values, dict) else None
            value_name = f"values.{nested_name}"
        else:
            value = metric.get(flattened_name) if isinstance(metric, dict) else None
            value_name = flattened_name
        label = f"{metric_name}.{value_name}"
        try:
            is_finite_number = (
                not isinstance(value, bool)
                and isinstance(value, (int, float))
                and math.isfinite(value)
            )
        except OverflowError:
            is_finite_number = False
        if not is_finite_number:
            raise ValueError(f"{label} must be a finite number")
        if value < minimum or (maximum is not None and value > maximum):
            raise ValueError(f"{label} is outside its valid range")
        extracted.append(value)

    return tuple(extracted)


def k6_summary_error(summary):
    """Returns why a k6 summary lacks the required, usable metrics."""
    try:
        extract_k6_metrics(summary)
    except ValueError as exc:
        return str(exc)
    return None


def load_k6_summary(summary_path):
    """Returns this run's valid k6 summary, or None if it is absent or invalid."""
    summary = load_existing_result(summary_path)
    if summary is None:
        print(f"Warning: no usable k6 summary at {summary_path}")
        return None

    error = k6_summary_error(summary)
    if error is not None:
        print(f"Warning: unusable k6 summary at {summary_path}: {error}")
        return None
    return summary


def _valid_recovery_seconds(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def score_and_report(k6_summary, chaos_result, security_before, security_after):
    """Scores the three pillars, writes the readiness report, returns the verdict.

    Returns True only when every pillar has passed. Missing data counts as a
    failure: the gate never silently skips a required pillar.
    """
    lines = ["# Readiness Report\n"]
    verdicts = []

    # --- Load / stress scoring ---
    lines.append("## Stress / Load Test\n")
    try:
        fail_rate, p95 = extract_k6_metrics(k6_summary)
    except ValueError as exc:
        k6_error = str(exc)
        verdicts.append(False)
        lines.append(f"- No usable k6 load-test evidence ({k6_error}) — FAIL")
    else:
        ok = fail_rate <= THRESHOLDS["max_http_failure_rate"]
        verdicts.append(ok)
        lines.append(f"- HTTP failure rate: {fail_rate:.2%} "
                      f"(threshold: {THRESHOLDS['max_http_failure_rate']:.0%}) "
                      f"— {'PASS' if ok else 'FAIL'}")

        ok = p95 <= THRESHOLDS["max_p95_latency_ms"]
        verdicts.append(ok)
        lines.append(f"- p95 latency: {p95:.1f}ms "
                      f"(threshold: {THRESHOLDS['max_p95_latency_ms']}ms) "
                      f"— {'PASS' if ok else 'FAIL'}")
    lines.append("")

    # --- Chaos / integrity scoring ---
    lines.append("## Infrastructure Chaos / Integrity\n")
    recovery = chaos_result.get("pod_recovery_seconds")
    lines.append(
        f"- PodChaos experiment applied: "
        f"{'PASS' if chaos_result.get('experiment_applied') is True else 'FAIL'}"
    )
    lines.append(
        f"- Pod disruption observed: "
        f"{'PASS' if chaos_result.get('disruption_observed') is True else 'FAIL'}"
    )
    lines.append(
        f"- PodChaos cleanup confirmed: "
        f"{'PASS' if chaos_result.get('cleanup_confirmed') is True else 'FAIL'}"
    )
    lines.append(
        f"- Deployment recovery measured: "
        f"{'PASS' if _valid_recovery_seconds(recovery) else 'FAIL'}"
    )
    if (
        chaos_result.get("status") == "PASS"
        and _valid_recovery_seconds(recovery)
    ):
        ok = recovery <= THRESHOLDS["max_pod_recovery_seconds"]
        verdicts.append(ok)
        lines.append(f"- Pod recovery time: {recovery}s "
                      f"(threshold: {THRESHOLDS['max_pod_recovery_seconds']}s) "
                      f"— {'PASS' if ok else 'FAIL'}")
    else:
        verdicts.append(False)
        lines.append("- Chaos experiment did not produce a recovery measurement — FAIL")
        lines.append(f"  Reason: {chaos_result.get('reason', 'no chaos evidence recorded')}")
        if chaos_result.get("status") == "PASS" and recovery is not None:
            lines.append(
                "  Reason: recovery measurement must be a finite, nonnegative number."
            )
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

    # Baseline: must exist, be internally consistent, and describe the
    # unprotected endpoint.
    baseline_error = security_result_error(security_before, "before")
    if baseline_error is not None:
        verdicts.append(False)
        lines.append(f"- Baseline evidence is invalid ({baseline_error}) — FAIL")
    else:
        attempts = security_before["total_attempts"]
        processed = security_before["processed_by_server"]
        blocked = security_before["blocked"]
        errors = security_before["network_errors"]
        lines.append(f"- Baseline (mode=before): {processed} of {attempts} "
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
        elif blocked > 0:
            verdicts.append(False)
            lines.append(f"- Baseline is not unprotected: {blocked} of {attempts} attempts were already "
                          f"blocked with HTTP 429, so RATE_LIMIT_ENABLED was true when it was measured. "
                          f"Re-measure it with RATE_LIMIT_ENABLED=false (delete "
                          f"results/security_before.json first) — FAIL")
        else:
            verdicts.append(True)
            lines.append("- Baseline measures an unprotected endpoint — PASS")
            lines.append(
                "- Expected baseline security gap observed: RATE_LIMIT_ENABLED=false "
                "and 0 HTTP 429 responses."
            )

    # "After" run: mandatory, correctly labeled evidence that protection is active.
    after_error = security_result_error(security_after, "after")
    if after_error is not None:
        verdicts.append(False)
        lines.append(f"- Hardened-state evidence is invalid ({after_error}) — FAIL")
    else:
        attempts = security_after["total_attempts"]
        processed = security_after["processed_by_server"]
        blocked = security_after["blocked"]
        errors = security_after["network_errors"]
        lines.append(f"- Hardened (mode=after): {processed} of "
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
    lines.append("- Scope note: the rate limiter is in-memory and maintained separately by each pod. "
                  "With multiple replicas, the limit is not globally shared across the application.")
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

    load_proc, summary_path, load_deadline = run_load_test(args.base_url)
    chaos_raised = False
    try:
        chaos_result = trigger_chaos()
    except (KeyboardInterrupt, SystemExit) as exc:
        if load_proc is not None:
            _reap_k6_during_interruption(load_proc, exc)
        raise
    except Exception as exc:
        chaos_raised = True
        chaos_result = chaos_failure(
            "chaos execution raised an unexpected exception",
            [f"{type(exc).__name__}: {exc}"],
        )
    if chaos_result.pop("_unexpected_exception", False):
        chaos_raised = True
    cleanup_confirmed = chaos_result.get("cleanup_confirmed")
    if cleanup_confirmed is False:
        _safe_log(
            "ERROR: post-chaos security tests will not run because PodChaos "
            "cleanup could not be confirmed."
        )
        post_chaos_ready = False
    elif cleanup_confirmed is not True:
        _safe_log(
            "ERROR: post-chaos security tests will not run because PodChaos "
            "cleanup status is unknown."
        )
        post_chaos_ready = False
    else:
        post_chaos_ready = wait_for_app_readiness(args.base_url)
    if chaos_raised and load_proc is not None:
        try:
            reaped, reap_detail = terminate_and_reap_load_test(load_proc)
        except (KeyboardInterrupt, SystemExit) as exc:
            reap_detail = (
                f"k6 reaper interrupted by {type(exc).__name__}: {exc}"
            )
            _reap_k6_during_interruption(load_proc, exc)
            chaos_result["status"] = "FAIL"
            chaos_result["reason"] += "; k6 cleanup failed"
            chaos_result.setdefault("detail", []).append(
                f"k6 cleanup error: {reap_detail}"
            )
            _safe_log(
                f"ERROR: {chaos_result['reason']}; "
                f"original detail: {'; '.join(chaos_result.get('detail') or [])}"
            )
            raise
        except Exception as exc:
            reaped = False
            reap_detail = f"reaper raised {type(exc).__name__}: {exc}"
        if not reaped:
            chaos_result["status"] = "FAIL"
            chaos_result["reason"] += "; k6 cleanup failed"
            chaos_result.setdefault("detail", []).append(
                f"k6 cleanup error: {reap_detail or 'the process did not exit'}"
            )
            _safe_log(
                "ERROR: k6 cleanup could not be confirmed after chaos failure: "
                f"{reap_detail or 'the process did not exit'}"
            )
        elif reap_detail:
            _safe_log(
                f"Warning: k6 was reaped despite cleanup errors: {reap_detail}"
            )

    k6_summary = None
    if load_proc is not None and not chaos_raised:
        try:
            k6_summary = wait_for_load_test(
                load_proc, summary_path, load_deadline
            )
        except (KeyboardInterrupt, SystemExit) as exc:
            _reap_k6_during_interruption(load_proc, exc)
            raise

    if args.security_mode == "before":
        security_before = load_existing_result(SECURITY_BASELINE_PATH)
        if post_chaos_ready:
            security_before = load_or_create_baseline(args.base_url)
        else:
            _safe_log(
                "ERROR: baseline brute-force test skipped because the target "
                "was not ready after Chaos Mesh cleanup."
            )
        # A previously recorded "after" measurement says nothing about the app
        # as it is deployed right now, so it is deliberately not reused here.
        security_after = None
    else:
        security_before = load_existing_result(SECURITY_BASELINE_PATH)
        if post_chaos_ready:
            security_after = run_security_test(args.base_url, "after")
        else:
            _safe_log(
                "ERROR: post-hardening brute-force test skipped because the "
                "target was not ready after Chaos Mesh cleanup."
            )
            security_after = None

    overall_pass = score_and_report(k6_summary, chaos_result, security_before, security_after)
    return 0 if overall_pass else 1


if __name__ == "__main__":
    sys.exit(main())
