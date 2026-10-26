# Chaos Engineering + Cybersecurity Resilience Testing Platform

A pre-publish resilience and security readiness gate for web applications, deploys a target app into an isolated environment and deliberately subjects it to load, infrastructure failure, and simulated attack, producing a single pass/fail readiness verdict.

See `PROJECT_SUMMARY.md` for the full project explanation, and the individual `phase-*.md` files for phase-by-phase implementation details.

## Requirements

### System Requirements
- Linux, macOS, or Windows with WSL2
- At least 8 GB RAM available (Minikube + multiple pods + load generation)
- Docker installed and running
- `sudo`/admin access for initial tool installation

### Tech Stack
| Layer | Tool | Purpose |
|---|---|---|
| Language | Python 3.x | Target app, test scripts, orchestrator |
| Web framework | Flask | Target application under test |
| Containerization | Docker | Packaging the target app |
| Orchestration | Kubernetes (Minikube) | Running/self-healing the app |
| Cluster CLI | kubectl | Interacting with the cluster |
| Load testing | k6 | Traffic/stress simulation |
| Chaos engineering | Chaos Mesh | Infrastructure failure injection |
| Security testing | Custom Python (`bruteforce_test.py`), optionally OWASP ZAP | Attack simulation |
| Observability | Prometheus + Grafana, or custom logging | Metrics/visibility during tests |
| CI/CD (optional) | GitHub Actions | Automated readiness gate |

### Python dependencies
Host-side tooling is installed from the repository root:
```bash
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```
The root `requirements.txt` pins only what the host scripts import: `requests`
(used by `security/bruteforce_test.py` and `observability/log_parser.py`). The
orchestrator uses the Python standard library only. The Flask application's
dependencies (`flask`, `prometheus-client`) are owned by `app/requirements.txt`
and are installed inside the image by `app/Dockerfile`, so they are deliberately
not repeated at the root.

No third-party rate-limiting library is used anywhere in this project. Rate
limiting is implemented directly in `app/app.py` (see the Phase 5 section below);
`flask-limiter` is not a dependency and must not be added.

## How to Run

### 1. Start the cluster
```bash
minikube start
kubectl get nodes       # confirm the node is Ready
```

### 2. Build the image, load it into Minikube, and deploy
```bash
docker build -t target-app:latest ./app
minikube image load target-app:latest
kubectl apply -f k8s/deployment.yaml
kubectl apply -f k8s/service.yaml
kubectl rollout status deployment/target-app --timeout=120s
kubectl wait --for=condition=Ready pods -l app=target-app --timeout=120s
kubectl get pods        # confirm 3 replicas Running
```
Two details matter here and are easy to get wrong:

* The build context is `./app` (the Dockerfile lives in `app/`), and the tag must
  be exactly `target-app:latest` — that is the `image:` in `k8s/deployment.yaml`,
  which uses `imagePullPolicy: Never`.
* `minikube image load` is the single documented image strategy. It copies the
  image into the node's image store and is runtime-agnostic, so it works whether
  Minikube was started with the `docker` or the `containerd` container runtime.
  `minikube docker-env` is not used anywhere in this project.

### 3. Expose the service
```bash
kubectl port-forward svc/target-app-service 8080:80
```
Leave that running in its own terminal and use `http://127.0.0.1:8080` as
`<service-url>` in the commands below. (`minikube service target-app-service --url`
also works, but its tunnel only lives as long as that command's process.)

### 4. (Optional) Set up observability
```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm install monitoring prometheus-community/kube-prometheus-stack \
  -f observability/prometheus-values.yaml
kubectl port-forward svc/monitoring-grafana 3000:80
```
`observability/log_parser.py` is the lightweight alternative to the full stack.

### 5. (Optional) Run the load test on its own
```bash
cd load-testing
k6 run --env BASE_URL=http://<service-url> load_test.js
```
`load_test.js` writes its summary from `handleSummary()`. The destination is
resolved to an absolute path (`K6_SUMMARY_PATH` when set by the orchestrator,
otherwise relative to the script file via `import.meta.resolve`), so the summary
always lands in `results/results_phase3.json` regardless of the directory k6 was
started from. `--summary-export` is not used anywhere in this project.

### 6. (Optional) Run the security test on its own
```bash
python security/bruteforce_test.py --url http://<service-url> --attempts 200 --mode before
```
`--url` expects the **base** URL — the script appends `/login` itself. `--mode before`
writes `results/security_before.json` and refuses to overwrite an existing baseline;
`--mode after` writes `results/security_after.json`. The two files are kept separate so a
protected run can never be mistaken for the unprotected baseline.

### 7. Run the full gate with the orchestrator
```bash
python orchestrator/orchestrator.py --base-url http://<service-url> --security-mode before
```
Now enable the protection that the gate is supposed to verify, redeploy, and re-run:
```bash
kubectl set env deployment/target-app RATE_LIMIT_ENABLED=true
kubectl rollout status deployment/target-app --timeout=120s

python orchestrator/orchestrator.py --base-url http://<service-url> --security-mode after
```
* `--security-mode before` measures the unprotected baseline (with `RATE_LIMIT_ENABLED=false`,
  as in `k8s/deployment.yaml`). An existing baseline is **reused, never overwritten** — delete
  `results/security_before.json` to re-measure it.
* `--security-mode after` is the authoritative gate run: it reuses the baseline, measures the
  hardened app, and can pass the security pillar. A `before` run always exits non-zero, because
  protection has not been demonstrated by it.
* Exit code `0` means the resilience gate passed; **any non-zero exit code means it failed**.
  The verdict and the evidence behind it are written to `results/readiness_report.md`.

What the gate refuses to pass:

| Condition | Result |
|---|---|
| Chaos Mesh missing / `kubectl apply` of the PodChaos failed | Chaos pillar FAIL (no recovery time is reported at all) |
| Experiment created but no pod-level disruption observed | Chaos pillar FAIL — healthy pods are not recovery evidence |
| `results/results_phase3.json` (k6 summary) missing or unreadable | Load pillar FAIL |
| `results/security_after.json` missing | Security pillar FAIL — "not evaluated" is never treated as PASS |
| Baseline shows HTTP 429 responses (app was already protected) | Baseline invalid → FAIL |
| No request reaches the target, or >5% of attempts end in network errors | Security pillar FAIL (unreachable ≠ protected) |

### 8. (Optional) Trigger the CI/CD gate
Push to the configured branch, or manually trigger the `resilience-gate.yml` workflow from the
GitHub Actions tab. The workflow runs the gate twice — once as deployed (it must fail) and once
after hardening it enables itself (it must pass) — and uses the orchestrator's exit code, not
`grep`, as the pass/fail signal. Results are uploaded as artifacts even when the gate fails.

## The existing rate limiter (Phase 5)

Rate limiting is implemented in `app/app.py` and is the only protection mechanism in the project.
It is controlled by one environment variable and three constants:

| Item | Value | Meaning |
|---|---|---|
| `RATE_LIMIT_ENABLED` | `false` by default (`k8s/deployment.yaml`, `app/Dockerfile`) | the limiter only acts when this is `"true"` |
| `RATE_LIMIT_MAX` | `5` | attempts allowed per IP per window, per pod |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | window length |
| Response when exceeded | `HTTP 429` ("too many attempts") | this is exactly what the security test counts as *blocked* |

Two honest caveats, both of which matter when reading a result:

* The counters live **in memory in each pod**, so the limit applies **per pod**. The Deployment
  runs 3 replicas, so up to `3 × 5 = 15` attempts can be processed per 60-second window across the
  whole application — it is **not** a global 5-request limit.
* Because the state is per pod and not persisted, a restarted or replaced pod starts with an empty
  window.

## Expected Outcome
Running the orchestrator end-to-end produces one readiness report (`results/readiness_report.md`)
with a verdict per pillar and one overall verdict:
```
## Stress / Load Test                       HTTP failure rate, p95 latency vs. thresholds
## Infrastructure Chaos / Integrity         pod recovery time, only if a disruption was observed
## Security / Threat Resilience             baseline + hardened measurements, network-error rule
**Overall verdict: READY TO PUBLISH / NOT READY — see failures above**
```
The same run exits `0` for "ready" and non-zero for "not ready", so the report is the human-readable
evidence and the exit code is the machine-readable gate.

Artifacts written per run (all under `results/`, all git-ignored — see `.gitignore`):

| File | Written by | Contents |
|---|---|---|
| `results/results_phase3.json` | `load-testing/load_test.js` | k6 end-of-test summary used for load scoring |
| `results/security_before.json` | `security/bruteforce_test.py --mode before` | unprotected baseline (never overwritten) |
| `results/security_after.json` | `security/bruteforce_test.py --mode after` | hardened-state measurement |
| `results/readiness_report.md` | `orchestrator/orchestrator.py` | the combined verdict and its evidence |
| `results/uptime_log.csv` | `observability/log_parser.py` (optional) | lightweight uptime/latency log |

There is no `results_phase4.json`: this pipeline combines load and chaos inside a single k6 run, so
the chaos evidence lives in the report rather than in a second k6 summary file.

## Project Status
Phases 0, 1, 1b (environment, target app, self-healing proof), 3, 4, 5, 6 and 7 (load testing, chaos,
security testing, orchestrator, CI gate) are implemented in this repository. Phase 2 (observability)
is implemented only in its lightweight form (`observability/log_parser.py`); the Prometheus/Grafana
path is optional and its dashboard is incomplete (see below). Phase 8 (final report package) is
ongoing. See `PROJECT_SUMMARY.md` for the roadmap table.

## Known gaps (tracked follow-ups, deliberately not fixed yet)
1. **Grafana dashboard is incomplete** — `observability/grafana-dashboard.json` does not yet panel
   the request-rate/latency/pod-health queries the phase-2 doc describes, and the Prometheus values
   file has not been verified against a live Helm install. This does not block the core resilience
   pipeline, which works from the orchestrator's measurement files.
2. **Chaos scope is a single pillar** — only the `pod-kill` PodChaos action is exercised; no network
   or stress chaos experiments exist yet.
3. **Per-pod, in-memory rate limiting** — the limiter is not global and not shared across replicas
   (documented above rather than "fixed", since replacing it is a design change).
4. **No automated tests for the cluster-facing code paths** — the chaos verification logic is
   exercised with a stubbed `kubectl` (`tests/`), not against a real cluster in this environment.
