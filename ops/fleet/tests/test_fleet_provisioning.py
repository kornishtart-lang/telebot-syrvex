"""اختبار تجهيز زبون جديد (PHASE_5/D.3): role+DB+Redis+GPG+.env.

SQL التزويد يُولَّد من القالب الفعلي ويُنفَّذ على PG المحاكاة —
فالاختبار يثبت أن قالب pg-provision-tenant.sql.tpl نفسه يعمل
(idempotent)، لا بنية موازية مزيفة.
"""
from __future__ import annotations

import pytest
from botctl_lib import state, tenant


class TestProvisioning:
    def test_pg_provision_sql_is_valid(self):
        """SQL المولّد صالح ويحمل كل الضمانات المطلوبة."""
        sql = tenant.render_pg_provision(
            tenant_id='test',
            pg_database='shopbot_test',
            pg_role='tenant_test_user',
            pg_password='PASS123')
        assert 'CREATE ROLE tenant_test_user' in sql
        assert 'CREATE DATABASE shopbot_test' in sql
        assert 'CONNECTION LIMIT 10' in sql
        assert 'statement_timeout = 30000' in sql
        # Idempotent: DO $$ BEGIN IF NOT EXISTS pattern
        assert 'IF NOT EXISTS' in sql
        errors = tenant.validate_sql(sql)
        assert errors == [], f"أخطاء بنية SQL: {errors}"

    def test_pg_provision_idempotent(self, real_postgres):
        """تشغيل SQL مرتين لا يفشل — الثانية إشعار "already exists"."""
        sql = tenant.render_pg_provision(
            't1', 'shopbot_t1', 'tenant_t1_user', 'PASS')
        real_postgres.exec(sql)
        real_postgres.exec(sql)   # مرة ثانية — يجب ألا يفشل
        assert real_postgres.role_exists('tenant_t1_user')
        assert real_postgres.database_exists('shopbot_t1')

    def test_pg_provision_revokes_public_access(self, real_postgres):
        """قاعدة الزبون مغلقة أمام PUBLIC — دفاع في العمق."""
        sql = tenant.render_pg_provision(
            't2', 'shopbot_t2', 'tenant_t2_user', 'PASS')
        real_postgres.exec(sql)
        server = real_postgres.server
        assert server.databases['shopbot_t2']['public_access'] is False

    def test_redis_index_allocator_picks_smallest_free(self, fleet_state,
                                                       mock_backup):
        """المخصِّص يختار أصغر فهرس متاح دائماً، والتعليق لا يحرر الفهرس."""
        tenant.new(fleet_state, 'a', 'basic')   # يحجز 0
        tenant.new(fleet_state, 'b', 'basic')   # يحجز 1
        tenant.new(fleet_state, 'c', 'basic')   # يحجز 2
        tenant.deploy(fleet_state, 'b')
        tenant.suspend(fleet_state, 'b', grace_days=14)
        tenant.new(fleet_state, 'd', 'basic')
        # المعلَّق يبقى صاحب فهرسه (بياناته باقية) — d يأخذ 3
        assert fleet_state.get_tenant('d').redis_db_index == 3
        # بعد تدمير b فعلياً يتحرر فهرس 1 لمن يليه
        mock_backup.enable_final_verified()
        tenant.destroy(fleet_state, 'b',
                       confirm_token=tenant.make_destroy_token('b'))
        tenant.new(fleet_state, 'e', 'basic')
        assert fleet_state.get_tenant('e').redis_db_index == 1

    def test_redis_index_exhaustion_at_16(self, fleet_state):
        """امتلاء الفهارس الـ16 = رفض واضح لا صمت ولا تكرار."""
        for i in range(16):
            tenant.new(fleet_state, f'box-{i:02d}', 'basic')
        with pytest.raises(RuntimeError, match="No free Redis DB index"):
            tenant.new(fleet_state, 'box-overflow', 'basic')

    def test_gpg_key_pair_generated_per_tenant(self, fleet_state):
        """كل زبون له زوج مفاتيح GPG منفصل ومختلف."""
        tenant.new(fleet_state, 'k1', 'basic')
        tenant.new(fleet_state, 'k2', 'basic')
        k1 = fleet_state.get_tenant('k1').gpg_key_id
        k2 = fleet_state.get_tenant('k2').gpg_key_id
        assert k1 != k2
        assert len(k1) > 0 and len(k2) > 0

    def test_new_duplicate_id_rejected(self, fleet_state):
        """معرف مكرر = رفض فوري قبل أي أثر جانبي."""
        tenant.new(fleet_state, 'dup-check', 'basic')
        with pytest.raises(state.DuplicateTenant):
            tenant.new(fleet_state, 'dup-check', 'basic')

    def test_new_invalid_id_rejected(self, fleet_state):
        """معرف خارج النمط (أحرف كبيرة/رموز/طول) = رفض قبل التزويد."""
        for bad in ('Upper-Case', 'with space', '-leading', 'a' * 41,
                    'ok_id!', ''):
            with pytest.raises(tenant.ProvisionError):
                tenant.new(fleet_state, bad, 'basic')
        # لم يُنشأ شيء إطلاقاً
        assert fleet_state.tenants == []

    def test_new_rollback_on_gpg_failure(self, fleet_state):
        """فشل خطوة وسطى يتراجع عن كل ما قبلها (atomic)."""
        original_gen = fleet_state.backends['gpg'].gen_key

        def broken_gen(tenant_id):
            raise RuntimeError("gpg keygen فشل (محاكاة كارثة)")

        fleet_state.backends['gpg'].gen_key = broken_gen
        with pytest.raises(RuntimeError):
            tenant.new(fleet_state, 'rollback-1', 'basic')
        fleet_state.backends['gpg'].gen_key = original_gen
        # لا أثر ناجٍ: لا entry ولا role ولا DB
        assert fleet_state.get_tenant('rollback-1') is None
        pg = fleet_state.backends['pg_server']
        assert not pg.role_exists('tenant_rollback_1_user')
        assert not pg.database_exists('shopbot_rollback_1')

    def test_generated_env_contains_no_placeholder_secrets(
            self, fleet_state, mock_docker):
        """.env المولَّد: توكن placeholder إن لم يُمرر، لكن بقية الأسرار
        حقيقية مولَّدة (لا قيم ثابتة من قالب)."""
        tenant.new(fleet_state, 'env-check', 'basic',
                   bot_token='123456:REAL-TOKEN-ABC')
        env = tenant.parse_env_text(mock_docker.read_env('env-check'))
        assert env['BOT_TOKEN'] == '123456:REAL-TOKEN-ABC'
        assert env['DEPLOYMENT_ID'] == 'env-check'
        assert env['REDIS_DB'] == '0'
        assert len(env['ENCRYPTION_KEY']) > 20
        assert env['POSTGRES_DB'] == 'shopbot_env_check'
        # المولَّد بلا توكن = placeholder واضح (لا يُنشر به أبداً)
        tenant.new(fleet_state, 'env-check-2', 'basic')
        env2 = tenant.parse_env_text(mock_docker.read_env('env-check-2'))
        assert 'PLACEHOLDER' in env2['BOT_TOKEN']
