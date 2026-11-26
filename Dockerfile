# Stage 1: Build Python virtual environment
FROM python:3.12-slim-bookworm AS python-builder

WORKDIR /build
COPY requirements.txt .

RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

# Stage 2: Install Wrangler CLI with Node.js 22
FROM node:22-bookworm-slim AS wrangler-builder

RUN npm install -g wrangler@4 \
    && npm cache clean --force

# Stage 3: Minimal production runtime image
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:/usr/local/bin:${PATH}" \
    HOME="/home/vpnbot" \
    XDG_CONFIG_HOME="/home/vpnbot/.config"

# Install minimal system runtime libraries required by Node.js/Wrangler and TLS
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

# Copy Python virtualenv and Node.js + Wrangler runtime from builder stages
COPY --from=python-builder /opt/venv /opt/venv
COPY --from=wrangler-builder /usr/local/bin/node /usr/local/bin/node
COPY --from=wrangler-builder /usr/local/lib/node_modules/wrangler /usr/local/lib/node_modules/wrangler

RUN ln -s /usr/local/lib/node_modules/wrangler/bin/wrangler.js /usr/local/bin/wrangler \
    && node --version \
    && wrangler --version

# Create dedicated non-root service user (UID/GID 1000)
RUN groupadd --gid 1000 vpnbot \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin vpnbot

WORKDIR /app

# Copy application source code with non-root ownership
COPY --chown=vpnbot:vpnbot main.py config.py ./
COPY --chown=vpnbot:vpnbot bot ./bot
COPY --chown=vpnbot:vpnbot database ./database
COPY --chown=vpnbot:vpnbot services ./services
COPY --chown=vpnbot:vpnbot scripts ./scripts
COPY --chown=vpnbot:vpnbot dashboard ./dashboard

# Create writable runtime directories for SQLite, backups, and Wrangler
RUN mkdir -p /app/data /app/backups /app/cf_pages_dist /app/.wrangler \
             /home/vpnbot/.config/.wrangler \
    && chown -R vpnbot:vpnbot /app /home/vpnbot

USER vpnbot

CMD ["python", "main.py"]

