#!/usr/bin/env bash
# Clean start: removes only the Altoguarda intelligence stack containers and images.
# NEVER touches the live Paper trading containers (altoguarda-orb-worker,
# alpharadar-*, alt-paper-*, alt-portable-*, orb-test-pg, etc.)
#
# Usage:
#   bash scripts/clean-start.sh           # stop, remove, pull fresh, start
#   bash scripts/clean-start.sh --dry-run # show what would be removed

set -euo pipefail

DRY_RUN=false
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=true

OUR_CONTAINERS=(
  alt-agi-prod
  alt-agi-stage-b
  alt-agi-final
  alt-backend-test-reader
  hermes
  hermes-dashboard
)

OUR_IMAGE_PATTERNS=(
  "localhost/alt-agi"
  "localhost/alt-backend-reader"
  "localhost/hermes-altoguarda"
  "ghcr.io/rrbanda/alt-agi"
  "ghcr.io/rrbanda/alt-backend-reader"
  "ghcr.io/rrbanda/hermes-agent"
)

echo "=== Altoguarda Intelligence Stack — Clean Start ==="
echo "Preserving all live trading containers."
echo ""

# Step 1: Stop and remove our containers
echo "── Step 1: Stop and remove our containers ──"
for name in "${OUR_CONTAINERS[@]}"; do
  if podman inspect "$name" &>/dev/null; then
    echo "  Removing: $name"
    $DRY_RUN || podman rm -f "$name"
  fi
done

# Step 2: Remove our images
echo ""
echo "── Step 2: Remove our local images ──"
for pattern in "${OUR_IMAGE_PATTERNS[@]}"; do
  while IFS= read -r img; do
    echo "  Removing image: $img"
    $DRY_RUN || podman rmi -f "$img" 2>/dev/null || true
  done < <(podman images --format "{{.Repository}}:{{.Tag}}" | grep "^${pattern}" 2>/dev/null || true)
done

# Step 3: Verify trading stack is still up
echo ""
echo "── Step 3: Verify live trading stack ──"
for name in altoguarda-orb-worker alpharadar-basic-observe-db; do
  status=$(podman inspect "$name" --format "{{.State.Status}}" 2>/dev/null || echo "not_found")
  if [[ "$status" == "running" ]]; then
    echo "  ✓ $name: running"
  else
    echo "  ✗ $name: $status (WARNING: trading system state changed!)"
  fi
done

if $DRY_RUN; then
  echo ""
  echo "Dry run complete — nothing was removed."
  exit 0
fi

# Step 4: Pull fresh images from GHCR
echo ""
echo "── Step 4: Pull fresh images from GHCR ──"
REGISTRY="ghcr.io/rrbanda"
podman pull "${REGISTRY}/alt-agi:latest"
podman pull "${REGISTRY}/alt-backend-reader:latest"
# Hermes uses official image — pull that too
podman pull "nousresearch/hermes-agent:stable"

# Step 5: Start the intelligence stack
echo ""
echo "── Step 5: Start the intelligence stack ──"
cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
  echo "ERROR: .env not found. Copy .env.example and fill in values."
  exit 1
fi

# Start core services (alt-agi + alt-backend reader)
podman-compose up -d alt-agi alt-backend

echo ""
echo "── Step 6: Health check ──"
sleep 8
curl -s "http://127.0.0.1:8090/health" | python3 -c "
import sys,json; d=json.load(sys.stdin)
if d.get('status') == 'ok':
    print(f'  ✓ alt-agi: {d[\"status\"]} db={d[\"db_engine\"]}')
else:
    print(f'  ✗ alt-agi: {d}')
    sys.exit(1)
"

echo ""
echo "=== Stack ready ==="
echo "  alt-agi API:    http://127.0.0.1:8090"
echo "  alt-backend:    http://127.0.0.1:8000  (internal)"
echo ""
echo "To start Hermes agent:"
echo "  podman-compose --profile hermes up -d hermes"
echo ""
echo "To start Hermes CLI (interactive):"
echo "  hermes -p maas-test --in /path/to/alt-agi -z 'your objective'"
