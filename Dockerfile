# syntax=docker/dockerfile:1

# CodeRAG container images — two build targets share one base:
#   docker build --target server -t coderag    .   # HTTP/REST API  (port 8000)
#   docker build --target ui     -t coderag-ui .   # Streamlit UI    (port 8501)
# Published to GHCR as :beta / :beta-ui by .github/workflows/docker-beta.yml.

ARG PYTHON_VERSION=3.12

# ---------- shared base ----------
FROM python:${PYTHON_VERSION}-slim AS base
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    CODERAG_STORE_DIR=/data \
    CODERAG_WATCHED_DIR=/workspace
LABEL org.opencontainers.image.source="https://github.com/Neverdecel/CodeRAG" \
      org.opencontainers.image.description="CodeRAG — local-first semantic code-search engine" \
      org.opencontainers.image.licenses="Apache-2.0"

# uv for fast, reproducible installs (copied from the official image).
COPY --from=ghcr.io/astral-sh/uv:0.8.17 /uv /uvx /usr/local/bin/

WORKDIR /app
# pyproject reads README.md and LICENSE-2.0.txt, so both are needed to build the wheel.
COPY pyproject.toml README.md LICENSE-2.0.txt ./
COPY coderag ./coderag

# Non-root runtime user; writable mount points for the index and the codebase.
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin coderag \
 && mkdir -p /data /workspace \
 && chown -R coderag:coderag /data /workspace

# ---------- HTTP/REST API image ----------
FROM base AS server
RUN uv pip install --system --no-cache ".[server]"
USER coderag
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:8000/status').status==200 else 1)"]
ENTRYPOINT ["coderag"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8000"]

# ---------- Streamlit UI image ----------
FROM base AS ui
RUN uv pip install --system --no-cache ".[ui]"
# `coderag ui` shells out to `streamlit run`; configure the server via env vars.
ENV STREAMLIT_SERVER_ADDRESS=0.0.0.0 \
    STREAMLIT_SERVER_PORT=8501 \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false
USER coderag
EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:8501/_stcore/health').status==200 else 1)"]
CMD ["coderag", "ui"]
