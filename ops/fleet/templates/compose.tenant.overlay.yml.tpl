# ops/fleet/templates/compose.tenant.overlay.yml.tpl
# Tenant overlay — يُولَّد بواسطة botctl deploy لكل زبون (القاعدة 2:
# لا كتابة يدوية إطلاقاً — botctl هو الواجهة الوحيدة)
# يُدمج فوق compose.platform.yml:
#   ops/fleet/fleet-compose.sh --tenant {TENANT_ID} <cmd>
# Variables: {TENANT_ID}, {PG_DATABASE}, {PG_ROLE}, {PG_PASSWORD}, {REDIS_DB_INDEX}, {BOT_TOKEN}, {ADMIN_IDS}, {REPORT_CHANNEL_ID}, {LOG_CHANNEL_ID}, {GPG_KEY_ID}, {MEMORY_LIMIT}, {CPUS_LIMIT}, {PIDS_LIMIT}, {BOT_VERSION}, {HEALTH_PORT}
# [PHASE_5] أسرار البوت (TOKEN/ADMIN/القنوات/مفتاح GPG) تعيش في
# tenants/{TENANT_ID}/.env (env_file أدناه) — القالب يعرف شكلها لكن قيمها
# لا تتكرر هنا إلا ما يحتاجه compose صراحة (PG/REDIS).
#
# [PHASE_7 pre-flight / V2] إصلاحات الصندوق الحقيقي:
#   - mem_limit/cpus/pids_limit بدل deploy.resources (خارج swarm تُتجاهل
#     بصمت — الحاوية كانت تُقرأ «محدودة» وليست كذلك؛ نفس إصلاح المنصة).
#   - healthcheck حقيقي على /health (docker ps يُظهر healthy بعد الإقلاع —
#     فحص 1 من فحوص الـ18). python موجود في صورة البوت، لا curl (VULN-6.8).
#   - منفذ الصحة منشور للمضيف: 8080+فهرس Redis لكل زبون (الريبlica داخل
#     الحاوية دائماً 8080 — البوت نفسه لا يتغير؛ الرئيسي النشر فقط).
#     Prometheus المركزي يكشط http://<box>:{HEALTH_PORT}/metrics بمفتاح
#     HEALTH_API_KEY للزبون (Bearer — G0fix6).

services:
  bot_{TENANT_ID}:
    image: shopbot/bot:{BOT_VERSION}   # صورة Docker مشتركة واحدة لكل البوتات
    container_name: bot_{TENANT_ID}
    restart: always
    env_file:
      - tenants/{TENANT_ID}/.env
    environment:
      POSTGRES_HOST: postgres
      POSTGRES_PORT: 5432
      POSTGRES_DB: {PG_DATABASE}
      POSTGRES_USER: {PG_ROLE}
      POSTGRES_PASSWORD: {PG_PASSWORD}
      REDIS_HOST: redis
      REDIS_PORT: 6379
      REDIS_DB: "{REDIS_DB_INDEX}"
    depends_on:
      postgres:
        condition: service_healthy
      redis:
        condition: service_healthy
    networks:
      - fleet_network
    # [V2] حدود non-swarm مفروضة فعلياً (كانت deploy.resources صامتة التجاهل)
    mem_limit: {MEMORY_LIMIT}
    cpus: '{CPUS_LIMIT}'
    pids_limit: {PIDS_LIMIT}
    # [V2] منفذ الصحة: المضيف 8080+فهرس الزبون → الحاوية 8080 دائماً
    ports:
      - "{HEALTH_PORT}:8080"
    healthcheck:
      test: ["CMD-SHELL", "python -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=5)\""]
      interval: 30s
      timeout: 10s
      retries: 3
      start_period: 40s
    volumes:
      - platform_backups:/backups:ro   # read-only — bot never writes backups
    mem_swappiness: 0
    logging:
      driver: json-file
      options:
        max-size: "5m"
        max-file: "2"
    # R12 least privilege — لا مقبس عامل الميناء إطلاقاً (لا sockets mounted)
