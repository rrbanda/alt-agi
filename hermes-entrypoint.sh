#!/usr/bin/env bash
# Hermes container entrypoint for the Altoguarda intelligence stack.
# Initialises the maas-test profile on first start, then runs Hermes.
set -euo pipefail

HERMES_HOME="${HERMES_HOME:-/opt/data}"
PROFILE_DIR="${HERMES_HOME}/profiles/maas-test"
INIT_DIR="/opt/data-init"

# First-start: copy bundled profile config if profile does not exist yet
if [ ! -f "${PROFILE_DIR}/config.yaml" ]; then
  echo "[hermes-entrypoint] Initialising maas-test profile..."
  mkdir -p "${PROFILE_DIR}"
  cp -n "${INIT_DIR}/profiles/maas-test/config.yaml" "${PROFILE_DIR}/config.yaml" 2>/dev/null || true
fi

# Write secrets from environment variables into the profile .env
# (never baked into the image — injected at runtime)
{
  echo "MAAS_API_KEY=${MAAS_API_KEY:-}"
  echo "ALT_AGI_API_TOKEN=${ALT_AGI_API_TOKEN:-}"
} > "${PROFILE_DIR}/.env"

echo "[hermes-entrypoint] Starting Hermes: $*"
exec hermes "$@"
