# Phase 4 — Infrastructure Chaos (Chaos Mesh)

**Status:** ✅ Implemented; one pod-level `PodChaos` experiment runtime-verified (not under load)

## What This Phase Covers
Deliberately injecting infrastructure failure — starting with pod kills — *while the app is under load from Phase 3* to test the "maintain integrity during stress" pillar. This is where "self-healing" (Phase 1b) gets tested under realistic, adverse conditions instead of in isolation.

## Runtime Evidence — 2026-11-21

One controlled `PodChaos` pod-kill experiment was run on a single-node Minikube cluster. It verified pod-level recovery, but did not include continuous load and is not evidence of zero downtime or node-level high availability.

- **Environment:** Kubernetes v1.37.0; Chaos Mesh v2.8.8
- **Experiment:** `target-app-pod-kill` in `default`; action `pod-kill`, mode `one`, selector `app=target-app`
- **Injection:** Chaos Mesh reported `Selected=True` and `AllInjected=True`
- **Before:** Deployment desired and ready replicas were both 3. The selected pod was `target-app-686966d97-x4xft` (`10.244.0.12`).
- **After:** That pod was replaced by `target-app-686966d97-qg9hg` (`10.244.0.18`); the other two original application pods remained running. Desired and ready replicas were both 3, and the replacement was `1/1 Running`.
- **Service check:** The health endpoint returned HTTP 200 with `{"status":"ok"}`.
- **Cleanup:** The `PodChaos` resource was deleted; `kubectl get podchaos -n default` returned no resources. `AllRecovered` was false in the last resource status before deletion; it is not reported as true.
- **Not measured:** Continuous traffic during injection and precise recovery time.

The local `results/` folder contained no terminal transcript for this run. This record preserves the verified observations, not reconstructed command output.

## What To Do
1. Install Chaos Mesh into the Minikube cluster (via Helm), and resolve any RBAC/permission issues so its controller can create/manage chaos experiments in your namespace
2. Define a `PodChaos` experiment manifest that kills one (or a percentage) of the app's pods, either once or on a repeating schedule
3. Run the Phase 3 k6 load test and the Chaos Mesh pod-kill experiment **at the same time**, targeting the same Deployment
4. Capture: how the app's success rate, latency, and error rate behave during the kill window, and how long it takes for the replacement pod to become `Ready` and start receiving traffic again *while load is still being generated*
5. Repeat the same experiment with different intensities (kill 1 pod vs. kill 2 of 3) if time allows, for a richer before/after comparison

## What To Expect
- A concrete answer to: "Does self-healing still work fast enough when the app is also under heavy load?"
- A likely-measurable dip in success rate / latency spike during the pod-kill window, followed by recovery once the replacement pod is Ready
- A comparison point against the Phase 3 baseline — e.g., "p95 latency was 800ms under load alone, but spiked to 3.2s for ~6 seconds during the pod kill, before recovering"

## Contribution to the Overall System
This is the second pillar ("integrity under stress") turned into evidence, and it directly builds on Phase 1b and Phase 3: it's the same self-healing behavior, but now proven under the exact conditions a production incident would actually look like (traffic + failure at the same time), not in isolation.

## Code / Function Reference
- `chaos/podchaos.yaml` — Chaos Mesh `PodChaos` experiment manifest (target selector, kill mode, schedule/duration)
- Re-uses `load_test.js` from Phase 3, run concurrently with the chaos experiment
- Output: chaos evidence is recorded in `results/readiness_report.md` by the orchestrator
  (pod UIDs / Ready counts observed before, during, and after the experiment). There is no
  separate `results_phase4.json`: this pipeline combines load and chaos inside a single k6
  run whose summary is `results/results_phase3.json`, so the chaos result lives in the
  report rather than in a second k6 summary file.

## How It Fits the Architecture
Maps to the **Infrastructure chaos (Chaos Mesh)** row, and is explicitly the point where the **Load generation** and **Orchestration** rows are exercised together rather than separately. This combined result is one of the key inputs to the Phase 6 orchestrator's scoring.
