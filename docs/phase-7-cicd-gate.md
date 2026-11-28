# Phase 7 — CI/CD Gate (Optional)

**Status:** ✅ Implemented (CI runs the gate twice — unprotected must FAIL, hardened must PASS — on the orchestrator exit code)

## What This Phase Covers
Automating the Phase 6 orchestrator inside a CI/CD pipeline (GitHub Actions), so a bad deployment is blocked automatically rather than relying on someone manually running the test suite. This turns the project from "a tool you run by hand" into "a gate that enforces the standard automatically."

## What To Do
1. `.github/workflows/resilience-gate.yml`, on push/PR to `main` (or manual `workflow_dispatch`):
   - Spins up Minikube, installs host tooling from root `requirements.txt`, installs k6
   - Builds `target-app:latest` from `./app` and makes it available via the single documented,
     runtime-agnostic strategy `minikube image load target-app:latest`
   - Deploys the target app, waits deterministically for rollout + Ready pods, installs/verifies
     Chaos Mesh and the `podchaos.chaos-mesh.org` CRD
   - Runs `orchestrator/orchestrator.py` first with `--security-mode before` (must FAIL while
     `RATE_LIMIT_ENABLED=false`), then sets `RATE_LIMIT_ENABLED=true`, redeploys, and re-runs with
     `--security-mode after`
   - Fails the workflow when the orchestrator's exit code is non-zero (exit 0 = pass); results are
     uploaded even when the gate fails
2. Demonstrate the gate actually blocking a bad deployment: temporarily remove the Phase 5 rate limiting, push, and show the pipeline fail on the security check
3. Re-add the fix, push again, and show the pipeline pass — a live, convincing "before/after" for the whole system, not just one component

## What To Expect
- A GitHub Actions run that shows red (failed) when the app doesn't meet the readiness bar, and green (passed) once it does
- This is the most "production-realistic" artifact in the project — it's the same pattern real DevSecOps teams use for deployment gates

## Contribution to the Overall System
This phase is optional but is the strongest possible capstone: it proves the orchestrator isn't just a local demo script, it's usable as a real automated gate in a real deployment pipeline. It's also the easiest phase to skip under time pressure without weakening the core three pillars, since Phases 3–6 already constitute a complete, demonstrable system on their own.

## Code / Function Reference
- `.github/workflows/resilience-gate.yml` — CI pipeline definition
- Re-uses `orchestrator.py` (Phase 6) as the actual test runner inside the pipeline
- Exit code of `orchestrator.py` (0 = pass, non-zero = fail) is what GitHub Actions uses to mark the job pass/fail

## How It Fits the Architecture
Maps to the **CI/CD gate (optional/future)** row. It consumes the Phase 6 orchestrator's verdict directly — no new testing logic is introduced here, only automation around when and how the existing suite runs.
