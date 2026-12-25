ARG NODE_IMAGE=node:22-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400
ARG PYTHON_IMAGE=python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f

FROM ${UV_IMAGE} AS uv-bin

FROM ${NODE_IMAGE} AS frontend-builder
WORKDIR /frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build:bundle

FROM ${PYTHON_IMAGE} AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv-bin /uv /uvx /usr/local/bin/
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
RUN groupadd --gid 10001 quantpilot \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /app --shell /usr/sbin/nologin quantpilot \
    && mkdir -p /app/data \
    && chown -R quantpilot:quantpilot /app/data \
    && chmod 0750 /app/data
COPY backend/ ./backend/
COPY scripts/ ./scripts/
COPY alembic.ini ./
COPY --from=frontend-builder /frontend/dist ./frontend/dist
ARG QUANTPILOT_RELEASE=dev
ARG OCI_IMAGE_VERSION=${QUANTPILOT_RELEASE}
ARG OCI_IMAGE_REVISION=${QUANTPILOT_RELEASE}
ARG OCI_IMAGE_SOURCE=https://github.com/Charles-0509/QuantPilot
ARG OCI_IMAGE_CREATED=unknown
ENV QUANTPILOT_RELEASE=${QUANTPILOT_RELEASE}
LABEL org.opencontainers.image.version="${OCI_IMAGE_VERSION}" \
      org.opencontainers.image.revision="${OCI_IMAGE_REVISION}" \
      org.opencontainers.image.source="${OCI_IMAGE_SOURCE}" \
      org.opencontainers.image.created="${OCI_IMAGE_CREATED}"
EXPOSE 10000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD curl -fsS http://127.0.0.1:10000/api/health || exit 1
USER quantpilot
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --app-dir backend --host ${QUANTPILOT_HOST:-0.0.0.0} --port ${QUANTPILOT_PORT:-10000} --workers 1 --proxy-headers --forwarded-allow-ips='*'"]
