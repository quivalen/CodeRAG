# syntax=docker/dockerfile:1

# CodeRAG container images — two build targets share one base:
#   docker build --target server -t coderag    .   # HTTP/REST API  (port 8000)
#   docker build --target ui     -t coderag-ui .   # Streamlit UI    (port 8501)
# Published to GHCR as :beta / :beta-ui by .github/workflows/docker-beta.yml.

ARG PYTHON_VERSION=3.12

# ---------- shared base ----------
# Digest-pinned for reproducible, tamper-evident builds. The digest is the
# authoritative reference; the trailing tag is a human-readable reminder only.
# Re-resolve with: docker buildx imagetools inspect python:${PYTHON_VERSION}-slim
FROM python:${PYTHON_VERSION}-slim@sha256:d764629ce0ddd8c71fd371e9901efb324a95789d2315a47db7e4d27e78f1b0e9 AS base
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    CODERAG_STORE_DIR=/data \
    CODERAG_WATCHED_DIR=/workspace
LABEL org.opencontainers.image.source="https://github.com/Neverdecel/CodeRAG" \
      org.opencontainers.image.description="CodeRAG — local-first semantic code-search engine" \
      org.opencontainers.image.licenses="Apache-2.0"

# uv for fast, reproducible installs (copied from the official image).
# Digest-pinned (re-resolve with: docker buildx imagetools inspect ghcr.io/astral-sh/uv:0.8.17).
COPY --from=ghcr.io/astral-sh/uv:0.8.17@sha256:e4644cb5bd56fdc2c5ea3ee0525d9d21eed1603bccd6a21f887a938be7e85be1 /uv /uvx /usr/local/bin/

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
# Include the LLM answer backends (openai covers self-hosted OpenAI-compatible
# servers like Ollama/vLLM too) so `--answer` works out of the box.
RUN uv pip install --system --no-cache ".[server,openai,anthropic]"
USER coderag
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:8000/status').status==200 else 1)"]
ENTRYPOINT ["coderag"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8000"]

# ---------- Streamlit UI image ----------
FROM base AS ui
# Include the LLM answer backends (openai covers self-hosted OpenAI-compatible
# servers like Ollama/vLLM too) so the UI's "Generate LLM answer" works.
RUN uv pip install --system --no-cache ".[ui,openai,anthropic]"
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
