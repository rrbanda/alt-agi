FROM python:3.11-slim

# Non-root user for security
RUN groupadd -r altagi && useradd -r -g altagi -d /app -s /sbin/nologin altagi

WORKDIR /app

# Install dependencies first for cache efficiency
COPY pyproject.toml .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -e ".[dev]"

# Copy application code
COPY alt_agi/ ./alt_agi/
COPY skills/ ./skills/
COPY contracts/ ./contracts/

# Data volume
RUN mkdir -p /data && chown altagi:altagi /data

USER altagi

EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8090/health')"

CMD ["python", "-m", "uvicorn", "alt_agi.main:app", \
     "--host", "0.0.0.0", "--port", "8090", "--log-level", "info"]
