# alt-agi — reproducible, non-root, read-only-rootfs friendly image.
# multi-arch (linux/amd64 + linux/arm64) — DuckDB wheel ships both.
#
# Dependencies come from uv.lock (uv sync --frozen --no-dev): exact versions,
# no dev tools. The project itself is NOT installed (editable or otherwise);
# the application runs from /app so skills/ and contracts/ resolve next to it.

ARG PYTHON_IMAGE=docker.io/library/python:3.11-slim-bookworm
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.9

FROM ${UV_IMAGE} AS uv

# ── Build stage: resolve the locked dependency set into /opt/venv ─────────────
FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
WORKDIR /src
COPY pyproject.toml uv.lock ./
# --frozen: fail if uv.lock is out of date with pyproject.toml (never re-resolve)
RUN uv sync --frozen --no-dev --no-install-project

# ── Runtime stage ─────────────────────────────────────────────────────────────
FROM ${PYTHON_IMAGE}

# Numeric non-root user (works with runAsNonRoot / runAsUser policies).
# uid/gid 999 matches previously published images, so the existing alt-agi-data
# volume (owned by 999) stays writable after upgrade.
# Security: apply all Debian security updates on top of the base image (the Trivy
# gate fails on fixable HIGH/CRITICAL), and remove pip/setuptools/wheel from the
# system interpreter — the app runs from /opt/venv and needs no packaging tools at
# runtime (they carried vulnerable vendored wheel/jaraco.context).
RUN groupadd -r -g 999 altagi && \
    useradd -r -u 999 -g altagi -d /app -s /usr/sbin/nologin altagi && \
    apt-get update && apt-get upgrade -y --no-install-recommends && \
    apt-get install -y --no-install-recommends libstdc++6 && \
    apt-get clean && rm -rf /var/lib/apt/lists/* && \
    python -m pip uninstall -y pip setuptools wheel && \
    rm -rf /usr/local/lib/python3.*/site-packages/pip* \
           /usr/local/lib/python3.*/site-packages/setuptools* \
           /usr/local/lib/python3.*/site-packages/wheel* \
           /usr/local/lib/python3.*/ensurepip

COPY --from=build /opt/venv /opt/venv

WORKDIR /app
COPY --chown=root:root alt_agi/ ./alt_agi/
COPY --chown=root:root skills/ ./skills/
# Hermes profile + cron job definitions (alt-agi hermes-cron-sync, export-skills)
COPY --chown=root:root agent-profiles/ ./agent-profiles/
COPY --chown=root:root contracts/ ./contracts/
# App-owned ops artifacts alt-infra exports from the pinned image (`python -m alt_agi export-alert-rules`).
COPY --chown=root:root deploy/alerts/ ./deploy/alerts/
# tradingview-screener vendored at v3.2.2 (removed from PyPI) — see vendor/*/PROVENANCE.md
COPY --chown=root:root vendor/ ./vendor/
RUN python -m compileall -q /app/alt_agi /app/vendor && \
    mkdir -p /data && chown altagi:altagi /data

# Build-time smoke test: app imports with the locked deps; dev tools are absent;
# duckdb matches the exact pin.
RUN PATH=/opt/venv/bin:$PATH PYTHONPATH=/app:/app/vendor PYTHONDONTWRITEBYTECODE=1 python -c "\
import importlib.util, duckdb, alt_agi.main, tradingview_screener; \
assert duckdb.__version__ == '2.0.1', duckdb.__version__; \
assert importlib.util.find_spec('pytest') is None, 'dev dependency leaked into image'; \
assert importlib.util.find_spec('pip') is None and importlib.util.find_spec('setuptools') is None, 'packaging tools in image'; \
print('image smoke ok duckdb', duckdb.__version__)"

# Read-only root filesystem support: the only writable paths needed are
#   /data  — DuckDB file, WAL and backups (persistent volume)
#   /tmp   — scratch + library caches (tmpfs/emptyDir)
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/app:/app/vendor \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    XDG_CACHE_HOME=/tmp/.cache \
    ALT_AGI_DB_PATH=/data/intelligence.duckdb \
    ALT_AGI_BACKUP_DIR=/data/backups

USER 999:999
EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8090/health', timeout=4).status == 200 else 1)"]

# Single process — DuckDB single-writer model; never more than one worker
CMD ["python", "-m", "uvicorn", "alt_agi.main:app", \
     "--host", "0.0.0.0", "--port", "8090", "--log-level", "info", "--workers", "1"]
