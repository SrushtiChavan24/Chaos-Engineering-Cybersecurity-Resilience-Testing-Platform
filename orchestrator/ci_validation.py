"""Validate CI evidence without interpreting an expected baseline failure as success."""

import argparse
import json
import sys
from pathlib import Path

from orchestrator import orchestrator

RESULTS_DIR = orchestrator.RESULTS_DIR
EXPECTED_ATTEMPTS = orchestrator.SECURITY_TEST_ATTEMPTS
BASELINE_EXPECTED_FAILURE = (
    "- Hardened-state evidence is invalid (result must be a JSON object) — FAIL"
)
BASELINE_GAP_EVIDENCE = (
    "- Expected baseline security gap observed: RATE_LIMIT_ENABLED=false "
    "and 0 HTTP 429 responses."
)


def _read_json(path):
    try:
        with path.open() as handle:
            return json.load(handle), None
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return None, f"could not read {path.name}: {exc}"


def is_nonempty_file(path):
    """Return whether path names a nonempty regular file."""
    path = Path(path)
    return path.is_file() and path.stat().st_size > 0


def _has_pass_line(report, prefix):
    return any(
        line.startswith(f"- {prefix}") and line.endswith(("— PASS", ": PASS"))
        for line in report.splitlines()
    )


def _security_errors(result, mode):
    error = orchestrator.security_result_error(result, mode)
    if error is not None:
        return [f"{mode} security evidence is invalid: {error}"]

    errors = []
    attempts = result["total_attempts"]
    if attempts != EXPECTED_ATTEMPTS:
        errors.append(
            f"{mode} security test ran {attempts} attempts; expected {EXPECTED_ATTEMPTS}"
        )
    if (result["processed_by_server"] + result["blocked"]) == 0:
        errors.append(f"{mode} security test received no HTTP responses")
    if result["network_errors"] / attempts > orchestrator.THRESHOLDS[
        "max_security_network_error_rate"
    ]:
        errors.append(f"{mode} security test exceeded the network-error threshold")
    return errors


def _validate_load_and_chaos(report, minimum_summaries):
    errors = []
    summaries = list(RESULTS_DIR.glob("results_phase3_*.json"))
    if len(summaries) < minimum_summaries:
        errors.append(
            f"found {len(summaries)} k6 summaries; expected at least {minimum_summaries}"
        )
    else:
        summary_path = max(summaries, key=lambda path: path.stat().st_mtime_ns)
        summary, error = _read_json(summary_path)
        if error:
            errors.append(error)
        else:
            try:
                fail_rate, p95 = orchestrator.extract_k6_metrics(summary)
            except ValueError as exc:
                errors.append(f"k6 summary is invalid: {exc}")
            else:
                if fail_rate > orchestrator.THRESHOLDS[
                    "max_http_failure_rate"
                ]:
                    errors.append("k6 HTTP failure rate exceeded its threshold")
                if p95 > orchestrator.THRESHOLDS[
                    "max_p95_latency_ms"
                ]:
                    errors.append("k6 p95 latency exceeded its threshold")

    for prefix in ("HTTP failure rate:", "p95 latency:", "Pod recovery time:"):
        if not _has_pass_line(report, prefix):
            errors.append(f"readiness report does not show {prefix[:-1]} passing")
    for evidence in (
        "PodChaos experiment applied:",
        "Pod disruption observed:",
        "PodChaos cleanup confirmed:",
        "Deployment recovery measured:",
    ):
        if not _has_pass_line(report, evidence):
            errors.append(f"readiness report does not confirm {evidence[:-1]}")
    return errors


def _validate_baseline_report(report):
    errors = []
    if "Overall verdict: NOT READY" not in report:
        errors.append("baseline report did not produce the expected NOT READY verdict")
    failures = [
        line for line in report.splitlines()
        if line.startswith("- ") and line.endswith("— FAIL")
    ]
    if failures != [BASELINE_EXPECTED_FAILURE]:
        errors.append(
            "baseline report does not contain only the expected missing-hardened-evidence "
            f"failure: {failures!r}"
        )
    if not _has_pass_line(report, "Baseline measures an unprotected endpoint"):
        errors.append("readiness report does not confirm the unprotected baseline")
    if BASELINE_GAP_EVIDENCE not in report:
        errors.append("readiness report does not identify the expected baseline security gap")
    for prefix in (
        "HTTP failure rate:",
        "p95 latency:",
        "Pod recovery time:",
        "PodChaos experiment applied:",
        "Pod disruption observed:",
        "PodChaos cleanup confirmed:",
        "Deployment recovery measured:",
    ):
        if not _has_pass_line(report, prefix):
            errors.append(f"baseline report does not confirm {prefix[:-1]} passing")
    return errors


def validate_phase(phase):
    """Return all evidence problems for the just-completed `before` or `after` phase."""
    if phase not in ("before", "after"):
        return [f"unsupported CI phase: {phase!r}"]

    report_path = RESULTS_DIR / "readiness_report.md"
    try:
        report = report_path.read_text()
    except (OSError, UnicodeError) as exc:
        return [f"could not read readiness_report.md: {exc}"]

    errors = _validate_load_and_chaos(report, 1 if phase == "before" else 2)
    failures = [
        line for line in report.splitlines()
        if line.startswith("- ") and line.endswith("— FAIL")
    ]

    baseline, error = _read_json(RESULTS_DIR / "security_before.json")
    if error:
        errors.append(error)
    else:
        errors.extend(_security_errors(baseline, "before"))
        if isinstance(baseline, dict):
            if baseline.get("blocked") != 0:
                errors.append(
                    "baseline shows rate-limit responses; unprotected mode was not active"
                )
            if baseline.get("processed_by_server") != EXPECTED_ATTEMPTS:
                errors.append(
                    "baseline did not process all "
                    f"{EXPECTED_ATTEMPTS} brute-force attempts"
                )
            if baseline.get("network_errors") != 0:
                errors.append("baseline security test recorded network errors")
        if not _has_pass_line(report, "Baseline measures an unprotected endpoint"):
            errors.append("readiness report does not confirm the unprotected baseline")
        if BASELINE_GAP_EVIDENCE not in report:
            errors.append("readiness report does not identify the expected baseline security gap")

    if phase == "before":
        errors.extend(_validate_baseline_report(report))
        return errors

    baseline_report_path = RESULTS_DIR / "readiness_report_before.md"
    try:
        baseline_report = baseline_report_path.read_text()
    except (OSError, UnicodeError) as exc:
        errors.append(f"could not read readiness_report_before.md: {exc}")
    else:
        errors.extend(_validate_baseline_report(baseline_report))

    hardened, error = _read_json(RESULTS_DIR / "security_after.json")
    if error:
        errors.append(error)
    else:
        errors.extend(_security_errors(hardened, "after"))
        if isinstance(hardened, dict):
            if hardened.get("blocked", 0) <= 0:
                errors.append("hardened security test observed no HTTP 429 responses")
            if hardened.get("processed_by_server", EXPECTED_ATTEMPTS) > orchestrator.THRESHOLDS[
                "max_bruteforce_processed"
            ]:
                errors.append(
                    "hardened security test exceeded the processed-attempt threshold"
                )
        if not _has_pass_line(report, "Attempts processed before blocking:"):
            errors.append("readiness report does not show the hardened security check passing")
        if not any(
            line.startswith("- Hardened (mode=after):")
            for line in report.splitlines()
        ):
            errors.append("readiness report does not include hardened security results")
    if "Overall verdict: READY TO PUBLISH" not in report:
        errors.append("hardened report did not produce the existing READY TO PUBLISH verdict")
    if failures:
        errors.append(f"hardened report contains failure lines: {failures!r}")
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("before", "after"))
    args = parser.parse_args(argv)
    errors = validate_phase(args.phase)
    if errors:
        print("CI evidence validation failed:")
        for error in errors:
            print(f"- {error}")
        return 1
    print(f"CI evidence validation passed for phase {args.phase}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
