# Chaos Engineering Cybersecurity Resilience Testing Platform

This college-project prototype combines a Flask application, Kubernetes, load
and security scripts, a Chaos Mesh experiment, monitoring configuration, and a
Python orchestrator. It is intended for controlled local demonstrations and
testing; it is **not production-certified**.

The orchestrator and CI resilience gate have successfully executed in GitHub
Actions (run [46172125790](https://github.com/SrushtiChavan24/Chaos-Engineering-Cybersecurity-Resilience-Testing-Platform/actions/runs/46172125790),
branch `main`, commit `42b84e85c0d0832803151c3a1583522bd584aa95`; the latest
main commit is `42b84e8`. This automated validation does not establish
continuous availability or validate chaos under continuous load. Historical
manual results below are identified separately and are not results from that CI
run.

See [PROJECT_SUMMARY.md](PROJECT_SUMMARY.md) for a concise overview and
[`docs/`](docs/) for phase notes. Some phase notes record plans or older
point-in-time status; use the evidence and limitations in this README and
PROJECT_SUMMARY as the current consolidated status.

## Architecture

```mermaid
flowchart LR
    Dev[Developer] --> Flask[Flask target app]
    Flask --> Image[Docker image]
    Image --> K8s[Kubernetes / Minikube]
    K8s --> Pods[3 target-app replicas]
    Pods --> Service[target-app-service]
    K6[k6 load test] --> Service
    Security[Python login test] --> Service
    Orchestrator[Python orchestrator] --> K6
    Orchestrator --> Security
    Orchestrator -. PodChaos .-> K8s
    Pods --> Monitor[Prometheus Operator / PodMonitor]
    Monitor --> Prometheus[Prometheus]
    Prometheus --> Grafana[Grafana dashboard]
    Orchestrator --> Results[Local results and readiness report]
```

| Component | Purpose |
|---|---|
| `app/` | Flask demo endpoints: `/health`, `/data`, `/login`, `/login-attempts`, and `/metrics`. Login rate limiting is an in-memory, per-process/per-pod demonstration control. |
| `k8s/` | Three-replica Deployment and NodePort Service. |
| `load-testing/` | k6 ramping-load script for `/data`. |
| `security/` | Python script that sends login attempts and counts HTTP 429 responses and network errors. |
| `chaos/` | One-pod Chaos Mesh `PodChaos` manifest. |
| `observability/` | Prometheus values, per-pod PodMonitor, Grafana dashboard JSON, and optional health-log CSV utility. |
| `orchestrator/` | Coordinates load, chaos observation/cleanup, security evidence, threshold scoring, and report creation. |
| `tests/` | Mocked orchestrator unit tests; they do not call live Kubernetes, k6, or security endpoints. |
| `.github/workflows/` | GitHub Actions resilience gate: builds and deploys the app, installs/verifies Chaos Mesh, asserts the unprotected baseline is rejected, then runs the hardened gate and uploads readiness report/results. |
| `results/` | Local runtime evidence. JSON, CSV, and report files are ignored by Git; preserve them separately if needed. |

## Prerequisites and installation

For the local cluster workflow, install:

- Python 3.11 or newer, with `venv` and `pip`
- Docker Engine/Desktop
- Minikube and `kubectl`
- Helm for Prometheus/Grafana and Chaos Mesh installation
- k6 for load testing
- A local environment with enough memory for Minikube and the monitoring stack; 8 GB or more is a practical target

Windows users should use WSL2 or an equivalent supported Docker/Minikube
environment. Ensure the terminal, Docker context, and Minikube are using the
intended environment. The NodePort connectivity issue described below remains
unresolved; use the documented `kubectl port-forward` route for local access.

From the repository root, install host-side Python dependencies in a virtual
environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

PowerShell activation:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

The root requirements are for host-side scripts. The target application's
dependencies are separately declared in `app/requirements.txt` and installed
into the container by `app/Dockerfile`. The orchestrator and its unit tests use
the Python standard library.

## Start the application

### Run Flask locally

```bash
python3 -m pip install -r app/requirements.txt
python3 app/app.py
```

The app listens on port 5000. Check `http://127.0.0.1:5000/health`. Rate
limiting defaults to disabled; set `RATE_LIMIT_ENABLED=true` to enable the
demonstration limiter.

### Build and run the container

```bash
docker build -t target-app:latest ./app
docker run --rm -p 5000:5000 -e RATE_LIMIT_ENABLED=false target-app:latest
```

## Deploy to Kubernetes / Minikube

Start Minikube, build the image from the `app/` context, and load it into the
cluster before applying the manifests:

```bash
minikube start
kubectl get nodes
docker build -t target-app:latest ./app
minikube image load target-app:latest
kubectl apply -f k8s/deployment.yaml
kubectl apply -f k8s/service.yaml
kubectl rollout status deployment/target-app --timeout=120s
kubectl wait --for=condition=Ready pods -l app=target-app --timeout=120s
kubectl get pods -l app=target-app
```

The Deployment expects the image tag `target-app:latest` and sets
`imagePullPolicy: Never`, so the image must be available to Minikube. It creates
three replicas. The Service is configured as `NodePort`, but Minikube NodePort
connectivity remains unresolved in this environment. The established local
workaround is port-forwarding:

```bash
kubectl port-forward svc/target-app-service 8080:80
```

Keep that command running and use `http://127.0.0.1:8080`; verify
`http://127.0.0.1:8080/health` before running tests.

## Monitoring

The Prometheus/Grafana stack is optional. For a fresh cluster, install the
configured kube-prometheus-stack chart and the application's PodMonitor:

```bash
helm install monitoring \
  oci://ghcr.io/prometheus-community/charts/kube-prometheus-stack \
  --version 92.14.1 \
  --namespace monitoring --create-namespace \
  -f observability/prometheus-values.yaml
kubectl apply -f observability/podmonitor.yaml
```

Port-forward Grafana and Prometheus in separate terminals:

```bash
kubectl port-forward svc/monitoring-grafana 3000:80 -n monitoring
kubectl port-forward svc/monitoring-kube-prometheus-prometheus 9090:9090 -n monitoring
```

Import `observability/grafana-dashboard.json` through Grafana's dashboard UI.
The configured local demo credentials are `admin` / `prom-operator`; change
them for any use beyond a local demonstration.

**Observed status:** the dashboard has been imported and metrics have been
displayed. The p95 latency panel has no data and is **not verified**. Three
Kubernetes control-plane Prometheus scrape targets were previously unavailable;
their current state has not been rechecked, and no claim is made that every
target is healthy. `observability/log_parser.py` is an optional, separate
health/latency CSV utility.

## Load testing

The k6 script targets `/data` and ramps through 20, 50, and 100 virtual users
over four 30-second stages. Its configured thresholds are p95 below 500 ms and
failed-request rate below 5%.

To keep the retained historical summary intact, use a unique output path for a
manual run (Bash/WSL example):

```bash
RUN_ID=$(date +%Y%m%d_%H%M%S)
export K6_SUMMARY_PATH="$(pwd)/results/results_phase3_manual_${RUN_ID}.json"
k6 run --env BASE_URL=http://127.0.0.1:8080 load-testing/load_test.js
unset K6_SUMMARY_PATH
```

Without `K6_SUMMARY_PATH`, a manual run writes the fixed
`results/results_phase3.json` path and may replace the retained file. The
orchestrator instead uses a unique summary path for each run and accepts the
summary only after a successful k6 exit.

## Security testing

The security script sends 200 login attempts. `--url` is the base URL; the
script appends `/login`. `before` measures the unprotected baseline and `after`
tests the rate-limited app. The Deployment defaults `RATE_LIMIT_ENABLED` to
false. Toggle the environment and wait for rollout before each measurement:

```bash
kubectl set env deployment/target-app RATE_LIMIT_ENABLED=false
kubectl rollout status deployment/target-app --timeout=120s
```

For a standalone run, write to a unique file so retained evidence is preserved:

```bash
RUN_ID=$(date +%Y%m%d_%H%M%S)
python3 security/bruteforce_test.py \
  --url http://127.0.0.1:8080 --attempts 200 --mode before \
  --output "results/security_before_manual_${RUN_ID}.json"

kubectl set env deployment/target-app RATE_LIMIT_ENABLED=true
kubectl rollout status deployment/target-app --timeout=120s

python3 security/bruteforce_test.py \
  --url http://127.0.0.1:8080 --attempts 200 --mode after \
  --output "results/security_after_manual_${RUN_ID}.json"
```

These named manual outputs are separate evidence; the orchestrator uses its own
fresh per-run output and the fixed `results/security_before.json` as the
historical baseline. The security script's default `before` output refuses to
overwrite an existing baseline unless explicitly told to do so. Preserve the
existing historical files unless a deliberate remeasurement is intended.

The limiter allows five attempts per IP per 60-second window **per pod** and
returns HTTP 429 after the limit is reached. It is in-memory and resets when a
pod restarts; it is not a global or production authentication control.

## Chaos Mesh experiment

The manifest at `chaos/podchaos.yaml` selects one `target-app` pod in the
`default` namespace and applies `pod-kill` for 10 seconds. Chaos Mesh, its
controller, and the `podchaos.chaos-mesh.org` CRD must be installed before
using it. Only run this in an isolated test cluster, never against production.

The experiment can be applied and inspected with:

```bash
kubectl apply -f chaos/podchaos.yaml
kubectl get podchaos -n default
kubectl describe podchaos target-app-pod-kill -n default
```

Remove this specific experiment after inspection:

```bash
kubectl delete -f chaos/podchaos.yaml --ignore-not-found
```

### Recorded manual evidence (2026-11-21)

One manually executed experiment ran on single-node Minikube with Kubernetes
v1.37.0 and Chaos Mesh v2.8.8:

- `target-app-pod-kill`, action `pod-kill`, mode `one`, selector
  `app=target-app`, namespace `default`
- Chaos Mesh reported `Selected=True` and `AllInjected=True`.
- Before injection, desired and ready replicas were 3. The selected pod was
  `target-app-686966d97-x4xft` (`10.244.0.12`).
- It was replaced by `target-app-686966d97-qg9hg` (`10.244.0.18`). The other
  two original pods remained running; desired and ready replicas were 3/3
  afterward, with the replacement `1/1 Running`.
- The Service health endpoint returned HTTP 200 with `{"status":"ok"}`.
- The PodChaos resource was deleted. `AllRecovered` was false in the last
  resource status before deletion and is not claimed as true.

This is evidence of pod-level recovery only. Continuous traffic during
injection was not measured, recovery time was not instrumented precisely, and
this does not demonstrate zero downtime or node-level high availability.

## Orchestrator and readiness report

The orchestrator requires a deployed app, a working Kubernetes context, k6,
and Chaos Mesh. It starts k6, waits 20 seconds, applies the PodChaos experiment,
checks that a target pod was disrupted and that the deployment returned to
full readiness, and attempts cleanup. It then evaluates the k6 summary and
security evidence and writes `results/readiness_report.md`.

Run it from the repository root, after setting the desired security state:

```bash
python3 orchestrator/orchestrator.py \
  --base-url http://127.0.0.1:8080 --security-mode after
```

`--security-mode before` measures or reuses the unprotected baseline; because
it does not supply an `after` measurement, that invocation is not expected to
pass the complete security pillar. `--security-mode after` uses the retained
baseline and performs a fresh hardened-state security run. The orchestrator
uses unique k6 and security output paths, validates their contents, applies
bounded subprocess timeouts, and reports a nonzero exit if required evidence
or cleanup is unsuccessful.

Configured gate criteria (not a claim that the full gate has passed):

| Pillar | Configured criterion |
|---|---|
| Load | k6 HTTP failure rate at most 5%; p95 latency at most 500 ms |
| Chaos | Pod-level disruption observed, deployment returns to expected ready replicas, measured recovery at most 15 seconds, cleanup confirmed |
| Security | Valid before/after evidence; baseline is unprotected; hardened run blocks at least one request and processes at most 30; network errors at most 5% |

**Automated CI validation:** GitHub Actions run
[46172125790](https://github.com/SrushtiChavan24/Chaos-Engineering-Cybersecurity-Resilience-Testing-Platform/actions/runs/46172125790)
completed successfully on `main` at commit
`42b84e85c0d0832803151c3a1583522bd584aa95`, in job `resilience-gate`. The
workflow starts Minikube, builds and deploys the application, installs Chaos
Mesh and verifies the PodChaos CRD, runs the unprotected baseline and expects
the gate to reject it, then enables rate limiting, redeploys, runs the
resilience gate, and uploads readiness report/results. The orchestrator also
checks Deployment replica readiness, Service endpoints, and HTTP `/health`.
Post-chaos security tests are conditional on confirmed cleanup and application
readiness. The successful workflow status is evidence that this automated
sequence completed; it does not establish zero downtime, chaos under load, or
the contents of uploaded artifacts.

## Unit tests

The orchestrator test suite uses mocks and temporary files; it does not run
real k6, kubectl, security tests, or chaos experiments.

Windows:

```powershell
py -3 -m unittest discover -s tests -v
```

WSL/Linux:

```bash
python3 -m unittest discover -s tests -v
```

Recorded readiness-patch validation: **67 orchestrator unit tests passed**.
These are mocked unit tests, distinct from the successful automated CI
workflow and from the historical manual experiments below; they do not
independently verify live Kubernetes behavior.

## Retained historical results

The following values come from files currently retained under `results/`.
Their JSON does not contain a trustworthy collection date or common run ID;
they are **historical component-level results**, not fresh evidence and not
proof that the measurements came from one orchestrated run.

| File | Recorded values |
|---|---|
| `results/results_phase3.json` | 8,132 iterations; 89 failed requests (about 1.09%); p95 about 194.62 ms; maximum 100 VUs; test duration about 120.29 s |
| `results/security_before.json` | 200 attempts; 200 processed; 0 blocked; 0 network errors |
| `results/security_after.json` | 200 attempts; 4 processed; 196 blocked; 0 network errors |

These files are ignored by Git. Do not treat their presence as proof of a
current run or overwrite them without preserving the evidence first.

## Known limitations and interpretation

- No chaos-under-load test has been validated; continuous traffic and exact
  recovery time were not measured in the manual PodChaos experiment.
- The Grafana The previous dashboard version was imported and displayed available metrics.
- Its p95 latency panel had no data. The redesigned nine-panel dashboard has
  passed static JSON and layout validation but is awaiting live Grafana import
  and verification..
- Minikube NodePort connectivity remains unresolved; use port-forwarding.
- Three Kubernetes control-plane Prometheus scrape targets were previously
  unavailable; their current state is unknown.
- Historical load and security files have no common run identifier and are not
  evidence of one integrated gate run.
- The successful CI run is automated validation, not proof of uninterrupted
  availability, zero downtime, or production readiness. Historical PodChaos
  evidence shows pod replacement and return to 3/3 Ready only.
- This is a college-project prototype, not a production-certified resilience
  or security platform. A passing configured gate would not itself constitute
  production certification.
