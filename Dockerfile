# syntax=docker/dockerfile:1.7
FROM node:24-slim AS frontend-build
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./frontend/
RUN cd frontend && npm ci
COPY frontend/ ./frontend/
RUN cd frontend && npm run build

FROM python:3.12-slim AS runtime
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ffmpeg git tzdata \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml ./
COPY src/ ./src/
COPY --from=frontend-build /web/src/dvbviewer_timer/static/ ./src/dvbviewer_timer/static/
RUN --mount=type=secret,id=movie_nfo_lib_token,required=true \
    set -eu; \
    token="$(cat /run/secrets/movie_nfo_lib_token)"; \
    token_urlenc="$(printf '%s' "$token" | sed 's/@/%40/g; s/:/%3A/g; s/\//%2F/g')"; \
    git_config_key="url.https://x-access-token:${token_urlenc}@github.com/.insteadOf"; \
    git config --global "$git_config_key" "https://github.com/"; \
    pip install --no-cache-dir .; \
    git config --global --unset-all "$git_config_key"; \
    unset token token_urlenc git_config_key; \
    rm -f /root/.gitconfig
EXPOSE 8080
CMD ["uvicorn", "dvbviewer_timer.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]
