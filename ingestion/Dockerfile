# NBA ingestion service image.
#
# Build (from the repository root - the build context must be the root):
#   docker build -f ingestion/Dockerfile -t nba-ingestion:local .
#
# Run (credentials are passed at runtime; nothing secret is baked into the image):
#   docker run --rm --env-file .env `
#     -v "${PWD}/data:/app/data" -v "${PWD}/logs:/app/logs" `
#     nba-ingestion:local --mode discover --season 2026
#
# Mounted volumes:
#   /app/data  raw/, normalized/, quarantine/, metadata/ingestion.db
#   /app/logs  rotating JSON log files

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PROJECT_ROOT=/app

WORKDIR /app

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /app --no-create-home app

COPY ingestion/requirements-runtime.txt ingestion/requirements-runtime.txt
RUN python -m pip install -r ingestion/requirements-runtime.txt

COPY ingestion/__init__.py ingestion/__init__.py
COPY ingestion/src ingestion/src

RUN mkdir -p data/raw data/normalized data/quarantine data/metadata logs \
    && chown -R app:app /app/data /app/logs

USER app

ENTRYPOINT ["python", "-m", "ingestion.src.main"]
CMD ["--help"]
