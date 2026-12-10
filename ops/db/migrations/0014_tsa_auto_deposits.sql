-- ═══════════════════════════════════════════════════════════════════════════
-- 0014_tsa_auto_deposits.sql — [PLAN_TSA v2.0 / PHASE_15 — 15-أ] أعمدة الدفع
-- التلقائي عبر TSA: تعريف المزوّد والمرجع الخارجي على pending_deposits + كود
-- آلي لطرق الدفع (payment_methods.code).
-- ═══════════════════════════════════════════════════════════════════════════
-- الفجوات: G-2 (لا مرجع خارجي) وG-3 (لا تمييز آلي) وG-6 (لا حماية ازدواج
-- ائتمان على مستوى القاعدة). الفهرس الفريد الجزئي على external_tx_id هو
-- خط الدفاع الأخير ضد الائتمان المزدوج تحت أي سباق (webhook × find_tx
-- × أدمن يدوي).
--
-- NO new ForeignKeys (عرف 0013 الخط 11 — أعمدة بيانات فقط). فهارس فقط
-- (يُرشَّح عليها): uq_...external_tx_id و idx_...track_id و uq_...code.
--
-- مُرآة في database/models.py — المرآة المجمدة ops/db/migrate_schema.py
-- + ops/tests/test_migrations.py تبقيهما متطابقين.
--
-- Idempotent (R-B3، نمط 0008/0009): IF NOT EXISTS — لا-op على تثبيتات
-- جديدة create_all يحمل الأعمدة أصلاً. الـ runner يملك المعاملات: لا
-- BEGIN/COMMIT هنا (ADR-0014).
-- ═══════════════════════════════════════════════════════════════════════════

-- pending_deposits — مزوّد الإيداع (tsa_sham | tsa_syriatel | tsa_crypto | manual)
ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS provider VARCHAR(32) NOT NULL DEFAULT 'manual';
-- المرجع الخارجي (رقم العملية / track_id الكريبتو) — UNIQUE جزئي: NULL للإيداعات غير المكتملة
ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS external_tx_id VARCHAR(128) NULL;
-- عملة الدفعة الفعلية من المزوّد (SYP | USD | EUR | USDT)
ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS currency VARCHAR(16) NULL;
-- المبلغ الخام كما عاد نصاً من المزوّد ("482500")
ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS raw_amount_text VARCHAR(32) NULL;
-- سعر الصرف المستخدم عند الائتمان (قيمة syp_per_usd نصاً — D13/C-3)
ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS fx_rate_used VARCHAR(32) NULL;
-- معرف التتبع الكريبتو من white-label (مفتاح بحث webhook الأساسي — D19)
ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS track_id VARCHAR(128) NULL;
-- عنوان الإيداع الكريبتو (إعادة عرضه للمستخدم ضمن الصلاحية دون نداء جديد — D4)
ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS crypto_address VARCHAR(128) NULL;
-- انتهاء صلاحية عنوان الكريبتو (tsa_crypto_expire يرفضه بعدها بمهلة 5 د)
ALTER TABLE pending_deposits ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ NULL;

-- الفهرس الفريد الجزئي — خط الدفاع الأخير ضد الائتمان المزدوج (D4/G-6):
-- لا صفّين مكتملين يحملان نفس المرجع الخارجي أبداً؛ NULL (غير المكتمل) مستثنى.
CREATE UNIQUE INDEX IF NOT EXISTS uq_pending_deposits_external_tx_id
    ON pending_deposits(external_tx_id) WHERE external_tx_id IS NOT NULL;
-- فهرس بحث webhook (track_id الأساسي — D19)
CREATE INDEX IF NOT EXISTS idx_pending_deposits_track_id
    ON pending_deposits(track_id) WHERE track_id IS NOT NULL;

-- payment_methods — الكود القابل للقراءة آلياً (sham_cash | syriatel_cash |
-- usdt | NULL=يدوي) — أساس توجيه deposit_step2 (D3)
ALTER TABLE payment_methods ADD COLUMN IF NOT EXISTS code VARCHAR(32) NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_payment_methods_code
    ON payment_methods(code) WHERE code IS NOT NULL;
