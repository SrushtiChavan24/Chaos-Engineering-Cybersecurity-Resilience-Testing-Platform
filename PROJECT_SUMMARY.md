# Project Summary: Chaos Engineering Cybersecurity Resilience Testing Platform

## Purpose and scope

This college-project prototype demonstrates how a small Flask application can
be exercised with load, a login-rate-limit check, pod-level chaos, and
monitoring. It provides scripts and a Python orchestrator that scores the
evidence and can write `results/readiness_report.md`.

The project is **not production-certified**. The orchestrator and CI resilience
gate have successfully executed in GitHub Actions
([run 46172125790](https://github.com/SrushtiChavan24/Chaos-Engineering-Cybersecurity-Resilience-Testing-Platform/actions/runs/46172125790),
branch `main`, commit `42b84e85c0d0832803151c3a1583522bd584aa95`; latest main
commit `42b84e8`). This automated validation does not establish uninterrupted
availability, zero downtime, or chaos-under-load behavior.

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
| Orchestrator unit tests | 67 passed in readiness-patch validation. Mocked unit tests; distinct from CI execution and manual experiments. |
| GitHub Actions resilience gate | Successful `resilience-gate` job in run [46172125790](https://github.com/SrushtiChavan24/Chaos-Engineering-Cybersecurity-Resilience-Testing-Platform/actions/runs/46172125790), branch `main`, commit `42b84e85c0d0832803151c3a1583522bd584aa95`. CI starts Minikube, builds/deploys the app, installs Chaos Mesh and verifies its PodChaos CRD, expects the unprotected baseline to fail the gate, then enables rate limiting, redeploys, runs the hardened gate, and uploads readiness report/results. No artifact contents or additional metrics are inferred here. |
| Orchestrator readiness checks | Includes Deployment replica readiness, Service endpoints, and HTTP `/health`; post-chaos security tests require confirmed cleanup and application readiness. |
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

This historical manual experiment demonstrates pod replacement and return to
3/3 Ready on a single-node cluster only. Continuous traffic was not measured,
recovery time was not instrumented precisely, and uninterrupted availability,
zero downtime, or node-level high availability is not established. These
historical results are not results from the latest CI run.

## Limitations

- No verified chaos-under-load experiment.
- No proof of uninterrupted availability or zero downtime.
- The Grafana p95 latency panel has no data and must not be described as
  verified.
- Minikube NodePort connectivity remains unresolved; local access uses
  `kubectl port-forward`.
- Three Kubernetes control-plane Prometheus scrape targets were previously
  unavailable; current status has not been rechecked.
- Retained load, security, and PodChaos results are historical manual
  component-level evidence, not measurements from the latest CI run.
- Successful CI execution validates the configured workflow, not production
  readiness or uninterrupted availability.
- This is a college-project prototype, not a production-certified resilience
  platform or security assessment.
