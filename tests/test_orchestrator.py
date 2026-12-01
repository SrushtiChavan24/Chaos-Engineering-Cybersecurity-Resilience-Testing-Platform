import argparse
import json
import math
import subprocess
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, call, patch

from orchestrator import ci_validation, orchestrator


K6_2_2_SUMMARY = {
    "metrics": {
        "http_req_failed": {
            "type": "rate",
            "values": {
                "rate": 0.010773751224289911,
                "passes": 88,
                "fails": 8080,
            },
        },
        "http_req_duration": {
            "type": "trend",
            "values": {
                "p(95)": 193.5922541,
            },
        },
    }
}


class TestOrchestratorScoring(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.results_dir = Path(self.temp_dir.name)
        self.security_before_path = self.results_dir / "security_before.json"
        self.security_after_path = self.results_dir / "security_after.json"

        for name, value in (
            ("RESULTS_DIR", self.results_dir),
            ("SECURITY_BASELINE_PATH", self.security_before_path),
            ("SECURITY_AFTER_PATH", self.security_after_path),
        ):
            patcher = patch.object(orchestrator, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.temp_dir.cleanup)

    def valid_security_results(self):
        security_before = {
            "mode": "before",
            "total_attempts": 200,
            "processed_by_server": 200,
            "blocked": 0,
            "network_errors": 0,
        }

        security_after = {
            "mode": "after",
            "total_attempts": 200,
            "processed_by_server": 4,
            "blocked": 196,
            "network_errors": 0,
        }

        return security_before, security_after

    def valid_chaos_result(self):
        return {
            "status": "PASS",
            "reason": "Pod recovered",
            "detail": ["Replacement pod became ready"],
            "experiment_applied": True,
            "disruption_observed": True,
            "pod_recovery_seconds": 2.0,
            "cleanup_confirmed": True,
        }

    def score(self, k6_summary):
        security_before, security_after = (
            self.valid_security_results()
        )

        return self.score_security_results(
            k6_summary, security_before, security_after
        )

    def score_security_results(self, k6_summary, security_before, security_after):
        return orchestrator.score_and_report(
            k6_summary,
            self.valid_chaos_result(),
            security_before,
            security_after,
        )

    def test_complete_passing_evidence_passes(self):
        summary = {
            "metrics": {
                "http_req_failed": {
                    "value": 0.01
                },
                "http_req_duration": {
                    "p(95)": 200.0
                },
            }
        }

        self.assertTrue(self.score(summary))

    def test_k6_2_2_nested_summary_is_validated_and_scored(self):
        self.assertIsNone(orchestrator.k6_summary_error(K6_2_2_SUMMARY))
        self.assertEqual(
            orchestrator.extract_k6_metrics(K6_2_2_SUMMARY),
            (0.010773751224289911, 193.5922541),
        )
        self.assertTrue(self.score(K6_2_2_SUMMARY))

        report = (self.results_dir / "readiness_report.md").read_text()
        self.assertIn("- HTTP failure rate: 1.08%", report)
        self.assertIn("- p95 latency: 193.6ms", report)

    def test_flattened_summary_uses_the_same_metric_extraction(self):
        summary = self.valid_k6_summary()

        self.assertIsNone(orchestrator.k6_summary_error(summary))
        self.assertEqual(
            orchestrator.extract_k6_metrics(summary),
            (0.01, 200.0),
        )
        self.assertTrue(self.score(summary))

    def test_invalid_k6_metric_values_are_rejected_in_both_formats(self):
        invalid_summaries = []
        for value in ("0.01", True, float("nan"), float("inf"), -0.01, 1.01):
            summary = deepcopy(K6_2_2_SUMMARY)
            summary["metrics"]["http_req_failed"]["values"]["rate"] = value
            invalid_summaries.append(summary)
        for value in ("200", False, float("nan"), float("inf"), -1):
            summary = deepcopy(K6_2_2_SUMMARY)
            summary["metrics"]["http_req_duration"]["values"]["p(95)"] = value
            invalid_summaries.append(summary)

        flattened = self.valid_k6_summary()
        flattened["metrics"]["http_req_failed"]["value"] = True
        invalid_summaries.append(flattened)
        flattened = self.valid_k6_summary()
        flattened["metrics"]["http_req_duration"]["p(95)"] = float("nan")
        invalid_summaries.append(flattened)

        missing_nested_rate = deepcopy(K6_2_2_SUMMARY)
        del missing_nested_rate["metrics"]["http_req_failed"]["values"]["rate"]
        invalid_summaries.append(missing_nested_rate)
        malformed_nested_values = deepcopy(K6_2_2_SUMMARY)
        malformed_nested_values["metrics"]["http_req_duration"]["values"] = []
        invalid_summaries.append(malformed_nested_values)
        missing_flattened_p95 = self.valid_k6_summary()
        del missing_flattened_p95["metrics"]["http_req_duration"]["p(95)"]
        invalid_summaries.append(missing_flattened_p95)

        for summary in invalid_summaries:
            with self.subTest(summary=summary):
                self.assertIsNotNone(orchestrator.k6_summary_error(summary))
                self.assertFalse(self.score(summary))

    def valid_k6_summary(self):
        return {
            "metrics": {
                "http_req_failed": {"value": 0.01},
                "http_req_duration": {"p(95)": 200.0},
            }
        }

    def test_existing_valid_before_and_after_security_evidence_passes(self):
        security_before, security_after = self.valid_security_results()

        self.assertTrue(self.score_security_results(
            self.valid_k6_summary(), security_before, security_after
        ))

    def test_missing_http_failure_rate_fails(self):
        summary = {
            "metrics": {
                "http_req_duration": {
                    "p(95)": 200.0
                }
            }
        }

        self.assertFalse(self.score(summary))

    def test_missing_p95_latency_fails(self):
        summary = {
            "metrics": {
                "http_req_failed": {
                    "value": 0.01
                }
            }
        }

        self.assertFalse(self.score(summary))

    def test_missing_k6_summary_fails(self):
        self.assertFalse(self.score(None))


    def test_chaos_failure_before_disruption(self):
        result = orchestrator.chaos_failure(
            "Chaos Mesh is unavailable"
        )

        self.assertEqual(result["status"], "FAIL")
        self.assertFalse(result["disruption_observed"])
        self.assertIsNone(result["pod_recovery_seconds"])

    def test_chaos_failure_after_disruption(self):
        result = orchestrator.chaos_failure(
            "Recovery timed out",
            ["Replacement pod did not become ready"],
            disruption_observed=True,
        )

        self.assertEqual(result["status"], "FAIL")
        self.assertTrue(result["disruption_observed"])
        self.assertIsNone(result["pod_recovery_seconds"])

    def test_successful_chaos_cleanup_preserves_pass(self):
        result = self.valid_chaos_result()
        chaos_file = Path("podchaos.yaml")
        cleanup = Mock(returncode=0, stdout="", stderr="")

        with patch.object(orchestrator, "kubectl", return_value=cleanup) as kubectl:
            cleaned = orchestrator.finish_chaos_result(result, chaos_file)

        self.assertEqual(cleaned["status"], "PASS")
        self.assertEqual(cleaned["pod_recovery_seconds"], 2.0)
        self.assertTrue(cleaned["cleanup_confirmed"])
        kubectl.assert_called_once_with(
            "delete", "-f", str(chaos_file), "--ignore-not-found"
        )

    def test_failed_chaos_cleanup_changes_pass_to_fail(self):
        result = self.valid_chaos_result()
        cleanup = Mock(returncode=1, stdout="", stderr="forbidden")

        with patch.object(orchestrator, "kubectl", return_value=cleanup):
            cleaned = orchestrator.finish_chaos_result(result, Path("podchaos.yaml"))

        self.assertEqual(cleaned["status"], "FAIL")
        self.assertIn("cleanup failed", cleaned["reason"])
        self.assertFalse(cleaned["cleanup_confirmed"])

    def test_failed_chaos_cleanup_preserves_disruption_and_recovery(self):
        result = self.valid_chaos_result()

        with patch.object(
            orchestrator, "kubectl", side_effect=OSError("kubectl unavailable")
        ):
            cleaned = orchestrator.finish_chaos_result(result, Path("podchaos.yaml"))

        self.assertEqual(cleaned["status"], "FAIL")
        self.assertTrue(cleaned["disruption_observed"])
        self.assertEqual(cleaned["pod_recovery_seconds"], 2.0)

    def test_security_nonzero_exit_does_not_reuse_historical_output(self):
        historical = self.valid_security_results()[1]
        original = json.dumps(historical)
        self.security_after_path.write_text(original)

        with patch.object(
            orchestrator, "run", return_value=Mock(returncode=1)
        ) as run:
            result = orchestrator.run_security_test("http://example.test", "after")

        self.assertIsNone(result)
        self.assertEqual(self.security_after_path.read_text(), original)
        command = run.call_args.args[0]
        output_path = Path(command[command.index("--output") + 1])
        self.assertNotEqual(output_path, self.security_after_path)

    def test_security_runs_use_unique_output_paths(self):
        output_paths = []
        valid_result = self.valid_security_results()[1]
        historical_result = self.valid_security_results()[1]
        historical_result["processed_by_server"] = 3
        historical_result["blocked"] = 197
        historical_contents = json.dumps(historical_result)
        self.security_after_path.write_text(historical_contents)

        def write_result(command, **kwargs):
            output_path = Path(command[command.index("--output") + 1])
            output_paths.append(output_path)
            output_path.write_text(json.dumps(valid_result))
            return Mock(returncode=0)

        with patch.object(orchestrator, "run", side_effect=write_result) as run:
            first = orchestrator.run_security_test(
                "http://example.test", "after"
            )
            second = orchestrator.run_security_test(
                "http://example.test", "after"
            )

        self.assertEqual(first, valid_result)
        self.assertEqual(second, valid_result)
        self.assertEqual(len(set(output_paths)), 2)
        self.assertTrue(all(path.parent == self.results_dir for path in output_paths))
        self.assertEqual(
            self.security_after_path.read_text(), historical_contents
        )
        for call_args, output_path in zip(run.call_args_list, output_paths):
            command = call_args.args[0]
            self.assertEqual(
                Path(command[command.index("--output") + 1]), output_path
            )
            self.assertEqual(
                call_args.kwargs["timeout"],
                orchestrator.SECURITY_TEST_TIMEOUT_SECONDS,
            )

    def test_successful_baseline_run_persists_only_when_missing(self):
        baseline = self.valid_security_results()[0]
        output_paths = []

        def write_result(command, **kwargs):
            output_path = Path(command[command.index("--output") + 1])
            output_paths.append(output_path)
            output_path.write_text(json.dumps(baseline))
            return Mock(returncode=0)

        with patch.object(orchestrator, "run", side_effect=write_result):
            result = orchestrator.load_or_create_baseline(
                "http://example.test"
            )

        self.assertEqual(result, baseline)
        self.assertEqual(json.loads(self.security_before_path.read_text()), baseline)
        self.assertEqual(len(output_paths), 1)
        self.assertNotEqual(output_paths[0], self.security_before_path)

    def test_security_run_rejects_missing_and_malformed_output(self):
        with patch.object(
            orchestrator, "run", return_value=Mock(returncode=0)
        ):
            self.assertIsNone(orchestrator.run_security_test(
                "http://example.test", "after"
            ))

        def write_malformed(command, **kwargs):
            output_path = Path(command[command.index("--output") + 1])
            output_path.write_text("{invalid")
            return Mock(returncode=0)

        with patch.object(orchestrator, "run", side_effect=write_malformed):
            self.assertIsNone(orchestrator.run_security_test(
                "http://example.test", "after"
            ))

    def test_security_run_rejects_timeout_and_launch_error(self):
        with patch.object(
            orchestrator,
            "run",
            side_effect=subprocess.TimeoutExpired(
                "security-test", orchestrator.SECURITY_TEST_TIMEOUT_SECONDS
            ),
        ):
            self.assertIsNone(orchestrator.run_security_test(
                "http://example.test", "after"
            ))

        with patch.object(
            orchestrator, "run", side_effect=OSError("interpreter unavailable")
        ):
            self.assertIsNone(orchestrator.run_security_test(
                "http://example.test", "after"
            ))

    def test_security_run_rejects_invalid_output(self):
        invalid_result = self.valid_security_results()[1]
        invalid_result["mode"] = "before"

        def write_invalid(command, **kwargs):
            output_path = Path(command[command.index("--output") + 1])
            output_path.write_text(json.dumps(invalid_result))
            return Mock(returncode=0)

        with patch.object(orchestrator, "run", side_effect=write_invalid):
            self.assertIsNone(orchestrator.run_security_test(
                "http://example.test", "after"
            ))

    def test_incorrect_baseline_mode_fails_security_scoring(self):
        security_before, security_after = self.valid_security_results()
        security_before["mode"] = "after"

        self.assertFalse(self.score_security_results(
            self.valid_k6_summary(), security_before, security_after
        ))

    def test_incorrect_hardened_mode_fails_security_scoring(self):
        security_before, security_after = self.valid_security_results()
        security_after["mode"] = "before"

        self.assertFalse(self.score_security_results(
            self.valid_k6_summary(), security_before, security_after
        ))

    def test_negative_security_counts_fail_scoring(self):
        for mode, field in (
            ("before", "processed_by_server"),
            ("after", "network_errors"),
        ):
            with self.subTest(mode=mode, field=field):
                security_before, security_after = self.valid_security_results()
                target = security_before if mode == "before" else security_after
                target[field] = -1

                self.assertFalse(self.score_security_results(
                    self.valid_k6_summary(), security_before, security_after
                ))

    def test_boolean_security_counts_fail_scoring(self):
        security_before, security_after = self.valid_security_results()
        security_before["blocked"] = False

        self.assertFalse(self.score_security_results(
            self.valid_k6_summary(), security_before, security_after
        ))

    def test_zero_security_attempts_fail_scoring(self):
        security_before, security_after = self.valid_security_results()
        security_before.update({
            "total_attempts": 0,
            "processed_by_server": 0,
            "blocked": 0,
            "network_errors": 0,
        })

        self.assertFalse(self.score_security_results(
            self.valid_k6_summary(), security_before, security_after
        ))

    def test_inconsistent_security_counts_fail_scoring(self):
        security_before, security_after = self.valid_security_results()
        security_after["network_errors"] = 1

        self.assertFalse(self.score_security_results(
            self.valid_k6_summary(), security_before, security_after
        ))

    def test_missing_security_count_fails_scoring(self):
        security_before, security_after = self.valid_security_results()
        del security_before["network_errors"]

        self.assertFalse(self.score_security_results(
            self.valid_k6_summary(), security_before, security_after
        ))

    def test_existing_baseline_is_reused_without_overwrite(self):
        baseline = self.valid_security_results()[0]
        original = json.dumps(baseline)
        self.security_before_path.write_text(original)

        with (
            patch.object(orchestrator, "run") as run,
            patch.object(orchestrator, "ROOT", self.results_dir),
        ):
            result = orchestrator.load_or_create_baseline("http://example.test")

        self.assertEqual(result, baseline)
        self.assertEqual(self.security_before_path.read_text(), original)
        run.assert_not_called()

    def test_kubectl_timeout_returns_explicit_failure(self):
        timeout = orchestrator.KUBECTL_TIMEOUT_SECONDS
        command = ["kubectl", "get", "pods"]

        with patch.object(
            orchestrator,
            "run",
            side_effect=subprocess.TimeoutExpired(command, timeout),
        ) as run:
            result = orchestrator.kubectl("get", "pods")

        self.assertEqual(
            result.returncode, orchestrator.KUBECTL_TIMEOUT_RETURN_CODE
        )
        self.assertIn(f"timed out after {timeout}s", result.stderr)
        run.assert_called_once_with(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def test_kubectl_launch_error_returns_explicit_failure(self):
        with patch.object(
            orchestrator, "run", side_effect=OSError("executable missing")
        ):
            result = orchestrator.kubectl("get", "pods")

        self.assertEqual(
            result.returncode, orchestrator.KUBECTL_LAUNCH_ERROR_RETURN_CODE
        )
        self.assertIn("could not start kubectl", result.stderr)

    def test_kubectl_json_timeout_is_not_successful_evidence(self):
        command = ["kubectl", "get", "deployment", "target-app"]

        with patch.object(
            orchestrator,
            "run",
            side_effect=subprocess.TimeoutExpired(
                command, orchestrator.KUBECTL_TIMEOUT_SECONDS
            ),
        ):
            data, error = orchestrator.kubectl_json(
                "get", "deployment", "target-app"
            )

        self.assertIsNone(data)
        self.assertIn("timed out", error)

    def test_post_chaos_readiness_requires_three_replicas_endpoint_and_http_200(self):
        class HealthResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

        with (
            patch.object(
                orchestrator,
                "kubectl_json",
                side_effect=[
                    ({"spec": {"replicas": 3}, "status": {"readyReplicas": 3}}, None),
                    ({"subsets": [{"addresses": [{"ip": "10.0.0.1"}]}]}, None),
                ],
            ) as kubectl_json,
            patch.object(
                orchestrator.urllib.request, "urlopen", return_value=HealthResponse()
            ) as urlopen,
        ):
            self.assertTrue(orchestrator.wait_for_app_readiness(
                "http://127.0.0.1:8080", timeout=0
            ))

        self.assertEqual(kubectl_json.call_count, 2)
        urlopen.assert_called_once_with(
            "http://127.0.0.1:8080/health", timeout=3
        )

    def test_post_chaos_readiness_failure_collects_diagnostics(self):
        with (
            patch.object(
                orchestrator,
                "kubectl_json",
                side_effect=[
                    ({"spec": {"replicas": 3}, "status": {"readyReplicas": 2}}, None),
                ],
            ),
            patch.object(
                orchestrator, "collect_app_readiness_diagnostics"
            ) as diagnostics,
            patch.object(orchestrator, "_safe_log"),
        ):
            self.assertFalse(orchestrator.wait_for_app_readiness(
                "http://127.0.0.1:8080", timeout=0
            ))

        diagnostics.assert_called_once_with()

    def test_cleanup_timeout_fails_without_erasing_recovery_evidence(self):
        result = self.valid_chaos_result()

        with patch.object(
            orchestrator,
            "run",
            side_effect=subprocess.TimeoutExpired(
                "kubectl delete", orchestrator.KUBECTL_TIMEOUT_SECONDS
            ),
        ):
            cleaned = orchestrator.finish_chaos_result(
                result, Path("podchaos.yaml")
            )

        self.assertEqual(cleaned["status"], "FAIL")
        self.assertTrue(cleaned["disruption_observed"])
        self.assertEqual(cleaned["pod_recovery_seconds"], 2.0)
        self.assertTrue(any("timed out" in line for line in cleaned["detail"]))

    def test_apply_failure_still_attempts_chaos_cleanup(self):
        chaos_file = orchestrator.ROOT / "chaos" / "podchaos.yaml"
        before_states = {
            f"target-app-{index}": {"uid": str(index), "ready": True}
            for index in range(3)
        }

        apply_outcomes = (
            Mock(returncode=1, stdout="", stderr="apply failed"),
            OSError("kubectl unavailable"),
        )
        for apply_outcome in apply_outcomes:
            with self.subTest(apply_outcome=apply_outcome):
                kubectl_results = [
                    Mock(returncode=0, stdout="", stderr=""),
                    Mock(returncode=0, stdout="", stderr=""),
                    apply_outcome,
                    Mock(returncode=0, stdout="", stderr=""),
                ]

                with (
                    patch.object(
                        orchestrator, "kubectl", side_effect=kubectl_results
                    ) as kubectl,
                    patch.object(
                        orchestrator,
                        "kubectl_json",
                        return_value=({"spec": {"replicas": 3}}, None),
                    ),
                    patch.object(
                        orchestrator,
                        "cluster_pod_states",
                        return_value=(before_states, None),
                    ),
                    patch.object(orchestrator.time, "sleep"),
                ):
                    result = orchestrator.trigger_chaos()

                self.assertEqual(result["status"], "FAIL")
                kubectl.assert_has_calls([
                    call("get", "crd", "podchaos.chaos-mesh.org"),
                    call("delete", "-f", str(chaos_file), "--ignore-not-found"),
                    call("apply", "-f", str(chaos_file)),
                    call("delete", "-f", str(chaos_file), "--ignore-not-found"),
                ])

    def test_stale_cleanup_timeout_prevents_experiment_apply(self):
        timeout_result = Mock(
            returncode=orchestrator.KUBECTL_TIMEOUT_RETURN_CODE,
            stdout="",
            stderr=(
                "kubectl timed out after "
                f"{orchestrator.KUBECTL_TIMEOUT_SECONDS}s"
            ),
        )
        self.assert_stale_cleanup_failure_blocks_apply(timeout_result)

    def test_stale_cleanup_nonzero_exit_prevents_experiment_apply(self):
        self.assert_stale_cleanup_failure_blocks_apply(
            Mock(returncode=1, stdout="", stderr="permission denied")
        )

    def test_stale_cleanup_launch_error_prevents_experiment_apply(self):
        self.assert_stale_cleanup_failure_blocks_apply(
            Mock(
                returncode=orchestrator.KUBECTL_LAUNCH_ERROR_RETURN_CODE,
                stdout="",
                stderr="could not start kubectl: missing executable",
            )
        )

    def assert_stale_cleanup_failure_blocks_apply(self, stale_result):
        chaos_file = orchestrator.ROOT / "chaos" / "podchaos.yaml"
        before_states = {
            f"target-app-{index}": {"uid": str(index), "ready": True}
            for index in range(3)
        }
        kubectl_results = [
            Mock(returncode=0, stdout="", stderr=""),
            stale_result,
        ]

        with (
            patch.object(orchestrator, "kubectl", side_effect=kubectl_results) as kubectl,
            patch.object(
                orchestrator,
                "kubectl_json",
                return_value=({"spec": {"replicas": 3}}, None),
            ),
            patch.object(
                orchestrator,
                "cluster_pod_states",
                return_value=(before_states, None),
            ),
            patch.object(orchestrator.time, "sleep"),
        ):
            result = orchestrator.trigger_chaos()

        self.assertEqual(result["status"], "FAIL")
        self.assertIn("stale PodChaos", result["reason"])
        self.assertIn(stale_result.stderr, result["detail"][0])
        self.assertEqual(kubectl.call_count, 2)
        self.assertNotIn(
            call("apply", "-f", str(chaos_file)),
            kubectl.call_args_list,
        )

    def test_unexpected_exception_after_apply_still_cleans_once(self):
        chaos_file = orchestrator.ROOT / "chaos" / "podchaos.yaml"
        before_states = {
            f"target-app-{index}": {"uid": str(index), "ready": True}
            for index in range(3)
        }
        kubectl_results = [
            Mock(returncode=0, stdout="", stderr=""),
            Mock(returncode=0, stdout="", stderr=""),
            Mock(returncode=0, stdout="applied", stderr=""),
            Mock(returncode=0, stdout="", stderr=""),
        ]

        with (
            patch.object(
                orchestrator, "kubectl", side_effect=kubectl_results
            ) as kubectl,
            patch.object(
                orchestrator,
                "kubectl_json",
                side_effect=[
                    ({"spec": {"replicas": 3}}, None),
                    RuntimeError("unexpected observation failure"),
                ],
            ),
            patch.object(
                orchestrator,
                "cluster_pod_states",
                return_value=(before_states, None),
            ),
            patch.object(orchestrator.time, "sleep"),
        ):
            result = orchestrator.trigger_chaos()

        self.assertEqual(result["status"], "FAIL")
        self.assertIn("unexpected observation failure", result["detail"][0])
        self.assertTrue(result["_unexpected_exception"])
        self.assertEqual(
            kubectl.call_args_list.count(
                call("delete", "-f", str(chaos_file), "--ignore-not-found")
            ),
            2,
        )
        self.assertEqual(
            kubectl.call_args_list[3],
            call("delete", "-f", str(chaos_file), "--ignore-not-found"),
        )

    def run_chaos_with_cleanup_result(
        self, post_apply_states, cleanup_result, time_values=None
    ):
        chaos_file = orchestrator.ROOT / "chaos" / "podchaos.yaml"
        before_states = {
            f"target-app-{index}": {"uid": str(index), "ready": True}
            for index in range(3)
        }
        disrupted_states = {
            name: state
            for name, state in before_states.items()
            if name != "target-app-2"
        }
        kubectl_results = [
            Mock(returncode=0, stdout="", stderr=""),
            Mock(returncode=0, stdout="", stderr=""),
            Mock(returncode=0, stdout="applied", stderr=""),
            cleanup_result,
        ]
        time_patcher = (
            patch.object(orchestrator.time, "monotonic", side_effect=time_values)
            if time_values is not None
            else patch.object(orchestrator.time, "monotonic", return_value=100)
        )
        with (
            patch.object(
                orchestrator, "kubectl", side_effect=kubectl_results
            ) as kubectl,
            patch.object(
                orchestrator,
                "kubectl_json",
                side_effect=[
                    ({"spec": {"replicas": 3}}, None),
                    (
                        {
                            "spec": {
                                "selector": {
                                    "labelSelectors": {"app": "target-app"},
                                    "namespaces": ["default"],
                                }
                            }
                        },
                        None,
                    ),
                ],
            ),
            patch.object(
                orchestrator,
                "cluster_pod_states",
                side_effect=[
                    (before_states, None),
                    *(
                        states if isinstance(states, BaseException)
                        else (states, None)
                        for states in post_apply_states
                    ),
                ],
            ),
            patch.object(orchestrator.time, "sleep"),
            time_patcher,
        ):
            result = orchestrator.trigger_chaos()

        return result, kubectl, chaos_file

    def test_recovery_duration_uses_monotonic_elapsed_time(self):
        before_states = {
            f"target-app-{index}": {"uid": str(index), "ready": True}
            for index in range(3)
        }
        disrupted_states = {
            name: state
            for name, state in before_states.items()
            if name != "target-app-2"
        }

        result, _, _ = self.run_chaos_with_cleanup_result(
            [disrupted_states, before_states],
            Mock(returncode=0, stdout="", stderr=""),
            time_values=[100, 100, 102, 102, 105, 107],
        )

        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["pod_recovery_seconds"], 5.0)

    def test_negative_recovery_duration_is_rejected(self):
        disrupted_states = {
            f"target-app-{index}": {"uid": str(index), "ready": True}
            for index in range(2)
        }

        result, _, _ = self.run_chaos_with_cleanup_result(
            [disrupted_states, {
                f"target-app-{index}": {"uid": str(index), "ready": True}
                for index in range(3)
            }],
            Mock(returncode=0, stdout="", stderr=""),
            time_values=[100, 100, 102, 102, 105, 101],
        )

        self.assertEqual(result["status"], "FAIL")
        self.assertTrue(result["disruption_observed"])
        self.assertIsNone(result["pod_recovery_seconds"])
        self.assertIn("finite, nonnegative", result["reason"])

    def test_non_finite_recovery_duration_is_rejected(self):
        before_states = {
            f"target-app-{index}": {"uid": str(index), "ready": True}
            for index in range(3)
        }
        disrupted_states = {
            name: state
            for name, state in before_states.items()
            if name != "target-app-2"
        }
        for invalid_time in (math.inf, math.nan, -math.inf):
            with self.subTest(invalid_time=invalid_time):
                result, _, _ = self.run_chaos_with_cleanup_result(
                    [disrupted_states, before_states],
                    Mock(returncode=0, stdout="", stderr=""),
                    time_values=[100, 100, 102, 102, 105, invalid_time],
                )

                self.assertEqual(result["status"], "FAIL")
                self.assertTrue(result["disruption_observed"])
                self.assertIsNone(result["pod_recovery_seconds"])

    def test_recovery_timeout_keeps_recovery_unmeasured(self):
        disrupted_states = {
            f"target-app-{index}": {"uid": str(index), "ready": True}
            for index in range(2)
        }

        result, _, _ = self.run_chaos_with_cleanup_result(
            [disrupted_states, disrupted_states],
            Mock(returncode=0, stdout="", stderr=""),
            time_values=[
                100,
                100,
                100,
                100,
                100,
                100 + orchestrator.CHAOS_RECOVERY_TIMEOUT + 1,
            ],
        )

        self.assertEqual(result["status"], "FAIL")
        self.assertTrue(result["disruption_observed"])
        self.assertIsNone(result["pod_recovery_seconds"])
        self.assertIn("return to", result["reason"])

    def run_chaos_interrupted_after_apply(self, cleanup_result):
        chaos_file = orchestrator.ROOT / "chaos" / "podchaos.yaml"
        before_states = {
            f"target-app-{index}": {"uid": str(index), "ready": True}
            for index in range(3)
        }
        kubectl_results = [
            Mock(returncode=0, stdout="", stderr=""),
            Mock(returncode=0, stdout="", stderr=""),
            Mock(returncode=0, stdout="applied", stderr=""),
            cleanup_result,
        ]
        logged = []
        with (
            patch.object(
                orchestrator, "kubectl", side_effect=kubectl_results
            ) as kubectl,
            patch.object(
                orchestrator,
                "kubectl_json",
                side_effect=[
                    ({"spec": {"replicas": 3}}, None),
                    KeyboardInterrupt("cancel experiment"),
                ],
            ),
            patch.object(
                orchestrator,
                "cluster_pod_states",
                return_value=(before_states, None),
            ),
            patch.object(orchestrator.time, "sleep"),
            patch.object(
                orchestrator, "_safe_log",
                side_effect=lambda message: logged.append(message),
            ),
        ):
            with self.assertRaises(KeyboardInterrupt) as raised:
                orchestrator.trigger_chaos()

        self.assertEqual(str(raised.exception), "cancel experiment")
        delete_call = call(
            "delete", "-f", str(chaos_file), "--ignore-not-found"
        )
        self.assertEqual(kubectl.call_args_list.count(delete_call), 2)
        self.assertEqual(
            kubectl.call_args_list.count(call("apply", "-f", str(chaos_file))),
            1,
        )
        return logged

    def test_keyboard_interrupt_after_apply_cleans_podchaos_once(self):
        self.run_chaos_interrupted_after_apply(
            Mock(returncode=0, stdout="", stderr="")
        )

    def test_cleanup_failure_during_interrupt_is_reported_without_masking_it(self):
        logged = self.run_chaos_interrupted_after_apply(
            Mock(returncode=1, stdout="", stderr="cleanup denied")
        )

        self.assertTrue(any("cleanup denied" in line for line in logged))
        self.assertTrue(any("interrupted" in line for line in logged))

    def test_score_rejects_invalid_recovery_duration(self):
        security_before, security_after = self.valid_security_results()
        for invalid_recovery in (-1, math.inf, math.nan, -math.inf, True):
            with self.subTest(invalid_recovery=invalid_recovery):
                chaos_result = self.valid_chaos_result()
                chaos_result["pod_recovery_seconds"] = invalid_recovery

                passed = orchestrator.score_and_report(
                    self.valid_k6_summary(),
                    chaos_result,
                    security_before,
                    security_after,
                )

                self.assertFalse(passed)

    def test_observation_exception_then_cleanup_failure_preserves_evidence(self):
        disrupted_states = {
            f"target-app-{index}": {"uid": str(index), "ready": True}
            for index in range(2)
        }
        result, kubectl, chaos_file = self.run_chaos_with_cleanup_result(
            [
                disrupted_states,
                RuntimeError("recovery observation failed"),
            ],
            Mock(returncode=1, stdout="", stderr="cleanup denied"),
            time_values=[100, 100, 100, 100, 100],
        )

        self.assertEqual(result["status"], "FAIL")
        self.assertIn("unexpected error", result["reason"])
        self.assertIn("PodChaos cleanup failed", result["reason"])
        self.assertTrue(result["disruption_observed"])
        self.assertIsNone(result["pod_recovery_seconds"])
        self.assertTrue(any("pods removed" in line for line in result["detail"]))
        self.assertTrue(any("recovery observation failed" in line for line in result["detail"]))
        self.assertTrue(any("cleanup denied" in line for line in result["detail"]))
        self.assertEqual(
            kubectl.call_args_list.count(
                call("delete", "-f", str(chaos_file), "--ignore-not-found")
            ),
            2,
        )

    def test_cleanup_result_processing_exception_returns_failure(self):
        class InvalidCleanupResult:
            @property
            def returncode(self):
                raise RuntimeError("return code unavailable")

        result = self.valid_chaos_result()
        original_reason = result["reason"]
        original_detail = list(result["detail"])
        with patch.object(orchestrator, "kubectl", return_value=InvalidCleanupResult()) as kubectl:
            cleaned = orchestrator.finish_chaos_result(
                result, Path("podchaos.yaml")
            )

        self.assertEqual(cleaned["status"], "FAIL")
        self.assertIn(original_reason, cleaned["reason"])
        self.assertTrue(cleaned["disruption_observed"])
        self.assertEqual(cleaned["pod_recovery_seconds"], 2.0)
        self.assertEqual(cleaned["detail"][:len(original_detail)], original_detail)
        self.assertTrue(any("return code unavailable" in line for line in cleaned["detail"]))
        kubectl.assert_called_once_with(
            "delete", "-f", "podchaos.yaml", "--ignore-not-found"
        )

    def test_logging_failure_during_cleanup_does_not_replace_result(self):
        result = self.valid_chaos_result()
        result["status"] = "FAIL"
        result["reason"] = "original experiment failure"
        result["detail"] = ["original experiment detail"]
        cleanup = Mock(returncode=1, stdout="", stderr="cleanup denied")

        with (
            patch.object(orchestrator, "kubectl", return_value=cleanup) as kubectl,
            patch.object(
                orchestrator, "print", side_effect=OSError("closed output"), create=True
            ),
        ):
            cleaned = orchestrator.finish_chaos_result(
                result, Path("podchaos.yaml")
            )

        self.assertEqual(cleaned["status"], "FAIL")
        self.assertIn("original experiment failure", cleaned["reason"])
        self.assertEqual(cleaned["disruption_observed"], True)
        self.assertEqual(cleaned["pod_recovery_seconds"], 2.0)
        self.assertIn("original experiment detail", cleaned["detail"])
        self.assertTrue(any("cleanup denied" in line for line in cleaned["detail"]))
        self.assertTrue(any("closed output" in line for line in cleaned["detail"]))
        kubectl.assert_called_once()

    def test_finalizer_exception_is_reported_without_repeating_cleanup(self):
        chaos_file = orchestrator.ROOT / "chaos" / "podchaos.yaml"
        before_states = {
            f"target-app-{index}": {"uid": str(index), "ready": True}
            for index in range(3)
        }
        kubectl_results = [
            Mock(returncode=0, stdout="", stderr=""),
            Mock(returncode=0, stdout="", stderr=""),
            Mock(returncode=0, stdout="applied", stderr=""),
            Mock(returncode=0, stdout="", stderr=""),
        ]
        original_finish = orchestrator.finish_chaos_result

        def finish_then_raise(result, path):
            original_finish(result, path)
            raise RuntimeError("finalizer post-processing failed")

        with (
            patch.object(orchestrator, "kubectl", side_effect=kubectl_results) as kubectl,
            patch.object(
                orchestrator,
                "kubectl_json",
                side_effect=[
                    ({"spec": {"replicas": 3}}, None),
                    RuntimeError("observation failed"),
                ],
            ),
            patch.object(
                orchestrator,
                "cluster_pod_states",
                return_value=(before_states, None),
            ),
            patch.object(
                orchestrator,
                "finish_chaos_result",
                side_effect=finish_then_raise,
            ),
            patch.object(orchestrator.time, "sleep"),
        ):
            result = orchestrator.trigger_chaos()

        self.assertEqual(result["status"], "FAIL")
        self.assertIn("unexpected error", result["reason"])
        self.assertIn("PodChaos cleanup failed", result["reason"])
        self.assertTrue(any("observation failed" in line for line in result["detail"]))
        self.assertTrue(any("finalizer post-processing failed" in line for line in result["detail"]))
        self.assertEqual(
            kubectl.call_args_list.count(
                call("delete", "-f", str(chaos_file), "--ignore-not-found")
            ),
            2,
        )

    def test_cleanup_failure_after_disruption_keeps_recovery_unmeasured(self):
        disrupted_states = {
            f"target-app-{index}": {"uid": str(index), "ready": True}
            for index in range(2)
        }
        result, kubectl, chaos_file = self.run_chaos_with_cleanup_result(
            [disrupted_states, disrupted_states],
            Mock(returncode=1, stdout="", stderr="cleanup denied"),
            time_values=[100, 100, 100, 100, 100, 161],
        )

        self.assertEqual(result["status"], "FAIL")
        self.assertTrue(result["disruption_observed"])
        self.assertIsNone(result["pod_recovery_seconds"])
        self.assertIn("pods removed", result["detail"][0])
        self.assertIn("cleanup denied", result["detail"][-1])
        self.assertEqual(
            kubectl.call_args_list.count(
                call("delete", "-f", str(chaos_file), "--ignore-not-found")
            ),
            2,
        )

    def test_cleanup_failure_after_recovery_preserves_measured_evidence(self):
        before_states = {
            f"target-app-{index}": {"uid": str(index), "ready": True}
            for index in range(3)
        }
        disrupted_states = {
            name: state
            for name, state in before_states.items()
            if name != "target-app-2"
        }
        result, kubectl, chaos_file = self.run_chaos_with_cleanup_result(
            [disrupted_states, before_states],
            Mock(returncode=1, stdout="", stderr="cleanup denied"),
        )

        self.assertEqual(result["status"], "FAIL")
        self.assertTrue(result["disruption_observed"])
        self.assertEqual(result["pod_recovery_seconds"], 0)
        self.assertIn("pods removed", result["detail"][0])
        self.assertIn("cleanup denied", result["detail"][-1])
        self.assertEqual(
            kubectl.call_args_list.count(
                call("delete", "-f", str(chaos_file), "--ignore-not-found")
            ),
            2,
        )

    def test_k6_is_boundedly_reaped_after_termination_timeout(self):
        process = Mock()
        process.wait.side_effect = [
            subprocess.TimeoutExpired("k6", 5),
            -9,
        ]

        reaped, detail = orchestrator.terminate_and_reap_load_test(process)

        self.assertTrue(reaped)
        self.assertIn("graceful termination", detail)
        process.terminate.assert_called_once_with()
        process.kill.assert_called_once_with()
        process.wait.assert_has_calls([
            call(timeout=orchestrator.K6_TERMINATE_TIMEOUT_SECONDS),
            call(timeout=orchestrator.K6_TERMINATE_TIMEOUT_SECONDS),
        ])

    def test_k6_graceful_termination_oserror_falls_back_to_reap(self):
        process = Mock()
        process.terminate.side_effect = OSError("terminate denied")
        process.wait.side_effect = [
            subprocess.TimeoutExpired("k6", 5),
            0,
        ]

        reaped, detail = orchestrator.terminate_and_reap_load_test(process)

        self.assertTrue(reaped)
        self.assertIn("terminate denied", detail)
        process.kill.assert_called_once_with()
        self.assertEqual(process.wait.call_count, 2)

    def test_k6_kill_error_and_final_reap_timeout_are_reported(self):
        process = Mock()
        process.wait.side_effect = [
            subprocess.TimeoutExpired("k6", 5),
            subprocess.TimeoutExpired("k6", 5),
        ]
        process.kill.side_effect = OSError("kill denied")

        reaped, detail = orchestrator.terminate_and_reap_load_test(process)

        self.assertFalse(reaped)
        self.assertIn("kill denied", detail)
        self.assertIn("final reap timed out", detail)
        process.wait.assert_has_calls([
            call(timeout=orchestrator.K6_TERMINATE_TIMEOUT_SECONDS),
            call(timeout=orchestrator.K6_TERMINATE_TIMEOUT_SECONDS),
        ])

    def test_k6_unexpected_reaper_errors_are_reported(self):
        process = Mock()
        process.kill.side_effect = RuntimeError("kill implementation failed")
        process.wait.side_effect = [
            subprocess.TimeoutExpired("k6", 5),
            subprocess.TimeoutExpired("k6", 5),
        ]

        reaped, detail = orchestrator.terminate_and_reap_load_test(process)

        self.assertFalse(reaped)
        self.assertIn("kill implementation failed", detail)
        self.assertIn("final reap timed out", detail)

    def test_k6_successful_termination_and_reap_preserves_success(self):
        process = Mock()
        process.wait.return_value = 0

        reaped, detail = orchestrator.terminate_and_reap_load_test(process)

        self.assertTrue(reaped)
        self.assertIsNone(detail)
        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(
            timeout=orchestrator.K6_TERMINATE_TIMEOUT_SECONDS
        )
        process.kill.assert_not_called()

    def test_wait_for_load_test_reports_timeout_and_reap_failure(self):
        process = Mock()
        process.wait.side_effect = subprocess.TimeoutExpired("k6", 90)
        logged = []
        with (
            patch.object(orchestrator.time, "monotonic", return_value=10),
            patch.object(
                orchestrator,
                "terminate_and_reap_load_test",
                return_value=(False, "final reap timed out"),
            ),
            patch.object(orchestrator, "_safe_log", side_effect=logged.append),
        ):
            summary = orchestrator.wait_for_load_test(
                process, self.results_dir / "run.json", deadline=100
            )

        self.assertIsNone(summary)
        self.assertEqual(len(logged), 1)
        self.assertIn("exceeded", logged[0])
        self.assertIn("final reap timed out", logged[0])

    def test_wait_for_load_test_preserves_timeout_when_reaping_is_interrupted(self):
        for interruption in (
            KeyboardInterrupt("cancel cleanup"),
            SystemExit(9),
        ):
            with self.subTest(interruption=type(interruption).__name__):
                process = Mock()
                process.wait.side_effect = subprocess.TimeoutExpired("k6", 0)
                logged = []
                with (
                    patch.object(orchestrator.time, "monotonic", return_value=10),
                    patch.object(
                        orchestrator,
                        "terminate_and_reap_load_test",
                        side_effect=interruption,
                    ),
                    patch.object(
                        orchestrator, "_safe_log",
                        side_effect=lambda message: logged.append(message),
                    ),
                ):
                    with self.assertRaises(type(interruption)) as raised:
                        orchestrator.wait_for_load_test(
                            process, self.results_dir / "run.json", deadline=0
                        )

                self.assertIs(raised.exception, interruption)
                self.assertTrue(any("exceeded" in line for line in logged))
                self.assertTrue(any("reaping is unconfirmed" in line for line in logged))

    def test_main_reaps_k6_when_chaos_raises(self):
        chaos_failure_result = orchestrator.chaos_failure(
            "unexpected observation error", ["observation failed"]
        )
        chaos_failure_result["_unexpected_exception"] = True
        trigger_outcomes = (
            {"side_effect": RuntimeError("chaos path failed")},
            {"return_value": chaos_failure_result},
        )

        for trigger_outcome in trigger_outcomes:
            with self.subTest(trigger_outcome=trigger_outcome):
                process = Mock()
                args = argparse.Namespace(
                    base_url="http://example.test", security_mode="before"
                )

                with (
                    patch.object(
                        orchestrator.argparse.ArgumentParser,
                        "parse_args",
                        return_value=args,
                    ),
                    patch.object(
                        orchestrator,
                        "run_load_test",
                        return_value=(process, Path("summary.json"), 100),
                    ),
                    patch.object(
                        orchestrator, "trigger_chaos", **trigger_outcome
                    ),
                    patch.object(
                        orchestrator,
                        "terminate_and_reap_load_test",
                        return_value=(False, "final reap timed out"),
                    ) as reap,
                    patch.object(orchestrator, "wait_for_load_test") as wait,
                    patch.object(
                        orchestrator,
                        "load_or_create_baseline",
                        return_value=self.valid_security_results()[0],
                    ),
                    patch.object(
                        orchestrator, "score_and_report", return_value=False
                    ) as score,
                ):
                    exit_code = orchestrator.main()

                self.assertEqual(exit_code, 1)
                reap.assert_called_once_with(process)
                wait.assert_not_called()
                chaos_result = score.call_args.args[1]
                self.assertEqual(chaos_result["status"], "FAIL")
                self.assertNotIn("_unexpected_exception", chaos_result)
                expected_detail = (
                    "chaos path failed"
                    if "side_effect" in trigger_outcome
                    else "observation failed"
                )
                self.assertTrue(any(
                    expected_detail in line for line in chaos_result["detail"]
                ))
                self.assertIn("k6 cleanup failed", chaos_result["reason"])
                self.assertTrue(any(
                    "final reap timed out" in line
                    for line in chaos_result["detail"]
                ))

    def test_main_preserves_chaos_failure_if_reaping_is_interrupted(self):
        process = Mock()
        args = argparse.Namespace(
            base_url="http://example.test", security_mode="before"
        )
        cleanup_interrupt = KeyboardInterrupt("cancel during reap")
        logged = []
        with (
            patch.object(
                orchestrator.argparse.ArgumentParser,
                "parse_args",
                return_value=args,
            ),
            patch.object(
                orchestrator,
                "run_load_test",
                return_value=(process, Path("summary.json"), 100),
            ),
            patch.object(
                orchestrator, "trigger_chaos",
                side_effect=RuntimeError("original chaos failure"),
            ),
            patch.object(
                orchestrator,
                "terminate_and_reap_load_test",
                side_effect=[cleanup_interrupt, (False, "final reap timed out")],
            ) as reap,
            patch.object(
                orchestrator, "_safe_log",
                side_effect=lambda message: logged.append(message),
            ),
            patch.object(orchestrator, "score_and_report") as score,
        ):
            with self.assertRaises(KeyboardInterrupt) as raised:
                orchestrator.main()

        self.assertIs(raised.exception, cleanup_interrupt)
        self.assertEqual(reap.call_count, 2)
        self.assertTrue(any("original chaos failure" in line for line in logged))
        self.assertTrue(any("final reap timed out" in line for line in logged))
        score.assert_not_called()

    def test_main_reaps_k6_and_reraises_interrupts(self):
        for interruption in (
            KeyboardInterrupt("cancel"),
            SystemExit(7),
        ):
            with self.subTest(interruption=type(interruption).__name__):
                process = Mock()
                args = argparse.Namespace(
                    base_url="http://example.test", security_mode="before"
                )
                with (
                    patch.object(
                        orchestrator.argparse.ArgumentParser,
                        "parse_args",
                        return_value=args,
                    ),
                    patch.object(
                        orchestrator,
                        "run_load_test",
                        return_value=(process, Path("summary.json"), 100),
                    ),
                    patch.object(
                        orchestrator, "trigger_chaos",
                        side_effect=interruption,
                    ),
                    patch.object(
                        orchestrator,
                        "terminate_and_reap_load_test",
                        return_value=(True, None),
                    ) as reap,
                    patch.object(orchestrator, "wait_for_load_test") as wait,
                    patch.object(orchestrator, "score_and_report") as score,
                ):
                    with self.assertRaises(type(interruption)) as raised:
                        orchestrator.main()

                self.assertIs(raised.exception, interruption)
                reap.assert_called_once_with(process)
                wait.assert_not_called()
                score.assert_not_called()

    def test_main_reaps_k6_after_interrupt_during_load_wait(self):
        process = Mock()
        args = argparse.Namespace(
            base_url="http://example.test", security_mode="before"
        )
        logged = []
        with (
            patch.object(
                orchestrator.argparse.ArgumentParser,
                "parse_args",
                return_value=args,
            ),
            patch.object(
                orchestrator,
                "run_load_test",
                return_value=(process, Path("summary.json"), 100),
            ),
            patch.object(
                orchestrator, "trigger_chaos",
                return_value=self.valid_chaos_result(),
            ),
            patch.object(
                orchestrator, "wait_for_load_test",
                side_effect=KeyboardInterrupt("cancel while waiting"),
            ),
            patch.object(
                orchestrator,
                "terminate_and_reap_load_test",
                return_value=(False, "final reap timed out"),
            ) as reap,
            patch.object(
                orchestrator, "_safe_log",
                side_effect=lambda message: logged.append(message),
            ),
            patch.object(orchestrator, "score_and_report") as score,
        ):
            with self.assertRaises(KeyboardInterrupt) as raised:
                orchestrator.main()

        self.assertEqual(str(raised.exception), "cancel while waiting")
        reap.assert_called_once_with(process)
        self.assertTrue(any("final reap timed out" in line for line in logged))
        score.assert_not_called()

    def test_main_report_fails_with_cleanup_and_unreaped_k6_details(self):
        process = Mock()
        chaos_result = orchestrator.chaos_failure(
            "PodChaos cleanup failed", ["PodChaos cleanup error: delete denied"]
        )
        chaos_result["_unexpected_exception"] = True
        args = argparse.Namespace(
            base_url="http://example.test", security_mode="before"
        )

        with (
            patch.object(
                orchestrator.argparse.ArgumentParser,
                "parse_args",
                return_value=args,
            ),
            patch.object(
                orchestrator,
                "run_load_test",
                return_value=(process, Path("summary.json"), 100),
            ),
            patch.object(
                orchestrator, "trigger_chaos", return_value=chaos_result
            ),
            patch.object(
                orchestrator,
                "terminate_and_reap_load_test",
                return_value=(False, "final reap timed out"),
            ),
            patch.object(
                orchestrator,
                "load_or_create_baseline",
                return_value=self.valid_security_results()[0],
            ),
        ):
            exit_code = orchestrator.main()

        report = (self.results_dir / "readiness_report.md").read_text()
        self.assertEqual(exit_code, 1)
        self.assertIn("PodChaos cleanup failed", report)
        self.assertIn("delete denied", report)
        self.assertIn("k6 cleanup failed", report)
        self.assertIn("final reap timed out", report)
        self.assertIn("NOT READY", report)

    def test_run_load_test_reports_general_launch_oserror(self):
        with (
            patch.object(
                orchestrator.subprocess,
                "Popen",
                side_effect=PermissionError("execution denied"),
            ),
            patch.object(orchestrator, "_safe_log") as log,
        ):
            process, summary_path, deadline = orchestrator.run_load_test(
                "http://example.test"
            )

        self.assertIsNone(process)
        self.assertFalse(summary_path.exists())
        self.assertIsNone(deadline)
        self.assertTrue(any(
            "PermissionError: execution denied" in call.args[0]
            for call in log.call_args_list
        ))

    def test_load_test_reaps_if_interrupted_after_process_creation(self):
        for interruption in (
            KeyboardInterrupt("cancel after launch"),
            SystemExit(8),
        ):
            with self.subTest(interruption=type(interruption).__name__):
                process = Mock()
                with (
                    patch.object(
                        orchestrator.subprocess, "Popen", return_value=process
                    ) as popen,
                    patch.object(
                        orchestrator.time, "monotonic",
                        side_effect=interruption,
                    ),
                ):
                    with self.assertRaises(type(interruption)) as raised:
                        orchestrator.run_load_test("http://example.test")

                self.assertIs(raised.exception, interruption)
                popen.assert_called_once()
                process.terminate.assert_called_once_with()
                process.wait.assert_called_once_with(
                    timeout=orchestrator.K6_TERMINATE_TIMEOUT_SECONDS
                )
                process.kill.assert_not_called()

    def test_load_test_uses_unique_summary_paths_without_replacing_legacy_result(self):
        legacy_path = self.results_dir / "results_phase3.json"
        legacy_path.write_text('{"historical": true}')

        with patch.object(orchestrator.subprocess, "Popen", return_value=Mock()):
            _, first_path, _ = orchestrator.run_load_test("http://example.test")
            _, second_path, _ = orchestrator.run_load_test("http://example.test")

        self.assertNotEqual(first_path, second_path)
        self.assertNotEqual(first_path, legacy_path)
        self.assertEqual(legacy_path.read_text(), '{"historical": true}')

    def test_k6_timeout_kills_process_and_does_not_read_summary(self):
        process = Mock()
        process.wait.side_effect = [
            subprocess.TimeoutExpired("k6", 90),
            subprocess.TimeoutExpired(
                "k6", orchestrator.K6_TERMINATE_TIMEOUT_SECONDS
            ),
            -9,
        ]

        with (
            patch.object(orchestrator, "load_k6_summary") as load_summary,
            patch.object(orchestrator.time, "monotonic", return_value=10),
        ):
            summary = orchestrator.wait_for_load_test(
                process, self.results_dir / "run.json", deadline=100
            )

        self.assertIsNone(summary)
        process.terminate.assert_called_once_with()
        process.kill.assert_called_once_with()
        self.assertEqual(process.wait.call_count, 3)
        process.wait.assert_has_calls([
            call(timeout=90),
            call(timeout=orchestrator.K6_TERMINATE_TIMEOUT_SECONDS),
            call(timeout=orchestrator.K6_TERMINATE_TIMEOUT_SECONDS),
        ])
        load_summary.assert_not_called()

    def test_k6_nonzero_exit_does_not_read_summary(self):
        process = Mock()
        process.wait.return_value = 2

        with (
            patch.object(orchestrator, "load_k6_summary") as load_summary,
            patch.object(orchestrator.time, "monotonic", return_value=10),
        ):
            summary = orchestrator.wait_for_load_test(
                process, self.results_dir / "run.json", deadline=100
            )

        self.assertIsNone(summary)
        load_summary.assert_not_called()

    def test_missing_and_malformed_k6_summaries_are_rejected(self):
        missing_path = self.results_dir / "missing.json"
        self.assertIsNone(orchestrator.load_k6_summary(missing_path))

        malformed_json_path = self.results_dir / "malformed.json"
        malformed_json_path.write_text("{invalid")
        self.assertIsNone(orchestrator.load_k6_summary(malformed_json_path))

        invalid_encoding_path = self.results_dir / "invalid-encoding.json"
        invalid_encoding_path.write_bytes(b"\xff")
        self.assertIsNone(orchestrator.load_k6_summary(invalid_encoding_path))

        missing_metric_path = self.results_dir / "missing-metric.json"
        missing_metric_path.write_text(json.dumps({
            "metrics": {
                "http_req_failed": {"value": 0.01},
            }
        }))
        self.assertIsNone(orchestrator.load_k6_summary(missing_metric_path))

    def test_score_rejects_malformed_k6_metrics(self):
        summary = {
            "metrics": {
                "http_req_failed": {"values": {"rate": "0.01"}},
                "http_req_duration": {"p(95)": 200.0},
            }
        }

        self.assertFalse(self.score(summary))


class TestCiPhaseValidation(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.results_dir = Path(self.temp_dir.name)
        patcher = patch.object(ci_validation, "RESULTS_DIR", self.results_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.temp_dir.cleanup)

    def write_common_evidence(self, k6_summary=None):
        (self.results_dir / "security_before.json").write_text(json.dumps({
            "mode": "before",
            "total_attempts": 200,
            "processed_by_server": 200,
            "blocked": 0,
            "network_errors": 0,
        }))
        if k6_summary is None:
            k6_summary = {
                "metrics": {
                    "http_req_failed": {"value": 0.01},
                    "http_req_duration": {"p(95)": 200.0},
                }
            }
        (self.results_dir / "results_phase3_ci.json").write_text(
            json.dumps(k6_summary)
        )

    def valid_report(self, phase):
        lines = [
            "# Readiness Report",
            "**Overall verdict: NOT READY**" if phase == "before"
            else "**Overall verdict: READY TO PUBLISH**",
            "- HTTP failure rate: 1.00% — PASS",
            "- p95 latency: 200.0ms — PASS",
            "## Infrastructure Chaos / Integrity",
            "- PodChaos experiment applied: PASS",
            "- Pod disruption observed: PASS",
            "- PodChaos cleanup confirmed: PASS",
            "- Deployment recovery measured: PASS",
            "- Pod recovery time: 2.0s — PASS",
            "## Security / Threat Resilience",
            "- Baseline measures an unprotected endpoint — PASS",
            ci_validation.BASELINE_GAP_EVIDENCE,
        ]
        if phase == "before":
            lines.append(ci_validation.BASELINE_EXPECTED_FAILURE)
        else:
            lines.extend([
                "- Hardened (mode=after): 4 of 200 attempts processed",
                "- Attempts processed before blocking: 4 — PASS",
            ])
        return "\n".join(lines)

    def test_baseline_accepts_only_expected_security_gate_failure(self):
        self.write_common_evidence()
        (self.results_dir / "readiness_report.md").write_text(
            self.valid_report("before")
        )

        self.assertEqual(ci_validation.validate_phase("before"), [])

    def test_baseline_requires_all_attempts_and_zero_network_errors(self):
        for field, value, message in (
            ("processed_by_server", 199, "did not process all 200"),
            ("network_errors", 1, "recorded network errors"),
        ):
            with self.subTest(field=field):
                self.write_common_evidence()
                baseline_path = self.results_dir / "security_before.json"
                baseline = json.loads(baseline_path.read_text())
                baseline[field] = value
                baseline_path.write_text(json.dumps(baseline))
                (self.results_dir / "readiness_report.md").write_text(
                    self.valid_report("before")
                )

                errors = ci_validation.validate_phase("before")

                self.assertTrue(any(message in error for error in errors))

    def test_baseline_accepts_orchestrator_report_for_unprotected_state(self):
        self.write_common_evidence()
        baseline = json.loads(
            (self.results_dir / "security_before.json").read_text()
        )
        chaos = {
            "status": "PASS",
            "reason": "Pod recovered",
            "detail": ["Replacement pod became ready"],
            "experiment_applied": True,
            "disruption_observed": True,
            "pod_recovery_seconds": 2.0,
            "cleanup_confirmed": True,
        }
        with patch.object(orchestrator, "RESULTS_DIR", self.results_dir):
            passed = orchestrator.score_and_report(
                json.loads((self.results_dir / "results_phase3_ci.json").read_text()),
                chaos,
                baseline,
                None,
            )

        self.assertFalse(passed)
        self.assertEqual(ci_validation.validate_phase("before"), [])

    def test_ci_validation_accepts_k6_2_2_and_matches_orchestrator_metrics(self):
        self.write_common_evidence(K6_2_2_SUMMARY)
        baseline = json.loads(
            (self.results_dir / "security_before.json").read_text()
        )
        chaos = {
            "status": "PASS",
            "reason": "Pod recovered",
            "detail": ["Replacement pod became ready"],
            "experiment_applied": True,
            "disruption_observed": True,
            "pod_recovery_seconds": 2.0,
            "cleanup_confirmed": True,
        }
        with patch.object(orchestrator, "RESULTS_DIR", self.results_dir):
            passed = orchestrator.score_and_report(
                K6_2_2_SUMMARY,
                chaos,
                baseline,
                None,
            )

        report = (self.results_dir / "readiness_report.md").read_text()
        self.assertFalse(passed)
        self.assertIn("- HTTP failure rate: 1.08%", report)
        self.assertIn("- p95 latency: 193.6ms", report)
        self.assertEqual(ci_validation.validate_phase("before"), [])

    def test_baseline_rejects_load_chaos_or_connectivity_failure(self):
        self.write_common_evidence()
        (self.results_dir / "results_phase3_ci.json").write_text(json.dumps({
            "metrics": {
                "http_req_failed": {"value": 0.2},
                "http_req_duration": {"p(95)": 200.0},
            }
        }))
        report = self.valid_report("before").replace(
            "- Pod recovery time: 2.0s — PASS",
            "- Pod recovery time: 2.0s — FAIL",
        )
        report = report.replace(
            "- HTTP failure rate: 1.00% — PASS",
            "- HTTP failure rate: 20.00% — FAIL",
        )
        (self.results_dir / "readiness_report.md").write_text(report)

        errors = ci_validation.validate_phase("before")

        self.assertTrue(any("k6 HTTP failure rate" in error for error in errors))
        self.assertTrue(any("Pod recovery time" in error for error in errors))
        self.assertTrue(any("only the expected" in error for error in errors))

    def test_hardened_validation_requires_both_phase_results(self):
        self.write_common_evidence()
        hardened = {
            "mode": "after",
            "total_attempts": 200,
            "processed_by_server": 4,
            "blocked": 196,
            "network_errors": 0,
        }
        (self.results_dir / "security_after.json").write_text(json.dumps(hardened))
        (self.results_dir / "results_phase3_hardened.json").write_text(json.dumps({
            "metrics": {
                "http_req_failed": {"value": 0.01},
                "http_req_duration": {"p(95)": 200.0},
            }
        }))
        (self.results_dir / "readiness_report_before.md").write_text(
            self.valid_report("before")
        )
        baseline = json.loads(
            (self.results_dir / "security_before.json").read_text()
        )
        chaos = {
            "status": "PASS",
            "reason": "Pod recovered",
            "detail": ["Replacement pod became ready"],
            "experiment_applied": True,
            "disruption_observed": True,
            "pod_recovery_seconds": 2.0,
            "cleanup_confirmed": True,
        }
        with patch.object(orchestrator, "RESULTS_DIR", self.results_dir):
            passed = orchestrator.score_and_report(
                json.loads((self.results_dir / "results_phase3_ci.json").read_text()),
                chaos,
                baseline,
                hardened,
            )

        self.assertTrue(passed)
        self.assertEqual(ci_validation.validate_phase("after"), [])

        (self.results_dir / "security_before.json").unlink()
        errors = ci_validation.validate_phase("after")
        self.assertTrue(any("security_before.json" in error for error in errors))


class TestWorkflowBaselineReportDetection(unittest.TestCase):
    def test_nonempty_file_check_is_independent_of_report_output_path(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            report_path = Path(temp_dir) / "reports" / "readiness_report.md"
            self.assertFalse(ci_validation.is_nonempty_file(report_path))

            report_path.parent.mkdir()
            report_path.touch()
            self.assertFalse(ci_validation.is_nonempty_file(report_path))

            report_path.write_text("# Readiness Report\n")
            self.assertTrue(ci_validation.is_nonempty_file(report_path))

    def test_workflow_checks_runner_report_file_and_keeps_exit_code(self):
        workflow_path = (
            Path(__file__).resolve().parents[1]
            / ".github"
            / "workflows"
            / "resilience-gate.yml"
        )
        workflow = workflow_path.read_text(encoding="utf-8")
        baseline_step = workflow.split("id: baseline_gate", 1)[1].split(
            "- name: Assert only the expected baseline failure occurred", 1
        )[0]

        self.assertIn("is_nonempty_file", baseline_step)
        self.assertIn("/workspace/results/readiness_report.md", baseline_step)
        self.assertNotIn("Readiness report written to", baseline_step)
        self.assertIn('echo "orchestrator_exit_code=$STATUS"', baseline_step)
        self.assertIn("exit $STATUS", baseline_step)


if __name__ == "__main__":
    unittest.main()
