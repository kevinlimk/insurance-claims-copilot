# Container image for the Streamlit demo (ADR-048).
#
# Code, dependencies and data/model artifacts are separate inputs:
#   - code + pinned deps come from this repo,
#   - data/processed/ (DuckDB file, Chroma store, risk model + calibration)
#     is produced by the pipeline (see README Setup) and copied in at build
#     time. It is ~450 MB and gitignored, so it never enters git history.
#
# Build:  docker build -t claims-copilot .
# Run:    docker run -p 8080:8080 claims-copilot
#         (add -e ANTHROPIC_API_KEY=... to give the agent tab a server key)

FROM python:3.13-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first, in their own layer, so code changes don't reinstall them.
COPY requirements.txt .
# XGBoost's Linux wheel pulls in NVIDIA's NCCL library (~420 MB) for
# multi-GPU training. Serving runs on CPU, so drop it to shrink the image.
RUN pip install -r requirements.txt \
    && pip uninstall -y nvidia-nccl-cu12

# Run as an unprivileged user, not root.
RUN useradd --create-home --uid 1000 app
USER app

# Pre-download Chroma's embedding model at build time so the first request
# doesn't pay for an ~80 MB download (and so the container works without
# outbound internet).
RUN python -c "from chromadb.utils.embedding_functions import DefaultEmbeddingFunction as E; E()(['warm up'])"

COPY --chown=app:app src/ src/
COPY --chown=app:app app/ app/
COPY --chown=app:app data/reference/guidelines/ data/reference/guidelines/
COPY --chown=app:app data/processed/ data/processed/
# Chroma opens its SQLite file read-write even for queries.
RUN chmod -R u+w data/processed

# Cloud Run (and most platforms) tell the container which port to listen on
# via $PORT; default to 8080 locally.
ENV PORT=8080
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://localhost:{os.environ[\"PORT\"]}/_stcore/health')"

CMD ["sh", "-c", "streamlit run app/streamlit_app.py --server.port=${PORT} --server.address=0.0.0.0 --server.headless=true --browser.gatherUsageStats=false"]
