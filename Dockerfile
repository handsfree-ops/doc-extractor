# The doc-extractor web API in a container (Milestone 7).
#   docker compose up --build      (see docker-compose.yml and docs/SETUP.md Part D)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install the project. "-e" (editable) keeps the code at /app/src, so the
# project folder (configs/, output/) is found at /app, like on the laptop.
COPY pyproject.toml ./
COPY src ./src
RUN pip install -e .

# Default configs inside the image (docker-compose also mounts ./configs read-only)
COPY configs ./configs

# Never run as root inside the container
RUN useradd --create-home --uid 1000 appuser && mkdir -p /app/output && chown -R appuser /app/output
USER appuser

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

# ONE worker: documents are processed one at a time (see src/extractor/api.py)
CMD ["uvicorn", "extractor.api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
