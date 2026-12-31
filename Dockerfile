# Build the React application first. Its API base is deliberately relative so
# a browser always talks to the same host that served the UI (including Unraid).
# The output is static files, so build it once on the build machine's own
# platform rather than again under emulation for each target platform.
FROM --platform=$BUILDPLATFORM node:22-alpine AS ui-builder

WORKDIR /ui
COPY ui/package*.json ./
RUN npm install --no-audit --no-fund
COPY ui/ ./
RUN npm run build

# Resolve Python dependencies in an isolated virtual environment.
FROM python:3.12-slim AS api-builder

WORKDIR /build
ENV DEBIAN_FRONTEND=noninteractive
COPY --from=ghcr.io/astral-sh/uv:0.11.33 /uv /uvx /bin/
COPY api/ ./
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && uv sync --no-install-project --no-dev

# Name the app version once, on the build machine's own platform. CI passes
# ONTHESPOT_VERSION, so git is not asked. A local build asks the clone's git:
# git describe output, or dev-<sha> with no version tags. It mounts the whole
# context, not just .git, so a zip download with no .git still builds and
# reports "dev". A git worktree's .git is a file that points outside the
# context, so it also reports "dev". The warning for that shows only in plain
# build output (--progress=plain). A blank or all-space ONTHESPOT_VERSION
# counts as unset.
FROM --platform=$BUILDPLATFORM alpine:3.25 AS version
RUN apk add --no-cache git
ARG ONTHESPOT_VERSION=
RUN --mount=type=bind,target=/src \
    g() { git -c safe.directory='*' -C /src "$@" 2>/dev/null; }; \
    v=$(printf '%s' "$ONTHESPOT_VERSION" | tr -d '[:space:]'); \
    if [ -z "$v" ] && [ -e /src/.git ]; then \
      v=$(g describe --tags --match 'v[0-9]*' --abbrev=7) \
        || { s=$(g rev-parse --short=7 HEAD) && v="dev-$s"; } \
        || echo "version: cannot read .git (worktree or submodule?); set ONTHESPOT_VERSION" >&2; \
    fi; \
    echo "${v:-dev}" > /version

# One runtime process serves both FastAPI and the compiled frontend.
FROM python:3.12-slim AS runtime

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY --from=denoland/deno:bin-2.9.5 /deno /usr/local/bin/deno
RUN chmod +x /usr/local/bin/deno

RUN groupadd -g 1000 appgroup && \
    useradd -u 1000 -g appgroup -m appusr

RUN chown -R appusr:appgroup /root

WORKDIR /app


COPY --from=api-builder /build/.venv /app/.venv
COPY --from=api-builder /build/src /app/app
COPY --from=ui-builder /ui/dist /app/ui/dist

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python \
    ONTHESPOTDIR=/root/.config/onthespot \
    ONTHESPOTCACHEDIR=/root/.config/onthespot/cache \
    ONTHESPOT_WEBUI_DIST=/app/ui/dist \
    PATH=/app/.venv/bin:$PATH \
    HOME=/root

# The entrypoint makes the data folders writable as root, then runs CMD as
# PUID:PGID (default 1000:1000). See docker/entrypoint.sh.
COPY --chmod=755 docker/entrypoint.sh /usr/local/bin/entrypoint.sh

EXPOSE 6767 6768

# The image has no curl, so the healthcheck asks the API with Python. It
# skips any proxy, so HTTP_PROXY in the container cannot send it elsewhere.
# With ONTHESPOT_API_TOKEN set it sends the token cookie, or the token gate
# would answer 401 and mark a working container unhealthy.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["/app/.venv/bin/python", "-c", "import os, urllib.request; t = os.environ.get('ONTHESPOT_API_TOKEN', '').strip(); r = urllib.request.Request('http://127.0.0.1:6767/system/rate-limit', headers={'Cookie': 'onthespot_token_6767=' + t} if t else {}); urllib.request.build_opener(urllib.request.ProxyHandler({})).open(r, timeout=4)"]

# CI passes the release tag, or git describe output for :edge, and the app
# reads that first. A local build leaves it blank, so the app reads the file
# the version stage wrote. Kept last so a new version or commit reuses every
# cached layer above.
ARG ONTHESPOT_VERSION=
ENV ONTHESPOT_VERSION=$ONTHESPOT_VERSION
COPY --from=version /version /app/app/onthespot/_build_version

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]

CMD ["/app/.venv/bin/python", "-m", "uvicorn", "onthespot.main:app", "--app-dir", "/app/app", "--host", "0.0.0.0", "--port", "6767"]
