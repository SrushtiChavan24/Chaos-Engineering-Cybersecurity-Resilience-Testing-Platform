# Phase 6 — Orchestrator

**Status:** ✅ Implemented; successfully executed in CI (see [Phase 7](phase-7-cicd-gate.md))

## What This Phase Covers
Tying every previous phase together into a single command that runs load testing, infrastructure chaos, and security testing as one coordinated suite, and produces one combined pass/fail readiness verdict. This is what turns the project from "a collection of separate scripts" into an actual **system** — the core product being demonstrated.

## Implemented behavior
`orchestrator/orchestrator.py` coordinates the k6 load test, Chaos Mesh
PodChaos experiment, security evidence, cleanup, scoring, and
`results/readiness_report.md` generation. It uses unique output files for
individual runs and fails when required evidence or cleanup cannot be
confirmed. Before chaos, it verifies the application is ready: the Deployment
has 3/3 Ready replicas, the Service has ready endpoints, and HTTP `/health`
responds successfully.

The chaos check observes pod-level disruption and return to the expected Ready
replica count. It does not establish continuous availability during disruption.
Post-chaos security testing runs only after PodChaos cleanup is confirmed and
application readiness is restored. The gate also validates security evidence
and load-test results against configured thresholds.

## What To Expect
- Running `python orchestrator/orchestrator.py --base-url http://<service-url> --security-mode before|after`
  executes the full suite end-to-end without manual intervention between phases
- A single, clear output: e.g.
  ```
  Load Test:      [verdict from collected k6 evidence]
  Chaos Recovery: [verdict from observed disruption and readiness]
  Security:       [verdict from validated before/after evidence]
  OVERALL:        [readiness verdict]
  ```
- This is the artifact that makes the "pre-publish gate" framing literal rather than metaphorical

## Contribution to the Overall System
This phase combines the individual test components into a readiness verdict and supplies the exit status consumed by Phase 7's CI/CD gate.

## Code / Function Reference
- `orchestrator/orchestrator.py` — main controller for readiness checks, load,
  chaos, security, cleanup, scoring, and reporting
- Reads/writes the JSON result files produced by Phases 3–5
- Output: `results/readiness_report.md` and per-run result files

## How It Fits the Architecture
Maps to the orchestrator component in the architecture. It coordinates load,
infrastructure chaos, and security testing; Phase 7 consumes its verdict.

## Validation evidence and limits
The orchestrator unit suite had **67 orchestrator unit tests passed** during readiness-patch validation; these were mocked tests, not live integration tests.
validation. These are mocked unit tests. The complete configured workflow also
executed successfully in GitHub Actions run
[46172125790](https://github.com/SrushtiChavan24/Chaos-Engineering-Cybersecurity-Resilience-Testing-Platform/actions/runs/46172125790),
branch `main`, commit `42b84e85c0d0832803151c3a1583522bd584aa95`; see
[Phase 7](phase-7-cicd-gate.md) for what CI did. This does not prove chaos under
continuous load, zero downtime, or production readiness. Historical manual
PodChaos evidence demonstrates pod replacement and a return to 3/3 Ready, not
continuous availability; no exact recovery time is claimed.
