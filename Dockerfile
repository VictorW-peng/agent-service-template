FROM node:24-alpine AS web
WORKDIR /build
COPY frontend/package*.json ./
ARG NPM_CONFIG_REGISTRY=https://registry.npmjs.org/
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim AS dependencies
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN pip install --no-cache-dir uv==0.9.26
WORKDIR /service/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv export --locked --no-dev --no-emit-project --output-file /tmp/requirements.txt --quiet \
    && uv venv .venv \
    && uv pip sync --require-hashes --index-url "$PIP_INDEX_URL" /tmp/requirements.txt

FROM python:3.13-slim
WORKDIR /service/backend
COPY --from=dependencies /service/backend /service/backend
COPY backend/app app
COPY --from=web /build/dist /service/site
COPY *.json /service/
ENV AGENT_SITE=/service/site
EXPOSE 8000
CMD [".venv/bin/uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
