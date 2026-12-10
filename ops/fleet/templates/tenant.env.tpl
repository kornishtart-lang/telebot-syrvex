# ops/fleet/templates/tenant.env.tpl — .env لزبون واحد — يُولَّد بواسطة botctl new
# لا تُكتب القيم يدوياً — botctl يولّد كل الأسرار (القاعدة 2 في MASTER_PLAN)
# الأسماء مطابقة لعقد البيئة ops/ops.env.example (V2 — أسماء حقيقية لا وهمية)

# === هوية الزبون ===
DEPLOYMENT_ID={TENANT_ID}
CUSTOMER_LABEL={CUSTOMER_LABEL}

# === البوت ===
BOT_TOKEN={BOT_TOKEN}
ADMIN_IDS={ADMIN_IDS}
ADMIN_REPORT_CHANNEL_ID={REPORT_CHANNEL_ID}
LOG_CHANNEL_ID={LOG_CHANNEL_ID}

# === قاعدة البيانات (يحددها compose overlay) ===
POSTGRES_HOST=postgres
POSTGRES_PORT=5432
POSTGRES_DB={PG_DATABASE}
POSTGRES_USER={PG_ROLE}
POSTGRES_PASSWORD={PG_PASSWORD}

# === Redis (فهرس منفصل لكل زبون) ===
REDIS_HOST=redis
REDIS_PORT=6379
REDIS_DB={REDIS_DB_INDEX}
REDIS_PASSWORD={PLATFORM_REDIS_PASSWORD}

# === التشفير (Fernet — يُولَّد لكل زبون) ===
ENCRYPTION_KEY={FERNET_KEY}

# === السحابة المركزية (أسماء rclone — عقد البيئة V2) ===
BACKUP_CLOUD_ENABLED=true
CLOUD_ENDPOINT={CENTRAL_ENDPOINT}
CLOUD_ACCESS_KEY_ID={CENTRAL_AK}
CLOUD_SECRET_ACCESS_KEY={CENTRAL_SK}
CLOUD_PATH={CLOUD_PATH}

# === خزينة المفاتيح ===
BACKUP_GPG_HOME=/gnupg
BACKUP_GPG_KEY_ID={GPG_KEY_ID}
BACKUP_CENTRAL_ENABLED=true
CENTRAL_ENDPOINT={CENTRAL_ENDPOINT}
CENTRAL_AK={CENTRAL_AK}
CENTRAL_SK={CENTRAL_SK}
CENTRAL_BUCKET={CENTRAL_BUCKET}

# === المراقبة ===
HEALTH_API_KEY={HEALTH_API_KEY}
PROMETHEUS_JOB_NAME=bot_{TENANT_ID}
# منفذ الصحة على المضيف (8080+فهرس Redis) — يستهلكه overlay وprometheus
# المركزي؛ داخل الحاوية يستمع البوت دائماً على 8080
HEALTH_PORT={HEALTH_PORT}

# === حدود الزبون ===
TENANT_MEMORY_LIMIT={MEMORY_LIMIT}
TENANT_PG_CONNECTION_LIMIT=10
TENANT_PG_STATEMENT_TIMEOUT=30000
