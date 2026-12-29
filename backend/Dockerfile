FROM python:3.13-slim AS sources
WORKDIR /sources
COPY build.env* scripts/package_sources.py uv.toml ./
ARG PIP_INDEX_URL
RUN python package_sources.py

FROM python:3.13-slim AS dependencies
RUN --mount=from=sources,source=/sources/PIP_INDEX_URL,target=/tmp/pip-index \
    pip install --no-cache-dir --index-url "$(cat /tmp/pip-index)" uv==0.9.26
WORKDIR /service/backend
COPY pyproject.toml uv.lock uv.toml ./
RUN --mount=from=sources,source=/sources/PIP_INDEX_URL,target=/tmp/pip-index \
    uv export --offline --locked --no-dev --no-emit-project --output-file /tmp/requirements.txt --quiet \
    && uv venv .venv \
    && uv pip sync --require-hashes --index-url "$(cat /tmp/pip-index)" /tmp/requirements.txt

FROM python:3.13-slim AS backend
WORKDIR /service/backend
COPY --from=dependencies /service/backend /service/backend
ENV APP_ENV=production AGENT_CONTAINER=1
COPY app app
COPY template.json startup.json application.json* ./
EXPOSE 8000
CMD [".venv/bin/python", "-m", "app.serve", "--host", "0.0.0.0", "--port", "8000"]
