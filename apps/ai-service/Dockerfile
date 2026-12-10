FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Dependency layer is cached separately so source edits do not reinstall wheels.
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir .

# Test stage, not built by default. Exists so the suite runs on the same Python
# and dependency set as production, and so `--network none` can be enforced:
# AHR-QSO-700 §1 requires the suite to replay fixtures rather than contact live
# sites, and the only way to prove that is to remove the network.
#
# config/ is mounted rather than copied, matching how compose supplies it — the
# build context is apps/ai-service, so the repo-root config is out of reach here.
#
#   docker build --target test -t ahr-test apps/ai-service
#   docker run --rm --network none -v "$PWD/config:/app/config:ro" ahr-test
FROM base AS test
COPY tests ./tests
RUN pip install --no-cache-dir ".[dev]"
CMD ["python", "-m", "pytest", "tests", "-q"]

FROM base AS runtime
ARG AHR_BUILD_REVISION
ENV AHR_BUILD_REVISION=${AHR_BUILD_REVISION}

# Run as a non-root user: this service fetches untrusted remote content.
RUN useradd --create-home --uid 10001 appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=3).status == 200 else 1)"

CMD ["uvicorn", "ahr.main:app", "--host", "0.0.0.0", "--port", "8000"]
