# Phase 7 — CI/CD Resilience Gate

**Status:** Implemented; the in-cluster runner revision has not yet been
executed in GitHub Actions.

Historical run of the earlier workflow: [46172125790](https://github.com/SrushtiChavan24/Chaos-Engineering-Cybersecurity-Resilience-Testing-Platform/actions/runs/46172125790),
branch `main`, commit `42b84e85c0d0832803151c3a1583522bd584aa95`, conclusion
`success`, job `resilience-gate`. That run predates the in-cluster runner
revision and does not validate it.

## What This Phase Covers
Automating the Phase 6 orchestrator inside a CI/CD pipeline (GitHub Actions), so a bad deployment is blocked automatically rather than relying on someone manually running the test suite. This turns the project from "a tool you run by hand" into "a gate that enforces the standard automatically."

## Implemented workflow
`.github/workflows/resilience-gate.yml` runs on pushes and pull requests to
`main`, and supports manual dispatch. The job starts Minikube, builds and
deploys the target application, installs Chaos Mesh, and verifies the
`podchaos.chaos-mesh.org` CRD. It then builds the runner image from
`orchestrator/Dockerfile`, loads it into Minikube, and applies the
namespace-scoped resources in `k8s/runner.yaml`.

Both phases execute with `kubectl exec` in the same runner pod and use
`http://target-app-service.default.svc.cluster.local`; application traffic
does not pass through a host-side port-forward. Baseline evidence is checked
for an actual unprotected security result and for passing load and chaos
evidence; only the expected baseline NOT READY report is accepted. Rate
limiting is then enabled and rolled out before the hardened phase runs. The
hardened validator requires passing k6 and recovery thresholds, verified
PodChaos application/disruption/cleanup, both security result files, and the
existing READY TO PUBLISH report. Results are copied from the runner pod and
uploaded as a workflow artifact.

The earlier run's successful conclusion is historical only. Local tests and
image/YAML validation do not establish that the revised workflow has passed in
GitHub Actions, nor do they establish uninterrupted availability, zero
downtime, or production readiness.

## What To Expect
- The baseline orchestrator is expected to exit nonzero because there is no
  hardened result yet; the workflow accepts that only after verifying the
  report identifies the expected security gap and no infrastructure failures.
- The hardened phase is expected to pass the existing readiness criteria.
- This is automated CI validation, distinct from mocked unit tests and from
  historical manually performed load, security, and PodChaos experiments.

## Contribution to the Overall System
This phase automates execution of the orchestrator and its configured readiness
criteria in GitHub Actions. A successful run is evidence of workflow
execution, not a production-readiness certification.

## Code / Function Reference
- `.github/workflows/resilience-gate.yml` — CI pipeline definition
- `orchestrator/Dockerfile` — Python/k6/kubectl test runner image
- `k8s/runner.yaml` — runner pod and least-privilege RBAC
- `orchestrator/ci_validation.py` — phase evidence assertions
- Re-uses `orchestrator.py` (Phase 6) as the actual test runner inside the pipeline
- The baseline's nonzero exit is accepted only when CI evidence validation confirms the expected security gap and no infrastructure failures; the hardened orchestrator exit controls the final gate.

## How It Fits the Architecture
Maps to the CI/CD gate component. It consumes the Phase 6 orchestrator's
verdict from inside Kubernetes and validates that expected baseline failure
is not masking a load, chaos, or connectivity failure.
