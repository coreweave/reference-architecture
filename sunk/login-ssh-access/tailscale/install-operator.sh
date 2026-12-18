#!/usr/bin/env bash
# Install the Tailscale Kubernetes operator using workload identity federation (no client secret).
# TS_CLIENT_ID: the Client ID of the OpenID Connect trust credential created in the Tailscale admin console.
set -euo pipefail
: "${TS_CLIENT_ID:?set TS_CLIENT_ID to the trust credential Client ID}"
TS_OPERATOR_VERSION="${TS_OPERATOR_VERSION:-1.106.6}"

helm repo add tailscale https://pkgs.tailscale.com/helmcharts >/dev/null 2>&1 || true
helm repo update tailscale

helm upgrade --install tailscale-operator tailscale/tailscale-operator \
  --version "${TS_OPERATOR_VERSION}" \
  --namespace=tailscale --create-namespace \
  --set-string oauth.clientId="${TS_CLIENT_ID}" \
  --set-string oauth.audience="api.tailscale.com/${TS_CLIENT_ID}" \
  --wait

kubectl get pods -n tailscale
