# Runbook: Backup GPG Keys — One-Time Provisioning [OPERATOR]

> Phase C / PLAN_V3 §Step C.4.3 · audience: the human operator on the VPS ·
> est. time: 10 minutes · done once per deployment (and re-done only if the
> key is compromised or rotated).

## Why a dedicated keypair

Every backup (DB tiers + Redis RDB) is GPG-encrypted to `BACKUP_GPG_RECIPIENT`
and detached-signed with `BACKUP_SIGNING_KEYID` **before** any upload (R11).
Restore-time verification refuses unsigned artifacts (fail-closed), so the
signing key must live where the sidecar can reach it — while NEVER entering
the repository or any release zip (`scripts/verify_release.sh` v2 refuses
`backup-keys/`, `*.gpg`, `*.asc`, `*.rdb` outright).

## Steps

```bash
# 1) Dedicated host directory (700 — root-only at creation time)
sudo mkdir -p /opt/bot/backup-keys
sudo chmod 700 /opt/bot/backup-keys

# 2) Generate the dedicated keypair INSIDE that homedir.
#    For the AUTOMATED signing key choose: (1) RSA and RSA, 4096 bits,
#    no expiry or a long one, and — the automation tradeoff — NO passphrase
#    (an empty passphrase). GPG asks for it twice; press Enter both times.
sudo gpg --homedir /opt/bot/backup-keys --full-generate-key

# 3) Note the key id (recipient) and the signing subkey id
sudo gpg --homedir /opt/bot/backup-keys --list-secret-keys --with-subkeys

# 4) Export the PUBLIC key and store the copy somewhere safe OFF the VPS
#    (password manager / cold storage) — it is what every future restore host
#    will need to verify and decrypt:
sudo gpg --homedir /opt/bot/backup-keys --armor --export <RECIPIENT_ID> \
    > backup_public_key.asc

# 5) Hand the directory to the sidecar's non-root user so the container can
#    read/write its keyring (docker-compose bind-mounts it at /gnupg):
#    discover the uid inside the image first:
cd /opt/bot && docker compose build backup
docker compose run --rm backup id          # note uid:gid, e.g. 100:100
sudo chown -R 100:100 /opt/bot/backup-keys
sudo chmod 700 /opt/bot/backup-keys        # owner-only, keep it tight

# 6) Wire the ids into .env (host paths — compose mounts them into the
#    sidecar at /gnupg and overrides BACKUP_GPG_HOME=/gnupg inside):
#      BACKUP_GPG_RECIPIENT=<RECIPIENT_ID>
#      BACKUP_SIGNING_KEYID=<SIGNING_SUBKEY_ID>
#      BACKUP_GPG_HOME=/opt/bot/backup-keys
sudo nano /opt/bot/.env
```

## Security tradeoffs (documented, accepted — ADR-0015 era)

- **Passphrase-less automated signing key.** Scheduled jobs cannot babysit a
  passphrase prompt. The mitigation is physical: the keyring directory is
  `700` and owned by the sidecar user only; the sidecar has no docker socket,
  a read-only scripts mount, and no other privilege (R12). Anyone who can
  `docker compose exec backup sh` can sign — that is the same trust domain as
  the backups themselves.
- **Encryption key ≠ signing key usage.** The recipient (encryption) key only
  needs its PUBLIC half on this host; the secret half lives in your offline
  copy. Losing `/opt/bot/backup-keys` entirely is recoverable by re-importing
  the public key — you only lose the ability to *sign* new backups until a new
  signing key is provisioned.
- **⚠️ NEVER** copy `/opt/bot/backup-keys` into the repo, a release zip, a
  backup channel, or a screenshot. `scripts/verify_release.sh` v2 exists
  precisely to refuse such accidents (`backup-keys/`, `*.gpg`, `*.asc`).

## Verification (agent-verifiable, R6)

```bash
# signed+encrypted artifact and no plaintext residue:
docker compose exec backup /ops/backup/backup.sh --tier manual
docker compose exec backup ls -l /backups | tail    # .gpg + .sig only, 600
# drill proves the round trip end-to-end (verifies sig BEFORE decrypt):
docker compose exec backup /ops/backup/restore_drill.sh
```

## Key escrow (PHASE_2 / STORAGE / P2.4) — the private half, protected

This runbook used to cover generating the key and exporting the PUBLIC half
only. Without an escrow of the PRIVATE half, losing the VPS loses every
restore — G1 becomes impossible. `docs/incidents/TEMPLATE.md` names the
three escrow locations; this is their implementation.

### What the escrow copy is

`ops/cloud/key_escrow.sh` exports the keypair (secret + public halves, one
armored blob) **symmetric-encrypted (AES256)** to:

1. the HOST copy — `/root/key-escrow/backup-key-<DEPLOYMENT_ID>.gpg`
   (configurable via `KEY_ESCROW_HINT`; this is the path doctor check
   `[11/12]` verifies), and
2. the CENTRAL vault — `central:<bucket>/<deployment-id>/vault/` (when
   `BACKUP_CENTRAL_ENABLED=true`; see
   `docs/runbooks/offsite-cloud.md` §10).

The provisioning kit runs this export at its `[escrow]` step automatically.
A third copy — offline, off-server — is the operator's to make from the
protected blob (the blob is inert without its passphrase, so copying it is
safe).

### The passphrase circularity (the recorded decision)

The keyring itself is batch/no-passphrase (the tradeoff above — the key
never leaves the VPS), so exporting it "as is" would be a secret with no
lock. The escrow copy is therefore protected by a passphrase that:

- is generated by the kit at provisioning time, and
- is printed **ONCE** on the deployment card — the operator stores it in a
  password manager **OFF the server** immediately.

It is never written to any file, log, or `.env`. Without it the escrow copy
cannot be opened — by design. Run standalone (key rotation, a stale-escrow
doctor warning), the script generates a fresh passphrase and prints it once
itself:

```bash
sudo bash ops/cloud/key_escrow.sh
```

### Doctor + freshness

Doctor check `[11/12]` verifies the escrow copy exists AND is fresh: its age
must be within `KEY_ESCROW_MAX_LAG_DAYS` (default 30) of the last successful
backup (`backup_state.json` → `last_success`). A stale escrow is a WARNING,
never a failure — a newly provisioned deployment is green after its first
export; re-exporting is cheap (`ops/cloud/key_escrow.sh`).

### Restoring FROM the escrow (the G1 flow)

On the operator's machine (never the bot VPS), after `rclone copy`-ing the
protected blob from the central vault (or reading the offline copy):

```bash
# 1. open the protected blob with the escrow passphrase → armored pair
gpg --batch --pinentry-mode loopback \
    --passphrase "<ESCROW PASSPHRASE from your password manager>" \
    --decrypt backup-key-<DEPLOYMENT_ID>.gpg > recovered-pair.asc

# 2. import the pair into a fresh keyring on the restore host
gpg --homedir /opt/bot/backup-keys --import recovered-pair.asc

# 3. verify sig then decrypt the backup artifact with this keyring
#    (restore.sh does sig-before-decrypt — R11)
bash ops/backup/restore.sh /tmp/g1/db_backup_<tier>_<ts>.sql.gz.gpg
```

Table/record counts must match the source; the raw transcript belongs in
`docs/launch-log.md` §G1.
