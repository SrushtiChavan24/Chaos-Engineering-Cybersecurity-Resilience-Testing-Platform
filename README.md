# Chaos Engineering Cybersecurity Resilience Testing Platform

A college-project prototype for demonstrating how a containerized web application behaves under application load, login brute-force attempts, Kubernetes pod disruption, and monitoring. A Python orchestrator combines measurements from these components and produces a readiness report.

> **Project status:** Demonstration prototype. The project has working components and useful local/CI evidence, but it is **not production-certified**. A successful unit-test run or CI job does not prove zero downtime, continuous availability, or production-grade security.

Repository: [SrushtiChavan24/Chaos-Engineering-Cybersecurity-Resilience-Testing-Platform](https://github.com/SrushtiChavan24/Chaos-Engineering-Cybersecurity-Resilience-Testing-Platform)

---

## Contents

- [1. Project overview](#1-project-overview)
- [2. What the platform tests](#2-what-the-platform-tests)
- [3. Architecture](#3-architecture)
- [4. Repository structure](#4-repository-structure)
- [5. Technology stack](#5-technology-stack)
- [6. Prerequisites](#6-prerequisites)
- [7. Setup on Windows with WSL2 and Ubuntu](#7-setup-on-windows-with-wsl2-and-ubuntu)
- [8. Install Python dependencies](#8-install-python-dependencies)
- [9. Run the Flask application locally](#9-run-the-flask-application-locally)
- [10. Build and run the Docker image](#10-build-and-run-the-docker-image)
- [11. Deploy to Kubernetes with Minikube](#11-deploy-to-kubernetes-with-minikube)
- [12. Access the application](#12-access-the-application)
- [13. Prometheus and Grafana monitoring](#13-prometheus-and-grafana-monitoring)
- [14. Load testing with k6](#14-load-testing-with-k6)
- [15. Security testing: brute-force simulation](#15-security-testing-brute-force-simulation)
- [16. Chaos Mesh pod disruption](#16-chaos-mesh-pod-disruption)
- [17. Python resilience orchestrator](#17-python-resilience-orchestrator)
- [18. Unit tests](#18-unit-tests)
- [19. GitHub Actions resilience gate](#19-github-actions-resilience-gate)
- [20. Recorded evidence and results](#20-recorded-evidence-and-results)
- [21. Troubleshooting](#21-troubleshooting)
- [22. Cleanup](#22-cleanup)
- [23. Suggested demonstration sequence](#23-suggested-demonstration-sequence)
- [24. Current limitations and future work](#24-current-limitations-and-future-work)

---

## 1. Project overview

Traditional application testing often checks whether an application works when everything is healthy. Chaos engineering adds controlled failure conditions and observes whether the system detects and recovers from them.

This project brings together a small Flask application and a local Kubernetes environment to demonstrate a repeatable resilience-testing workflow:

1. Run a target web application.
2. Package the application as a Docker image.
3. deploy it to Kubernetes.
4. Generate application traffic with k6.
5. Simulate repeated login attempts and compare behaviour before and after enabling a rate limiter.
6. Delete a target pod using Chaos Mesh and observe Kubernetes replacement behaviour.
7. Collect application and Kubernetes metrics using Prometheus and Grafana.
8. Use a Python orchestrator to coordinate tests, validate measurements, apply configured thresholds, clean up the experiment, and write a Markdown readiness report.

The platform is intended for learning, controlled experimentation, and a college demonstration. It is not a general-purpose production resilience product.

### Project objectives

- Demonstrate containerization and Kubernetes deployment.
- Observe Kubernetes self-healing after a pod is terminated.
- Measure request latency and failure rate under load.
- Demonstrate a basic login rate-limiting control.
- Inject a controlled pod-level fault using Chaos Mesh.
- Collect application and infrastructure metrics.
- Automate a sequence of checks and produce a pass/fail report.
- Run unit tests and a resilience workflow in GitHub Actions.

### What this project does not claim

- It does not prove zero downtime.
- It does not provide globally coordinated rate limiting.
- It is not a complete authentication system or penetration-testing suite.
- It does not test node failure, multi-region failover, database recovery, or every network failure mode.
- It is not production-certified.
- A passing configured gate is not a production-readiness certificate.

---

## 2. What the platform tests

| Test area | Tool or component | What is observed |
|---|---|---|
| Application health | Flask `/health` | Whether the application responds with HTTP 200 |
| Application load | k6 | Request count, failed-request rate, latency percentiles |
| Security behaviour | `security/bruteforce_test.py` | Login attempts processed, blocked with HTTP 429, and network errors |
| Pod disruption | Chaos Mesh `PodChaos` | Whether one selected pod is terminated and replaced |
| Kubernetes health | Kubernetes Deployment and Service | Desired/ready replicas and Service endpoints |
| Application metrics | Prometheus client and PodMonitor | Request count and request-latency metrics |
| Infrastructure monitoring | kube-prometheus-stack and Grafana | Pod readiness, replicas, errors, CPU, memory, and network activity |
| Orchestration | `orchestrator/orchestrator.py` | Whether required evidence satisfies configured thresholds |
| Automated workflow | GitHub Actions | Unit tests, cluster setup, baseline/hardened runs, and artifact upload |

---

## 3. Architecture

```mermaid
flowchart TD
    Dev[Developer / Demo Operator] --> Repo[Git repository]
    Repo --> Flask[Flask target application]
    Flask --> Docker[Docker image]
    Docker --> K8s[Kubernetes on Minikube]
    K8s --> Pods[Target application pods]
    Pods --> Svc[target-app-service]

    K6[k6 load test] --> Svc
    Sec[Brute-force simulation] --> Svc
    Orch[Python orchestrator] --> K6
    Orch --> Sec
    Orch --> Chaos[Chaos Mesh PodChaos]
    Chaos --> K8s

    Pods --> Metrics[/metrics endpoint]
    Metrics --> PM[Prometheus PodMonitor]
    PM --> Prom[Prometheus]
    Prom --> Grafana[Grafana dashboard]

    K8s --> Checks[Readiness and endpoint checks]
    K6 --> Orch
    Sec --> Orch
    Checks --> Orch
    Orch --> Report[Readiness report]
```

### End-to-end workflow

1. Build the Flask application image from the `app/` directory.
2. Make the image available to Minikube.
3. Apply the Kubernetes Deployment and Service.
4. Wait for the expected replicas and Service endpoints.
5. Expose the Service to the host with `kubectl port-forward`.
6. Run the k6 load test against `/data`.
7. Inject a one-pod disruption while the test is running.
8. Observe pod replacement and application readiness.
9. Evaluate the security baseline and hardened-state evidence.
10. Validate the measurements against the orchestrator thresholds.
11. Remove the temporary PodChaos resource and write `results/readiness_report.md`.

The full local orchestration sequence has not completed successfully in the latest recorded WSL environment because the port-forward process exited when its selected backend pod was deleted. The individual components have separate successful test evidence; see [Recorded evidence and results](#20-recorded-evidence-and-results).

---

## 4. Repository structure

```text
Chaos-Engineering-Cybersecurity-Resilience-Testing-Platform/
│
├── .github/
│   └── workflows/
│       └── resilience-gate.yml
│
├── app/
│   ├── app.py
│   ├── Dockerfile
│   └── requirements.txt
│
├── chaos/
│   └── podchaos.yaml
│
├── docs/
│   ├── phase-0-environment-setup.md
│   ├── phase-1-target-app-deployment.md
│   ├── phase-1b-self-healing-proof.md
│   ├── phase-2-observability.md
│   ├── phase-3-load-testing.md
│   ├── phase-4-infrastructure-chaos.md
│   ├── phase-5-security-testing.md
│   ├── phase-6-orchestrator.md
│   ├── phase-7-cicd-gate.md
│   └── phase-8-documentation.md
│
├── k8s/
│   ├── deployment.yaml
│   └── service.yaml
│
├── load-testing/
│   └── load_test.js
│
├── observability/
│   ├── grafana-dashboard.json
│   ├── log_parser.py
│   ├── podmonitor.yaml
│   └── prometheus-values.yaml
│
├── orchestrator/
│   └── orchestrator.py
│
├── results/
│   └── .gitkeep
│
├── security/
│   └── bruteforce_test.py
│
├── tests/
│   └── test_orchestrator.py
│
├── .gitignore
├── PROJECT_SUMMARY.md
├── README.md
└── requirements.txt
```

### Folder responsibilities

- **`app/`** — Flask application, container build instructions, and application dependencies.
- **`k8s/`** — Kubernetes Deployment and Service manifests.
- **`load-testing/`** — k6 workload script.
- **`security/`** — brute-force simulation script.
- **`chaos/`** — Chaos Mesh pod-kill experiment manifest.
- **`observability/`** — Prometheus configuration, PodMonitor, Grafana dashboard JSON, and optional lightweight CSV health logger.
- **`orchestrator/`** — Python workflow coordinator, evidence validation, scoring, and report generation.
- **`tests/`** — mocked unit tests for the orchestrator.
- **`.github/workflows/`** — GitHub Actions CI resilience gate.
- **`docs/`** — phase-by-phase implementation notes.
- **`results/`** — generated local test evidence. Runtime outputs should not be committed by default.

---

## 5. Technology stack

| Technology | Role |
|---|---|
| Python and Flask | Target web application, security test, and orchestrator |
| Docker | Application container image |
| Kubernetes | Deployment management, probes, service discovery, and pod replacement |
| Minikube | Local Kubernetes cluster |
| kubectl | Kubernetes administration |
| Helm | Installation of monitoring and Chaos Mesh components |
| Prometheus | Metrics collection |
| Grafana | Metrics visualization |
| k6 | HTTP load generation |
| Chaos Mesh | Controlled Kubernetes fault injection |
| GitHub Actions | Automated tests and resilience workflow |
| pytest / unittest | Orchestrator unit testing |

---

## 6. Prerequisites

The full local demonstration uses the following tools:

- Windows 10/11 with WSL2, or a supported Linux environment.
- Ubuntu installed inside WSL2.
- Docker Desktop with WSL integration enabled, or a working Docker Engine.
- Python 3.11 or newer, with `pip` and `venv`.
- Git.
- Minikube.
- kubectl.
- Helm.
- k6.
- Internet access for downloading images and charts.

A local Kubernetes cluster plus Prometheus/Grafana consumes significant memory. 8 GB RAM or more is a practical starting point; available resources and Docker Desktop settings affect how much can run simultaneously.

Check the tools:

```bash
git --version
python3 --version
python3 -m pip --version
docker --version
minikube version
kubectl version --client
helm version
k6 version
```

If a command is not found, install that tool before proceeding.

---

## 7. Setup on Windows with WSL2 and Ubuntu

### 7.1 Install WSL2

Open PowerShell as Administrator:

```powershell
wsl --install
```

Restart Windows if requested. Install or launch an Ubuntu distribution, then create the Linux username and password.

Check WSL:

```powershell
wsl --status
wsl -l -v
```

The Ubuntu distribution should use WSL version 2.

### 7.2 Update Ubuntu

In the Ubuntu terminal:

```bash
sudo apt update
sudo apt upgrade -y
sudo apt install -y git curl wget ca-certificates gnupg lsb-release \
  build-essential python3 python3-pip python3-venv
```

### 7.3 Install Docker Desktop

1. Install Docker Desktop for Windows.
2. Open Docker Desktop settings.
3. Enable the WSL 2 based engine.
4. Under Resources / WSL Integration, enable integration for the Ubuntu distribution.
5. Restart Docker Desktop if requested.

Verify from Ubuntu:

```bash
docker version
docker info
docker run --rm hello-world
```

If `docker` is unavailable in Ubuntu, check WSL integration and restart the distribution:

```powershell
wsl --shutdown
```

Then reopen Ubuntu.

### 7.4 Install kubectl

Follow the official Kubernetes installation instructions for the Linux distribution in use:

https://kubernetes.io/docs/tasks/tools/install-kubectl-linux/

Verify:

```bash
kubectl version --client
```

### 7.5 Install Minikube

Follow the official Linux installation instructions:

https://minikube.sigs.k8s.io/docs/start/

Verify:

```bash
minikube version
```

### 7.6 Install Helm

Follow the official Helm installation instructions:

https://helm.sh/docs/intro/install/

Verify:

```bash
helm version
```

### 7.7 Install k6

Use the official k6 Linux installation guide:

https://grafana.com/docs/k6/latest/set-up/install-k6/

Verify:

```bash
k6 version
```

### 7.8 Clone the project

Choose a simple path without spaces. For example:

```bash
mkdir -p ~/projects
cd ~/projects
git clone https://github.com/SrushtiChavan24/Chaos-Engineering-Cybersecurity-Resilience-Testing-Platform.git
cd Chaos-Engineering-Cybersecurity-Resilience-Testing-Platform
```

Check the repository:

```bash
git status
ls
```

---

## 8. Install Python dependencies

Create and activate a virtual environment from the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

The root `requirements.txt` contains host-side dependencies. The target Flask application's dependencies are also declared in `app/requirements.txt` and installed inside the Docker image by `app/Dockerfile`.

If you want to run Flask directly on the host, install the app dependencies too:

```bash
python -m pip install -r app/requirements.txt
```

Check the installed packages:

```bash
python -m pip list
```

To leave the virtual environment:

```bash
deactivate
```

---

## 9. Run the Flask application locally

From the repository root, activate the virtual environment and run:

```bash
source .venv/bin/activate
python app/app.py
```

The app listens on port `5000`.

In another terminal, test the health endpoint:

```bash
curl -i http://127.0.0.1:5000/health
```

Expected response: HTTP `200` and a JSON body similar to:

```json
{"status":"ok"}
```

### Application endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/health` | Health response used by Kubernetes probes |
| GET | `/data` | Simulated backend work for load testing |
| POST | `/login` | Deliberately testable login endpoint |
| GET | `/login-attempts` | Returns the in-memory login-attempt counts |
| GET | `/metrics` | Exposes Prometheus metrics |

Example request to `/data`:

```bash
curl http://127.0.0.1:5000/data
```

Example login request:

```bash
curl -i -X POST http://127.0.0.1:5000/login \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"wrong-password"}'
```

The application contains a demonstration user record in source code. Do not reuse this pattern or hard-coded credentials in a real application.

### `/data` behaviour

The endpoint sleeps for a random interval between approximately 50 and 200 milliseconds to simulate backend processing. It also has a 1% random failure branch that returns HTTP 500. Therefore, occasional HTTP 500 responses can occur even without a chaos experiment.

### Login rate limiter

The environment variable `RATE_LIMIT_ENABLED` controls the limiter:

- `false` — rate limiting disabled.
- `true` — rate limiting enabled.

When enabled, the in-memory limiter permits up to five login attempts per IP address per 60-second window in each application process. Further attempts receive HTTP `429`.

This is a teaching/demo control. It is not distributed across pods, does not use shared storage, and is not a substitute for a production authentication or abuse-prevention system.

---

## 10. Build and run the Docker image

The Dockerfile is in `app/`, so the Docker build context must be `./app`.

From the repository root:

```bash
docker build -t target-app:latest ./app
```

Run the container:

```bash
docker run --rm -p 5000:5000 \
  -e RATE_LIMIT_ENABLED=false \
  target-app:latest
```

Test it from another terminal:

```bash
curl -i http://127.0.0.1:5000/health
```

Stop the container with `Ctrl+C`.

---

## 11. Deploy to Kubernetes with Minikube

### 11.1 Start Minikube

```bash
minikube start --driver=docker
kubectl get nodes
kubectl config current-context
```

The node should show `Ready`.

### 11.2 Build and load the image

The Kubernetes Deployment uses:

- Image: `target-app:latest`
- `imagePullPolicy: Never`

Therefore, make sure the image is available inside Minikube:

```bash
docker build -t target-app:latest ./app
minikube image load target-app:latest
```

### 11.3 Apply the manifests

```bash
kubectl apply -f k8s/deployment.yaml
kubectl apply -f k8s/service.yaml
```

Wait for the Deployment:

```bash
kubectl rollout status deployment/target-app --timeout=120s
kubectl wait --for=condition=Ready pods \
  -l app=target-app --timeout=120s
```

Inspect the resources:

```bash
kubectl get deployment target-app
kubectl get pods -l app=target-app -o wide
kubectl get service target-app-service
kubectl get endpoints target-app-service
```

### 11.4 Replica count

The checked-in `k8s/deployment.yaml` currently declares **3 replicas**. The December 1 local demonstration used **5 replicas**. These are different configurations; the five-replica live result must not be presented as the default manifest state.

To scale the running Deployment to five replicas:

```bash
kubectl scale deployment/target-app --replicas=5
kubectl rollout status deployment/target-app --timeout=120s
kubectl get deployment target-app
kubectl get pods -l app=target-app
```

Scaling a live Deployment does not automatically update the checked-in YAML. If you want the repository default to be five, edit `spec.replicas` in `k8s/deployment.yaml` and test that change before committing it.

### 11.5 Kubernetes self-healing

Kubernetes continuously reconciles the actual state toward the desired Deployment state. If a managed pod is deleted, the Deployment controller creates a replacement pod.

Observe pods in one terminal:

```bash
kubectl get pods -l app=target-app -w
```

In another terminal, delete one selected pod (use only the test cluster):

```bash
POD=$(kubectl get pods -l app=target-app -o jsonpath='{.items[0].metadata.name}')
kubectl delete pod "$POD" --wait=false
```

Then inspect:

```bash
kubectl get pods -l app=target-app -o wide
kubectl get endpoints target-app-service
```

This demonstrates pod replacement. It does not by itself prove that every request succeeds during replacement.

---

## 12. Access the application

The Service is configured as `NodePort`. In the recorded WSL2 + Minikube Docker-driver environment, accessing the Minikube NodePort IP directly from WSL timed out. The established workaround is `kubectl port-forward`.

Run this in a dedicated terminal and leave it running:

```bash
kubectl port-forward svc/target-app-service 8080:80
```

Use this base URL in another terminal:

```text
http://127.0.0.1:8080
```

Verify:

```bash
curl -i http://127.0.0.1:8080/health
```

Expected: HTTP 200.

If port 8080 is already in use, choose another local port, for example:

```bash
kubectl port-forward svc/target-app-service 18080:80
```

Then use `http://127.0.0.1:18080`.

**Important:** `kubectl port-forward` is a local tunnel to a selected backend. In the recorded local experiments, deleting the pod selected by the port-forward caused the tunnel to exit. This interrupted the orchestrator's access to the app. Do not assume `nohup` makes a port-forward reconnect automatically.

---

## 13. Prometheus and Grafana monitoring

Monitoring is an optional but important part of the demonstration.

The project includes:

- `observability/prometheus-values.yaml` — Helm values for kube-prometheus-stack.
- `observability/podmonitor.yaml` — selects target application pods and scrapes the named `metrics` port at `/metrics`.
- `observability/grafana-dashboard.json` — dashboard JSON currently checked into the repository.
- `observability/log_parser.py` — lightweight alternative that periodically polls `/health` and writes a CSV file.

### 13.1 Install kube-prometheus-stack

Start with a running Minikube cluster. Install the chart:

```bash
helm install monitoring \
  oci://ghcr.io/prometheus-community/charts/kube-prometheus-stack \
  --version 92.14.1 \
  --namespace monitoring --create-namespace \
  -f observability/prometheus-values.yaml
```

Check the monitoring pods:

```bash
kubectl get pods -n monitoring
```

Apply the target application's PodMonitor:

```bash
kubectl apply -f observability/podmonitor.yaml
kubectl get podmonitor -n default
```

The PodMonitor selects pods labelled `app: target-app` and scrapes the `metrics` port at `/metrics` every 30 seconds.

### 13.2 Open Grafana

In a dedicated terminal:

```bash
kubectl port-forward svc/monitoring-grafana 3000:80 -n monitoring
```

Open:

```text
http://127.0.0.1:3000
```

The current local demo values in `observability/prometheus-values.yaml` are:

- Username: `admin`
- Password: `prom-operator`

These are demonstration defaults only. Change them for any environment beyond a local disposable lab.

### 13.3 Open Prometheus

In another terminal:

```bash
kubectl port-forward svc/monitoring-kube-prometheus-prometheus \
  9090:9090 -n monitoring
```

Open:

```text
http://127.0.0.1:9090
```

### 13.4 Dashboard panels: checked-in JSON versus live Grafana

There is a known difference between the dashboard JSON in the repository and the dashboard currently visible in the local Grafana instance.

**The checked-in `observability/grafana-dashboard.json` currently contains six panels:**

1. Request Rate by Route and Status
2. Pooled p95 Request Latency
3. Ready Target App Pods
4. Available Deployment Replicas
5. HTTP 5xx Response Rate
6. Container Restarts by Pod

**The live Grafana dashboard reported in the December 1 demonstration displays ten panels:**

1. Request Rate by Route and Status
2. Pooled p95 Request Latency
3. Ready Target App Pods
4. Available Deployment Replicas
5. HTTP 5xx Response Rate
6. Container Restarts by Pod
7. Target App CPU Usage by Pod
8. Target App Memory Usage by Pod
9. Pod Network Receive Rate
10. Pod Network Transmit Rate

The four CPU, memory, and network panels are visible in the live dashboard, but are not present in the checked-in six-panel JSON or its local backup. Consequently, a fresh clone importing the checked-in JSON should not be expected to reproduce all ten panels. Export the verified live dashboard from Grafana and update the repository JSON if you want the ten-panel version to be reproducible from Git.

The presence of a panel does not automatically prove its query is returning data. Check the time range, Prometheus target health, and query results when demonstrating it. The p95 panel is included in both the six-panel JSON and the reported ten-panel live dashboard; do not claim that it always has data unless you have verified its current query output.

### 13.5 Lightweight CSV health logger

If you do not want to install the full monitoring stack, use `observability/log_parser.py` to poll the application's health endpoint:

```bash
python observability/log_parser.py \
  --url http://127.0.0.1:8080 \
  --duration 120 \
  --output results/uptime_log.csv
```

It records a timestamp, response time in milliseconds, and whether the health request succeeded. It is a separate utility and does not replace Prometheus/Grafana.

---

## 14. Load testing with k6

The script `load-testing/load_test.js` sends GET requests to `/data`.

### 14.1 Workload profile

The script uses four 30-second stages:

| Stage | Duration | Target virtual users |
|---|---:|---:|
| Ramp up | 30 seconds | 20 |
| Increase | 30 seconds | 50 |
| Peak | 30 seconds | 100 |
| Ramp down | 30 seconds | 0 |

It also checks for HTTP 200 and response times below 500 ms.

### 14.2 Configured thresholds

- p95 request duration below 500 ms.
- Failed-request rate below 5%.

These are configured test thresholds, not a guarantee that a particular run passes them.

### 14.3 Run a manual load test

First make sure the app is accessible, for example through port-forwarding on port 8080.

From the repository root:

```bash
k6 run --env BASE_URL=http://127.0.0.1:8080 load-testing/load_test.js
```

The script writes a JSON summary. To avoid replacing an existing summary, use a unique absolute path:

```bash
RUN_ID=$(date +%Y%m%d_%H%M%S)
export K6_SUMMARY_PATH="$(pwd)/results/k6_manual_${RUN_ID}.json"

k6 run --env BASE_URL=http://127.0.0.1:8080 load-testing/load_test.js

unset K6_SUMMARY_PATH
```

Inspect the JSON summary:

```bash
python3 -m json.tool "results/k6_manual_${RUN_ID}.json" | less
```

### 14.4 Interpret the results

Pay attention to:

- `http_reqs` — total HTTP requests.
- `http_req_failed` — failed-request rate.
- `http_req_duration` — request latency distribution.
- `p(95)` — the 95th percentile latency.
- `iterations` — completed script iterations.

The Flask `/data` endpoint deliberately has a 1% random 500-response branch. A small number of failed requests can therefore occur during a baseline run. Record the actual result; do not attribute every failure to a chaos event.

The orchestrator parses the k6 summary schema produced by the tested k6 version. The parser fix in this branch reads `http_req_failed.value` and `http_req_duration["p(95)"]` rather than older nested `.values` fields.

---

## 15. Security testing: brute-force simulation

The script `security/bruteforce_test.py` simulates repeated login attempts against `/login`.

It accepts a base URL and appends `/login` itself.

### 15.1 Understand the two modes

- `before` — measure the app with `RATE_LIMIT_ENABLED=false`.
- `after` — measure the app with `RATE_LIMIT_ENABLED=true`.

The script sends 200 attempts by default and records:

- total attempts,
- attempts processed by the server,
- attempts blocked with HTTP 429,
- network errors,
- elapsed time,
- mode.

The default output files are `results/security_before.json` and `results/security_after.json`. The script protects an existing `before` baseline from accidental overwrite. Use a separate `--output` path for repeatable manual runs.

### 15.2 Run the unprotected baseline

Set the Deployment environment variable to false and wait for rollout:

```bash
kubectl set env deployment/target-app RATE_LIMIT_ENABLED=false
kubectl rollout status deployment/target-app --timeout=120s
```

Run:

```bash
RUN_ID=$(date +%Y%m%d_%H%M%S)

python security/bruteforce_test.py \
  --url http://127.0.0.1:8080 \
  --attempts 200 \
  --mode before \
  --output "results/security_before_${RUN_ID}.json"
```

### 15.3 Enable rate limiting

```bash
kubectl set env deployment/target-app RATE_LIMIT_ENABLED=true
kubectl rollout status deployment/target-app --timeout=120s
```

Run the hardened measurement:

```bash
python security/bruteforce_test.py \
  --url http://127.0.0.1:8080 \
  --attempts 200 \
  --mode after \
  --output "results/security_after_${RUN_ID}.json"
```

### 15.4 Understand the limiter's scope

The limiter is implemented using Python dictionaries in each Flask process. It is:

- in-memory,
- per process / per pod,
- not shared between replicas,
- reset when a pod restarts,
- not a global limit for the entire Kubernetes Service.

With multiple replicas, requests can be handled by different pods, each with its own counter. Do not describe the observed 429 responses as a globally enforced account or IP limit.

This is a controlled demonstration of rate-limiting behaviour, not a full security assessment. A production system would need additional protections, shared state or gateway enforcement, secure credential storage, authentication hardening, and audit logging.

---

## 16. Chaos Mesh pod disruption

The project includes `chaos/podchaos.yaml`.

It defines a `PodChaos` experiment with:

- Action: `pod-kill`
- Mode: `one`
- Namespace: `default`
- Selector: `app=target-app`
- Duration: `10s`

### 16.1 Install Chaos Mesh

Chaos Mesh must be installed in the Minikube cluster, and its controllers and `podchaos.chaos-mesh.org` CRD must be ready before applying the manifest.

Follow the official installation documentation for a compatible version:

https://chaos-mesh.org/docs/production-installation-using-helm/

The repository's GitHub Actions workflow installs Chaos Mesh v2.6.2. A local experiment in the recorded environment used v2.8.8. These are different environments; do not assume the exact versions are interchangeable without checking compatibility.

Verify the CRD:

```bash
kubectl get crd podchaos.chaos-mesh.org
```

### 16.2 Inspect the target pods

```bash
kubectl get pods -l app=target-app -o wide
kubectl get deployment target-app
```

### 16.3 Apply the experiment

Only use an isolated test cluster:

```bash
kubectl apply -f chaos/podchaos.yaml
kubectl get podchaos -n default
kubectl describe podchaos target-app-pod-kill -n default
```

Observe the Deployment and pods:

```bash
kubectl get pods -l app=target-app -w
```

### 16.4 Clean up

```bash
kubectl delete -f chaos/podchaos.yaml --ignore-not-found
kubectl get podchaos -A
```

The orchestrator also attempts to clean up the experiment. Always inspect the cluster after a run rather than assuming cleanup succeeded.

**Safety:** Never run a pod-kill experiment against a production or shared cluster. Confirm the Kubernetes context and namespace before injecting faults.

---

## 17. Python resilience orchestrator

The main orchestration code is `orchestrator/orchestrator.py`.

It combines several test stages and evaluates the evidence against configured limits. The command-line interface requires a live application base URL and accepts a security mode.

### 17.1 Run the orchestrator

Ensure:

- Minikube is running.
- The target Deployment is ready.
- The Service has endpoints.
- `kubectl` points to the intended test cluster.
- k6 is installed.
- Chaos Mesh and its PodChaos CRD are installed.
- The target app is accessible at the supplied URL.
- The security baseline evidence is available when running the hardened mode.

Start port-forwarding in a separate terminal:

```bash
kubectl port-forward svc/target-app-service 8080:80
```

Then run:

```bash
python orchestrator/orchestrator.py \
  --base-url http://127.0.0.1:8080 \
  --security-mode after
```

The orchestrator starts a k6 run, waits for the configured ramp period, injects a pod disruption, observes readiness and recovery, attempts cleanup, validates load and security evidence, scores the pillars, and writes:

```text
results/readiness_report.md
```

It also creates unique k6 summary filenames for individual runs so that an old or partial result is not accidentally treated as the current test result.

### 17.2 Security modes

- `--security-mode before` measures or reuses the unprotected baseline. It is used to demonstrate that an unprotected state should not pass the complete hardened security gate.
- `--security-mode after` uses the baseline and performs the hardened-state security test.

Do not overwrite `results/security_before.json` casually. It is intended to represent the unprotected baseline. The security script refuses to overwrite that default baseline unless explicitly instructed.

### 17.3 Configured thresholds

The current orchestrator thresholds are:

| Measurement | Configured maximum |
|---|---:|
| HTTP failure rate | 0.05 (5%) |
| p95 latency | 500 ms |
| Pod recovery time | 15 seconds |
| Brute-force attempts processed | 30 |
| Security-test network error rate | 0.05 (5%) |

These values are the configured acceptance criteria. They are not evidence that a real run met them.

The orchestrator also checks the structure and validity of the input evidence. Missing or invalid k6/security evidence must not be treated as a successful measurement.

### 17.4 Dynamic replica readiness

The updated orchestrator reads the Deployment's desired replica count and compares it with ready replicas. This avoids assuming that every environment uses exactly three replicas.

### 17.5 k6 summary compatibility fix

The updated parser handles the k6 summary shape observed in the local k6 v2.x environment:

- `http_req_failed.value`
- `http_req_duration["p(95)"]`

The matching unit-test fixtures were updated. This matters because an incorrect JSON path can make a valid k6 result appear missing or invalid.

### 17.6 Report interpretation

A readiness report is a result of one particular run and its inputs. Review:

- whether k6 completed and produced a valid summary,
- whether the measured failure rate and p95 satisfy the configured limits,
- whether the pod disruption was observed,
- whether the Deployment returned to the expected readiness,
- whether recovery time satisfies the threshold,
- whether the PodChaos resource was cleaned up,
- whether the security baseline and hardened-state evidence are valid,
- whether the security test had too many network errors.

A report marked `NOT READY` is useful evidence: it identifies a failed or incomplete gate. Do not change thresholds simply to make a report pass.

---

## 18. Unit tests

The orchestrator tests use mocks and temporary files. They do not run a live Minikube cluster, real k6 load, Chaos Mesh injection, or real brute-force traffic.

From the repository root with the virtual environment activated:

```bash
python -m pytest -q tests/test_orchestrator.py
```

Or use the standard-library test runner:

```bash
python -m unittest discover -s tests -v
```

The recorded validation for the updated orchestrator and its matching test file was:

```text
67 passed, 20 subtests passed
```

The tests were run using the Python environment in the original local project folder while the test files were in the new Git worktree. Python printed a `sys.prefix` warning because the virtual environment was referenced through a different path; the tests still completed successfully. For a clean reproduction, create a fresh `.venv` inside the cloned repository and install dependencies there.

---

## 19. GitHub Actions resilience gate

The workflow is:

```text
.github/workflows/resilience-gate.yml
```

It runs on:

- pushes to `main`,
- pull requests targeting `main`,
- manual `workflow_dispatch`.

The workflow performs these broad steps:

1. Checks out the repository.
2. Sets up Python 3.11.
3. Installs host-side Python dependencies.
4. Runs orchestrator unit tests.
5. Installs k6.
6. Starts Minikube with the Docker driver.
7. Builds `target-app:latest` from `./app`.
8. Loads the image into Minikube.
9. Applies the Kubernetes Deployment and Service.
10. Installs Chaos Mesh and verifies the PodChaos CRD.
11. Runs the unprotected baseline and expects the gate to reject that state.
12. Enables rate limiting and waits for the rollout.
13. Runs the hardened resilience gate.
14. Uploads the `results/` directory as a workflow artifact.

The workflow currently expects **3/3** ready replicas because the checked-in Kubernetes manifest declares three replicas. The local five-replica demonstration is separate from this CI configuration.

### Historical successful workflow

A previous GitHub Actions run completed successfully:

- Run: [46172125790](https://github.com/SrushtiChavan24/Chaos-Engineering-Cybersecurity-Resilience-Testing-Platform/actions/runs/46172125790)
- Branch: `main`
- Commit: `42b84e85c0d0832803151c3a1583522bd584aa95`

This is historical CI evidence for that workflow revision. It must not be presented as proof that the latest local integrated run passed or that the system provides zero downtime.

---

## 20. Recorded evidence and results

This section separates different evidence types. Values from different tests must not be combined into a single synthetic run.

### 20.1 Unit-test evidence

- `67 passed`
- `20 subtests passed`

Scope: mocked orchestrator unit tests. No live Kubernetes or Chaos Mesh operations are performed by these tests.

### 20.2 Kubernetes baseline — December 1, 2026

The local Minikube Deployment was observed with:

- 5 desired replicas,
- 5 available replicas,
- 5 ready replicas,
- all five target pods Running and Ready,
- Service endpoints pointing to the five pods,
- `/health` returning HTTP 200,
- Prometheus reporting five target-app pods up.

This was the five-replica live state. The checked-in Deployment YAML still defaults to three replicas.

### 20.3 Direct Kubernetes pod deletion

A direct `kubectl delete pod` experiment recorded:

- selected pod was deleted,
- replacement pod was created,
- Deployment returned to 5/5 ready,
- Service endpoints returned to five,
- observed recovery time: **7.08 seconds**,
- sampled `/health` failures: **0**.

This was a direct Kubernetes deletion test, not a Chaos Mesh experiment. Zero sampled health failures does not prove zero downtime or uninterrupted success for all clients.

### 20.4 k6 baseline load

A separate baseline run used five virtual users for 30 seconds against `/data`:

| Measurement | Result |
|---|---:|
| Requests | 242 |
| Throughput | 7.887 requests/second |
| Failed requests | 1 |
| Failure rate | 0.41% |
| Average latency | 127.67 ms |
| Median latency | 130.67 ms |
| p90 latency | 182.04 ms |
| p95 latency | 189.57 ms |
| Maximum latency | 204.04 ms |

The one HTTP failure is consistent with the app's deliberately configured random 1% failure branch; it is not evidence of a chaos event.

### 20.5 k6 load while one pod was deleted

A separate five-VU, 60-second test ran while one pod was deleted:

| Measurement | Result |
|---|---:|
| Requests | 479 |
| Throughput | 7.904 requests/second |
| Failed requests | 4 |
| Failure rate | 0.83% |
| Average latency | 129.33 ms |
| Median latency | 129.17 ms |
| p90 latency | 186.99 ms |
| p95 latency | 194.30 ms |
| Maximum latency | 203.60 ms |
| Observed pod recovery | 32 seconds |

The k6 process exited with code 0, but four HTTP 500 responses were recorded. The available evidence does not correlate each 500 response with the exact deletion/recovery interval. Do not describe this as zero failed requests or zero downtime.

The k6 JSON threshold flags were false in these recorded summaries despite the numeric measurements being below the configured limits. The orchestrator evaluates parsed measured values separately; the threshold flag in the k6 JSON should not be represented as having passed.

### 20.6 Security before/after evidence

Recorded 200-attempt tests:

| Mode | Processed by server | Blocked with HTTP 429 | Network errors |
|---|---:|---:|---:|
| Before rate limiting | 200 | 0 | 0 |
| After rate limiting | 15 | 185 | 0 |

The hardened run blocked 185 of 200 attempts (92.5%) in the tested setup. A repeat hardened run produced the same processed/blocked counts.

This demonstrates the configured per-pod in-memory limiter under the tested request path. It does not demonstrate a globally shared limiter across replicas.

### 20.7 Chaos Mesh recovery evidence

Two separate orchestrator attempts successfully applied a real Chaos Mesh pod-kill experiment and observed pod replacement:

- Run 1 observed recovery in **6.65 seconds**.
- Run 2 observed recovery in **6.62 seconds**.
- PodChaos cleanup succeeded in both attempts.

These are Chaos Mesh recovery observations. They are separate from the direct `kubectl delete pod` experiment.

### 20.8 Latest local integrated orchestrator attempts

Two integrated local attempts were made using a host `kubectl port-forward` to the Service.

In both attempts:

- k6 started,
- Chaos Mesh successfully killed one target pod,
- replacement recovery was observed,
- the selected port-forward process exited when its backend pod was removed,
- k6 then encountered connection-refused errors,
- no usable k6 summary was available,
- post-chaos readiness/security stages could not complete through that tunnel,
- the orchestrator exited with code 1 and reported the run as not ready.

Therefore, **the latest local integrated orchestrator gate did not pass**. The component-level results above remain useful, but they do not combine into a successful end-to-end local gate run.

### 20.9 Evidence files

The local demonstration retained files under `results/resilience-demo/`, including baseline, recovery, load, and orchestrator logs. Runtime result files are intentionally excluded from normal source control. Keep a separate copy of raw evidence if it is required for a report or evaluation.

---

## 21. Troubleshooting

### Docker command is unavailable inside Ubuntu

- Confirm Docker Desktop is running.
- Enable WSL integration for the correct Ubuntu distribution.
- Run `wsl --shutdown` in PowerShell, then reopen Ubuntu.
- Check `docker version`.

### Python virtual environment activation fails

Use the Linux activation command inside WSL:

```bash
source .venv/bin/activate
```

Do not use the Windows path `.venv\Scripts\activate` inside Ubuntu/WSL.

If the environment was created in another folder or moved, recreate it in the current repository:

```bash
deactivate 2>/dev/null || true
rm -rf .venv
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### Minikube cannot start or image pulls time out

Check:

```bash
docker info
minikube status
kubectl get nodes
```

If Minikube is partially initialized, inspect its logs before deleting or recreating the profile. Avoid deleting a working cluster if it contains evidence you still need.

### Pod is in `ImagePullBackOff` or `ErrImageNeverPull`

The Deployment uses `imagePullPolicy: Never`. Rebuild and load the image:

```bash
docker build -t target-app:latest ./app
minikube image load target-app:latest
kubectl rollout restart deployment/target-app
kubectl rollout status deployment/target-app --timeout=120s
```

### Pod is not Ready

Inspect:

```bash
kubectl get pods -l app=target-app -o wide
kubectl describe pods -l app=target-app
kubectl logs deployment/target-app
kubectl get events --sort-by=.lastTimestamp
```

Check that the container listens on port 5000 and that `/health` responds.

### NodePort does not open from WSL

Use port-forwarding instead:

```bash
kubectl port-forward svc/target-app-service 8080:80
```

Then test `http://127.0.0.1:8080/health`.

### Port-forward stops during chaos

This is a known limitation of the recorded local setup. The tunnel may be attached to a backend pod that is killed by the experiment. Restarting it manually restores access, but does not retroactively make the integrated run successful. A more robust design would run the load generator inside the cluster or use a stable in-cluster test Job/service path.

### Prometheus has no target-app metrics

Check:

```bash
kubectl get podmonitor -n default
kubectl get pods -l app=target-app --show-labels
kubectl get endpoints target-app-service
kubectl logs -n monitoring statefulset/monitoring-kube-prometheus-prometheus
```

Confirm the PodMonitor release label matches the Helm release and that the target pods expose the named `metrics` port on `/metrics`.

### Grafana dashboard has six panels instead of ten

The repository JSON contains six panels. The local live Grafana dashboard was reported to show ten. Export the live dashboard from Grafana and update `observability/grafana-dashboard.json` if you want new installations to get all ten panels.

### Orchestrator says the k6 summary is missing or invalid

- Check the k6 process exit code.
- Confirm the target URL is reachable.
- Inspect the orchestrator log for connection-refused errors.
- Confirm the JSON summary was written and is valid.
- Do not reuse a stale summary from a previous run.
- The updated parser expects the k6 v2.x summary fields described above.

### Security test reports network errors

Check that the application is reachable and that the port-forward is still running. A network error is not the same as a blocked login attempt; do not count it as successful rate limiting.

---

## 22. Cleanup

Delete the specific PodChaos experiment if it exists:

```bash
kubectl delete -f chaos/podchaos.yaml --ignore-not-found
```

Stop any `kubectl port-forward` processes with `Ctrl+C` in their terminals.

To remove the application resources:

```bash
kubectl delete -f k8s/service.yaml --ignore-not-found
kubectl delete -f k8s/deployment.yaml --ignore-not-found
```

If you installed monitoring and want to remove it:

```bash
helm uninstall monitoring -n monitoring
kubectl delete namespace monitoring --ignore-not-found
```

Only remove Chaos Mesh if you intentionally want to uninstall it from this test cluster and have checked the installation method used. Do not remove shared cluster components without permission.

To stop Minikube:

```bash
minikube stop
```

To delete the Minikube profile entirely:

```bash
minikube delete
```

**Warning:** `minikube delete` destroys the local cluster and its workloads. Preserve any evidence you need before running it.

---

## 23. Suggested demonstration sequence

A concise project demonstration can follow this order:

1. Explain the project objective and architecture diagram.
2. Show the Flask endpoints and `/health` response.
3. Show the Docker image and Kubernetes Deployment.
4. Show the running pods, replica count, and Service endpoints.
5. Open Grafana and explain the live dashboard panels.
6. Run a short k6 test and explain request rate, p95 latency, and failures.
7. Explain the `before` brute-force result.
8. Enable rate limiting, rerun the security script, and explain HTTP 429.
9. Apply the Chaos Mesh PodChaos experiment in the isolated cluster.
10. Show pod replacement and the recovery measurement.
11. Explain the orchestrator thresholds and readiness report.
12. Finish with limitations: per-pod in-memory rate limiting, NodePort/port-forward behaviour, and the fact that the latest integrated local run did not pass.

Be clear about which results are live during the presentation and which are historical evidence.

---

## 24. Current limitations and future work

### Current limitations

- The login limiter is in-memory and per pod, not globally coordinated.
- The target app deliberately returns random HTTP 500 responses on `/data`.
- The checked-in Kubernetes Deployment defaults to three replicas; the recorded local demo used five.
- The checked-in Grafana JSON has six panels while the live dashboard was reported to have ten.
- Minikube NodePort access from the recorded WSL2 Docker-driver environment was unreliable; port-forwarding was used.
- Deleting the backend pod selected by `kubectl port-forward` interrupted the local integrated test path.
- Two latest integrated local orchestrator runs did not pass because the tunnel stopped and k6 could not complete.
- The unit tests are mocked and do not replace live integration tests.
- The CI success is historical evidence for the referenced workflow run, not proof of every current local configuration.
- No claim is made of zero downtime, node-level high availability, or production certification.

### Future improvements

1. Export and commit the verified ten-panel Grafana dashboard.
2. Run k6 from inside the Kubernetes cluster using a Job or dedicated runner, so pod disruption does not kill the host-side traffic path.
3. Add time-correlated request and chaos event records to distinguish random application errors from fault-induced errors.
4. Replace per-pod in-memory rate limiting with a shared store or API gateway policy.
5. Add authentication hardening, secret management, and structured audit events.
6. Add more controlled experiments such as network delay, packet loss, and dependency unavailability, with strict safety controls.
7. Improve evidence retention with unique run IDs and a machine-readable run manifest.
8. Add integration tests that exercise a disposable Kubernetes environment.
9. Pin and document compatible Kubernetes, Minikube, Helm chart, and Chaos Mesh versions.

---

## License and project use

Check the repository for its current license before reusing or redistributing the code. Run chaos experiments only in environments you own or are explicitly authorized to test.
