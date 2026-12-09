# ops/backup/Dockerfile — backup sidecar: pg_dump client + GPG + supercronic + rclone
# Phase C (PLAN_V3 §Step C.1 / PROMPT_PHASE_C STEP C.1).
# [V4 Phase B] relocated Dockerfile.backup → ops/backup/Dockerfile (git mv;
# comment paths only — the image itself is unchanged).
# [V4 Phase C / PLAN_V4 §Step C.1 / ADR-0018] rclone added (pinned) — the
# authoritative off-site target is now an S3-compatible remote configured
# from env vars only (RCLONE_CONFIG_OFFSITE_*); no rclone.conf with secrets
# ever lands on disk (R11-cloud extension). rclone ships in alpine:3.20
# community; version verified 2026-11-02 against
# https://pkgs.alpinelinux.org/package/v3.20/community/x86_64/rclone →
# 1.66.0-r5. Pinned to that exact build (R7: pinned, not :latest).
#
# Design: NO application code baked in — all logic arrives via the read-only
# ./ops/backup bind mount (see docker-compose.yml `backup` service). The image
# is only a toolbox: postgres client, GPG, curl (Telegram upload), rclone
# (cloud upload — Phase C), bash, and supercronic as the scheduler,
# supervised by tini (PID 1 reaping).
#
# Verified package paths on alpine:3.20 (dl-cdn.alpinelinux.org APKINDEX,
# checked 2026-10-31): tini → /sbin/tini, supercronic → /usr/bin/supercronic.
# The ENTRYPOINT below uses /usr/bin/tini and /usr/local/bin/supercronic per
# the contract, so the RUN creates compatibility symlinks for both.
#
# [Phase C deviation, logged in V3 execution log §C.1 (archived externally — see docs/history/README.md)] `redis` (redis-cli)
# added on top of the contract package list: ops/backup/cron/backup.crontab
# schedules ops/backup/redis_backup.sh (15 2 * * *), which requires redis-cli;
# without it the daily Redis dump would fail forever and page the admin
# channel at 02:15 nightly. alpine:3.20 `redis` ships /usr/bin/redis-cli.
FROM alpine:3.20
# [V4 Phase C] rclone pinned to 1.66.0-r5 (alpine:3.20 community, verified
# 2026-11-02). R7: pinned package version, never :latest.
# [phase-0.T0.6] backupcmd group with fixed GID 2999 created here and in the
# bot Dockerfile; the backup user is added to it. UID 10001 matches botuser so
# the bot can read owner-only backup artifacts from its read-only mount.
# /backup_cmds is owned by backup:backupcmd with mode 2770 (setgid bit).
RUN apk add --no-cache postgresql15-client gnupg curl bash supercronic tini redis rclone==1.66.0-r5 \
  && ln -sf /sbin/tini /usr/bin/tini \
  && ln -sf /usr/bin/supercronic /usr/local/bin/supercronic \
  && addgroup -S backup \
  && adduser -S -u 10001 -G backup backup \
  && addgroup -g 2999 -S backupcmd \
  && addgroup backup backupcmd \
  && mkdir -p /backups /backup_cmds /gnupg /ops/cloud /ops/backup /etc/cron.d \
  && chown -R backup:backup /backups \
  && chown backup:backup /gnupg \
  && chown backup:backupcmd /backup_cmds \
  && chmod 2770 /backup_cmds \
  && chmod 700 /gnupg
USER backup
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/supercronic", "-passthrough-logs", "/etc/cron.d/backup"]
