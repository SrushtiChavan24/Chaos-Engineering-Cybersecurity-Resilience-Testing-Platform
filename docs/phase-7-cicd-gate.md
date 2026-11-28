# Phase 7 — CI/CD Resilience Gate

**Status:** ✅ Implemented and successfully executed

Latest verified run: [46172125790](https://github.com/SrushtiChavan24/Chaos-Engineering-Cybersecurity-Resilience-Testing-Platform/actions/runs/46172125790),
branch `main`, commit `42b84e85c0d0832803151c3a1583522bd584aa95`, conclusion
`success`, job `resilience-gate`. Latest main commit: `42b84e8`.

## What This Phase Covers
Automating the Phase 6 orchestrator inside a CI/CD pipeline (GitHub Actions), so a bad deployment is blocked automatically rather than relying on someone manually running the test suite. This turns the project from "a tool you run by hand" into "a gate that enforces the standard automatically."

## Implemented workflow
`.github/workflows/resilience-gate.yml` runs on pushes and pull requests to
`main`, and supports manual dispatch. The job starts Minikube, installs host
dependencies and k6, builds the target application image, deploys it to
Kubernetes, installs Chaos Mesh, and verifies the `podchaos.chaos-mesh.org`
CRD.

The job checks Deployment replicas, Service endpoints, and HTTP `/health`
before invoking the orchestrator. It first runs the unprotected baseline and
asserts that the gate rejects it. It then enables rate limiting, waits for
redeployment, runs the hardened resilience gate, and uploads readiness
report/results. The orchestrator's exit status determines whether the hardened
gate passes.

The referenced run completed successfully. This confirms successful execution
of the workflow, including its expected baseline rejection and hardened gate
step; it does not establish uninterrupted availability, zero downtime, or
production readiness. No report contents, metrics, or artifact findings are
asserted here.

## What To Expect
- The baseline is expected to fail at the gate and is asserted as such within
  the successful workflow; the final protected gate is expected to pass.
- This is automated CI validation, distinct from mocked unit tests and from
  historical manually performed load, security, and PodChaos experiments.

## Contribution to the Overall System
This phase automates execution of the orchestrator and its configured readiness
criteria in GitHub Actions. A successful run is evidence of workflow
execution, not a production-readiness certification.

## Code / Function Reference
- `.github/workflows/resilience-gate.yml` — CI pipeline definition
- Re-uses `orchestrator.py` (Phase 6) as the actual test runner inside the pipeline
- Exit code of `orchestrator.py` (0 = pass, non-zero = fail) is what GitHub Actions uses to mark the job pass/fail

## How It Fits the Architecture
Maps to the CI/CD gate component. It consumes the Phase 6 orchestrator's
verdict; it adds automation around execution rather than separate test logic.
