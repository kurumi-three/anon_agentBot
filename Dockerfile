# ── Stage 1: Build React Web Workbench & Admin UI ─────────────────────────────
FROM node:22-alpine AS ui-builder
ARG NPM_REGISTRY=https://registry.npmjs.org
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
RUN npm config set registry "$NPM_REGISTRY" && npm ci
COPY ui/ ./
RUN npm run build

# ── Stage 2: Lightweight Headless Server Runtime (Zero PySide6 / Desktop GUI) ─
FROM python:3.12-slim AS runtime
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG APT_MIRROR=

ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_INDEX_URL=${PIP_INDEX_URL} \
    PERSONAI_DATA_DIR=/data/.personai

RUN if [ -n "$APT_MIRROR" ]; then \
        for f in /etc/apt/sources.list /etc/apt/sources.list.d/debian.sources; do \
            [ -f "$f" ] && sed -i "s|deb.debian.org|${APT_MIRROR}|g; s|security.debian.org|${APT_MIRROR}|g" "$f"; \
        done; \
    fi \
    && apt-get update && apt-get install -y --no-install-recommends \
        tzdata \
        ca-certificates \
        curl \
        tini \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime \
    && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1000 personai \
    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/sh personai

WORKDIR /app

# Install headless server dependencies only (skips ~450MB PySide6 desktop packages)
RUN pip install --no-cache-dir \
        "fastapi>=0.115,<1" \
        "uvicorn>=0.30" \
        "httpx>=0.27,<1" \
        "watchdog>=4.0" \
        "psutil>=5.9" \
        "websockets>=15,<17" \
        "pillow>=10.0" \
        "ddgs>=9.0" \
        "trafilatura>=2.0" \
        "pypdf>=5.0" \
        "faiss-cpu>=1.13,<2"

COPY pyproject.toml README.md main.py ./
COPY personai ./personai
COPY plugins ./plugins
COPY roles ./roles
COPY examples/plugins/task-status ./examples/plugins/task-status
COPY tools/official_plugins.py ./tools/official_plugins.py
COPY --from=ui-builder /ui/dist ./ui/dist

# Install package metadata & CLI scripts without pulling desktop GUI wheels,
# and bundle official plugins (e.g. QQ OneBot adapter) for 1-click Web install.
RUN pip install --no-cache-dir --no-deps . \
    && if [ -d plugins/bundled ]; then \
           mkdir -p build/official-plugins && cp plugins/bundled/*.zip build/official-plugins/; \
       else python tools/official_plugins.py --package build/official-plugins; fi \
    && python tools/official_plugins.py --verify-bundled \
    && mkdir -p /data/.personai /data/workspace \
    && chown -R personai:personai /app /data

# Drop root privileges at container startup while fixing ownership on upgraded /data volumes.
RUN printf '%s\n' \
    '#!/bin/sh' \
    'set -eu' \
    'if [ "$(id -u)" = "0" ]; then' \
    '    mkdir -p /data/.personai /data/workspace' \
    '    chown -R personai:personai /data' \
    '    exec setpriv --reuid=personai --regid=personai --init-groups "$@"' \
    'fi' \
    'exec "$@"' > /usr/local/bin/personai-entrypoint.sh \
    && chmod 0755 /usr/local/bin/personai-entrypoint.sh

VOLUME ["/data"]
EXPOSE 8765

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/personai-entrypoint.sh"]
CMD ["python", "main.py", "web", "--host", "0.0.0.0", "--port", "8765", "--allow-lan", "--no-open"]
