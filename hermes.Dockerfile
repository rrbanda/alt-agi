# Hermes Agent container for the Altoguarda intelligence stack.
#
# Wraps the official Hermes build with the maas-test profile pre-configured.
# Credentials (MAAS_API_KEY, ALT_AGI_API_TOKEN) are injected at runtime via
# environment variables — never baked into the image.
#
# The container mounts a config volume at /opt/data (equivalent to ~/.hermes).
# The maas-test profile lives at /opt/data/profiles/maas-test/.
#
# Build:
#   podman build -f hermes.Dockerfile -t hermes-altoguarda:latest .
#
# Run (see compose.yaml for the full stack):
#   podman run -d --name hermes \
#     --network host \
#     -v hermes-data:/opt/data \
#     -e HERMES_UID=$(id -u) \
#     -e HERMES_GID=$(id -g) \
#     -e MAAS_API_KEY=<key> \
#     -e ALT_AGI_API_TOKEN=<token> \
#     hermes-altoguarda:latest

# ── Stage 1: Clone and build Hermes from source ───────────────────────────────
# Hermes uses its own multi-stage Dockerfile; we pull from the official repo.
# Pin to the installed version for reproducibility.

FROM nousresearch/hermes-agent:stable

# Install alt_agi into the Hermes venv so the MCP adapter subprocess can import it.
# Hermes uses /opt/hermes/.venv/bin/python3 (Python 3.14) with no pip bundled.
# Bootstrap pip via get-pip.py, then install alt_agi dependencies.
COPY pyproject.toml /tmp/alt-agi-build/
COPY alt_agi/ /tmp/alt-agi-build/alt_agi/
RUN curl -sS https://bootstrap.pypa.io/get-pip.py | /opt/hermes/.venv/bin/python3 - --quiet && \
    /opt/hermes/.venv/bin/pip install --no-cache-dir /tmp/alt-agi-build && \
    rm -rf /tmp/alt-agi-build

# ── Inject Altoguarda profile configuration ───────────────────────────────────

# Copy the maas-test profile config (no secrets — those come from env vars)
COPY hermes-profiles/ /opt/data-init/profiles/

# Entrypoint script: initialises profile on first start, then runs gateway
COPY hermes-entrypoint.sh /usr/local/bin/hermes-entrypoint.sh
RUN chmod +x /usr/local/bin/hermes-entrypoint.sh

ENTRYPOINT ["/usr/local/bin/hermes-entrypoint.sh"]
CMD ["gateway", "run"]
