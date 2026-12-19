FROM python:3.13-slim AS sources
WORKDIR /sources
COPY build.env* scripts/package_sources.py backend/uv.toml ./
ARG PIP_INDEX_URL
ARG NPM_CONFIG_REGISTRY
RUN python package_sources.py

FROM node:24-alpine AS web
WORKDIR /build
COPY frontend/package*.json frontend/.npmrc ./
RUN --mount=from=sources,source=/sources/NPM_CONFIG_REGISTRY,target=/tmp/npm-registry \
    if [ -s /tmp/npm-registry ]; then export NPM_CONFIG_REGISTRY="$(cat /tmp/npm-registry)"; fi && npm ci
COPY frontend/ ./
RUN npm run build

FROM nginx:alpine AS frontend
COPY frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=web /build/dist /usr/share/nginx/html

FROM python:3.13-slim AS dependencies
RUN --mount=from=sources,source=/sources/PIP_INDEX_URL,target=/tmp/pip-index \
    pip install --no-cache-dir --index-url "$(cat /tmp/pip-index)" uv==0.9.26
WORKDIR /service/backend
COPY backend/pyproject.toml backend/uv.lock backend/uv.toml ./
RUN --mount=from=sources,source=/sources/PIP_INDEX_URL,target=/tmp/pip-index \
    uv export --offline --locked --no-dev --no-emit-project --output-file /tmp/requirements.txt --quiet \
    && uv venv .venv \
    && uv pip sync --require-hashes --index-url "$(cat /tmp/pip-index)" /tmp/requirements.txt

FROM python:3.13-slim AS backend
WORKDIR /service/backend
COPY --from=dependencies /service/backend /service/backend
COPY backend/app app
COPY *.json /service/
EXPOSE 8000
CMD [".venv/bin/python", "-m", "app.serve", "--host", "0.0.0.0", "--port", "8000"]
