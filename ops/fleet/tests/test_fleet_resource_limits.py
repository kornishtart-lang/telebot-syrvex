"""اختبار حدود الموارد لكل زبون (PHASE_5/D.4a).

basic: 384M / 0.3 cpu / 80 pids / 10 اتصالات PG
pro:   768M / 0.6 cpu / 160 pids / 20 اتصالات PG
والحدود تُطبَّق فعلياً في الحاوية (overlay) وفي PG (CONNECTION LIMIT)
لا في fleet.yml فقط.
"""
from __future__ import annotations

import pytest
from botctl_lib import state, tenant


class TestResourceLimits:
    def test_memory_limit_384MB(self, fleet_state):
        tenant.new(fleet_state, 'lim1', 'basic')
        t = fleet_state.get_tenant('lim1')
        assert t.limits.memory == '384M'

    def test_basic_plan_full_limits(self, fleet_state):
        """الخطة basic كاملة: ذاكرة/cpu/pids/اتصالات/مهلة."""
        tenant.new(fleet_state, 'lim-basic', 'basic')
        lim = fleet_state.get_tenant('lim-basic').limits
        assert lim.memory == '384M'
        assert lim.cpus == '0.3'
        assert lim.pids == 80
        assert lim.pg_connection_limit == 10
        assert lim.pg_statement_timeout == 30000

    def test_pg_connection_limit_10(self, fleet_state):
        """CONNECTION LIMIT 10 يُكتب فعلياً في SQL التزويد."""
        tenant.new(fleet_state, 'lim2', 'basic')
        t = fleet_state.get_tenant('lim2')
        sql = tenant.render_pg_provision(
            'lim2', t.pg_database, t.pg_role, 'PASS',
            connection_limit=t.limits.pg_connection_limit,
            statement_timeout=t.limits.pg_statement_timeout)
        assert 'CONNECTION LIMIT 10' in sql

    def test_connection_limit_enforced_in_sim_pg(self, fleet_state):
        """الحد يُطبَّق فعلاً: role الزبون يحمل CONNECTION LIMIT من SQL."""
        tenant.new(fleet_state, 'lim-enf', 'basic')
        pg = fleet_state.backends['pg_server']
        assert pg.connlimit('tenant_lim_enf_user') == 10
        assert pg.statement_timeout('tenant_lim_enf_user') == 30000

    def test_pro_plan_doubles_limits(self, fleet_state):
        """plan=pro يرفع الذاكرة لـ 768M و connection limit لـ 20."""
        tenant.new(fleet_state, 'pro1', 'pro')
        t = fleet_state.get_tenant('pro1')
        assert t.limits.memory == '768M'
        assert t.limits.pg_connection_limit == 20
        assert t.limits.cpus == '0.6'
        assert t.limits.pids == 160

    def test_pro_plan_sql_carries_20(self, fleet_state):
        """SQL التزويد لزبون pro يحمل CONNECTION LIMIT 20 فعلياً."""
        tenant.new(fleet_state, 'pro-sql', 'pro')
        t = fleet_state.get_tenant('pro-sql')
        sql = tenant.render_pg_provision(
            'pro-sql', t.pg_database, t.pg_role, 'PASS',
            connection_limit=t.limits.pg_connection_limit,
            statement_timeout=t.limits.pg_statement_timeout)
        assert 'CONNECTION LIMIT 20' in sql
        pg = fleet_state.backends['pg_server']
        assert pg.connlimit('tenant_pro_sql_user') == 20

    def test_container_limits_enforced_after_deploy(self, fleet_state,
                                                    mock_docker):
        """deploy يطبّق حدود fleet.yml على الحاوية (قراءة من overlay)."""
        tenant.new(fleet_state, 'lim-dep', 'basic')
        tenant.deploy(fleet_state, 'lim-dep')
        limits = mock_docker.container_limits('bot_lim-dep')
        assert limits['memory'] == '384M'
        assert limits['cpus'] == '0.3'
        assert limits['pids'] == 80

    def test_negative_limits_rejected(self):
        """حدود سلبية/صفرية في fleet.yml = رفض عند التحقق."""
        from botctl_lib.state import Limits, Tenant
        st = state.State()
        t = Tenant(id='bad-limits')
        t.limits = Limits.from_dict(
            {'memory': '384M', 'cpus': '0.3', 'pids': -5,
             'pg_connection_limit': 10, 'pg_statement_timeout': 30000})
        st.tenants.append(t)
        with pytest.raises(state.FleetValidationError):
            st.validate()

    def test_bad_memory_format_rejected(self):
        """صيغة ذاكرة غير مفهومة (384MB / -1M) = رفض."""
        from botctl_lib.state import Limits, Tenant
        for bad_mem in ('384MB', '-1M', '384', 'M'):
            st = state.State()
            t = Tenant(id='bad-mem')
            t.limits = Limits.from_dict(
                {'memory': bad_mem, 'cpus': '0.3', 'pids': 80,
                 'pg_connection_limit': 10, 'pg_statement_timeout': 30000})
            st.tenants.append(t)
            with pytest.raises(state.FleetValidationError):
                st.validate()

    def test_no_docker_socket_in_overlay(self):
        """overlay المولَّد لا يحتوي أي مقبس docker (R12 أقل صلاحية)."""
        overlay = tenant.render_overlay({
            'TENANT_ID': 't', 'MEMORY_LIMIT': '384M', 'CPUS_LIMIT': '0.3',
            'PIDS_LIMIT': '80'})
        assert 'docker.sock' not in overlay
        assert '/var/run/docker' not in overlay

    def test_overlay_declares_depends_on_platform(self):
        """البوت ينتظر صحة postgres/redis قبل الإقلاع."""
        overlay = tenant.render_overlay({
            'TENANT_ID': 't', 'MEMORY_LIMIT': '384M', 'CPUS_LIMIT': '0.3',
            'PIDS_LIMIT': '80'})
        assert 'postgres:' in overlay and 'redis:' in overlay
        assert 'service_healthy' in overlay
