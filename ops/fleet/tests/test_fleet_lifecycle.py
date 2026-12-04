"""اختبار دورة حياة الزبون الكاملة (PHASE_5/D.2).

new → deploy → suspend → resume → destroy — كل انتقال حالة موثق،
وكل خطوة تترك أثراً في fleet.yml وفي سجل التدقيق، والتدمير محمي
بتوكن مطبوع + نسخة نهائية محققة (القاعدة المطلقة R2).
"""
from __future__ import annotations

import pytest
from botctl_lib import tenant


class TestLifecycle:
    def test_new_tenant_creates_pending_state(self, fleet_state):
        """new يضع الزبون في pending مع role/db وفهرس redis."""
        tenant.new(fleet_state, 'test-1', 'basic')
        t = fleet_state.get_tenant('test-1')
        assert t.state == 'pending'
        assert t.pg_role == 'tenant_test_1_user'
        assert t.pg_database == 'shopbot_test_1'
        assert t.redis_db_index == 0   # أول فهرس متاح
        assert t.gpg_key_id            # وُلِّد فعلياً

    def test_new_provisions_real_resources(self, fleet_state, mock_docker):
        """new ينشئ role+DB فعلياً ويكتب .env بتصريح 600."""
        tenant.new(fleet_state, 'prov-1', 'basic')
        pg = fleet_state.backends['pg_server']
        assert pg.role_exists('tenant_prov_1_user')
        assert pg.database_exists('shopbot_prov_1')
        assert mock_docker.env_file_exists('prov-1')
        import os
        mode = oct(os.stat(mock_docker.env_path('prov-1')).st_mode & 0o777)
        assert mode in ('0o600', '0600')

    def test_deploy_moves_to_active(self, fleet_state, mock_docker):
        """deploy يشغل الحاوية ويحول الحالة لـ active."""
        tenant.new(fleet_state, 'test-2', 'basic')
        tenant.deploy(fleet_state, 'test-2')
        t = fleet_state.get_tenant('test-2')
        assert t.state == 'active'
        assert mock_docker.container_running('bot_test-2')

    def test_suspend_stops_container_keeps_data(self, fleet_state, mock_docker):
        """suspend يوقف الحاوية لكن يحتفظ بـ .env و volume."""
        tenant.new(fleet_state, 'test-3', 'basic')
        tenant.deploy(fleet_state, 'test-3')
        tenant.suspend(fleet_state, 'test-3', grace_days=14)
        t = fleet_state.get_tenant('test-3')
        assert t.state == 'suspended'
        assert t.suspended_until                       # تاريخ انتهاء السماح
        assert not mock_docker.container_running('bot_test-3')
        assert mock_docker.volume_exists('test-3')
        assert mock_docker.env_file_exists('test-3')

    def test_resume_returns_to_active(self, fleet_state, mock_docker):
        """resume يشغل الحاوية ويعيد الحالة active ويمحو نهاية السماح."""
        tenant.new(fleet_state, 'test-3b', 'basic')
        tenant.deploy(fleet_state, 'test-3b')
        tenant.suspend(fleet_state, 'test-3b', grace_days=7)
        tenant.resume(fleet_state, 'test-3b')
        t = fleet_state.get_tenant('test-3b')
        assert t.state == 'active'
        assert t.suspended_until is None
        assert mock_docker.container_running('bot_test-3b')

    def test_destroy_requires_confirm_token(self, fleet_state):
        """destroy بدون confirm_token = فشل (exit 4 في CLI)."""
        tenant.new(fleet_state, 'test-4', 'basic')
        with pytest.raises(tenant.ConfirmRequired):
            tenant.destroy(fleet_state, 'test-4', confirm_token='')

    def test_destroy_with_wrong_token_fails(self, fleet_state):
        """destroy بـ confirm_token خاطئ = فشل."""
        tenant.new(fleet_state, 'test-5', 'basic')
        with pytest.raises(tenant.ConfirmRequired):
            tenant.destroy(fleet_state, 'test-5', confirm_token='WRONG')

    def test_destroy_without_final_backup_fails(self, fleet_state, mock_backup):
        """destroy بلا نسخة نهائية محققة = فشل (exit 3 في CLI)."""
        tenant.new(fleet_state, 'test-6', 'basic')
        tenant.deploy(fleet_state, 'test-6')
        mock_backup.disable()   # محاكاة: لا نسخة نهائية
        with pytest.raises(tenant.FinalBackupRequired):
            tenant.destroy(
                fleet_state, 'test-6',
                confirm_token=tenant.make_destroy_token('test-6'))

    def test_destroy_deletes_every_resource(self, fleet_state, mock_docker,
                                            mock_backup):
        """destroy يحذف: حاوية + env + volume + role/DB + keyring."""
        tenant.new(fleet_state, 'test-7', 'basic')
        tenant.deploy(fleet_state, 'test-7')
        token = tenant.make_destroy_token('test-7')
        tenant.destroy(fleet_state, 'test-7', confirm_token=token)
        pg = fleet_state.backends['pg_server']
        assert not pg.role_exists('tenant_test_7_user')
        assert not pg.database_exists('shopbot_test_7')
        assert not mock_docker.container_running('bot_test-7')
        assert not mock_docker.volume_exists('test-7')
        assert not mock_docker.env_file_exists('test-7')

    def test_full_lifecycle_new_deploy_suspend_resume_destroy(
            self, fleet_state, mock_docker, mock_backup):
        """الدورة الكاملة تنجح بترتيب صحيح مع سجل تاريخي."""
        tenant.new(fleet_state, 'test-full', 'basic')
        assert fleet_state.get_tenant('test-full').state == 'pending'
        tenant.deploy(fleet_state, 'test-full')
        assert fleet_state.get_tenant('test-full').state == 'active'
        tenant.suspend(fleet_state, 'test-full', grace_days=14)
        assert fleet_state.get_tenant('test-full').state == 'suspended'
        tenant.resume(fleet_state, 'test-full')
        assert fleet_state.get_tenant('test-full').state == 'active'
        mock_backup.enable_final_verified()
        tenant.destroy(
            fleet_state, 'test-full',
            confirm_token=tenant.make_destroy_token('test-full'))
        assert fleet_state.get_tenant('test-full') is None  # أزيل من fleet.yml
        # لكن السجل التاريخي باقٍ
        fleet_state.load_history()
        assert fleet_state.history_contains('test-full', 'destroyed')

    def test_lifecycle_writes_audit_trail(self, fleet_state, tmp_path):
        """كل خطوة دورة حياة تترك سطراً في سجل التدقيق — بلا أسرار."""
        tenant.new(fleet_state, 'audit-1', 'basic')
        tenant.deploy(fleet_state, 'audit-1')
        audit_file = tmp_path / 'docs' / 'incidents' / 'fleet-audit.log'
        assert audit_file.exists()
        lines = audit_file.read_text(encoding='utf-8').splitlines()
        assert any('action=new' in ln and 'result=ok' in ln for ln in lines)
        assert any('action=deploy' in ln for ln in lines)
        # R4: لا أسرار في السجل أبداً
        env_secrets = mock_docker_env_secrets(fleet_state, 'audit-1')
        for secret in env_secrets:
            assert secret not in '\n'.join(lines), "سر في سجل التدقيق!"


def mock_docker_env_secrets(fleet_state, tenant_id):
    """استخرج قيم .env الحساسة للتأكد أنها لا تظهر في أي سجل."""
    text = fleet_state.backends['docker'].read_env(tenant_id)
    secrets = []
    for line in text.splitlines():
        if '=' in line and not line.startswith('#'):
            key, _, value = line.partition('=')
            if (any(k in key for k in ('PASSWORD', 'TOKEN', 'KEY',
                                       'SECRET', 'FERNET'))
                    and len(value) > 8):
                secrets.append(value)
    return secrets
