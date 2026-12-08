# syntax=docker/dockerfile:1.7
FROM node:24-slim AS frontend-build
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./frontend/
RUN cd frontend && npm ci
COPY frontend/ ./frontend/
COPY docs/search.md ./docs/search.md
RUN cd frontend && npm run build

FROM python:3.12-slim AS runtime
# The commit the image was built from; the header names it instead of the
# asset file. Compose passes it; empty falls back to a hash of the package.
ARG GIT_SHA=""
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    AVIOR_DEPLOY_SHA=${GIT_SHA}
WORKDIR /app
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ffmpeg git tzdata \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml ./
# The pinned library release is the version the header names: movie_nfo_lib's
# own __version__ lagged behind its tags (v1.0.81 still said 1.0.79).
RUN set -eu; \
    ref="$(sed -n 's/.*movie_nfo_lib\.git@\(v[0-9][0-9.]*\).*/\1/p' pyproject.toml | head -1)"; \
    printf '%s' "$ref" > /app/.deploy-lib
# The hint in the start error points here.
COPY config.example.yaml ./config.example.yaml
COPY src/ ./src/
# Operational tooling: snapshot, delete and audit the foreign DVBMS timers. It
# runs inside the container so the DVBMS credentials never leave the environment.
COPY tools/ ./tools/
COPY --from=frontend-build /web/src/avior_mediamanagement/static/ ./src/avior_mediamanagement/static/
# Der Commit, mit dem das Image gebaut wurde: GIT_SHA, sonst aus dem
# Build-Kontext. Der Header zeigt ihn statt eines austauschbaren Hashs.
COPY .git ./.git
RUN set -eu; \
    # The marker names the commit of the tree that was copied, never the
    # GIT_SHA build argument: a stale build context must show its real hash.
    printf '%s' "$(git -C /app rev-parse HEAD)" > /app/.deploy-sha; \
    rm -rf /app/.git
ARG GIT_TOKEN
RUN --mount=type=cache,target=/root/.cache/pip set -eu; \
    git_config_key=""; \
    if [ -n "$GIT_TOKEN" ]; then \
        token_urlenc="$(printf '%s' "$GIT_TOKEN" | sed 's/%/%25/g; s/@/%40/g; s/:/%3A/g; s/\//%2F/g')"; \
        git_config_key="url.https://x-access-token:${token_urlenc}@github.com/.insteadOf"; \
        git config --global "$git_config_key" "https://github.com/"; \
        unset token_urlenc; \
    fi; \
    pip install .; \
    if [ -n "$git_config_key" ]; then git config --global --unset-all "$git_config_key"; fi; \
    rm -f /root/.gitconfig
EXPOSE 8080
CMD ["python", "-m", "avior_mediamanagement.serve"]
