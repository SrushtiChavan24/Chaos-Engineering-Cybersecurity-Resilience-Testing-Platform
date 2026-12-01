FROM python:3.11-slim-bookworm

ARG K6_VERSION=2.2.0
ARG KUBECTL_VERSION=v1.30.0

WORKDIR /workspace

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl tar \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir requests==2.34.2 \
    && curl -fsSLo /tmp/k6.tar.gz \
        "https://github.com/grafana/k6/releases/download/v${K6_VERSION}/k6-v${K6_VERSION}-linux-amd64.tar.gz" \
    && tar -xzf /tmp/k6.tar.gz -C /tmp \
    && install "/tmp/k6-v${K6_VERSION}-linux-amd64/k6" /usr/local/bin/k6 \
    && rm -rf /tmp/k6.tar.gz "/tmp/k6-v${K6_VERSION}-linux-amd64" \
    && curl -fsSLo /usr/local/bin/kubectl \
        "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/amd64/kubectl" \
    && chmod 0755 /usr/local/bin/kubectl

COPY orchestrator/ ./orchestrator/
COPY security/ ./security/
COPY load-testing/ ./load-testing/
COPY chaos/ ./chaos/
COPY k8s/ ./k8s/
RUN mkdir -p results

CMD ["sleep", "infinity"]
