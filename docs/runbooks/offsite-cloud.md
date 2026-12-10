# Runbook: Off-Site Cloud Storage (S3 / R2 / B2 / MinIO)

> [V4 Phase C / ADR-0018] The authoritative off-site copy of every backup lives
> in an S3-compatible cloud store. Telegram is the immediate secondary + notify
> channel. This runbook covers bucket creation, least-privilege IAM, rotation,
> and the MinIO self-host alternative for CI.

## 1. Choose a provider

| Provider | Pros | Cons | Cost estimate (10 GB backups) |
|----------|------|------|-------------------------------|
| **Cloudflare R2** | No egress fees; S3-compatible; generous free tier | Newer ecosystem; smaller region selection | ~$0.015/GB·mo storage, $0 egress |
| **Backblaze B2** | Cheap; simple pricing; S3-compatible | Egress fees (1 free tier up to daily avg) | ~$0.006/GB·mo storage, egress ~$0.01/GB |
| **AWS S3** | Standard; deep archive options | Egress fees; more complex IAM | ~$0.023/GB·mo (Standard), egress ~$0.09/GB |
| **MinIO (self-host)** | Free; full S3 API; CI/test stand-in | You operate it; no durability guarantee | cost of the host |

**Recommendation**: Cloudflare R2 for production (no egress = cheap restores);
MinIO for CI/staging (Phase F's GitHub Actions workflow uses it as the test
stand-in).

## 2. Create the bucket

### Cloudflare R2
1. Dashboard → R2 Object Storage → Create bucket.
2. Name: `shopbot-backups` (or `<deployment-id>-backups` for fleet isolation).
3. Default location: automatic (or pick the region closest to your VPS).
4. DO NOT enable public access — the bucket is private.

### Backblaze B2
1. Account → Buckets → Create a bucket.
2. Name: `shopbot-backups`; Files in Bucket are: **Private**.
3. Note the `s3.<region>.backblazeb2.com` endpoint URL.

### AWS S3
1. S3 console → Create bucket.
2. Name: `shopbot-backups`; Region: closest to VPS.
3. Block all public access; default encryption: SSE-S3 (the GPG layer is the
   real encryption — SSE-S3 is defense in depth).

## 3. Create a least-privilege IAM key

The key must be able to read/write/delete **on the one prefix only** — never
on the whole bucket, never on other buckets, never list-all.

### Cloudflare R2
1. R2 → Manage API Tokens → Create API token.
2. Permissions: **Object Read & Write**.
3. Specify bucket: `shopbot-backups` (or the deployment's bucket).
4. The token gives you: Access Key ID, Secret Access Key, endpoint URL
   (`https://<account_id>.r2.cloudflarestorage.com`).

### Backblaze B2
1. Account → App Keys → Add a new Application Key.
2. Name: `shopbot-backup-sidecar`; Allow access to: **one bucket only**
   (`shopbot-backups`); Capabilities: `readFiles`, `writeFiles`, `deleteFiles`.
3. Note: keyID, applicationKey, endpoint.

### AWS S3
1. IAM → Users → Create user (`shopbot-backup-sidecar`).
2. Attach an inline policy scoped to the one prefix:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"],
      "Resource": "arn:aws:s3:::shopbot-backups/<deployment-id>/*"
    },
    {
      "Effect": "Allow",
      "Action": ["s3:ListBucket"],
      "Resource": "arn:aws:s3:::shopbot-backups",
      "Condition": {
        "StringLike": {"s3:prefix": ["<deployment-id>/*"]}
      }
    }
  ]
}
```

3. Create access key → note Access Key ID + Secret Access Key.

## 4. Configure the sidecar (env-only, no rclone.conf)

The remote materializes from `RCLONE_CONFIG_*` env vars (rclone-native
env-config mode). Set these in `.env` (NEVER commit the real `.env`):

```bash
BACKUP_CLOUD_ENABLED=true
BACKUP_CLOUD_REMOTE=offsite
# [phase-2.T2.3] isolation: the path ALWAYS carries this deployment's id —
# a shared path breaks the per-customer prefix policy above.
BACKUP_CLOUD_PATH=offsite:shopbot-backups/<deployment-id>/backups

# Cloudflare R2:
RCLONE_CONFIG_OFFSITE_TYPE=s3
RCLONE_CONFIG_OFFSITE_PROVIDER=Cloudflare
RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID=<your R2 access key>
RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY=<your R2 secret>
RCLONE_CONFIG_OFFSITE_ENDPOINT=https://<account_id>.r2.cloudflarestorage.com
RCLONE_CONFIG_OFFSITE_REGION=auto
```

For B2 / AWS S3 / MinIO, see the per-provider examples in `.env.example` and
`ops/ops.env.example`.

**R11-cloud invariant**: NO `rclone.conf` file with secrets ever lands on disk.
The env vars are passed to the sidecar via compose `env_file: .env`. Process
listings carry the remote NAME (`offsite:bucket/path`) but never the secret.

## 5. Verify

After `docker compose up -d backup`:

1. **Manual backup**: `docker exec telegram_shop_backup bash /ops/backup/backup.sh --tier daily`
   → check logs for `☁️ [V6] cloud upload ok` → check the bucket (R2/B2/S3
   console) for the `.sql.gz.gpg` + `.sig` objects under `backups/daily/`.
2. **cloud_state.json**: `docker exec telegram_shop_backup cat /backups/cloud_state.json`
   → should show `"last_upload_status":"ok"` and the tier entries with
   names/sizes/modtimes.
3. **Drill from cloud**: `docker exec telegram_shop_backup bash /ops/backup/restore_drill.sh --source cloud`
   → downloads the newest daily artifact from the cloud → verifies → restores
   into scratch → row-counts → drops scratch.
4. **Metrics**: `curl -H "X-Health-API-Key: <key>" http://localhost:8080/metrics |
   grep backup_cloud` → `backup_cloud_last_success_timestamp` > 0.
5. **Watchdog**: if cloud upload is stale > 25 h, the watchdog sends a `[WATCHDOG]
   Cloud off-site stale` alert to the admin channel.

## 6. Rotate the IAM key

Quarterly or on any suspicion of compromise:

1. Create a new IAM key (same least-privilege policy).
2. Update `.env`: replace `RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID` and
   `RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY`.
3. `docker compose up -d backup` (restart picks up the new env).
4. Run a manual backup → verify cloud upload ok.
5. Revoke the old IAM key.

## 7. Cost monitoring

- **R2**: dashboard shows storage + operations. Backups are write-once/read-rarely
  → Class A operations (writes) are the main cost driver; egress is free.
- **B2**: dashboard shows storage + download. The daily backup writes ~30
  objects/month; the weekly drill reads ~4 objects/month.
- **AWS S3**: CloudWatch → Billing. Set a billing alarm at 2× the expected monthly
  cost.

## 8. MinIO (CI / self-host alternative)

Phase F's GitHub Actions workflow uses MinIO as the cloud stand-in (same S3
API, throwaway creds, runs in the compose stack). For a self-hosted production
alternative:

1. Run MinIO in a container on a separate host (NOT the bot VPS — that defeats
   the off-site purpose).
2. Create a bucket `shopbot-backups` + an access key scoped to it.
3. Configure the sidecar with:
   ```
   RCLONE_CONFIG_OFFSITE_TYPE=s3
   RCLONE_CONFIG_OFFSITE_PROVIDER=Minio
   RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID=minio
   RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY=<your MinIO secret>
   RCLONE_CONFIG_OFFSITE_ENDPOINT=http://<minio-host>:9000
   RCLONE_CONFIG_OFFSITE_REGION=us-east-1
   ```
4. The rest of the chain (cloud_sync.sh, drill --source cloud, metrics,
   watchdog) works identically.

**Note**: self-hosted MinIO does NOT provide the durability guarantee of a
managed cloud store. Use it only when a managed store is not an option, and
replicate the MinIO volume to a separate physical host.

## 9. Disaster recovery (restore from cloud)

If the VPS is lost and you need to restore from the cloud on a new host:

1. Install the provisioning kit (Phase G: `ops/provision/new_deployment.sh`).
2. Provide the same GPG keypair (restore from the offline backup of
   `/opt/bot/backup-keys` — see `docs/runbooks/backup-gpg-keys.md`).
3. Provide the cloud IAM key (the same one in `.env`).
4. `rclone copy offsite:shopbot-backups/<deployment-id>/backups/daily/ /tmp/restore/ --include "db_backup_daily_*.sql.gz.gpg*" --max-age 48h`
5. `bash ops/backup/restore.sh /tmp/restore/db_backup_daily_<ts>.sql.gz.gpg`
   (signature verification BEFORE decrypt — R11; the `.sig` must be present).

This is exactly what `restore_drill.sh --source cloud` tests weekly — the DR
path is the drill path.

## 10. The central replication server (PHASE_2 / STORAGE — operator build)

A SECOND, operator-owned off-site copy on a self-hosted MinIO, on a server
you control. It is NOT a replacement for the managed cloud remote above — it
is an additional layer:

- `ops/cloud/central_sync.sh` — an hourly cron job (minute 0, offset 15 min
  after the :45 hourly backup tier) replicating the NEWEST **signed**
  `.sql.gz.gpg` + `.sig` to `central:<bucket>/<deployment-id>/backups/`.
  The G1 gate ("a backup restored from outside the server") restores FROM
  this copy.
- `ops/cloud/key_escrow.sh` — the key VAULT layer: the protected GPG keypair
  escrow lands at `central:<bucket>/<deployment-id>/vault/` (see
  `docs/runbooks/backup-gpg-keys.md` § escrow).

**Deliberate semantics (opposite of the authoritative offsite remote): a
central upload failure NEVER fails the local backup** — it surfaces in
`central_state.json` (secret-free) + the log + the cron exit code only.

### Building it (~2 hours, once)

1. **A separate server** (never the bot VPS — co-locating them defeats the
   purpose). Practical minimum: 1 vCPU / 1 GB RAM / 25 GB disk.
2. Docker + a MinIO container **with TLS** (Let's Encrypt or your own CA) —
   a plaintext endpoint outside the local network is refused (provisioning
   only accepts `https://` endpoints).
3. Bucket `shopbot-central` + **one access key PER deployment**, least
   privilege: read/write inside that deployment's prefix ONLY
   (`<deployment-id>/*`). Never a shared key that can see other deployments —
   isolation is enforced by the scoped key, not just by convention.
4. Firewall: ports 9000/9001 open to the bot VPS address(es) only.
5. Record the coordinates (they go to the provisioning flags — **never into
   the repo**): `CENTRAL_ENDPOINT` / `CENTRAL_AK` / `CENTRAL_SK` /
   `CENTRAL_BUCKET`.
6. Honesty note (same as §8): self-hosted MinIO has no managed-store
   durability guarantee. Replicate the MinIO volume to another host/provider
   — or consciously accept the risk.

### Wiring a deployment to it

At provisioning time (all four flags or none — omitting them DEFERS central;
the deployment card says so):

```bash
bash ops/provision/new_deployment.sh ... \
    --central-endpoint https://minio.example.com:9000 \
    --central-access-key  <per-deployment AK> \
    --central-secret-key  <per-deployment SK> \
    --central-bucket      shopbot-central
```

For an EXISTING deployment, set in `/opt/<id>/.env` (then re-run
`ops/cloud/key_escrow.sh` to push the vault copy):

```
BACKUP_CENTRAL_ENABLED=true
BACKUP_CENTRAL_REMOTE=central
BACKUP_CENTRAL_BUCKET=shopbot-central
RCLONE_CONFIG_CENTRAL_TYPE=s3
RCLONE_CONFIG_CENTRAL_PROVIDER=Minio
RCLONE_CONFIG_CENTRAL_ACCESS_KEY_ID=<per-deployment AK>
RCLONE_CONFIG_CENTRAL_SECRET_ACCESS_KEY=<per-deployment SK>
RCLONE_CONFIG_CENTRAL_ENDPOINT=https://minio.example.com:9000
RCLONE_CONFIG_CENTRAL_REGION=us-east-1
```

The `central` remote is ENV-ONLY (R-C3, same as `offsite`): no
`rclone.conf` with secrets ever lands on disk. Doctor check `[11/12]`
verifies the escrow copy (existence + freshness);
`central_state.json`'s `last_status` is what monitoring watches.

### Restoring from it (the G1 proof)

From the OPERATOR's machine (never the bot VPS):

```bash
rclone copy central:shopbot-central/<deployment-id>/backups/ /tmp/g1/ \
    --include "db_backup_*.sql.gz.gpg*" --max-age 48h
# signature verification BEFORE decrypt (R11), then decrypt with the
# ESCROW key (docs/runbooks/backup-gpg-keys.md § escrow), then:
bash ops/backup/restore.sh /tmp/g1/db_backup_<tier>_<ts>.sql.gz.gpg
```

Table/record counts must match the source — the raw transcript belongs in
`docs/launch-log.md` §G1.

---

**Related**: ADR-0018 (the decision), ADR-0015 (Telegram demoted to secondary),
`ops/cloud/cloud_sync.sh` (the uploader), `ops/backup/restore_drill.sh` (the
weekly cloud drill), `docs/runbooks/backup-gpg-keys.md` (GPG key management).
