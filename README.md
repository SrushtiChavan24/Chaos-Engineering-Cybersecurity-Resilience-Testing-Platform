# Chaos Engineering + Cybersecurity Resilience Testing Platform

This college/research prototype explores how a small web application behaves under
load, a simulated login attack, and infrastructure disruption. It combines a
Flask application, Docker, Kubernetes, k6, a Python test orchestrator, and a
Prometheus/Grafana observability stack.

The application, load test, security test, monitoring configuration, and
orchestrator are implemented. Several individual components have runtime
evidence, but the complete orchestrated workflow has **not** been verified
end-to-end. In particular, the local cluster currently lacks the Chaos Mesh
runtime prerequisite, and no successful CI run is verified for the
`baseline-hardening` branch. This is a research/demo project, not a
production-certified resilience platform.

See [PROJECT_SUMMARY.md](PROJECT_SUMMARY.md) for additional background and
[`docs/`](docs/) for phase-specific notes. Some phase documents still contain
older status statements; use the status distinctions and evidence in this
README for the current project state.

## Architecture

```mermaid
flowchart LR
    Dev[Developer] --> App[Flask target app]
    App --> Image[Docker image]
    Image --> K8s[Kubernetes / Minikube]
    K8s --> Pods[3 target-app pods]
    Pods --> Svc[target-app-service]
    K6[k6 load test] --> Svc
    Sec[Python brute-force test] --> Svc
    Orch[Python orchestrator] --> K6
    Orch --> Sec
    Orch -. PodChaos experiment<br/>requires Chaos Mesh .-> K8s
    Pods -->|/metrics| PM[Prometheus Operator / PodMonitor]
    PM --> Prom[Prometheus]
    Prom --> Grafana[Grafana dashboard]
    CI[GitHub Actions workflow] -. provisions and runs tests .-> K8s
    Orch --> Evidence[Local results / readiness report]
```

The PodMonitor discovers each application pod separately, so Prometheus can
scrape each replica's `/metrics` endpoint. Grafana reads Prometheus data. The
orchestrator coordinates load, chaos, and security checks and writes a combined
readiness report when run; it does not make the complete run successful merely
by existing.

## Requirements

### System Requirements
- Linux, macOS, or Windows with WSL2
- At least 8 GB RAM available (Minikube + multiple pods + load generation)
- Docker installed and running
- `sudo`/admin access for initial tool installation

### Tech Stack
| Component | Technology | Role |
|---|---|---|
| Application | Python 3.11, Flask, `prometheus-client` | Demo routes, in-memory login limiter, `/metrics` |
| Container | Docker | Builds the target app image |
| Orchestration | Kubernetes via Minikube, `kubectl` | Runs the 3-replica app and Service |
| Load test | k6 | Ramping virtual-user test against `/data` |
| Chaos experiment | Chaos Mesh `PodChaos` | Defines a one-pod kill; needs the operator/CRD installed |
| Security check | Python `requests` script | Sends test login attempts and records HTTP 429 responses |
| Metrics and dashboard | Prometheus Operator, Prometheus, Grafana | Per-pod scrape, Kubernetes/app metrics, dashboard |
| Coordination | Python standard-library orchestrator | Runs checks, scores available evidence, writes a readiness report |
| Automation | GitHub Actions | Defines a CI workflow; successful run on this branch is not verified |

### Python dependencies
Host-side tooling is installed from the repository root:
```bash
python -m venv .venv
source .venv/bin/activate       # PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
```
The root requirements file is for host-side tooling. The orchestrator uses
only the Python standard library; the security script and log parser use
`requests`. The application image independently installs Flask and
`prometheus-client` from `app/requirements.txt`.

No third-party rate-limiting library is used anywhere in this project. Rate
limiting is implemented directly in `app/app.py` (see the Phase 5 section below);
`flask-limiter` is not a dependency and must not be added.

## Repository structure

```text
app/                 Flask app, Dockerfile, and app requirements
chaos/               Chaos Mesh PodChaos manifest
docs/                Phase-by-phase project documentation
k8s/                 target-app Deployment and Service
load-testing/        k6 load-test script
observability/       PodMonitor, Prometheus values, dashboard JSON, log parser
orchestrator/        Python resilience orchestrator
results/             Local generated evidence (ignored by Git; not source files)
security/            Python brute-force test
.github/workflows/   GitHub Actions resilience-gate workflow
README.md            Project guide and current status
PROJECT_SUMMARY.md   Project background and earlier phase overview
requirements.txt     Host-side Python dependencies
```

There is no automated `tests/` suite in the current repository.

## How to Run

The commands below assume a local development environment with Python, Docker,
Minikube, `kubectl`, Helm, and k6 installed as needed. On Windows, run the
commands from WSL2 or use PowerShell equivalents where noted.

### Run the Flask app locally

```bash
python -m venv .venv
source .venv/bin/activate              # PowerShell: .venv\Scripts\Activate.ps1
pip install -r app/requirements.txt
python app/app.py
```

The app listens on port `5000`; check `http://127.0.0.1:5000/health`. Its
`RATE_LIMIT_ENABLED` default is `false`.

### Build and run the Docker image locally

```bash
docker build -t target-app:latest ./app
docker run --rm -p 5000:5000 -e RATE_LIMIT_ENABLED=true target-app:latest
```

The container also defaults the limiter to `false` unless the environment
variable is explicitly set.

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

The local stack uses the `monitoring` Helm release in the `monitoring`
namespace. For a fresh cluster, install the pinned chart version and apply the
PodMonitor:

```bash
helm install monitoring \
  oci://ghcr.io/prometheus-community/charts/kube-prometheus-stack \
  --version 92.14.1 \
  --namespace monitoring --create-namespace \
  -f observability/prometheus-values.yaml
kubectl apply -f observability/podmonitor.yaml
```

Access Grafana at `http://127.0.0.1:3000` and Prometheus at
`http://127.0.0.1:9090`, each using a separate terminal:

```bash
kubectl port-forward svc/monitoring-grafana 3000:80 -n monitoring
kubectl port-forward svc/monitoring-kube-prometheus-prometheus 9090:9090 -n monitoring
```

The dashboard definition is `observability/grafana-dashboard.json`; import it
through Grafana's dashboard UI when setting up a fresh instance. The values
file configures the demo Grafana admin password as `prom-operator`; change it
before any use beyond a local demonstration. `observability/log_parser.py` is
an optional lightweight log-based utility, not a replacement for the verified
Prometheus dashboard.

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

For a fresh unprotected baseline, first make sure the deployment has rate limiting
disabled and wait for its rollout:

```bash
kubectl set env deployment/target-app RATE_LIMIT_ENABLED=false
kubectl rollout status deployment/target-app --timeout=120s
python security/bruteforce_test.py --url http://<service-url> --attempts 200 --mode before
```
`--url` expects the **base** URL — the script appends `/login` itself. `--mode before`
writes `results/security_before.json` and refuses to overwrite an existing baseline;
`--mode after` writes `results/security_after.json`. The two files are kept separate so a
protected run can never be mistaken for the unprotected baseline. For the hardened check,
enable rate limiting and wait for the deployment rollout before running the `after` mode:

```bash
kubectl set env deployment/target-app RATE_LIMIT_ENABLED=true
kubectl rollout status deployment/target-app --timeout=120s
python security/bruteforce_test.py --url http://<service-url> --attempts 200 --mode after
```

The `before` script refuses to overwrite its existing baseline. The `after` script writes
to the existing hardened-result path, so preserve or copy any evidence you need before
re-running it.

### 7. Run the full gate with the orchestrator

**This is implemented but not currently verified end-to-end.** It requires k6 and a
working Chaos Mesh installation with the `PodChaos` CRD. The audited local cluster
does not currently meet that Chaos Mesh prerequisite; do not interpret an incomplete
run or an old result file as a successful integrated gate.

```bash
python orchestrator/orchestrator.py --base-url http://<service-url> --security-mode before
```
The `before` mode is expected to fail the security gate. In a controlled test environment,
enable protection and use the hardened mode:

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
The workflow at `.github/workflows/resilience-gate.yml` is configured for pushes and pull
requests to `main`, and for manual dispatch. It defines a baseline run, a hardened run, and
artifact upload, but there is no successful run verified on `baseline-hardening`. The
inspected `main` run failed during image build with a BuildKit image-inspection `404`; later
steps did not run. Treat this workflow as implemented, not as a verified passing CI gate.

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
  whole application if requests reach all three pods — it is **not** a global 5-request limit.
* Because the state is per pod and not persisted, a restarted or replaced pod starts with an empty
  window.

## Configured resilience thresholds

These are source-code settings, not a claim that the full gate has passed:

| Check | Configured criterion |
|---|---|
| k6 p95 request duration | Less than 500 ms in `load-testing/load_test.js`; the orchestrator scores at or below 500 ms |
| k6 failed-request rate | Less than 5% in k6; the orchestrator scores at or below 5% |
| Pod recovery after observed chaos | At or below 15 seconds |
| Hardened brute-force test | At least one request blocked with HTTP 429 and at most 30 processed requests out of 200 |
| Security-test network errors | No more than 5% of attempts; no HTTP responses is a failure |

The orchestrator also requires load, chaos, baseline-security, and hardened-security
evidence. The code has known freshness and completeness limitations described below,
so these configured thresholds do not make a stale or incomplete run trustworthy.

## Grafana dashboard

The dashboard definition is [`observability/grafana-dashboard.json`](observability/grafana-dashboard.json).
It has six panels:

1. Request rate by route and HTTP status.
2. Pooled p95 request latency (the current application histogram observations are for `/data`).
3. Ready target-app pods.
4. Available target-app deployment replicas.
5. HTTP 5xx response rate.
6. Container restarts by pod.

The user has visually confirmed that the dashboard is imported and its panels render.
Dashboard persistence after pod recreation has not been tested. Dashboard visualization
is not evidence that the full resilience workflow ran.

## Current evidence

The following is component-level evidence only, not a fresh integrated readiness result:

| Area | Evidence and scope |
|---|---|
| Kubernetes app | `target-app` Deployment reported 3/3 Ready replicas; the deployment's rate-limiter environment was verified enabled at the time of the reported check |
| Prometheus | Prometheus and Grafana are running locally in Kubernetes and accessed through port-forwards; three independent PodMonitor targets were verified `UP` with no scrape errors at test time |
| Grafana | User-confirmed import and visual rendering of all six panels; persistence is unverified |
| k6 baseline | Retained local summary records 8,132 requests, approximately 194.65 ms p95, and approximately 1.09% failed requests |
| Security baseline | Retained local result records 200 processed attempts, 0 blocked, and 0 network errors |
| Hardened security test | Retained local result records 4 processed and 196 blocked out of 200, with 0 network errors |
| Integrated orchestrator | No complete fresh readiness report has been generated |
| Chaos Mesh | One controlled pod-level `PodChaos` run verified on 2026-11-21; replacement restored 3/3 Ready and the Service health check returned HTTP 200. No continuous-traffic or precise recovery-time measurement; details in [Phase 4](docs/phase-4-infrastructure-chaos.md#runtime-evidence--2026-11-21) |
| GitHub Actions | No successful run verified on `baseline-hardening`; the inspected `main` run failed during image build with a BuildKit image-inspection `404` before later steps ran |

Runtime observations are snapshots, not guarantees of continuous availability. Local files
under `results/` are ignored by Git; preserve them separately if they are needed as project
evidence. The project has no automated `tests/` suite at this time.

## Implementation and verification status

| Status | Components |
|---|---|
| **IMPLEMENTED** | Flask app and metrics endpoint; Docker image definition; 3-replica Kubernetes Deployment and Service; PodMonitor and Prometheus values; six-panel Grafana dashboard JSON; k6 and brute-force scripts; Python orchestrator; GitHub Actions workflow |
| **RUNTIME VERIFIED** | Target application at 3/3 Ready; per-pod Prometheus scraping (three targets up, no scrape errors); k6 baseline run; brute-force before/after checks (hardened result: 4 processed, 196 blocked); one controlled pod-level Chaos Mesh `PodChaos` run (replacement restored 3/3 Ready; not run under continuous load); Grafana dashboard import and rendering (user-confirmed) |
| **IMPLEMENTED BUT NOT RUNTIME VERIFIED** | Full integrated orchestrator workflow; CI gate on `baseline-hardening`; dashboard persistence after pod recreation |
| **REMAINING** | Run a controlled pod-kill together with continuous load and capture traffic and recovery measurements; harden and test orchestrator evidence handling; fix and successfully run the CI workflow on this branch; generate a fresh end-to-end readiness report; test dashboard persistence |

## Known limitations

- **Chaos evidence is limited.** One local `PodChaos` pod-kill run is documented in
  [Phase 4](docs/phase-4-infrastructure-chaos.md#runtime-evidence--2026-11-21). It did
  not measure continuous traffic or precise recovery time, and `AllRecovered` was false
  before cleanup. It does not verify the orchestrator's integrated chaos path or establish
  zero downtime or node-level high availability.
- **The orchestrator is not production-hardened.** Its k6 subprocess has no timeout and
  its return code is not used as a gate; fixed result filenames can allow stale evidence
  to be reused; incomplete load summaries may not fail closed; and its chaos recovery
  measurement is Kubernetes readiness, not correlated user-traffic recovery.
- **CI is not proven successful.** The workflow contains `@latest` for Minikube setup and
  a remote Chaos Mesh install script. Its baseline assertion checks for a generic gate
  failure, not specifically a security-pillar failure. The inspected remote build failure
  occurred before test/deployment steps, and no successful run on this branch is verified.
- **No integrated report exists yet.** The local load/security evidence is from individual
  runs and is not tied together with a fresh chaos result and common run identifier.
- **Rate limiting is per process/pod and in memory.** It is a demo control, not a global
  authentication defense; pod restarts reset its state.
- **No automated unit/integration test suite is present.**
- **Dashboard persistence is untested.** The user confirmed rendering, but no
  pod-recreation persistence test has been performed.
- **This is a college/research prototype.** It has not been certified for production
  readiness or security assurance.

## Roadmap to mid-December 2026

1. **November 16–22:** Run a controlled pod-kill with continuous application traffic and
   record disruption and recovery measurements; the pod-level recovery-only run is
   documented, but this combined test remains outstanding.
2. **November 23–29:** Add focused tests and harden orchestrator process timeouts/status,
   result freshness, required metrics, and run-specific evidence handling.
3. **November 30–December 6:** Make CI inputs reproducible, fix the image-build issue,
   make the baseline assertion security-specific, and obtain a successful workflow run
   on `baseline-hardening`.
4. **December 7–15:** Run and archive a fresh integrated report, test Grafana persistence
   after pod recreation, reconcile documentation with evidence, and prepare the final
   demonstration.

## Evidence files generated by the tools

The scripts write local files under `results/`; `.gitignore` excludes these artifacts
from Git. Do not treat the expected file list as evidence that each file exists or was
generated in the same run.

| File | Producer | Purpose |
|---|---|---|
| `results/results_phase3.json` | `load-testing/load_test.js` | k6 end-of-test summary |
| `results/security_before.json` | `security/bruteforce_test.py --mode before` | Unprotected baseline; the script refuses to overwrite an existing baseline by default |
| `results/security_after.json` | `security/bruteforce_test.py --mode after` | Hardened-state measurement |
| `results/readiness_report.md` | `orchestrator/orchestrator.py` | Combined pillar verdict and evidence; not yet generated from a complete fresh run |
| `results/uptime_log.csv` | `observability/log_parser.py` (optional) | Lightweight uptime/latency data |

The k6 summary measures the load-test run while the orchestrator may trigger chaos;
it does not separately identify request outcomes during the disruption window.
