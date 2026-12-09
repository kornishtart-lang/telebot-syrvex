# Stage 1: Build dependencies
# VULN-6.8: builder stage may include curl + build tools; production stage must NOT
FROM python:3.11-slim-bookworm AS builder

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE 1
ENV PYTHONUNBUFFERED 1

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

# Stage 2: Final production image
# VULN-6.8: no curl in production stage — removed to shrink attack surface
FROM python:3.11-slim-bookworm

WORKDIR /app

# Install runtime dependencies — VULN-6.8: curl deliberately NOT installed
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    tini \
    && rm -rf /var/lib/apt/lists/*

# Copy installed dependencies from builder
COPY --from=builder /install /usr/local

# VULN-6.4: Create non-root user for security (system user, no shell, no home)
# [phase-0.T0.6] backupcmd group with fixed GID 2999 created in BOTH images
# (here and in ops/backup/Dockerfile). botuser is added to it so the bot can
# write trigger files to the backup_cmds volume that the backup sidecar
# (running as user `backup`, also in group 2999) can read+delete. This ends
# the ownership war where whichever container created a file first locked the
# other out (EACCES on the trigger-file protocol).
# UID 10001 is shared with the backup user so the bot can read owner-only
# (0600) backup artifacts from its read-only volume without group permissions.
RUN groupadd --system botuser \
    && groupadd --system --gid 2999 backupcmd \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin --gid botuser botuser \
    && usermod -aG backupcmd botuser \
    && mkdir -p /app \
    && chown -R botuser:botuser /app
USER botuser

# Copy project files
COPY --chown=botuser:botuser . .

# VULN-6.8: Healthcheck via Python stdlib (urllib) instead of curl — keeps production image curl-free
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request, sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=5).status == 200 else 1)" || exit 1

# tini كـ init process لمعالجة signals بشكل صحيح
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "main.py"]
