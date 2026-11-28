# Project Summary: Chaos Engineering Cybersecurity Resilience Testing Platform

## Purpose and scope

This college-project prototype demonstrates how a small Flask application can
be exercised with load, a login-rate-limit check, pod-level chaos, and
monitoring. It provides scripts and a Python orchestrator that scores the
evidence and can write `results/readiness_report.md`.

The project is **not production-certified**. Individual components have
recorded evidence, but the complete orchestrated workflow has not been
validated end to end. In particular, chaos has not been validated under
continuous load.

## Architecture

| Component | Implementation |
|---|---|
| Target application | Flask routes `/health`, `/data`, `/login`, `/login-attempts`, `/metrics` in `app/app.py` |
| Container and cluster | `app/Dockerfile`; three-replica Deployment and NodePort Service in `k8s/`; local Kubernetes via Minikube |
| Load test | `load-testing/load_test.js`, a k6 ramping test against `/data` |
| Security test | `security/bruteforce_test.py`, 200 login attempts in `before` or `after` mode |
| Chaos | `chaos/podchaos.yaml`, a one-pod `PodChaos` kill targeting `app=target-app` |
| Monitoring | Prometheus Operator PodMonitor, Prometheus values, Grafana dashboard JSON, and optional `observability/log_parser.py` |
| Orchestration | `orchestrator/orchestrator.py` coordinates test evidence, cleanup, scoring, and report generation |
| Tests | `tests/test_orchestrator.py`; mocked unit tests, no live cluster or security operations |

See [README.md](README.md) for prerequisites, setup, run commands, and
operational details.

## Recorded evidence

Evidence must be interpreted by scope and date. The local result JSON files do
not include a trustworthy collection date or common run identifier.

| Evidence | Result and scope |
|---|---|
| Orchestrator unit tests | 65 tests passed on Windows and WSL. These are mocked unit tests, not end-to-end validation. |
| Grafana | Dashboard imported and displaying available metrics. The p95 latency panel has no data and is not verified. |
| Historical k6 file | `results/results_phase3.json`: 8,132 iterations, 89 failed requests (about 1.09%), p95 about 194.62 ms, 100 maximum VUs, about 120.29 seconds. Historical component evidence only. |
| Historical security baseline | `results/security_before.json`: 200 processed, 0 blocked, 0 network errors. |
| Historical hardened test | `results/security_after.json`: 4 processed, 196 blocked, 0 network errors out of 200 attempts. |
| Manual PodChaos experiment, 2026-11-21 | On single-node Minikube, Kubernetes v1.37.0 and Chaos Mesh v2.8.8, the selected pod was replaced; desired and ready replicas returned to 3/3 and the Service health endpoint returned HTTP 200. |

The manual experiment used `target-app-pod-kill`, action `pod-kill`, mode
`one`, selector `app=target-app`, namespace `default`. Chaos Mesh reported
`Selected=True` and `AllInjected=True`. The deleted pod
`target-app-686966d97-x4xft` (`10.244.0.12`) was replaced by
`target-app-686966d97-qg9hg` (`10.244.0.18`); the other two original pods
remained running. The resource was deleted afterward. `AllRecovered` was false
in the last resource status before deletion and is not reported as true.

This demonstrates pod-level recovery on a single-node cluster only. Continuous
traffic was not measured, recovery time was not instrumented precisely, and
zero downtime or node-level high availability is not established.

## Limitations

- No full end-to-end validation of the entire orchestrator workflow.
- No chaos-under-load validation.
- The Grafana p95 latency panel has no data and must not be described as
  verified.
- Minikube NodePort connectivity remains unresolved; local access uses
  `kubectl port-forward`.
- Three Kubernetes control-plane Prometheus scrape targets were previously
  unavailable; current status has not been rechecked.
- Retained load and security results are historical, component-level artifacts,
  not a fresh integrated readiness result.
- A CI workflow is present, but no successful end-to-end CI run is claimed.
- This is a college-project prototype, not a production-certified resilience
  platform or security assessment.
