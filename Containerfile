# multi-arch (linux/amd64 + linux/arm64) — DuckDB wheel ships both
FROM python:3.11-slim

# Non-root user for security
RUN groupadd -r altagi && useradd -r -g altagi -d /app -s /sbin/nologin altagi

WORKDIR /app

# Install system dependencies (DuckDB needs libstdc++)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies first for cache efficiency
COPY pyproject.toml .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -e ".[dev]"

# Copy application code
COPY alt_agi/ ./alt_agi/
COPY skills/ ./skills/
COPY contracts/ ./contracts/
# tradingview-screener vendored at v3.2.2 (removed from PyPI Dec 2026)
COPY vendor/ ./vendor/

# Durable data directory (mounted as named volume)
RUN mkdir -p /data && chown altagi:altagi /data

USER altagi

ENV ALT_AGI_DB_PATH=/data/intelligence.duckdb
# Make vendored packages importable
ENV PYTHONPATH=/app/vendor

EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8090/health')"

# Single process — DuckDB single-writer model; no workers
CMD ["python", "-m", "uvicorn", "alt_agi.main:app", \
     "--host", "0.0.0.0", "--port", "8090", "--log-level", "info", "--workers", "1"]
