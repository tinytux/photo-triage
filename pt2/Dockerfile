ARG PYTHON_IMAGE=python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
ARG NODE_IMAGE=node:24-trixie-slim@sha256:4d00acb4bcc42c454c4eb801526f7ad7f772ea3bd4fd168c5cc2e384abcbb9d4
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f

FROM ${NODE_IMAGE} AS frontend-dependencies
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund

FROM frontend-dependencies AS frontend
COPY frontend/ ./
RUN npm run build

FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS python-base
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libimage-exiftool-perl \
    && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/opt/venv/bin:$PATH"

FROM python-base AS dependencies
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

FROM python-base AS checks
COPY --from=frontend-dependencies /usr/local/bin/node /usr/local/bin/node
COPY --from=frontend-dependencies /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm
COPY --from=frontend-dependencies --chown=10001:10001 /frontend ./frontend
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
# Cache the browser and its system libraries independently of app source edits.
RUN ./frontend/node_modules/.bin/playwright install --with-deps chromium --only-shell \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --locked
COPY --from=frontend /frontend/dist ./dist
COPY --chown=10001:10001 frontend/ ./frontend/
COPY app/ ./app/
COPY tests/ ./tests/
ENV HOME=/tmp
USER 10001:10001
CMD ["sh", "-ec", "python -m unittest discover -s tests -v && npm --prefix frontend run typecheck && npm --prefix frontend run test:e2e"]

FROM python-base AS runtime
RUN install -d -o 10001 -g 10001 /data
ENV PT2_STATE=/data
COPY --from=dependencies /opt/venv /opt/venv
COPY --from=frontend /frontend/dist ./dist
COPY app/ ./app/
USER 10001:10001
CMD ["python", "-m", "uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
