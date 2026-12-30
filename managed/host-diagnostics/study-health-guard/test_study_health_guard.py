import importlib.util
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

GUARD_PATH = pathlib.Path(__file__).with_name('study_health_guard.py')
spec = importlib.util.spec_from_file_location('study_health_guard', GUARD_PATH)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class StudyHealthGuardTests(unittest.TestCase):
    def _run_main(self, argv, *, violations=None, ntfc=(0.01, 10, None), cpu=None, policy=None, unattended=None, hib_ready=None, ac=1, batt=80, hr=None):
        violations = violations or []
        cpu = cpu or {'perfPct': 102.5, 'baseMHz': 3301.0, 'estMHz': 3383.5, 'utilPct': 10.0, 'tempC': 52.0}
        policy = policy if policy is not None else ([], {'hibernateEnabled': 1, 'dcLowLevel': 20, 'dcLowAction': 2, 'dcCritLevel': 12, 'dcCritAction': 2})
        unattended = unattended if unattended is not None else ([], {'forceDaemon': True, 'wantRunning': True, 'backendState': 'Running', 'online': True})
        hib_ready = hib_ready if hib_ready is not None else ([], {'pwrHibernateAllowed': True, 'hiberfilExists': True, 'shutdownPrivilegeOk': True, 'shutdownPrivilegeErr': 0})

        def fake_power_status(ref):
            st = ref._obj
            st.ACLineStatus = ac
            st.BatteryLifePercent = batt
            st.SystemStatusFlag = 0
            return 1

        stdout_chunks = []
        with mock.patch.object(sys, 'argv', ['study_health_guard.py'] + argv), \
             mock.patch.object(mod, 'check_msix_paths', return_value=(violations, [])), \
             mock.patch.object(mod, 'read_ntfc_pool', return_value=ntfc), \
             mock.patch.object(mod, 'read_cpu_clock_and_temp', return_value=cpu), \
             mock.patch.object(mod, 'check_battery_policy', return_value=policy), \
             mock.patch.object(mod, 'check_unattended_remote', return_value=unattended), \
             mock.patch.object(mod, 'check_hibernate_readiness', return_value=hib_ready), \
             mock.patch.object(mod, 'get_hr_handles', return_value=hr), \
             mock.patch.object(mod.k32, 'GetSystemPowerStatus', side_effect=fake_power_status), \
             mock.patch('builtins.print', side_effect=lambda s: stdout_chunks.append(s)):
            rc = 0
            try:
                mod.main()
            except SystemExit as exc:
                rc = int(exc.code or 0)
        return rc, json.loads(''.join(stdout_chunks))

    def test_healthy_passes_green(self):
        rc, rep = self._run_main(['--check'])
        self.assertEqual(rc, 0)
        self.assertTrue(rep['healthy'])
        self.assertEqual(rep['alerts'], [])

    def test_red_msix_junction_violation(self):
        bad = r'C:\Users\14224\AppData\Local\OpenAI\Codex'
        rc, rep = self._run_main(['--check'], violations=[bad])
        self.assertEqual(rc, 2)
        self.assertFalse(rep['healthy'])
        self.assertIn(f'MSIX_CODEX_REPARSE_POINT:{bad}', rep['alerts'])

    def test_red_ntfc_pool_high(self):
        rc, rep = self._run_main(['--check'], ntfc=(312.5, 999999, None))
        self.assertEqual(rc, 2)
        self.assertTrue(rep['ntfc']['alert'])
        self.assertTrue(any(a.startswith('NTFC_NONPAGED_POOL_HIGH:') for a in rep['alerts']))

    def test_red_prochot_391mhz_lock_and_no_false_positive_on_real_overheat(self):
        rc, rep = self._run_main(
            ['--check'],
            cpu={'perfPct': 11.85, 'baseMHz': 3301.0, 'estMHz': 391.2, 'utilPct': 10.8, 'tempC': 41.1},
            ac=1,
            batt=22,
        )
        self.assertEqual(rc, 2)
        self.assertTrue(rep['cpu']['prochotAlert'])
        self.assertTrue(any(a.startswith('CPU_PROCHOT_LOCK:') for a in rep['alerts']))

        rc_hot, rep_hot = self._run_main(
            ['--check'],
            cpu={'perfPct': 15.0, 'baseMHz': 3301.0, 'estMHz': 495.2, 'utilPct': 20.0, 'tempC': 92.0},
            ac=1,
            batt=80,
        )
        self.assertEqual(rc_hot, 0)
        self.assertFalse(rep_hot['cpu']['prochotAlert'])

    def test_red_battery_policy_drift_and_emergency_hibernate_dry_run(self):
        rc, rep = self._run_main(
            ['--check', '--enforce-battery-hibernate', '--dry-run-hibernate'],
            policy=(['HIBERNATE_DISABLED'], {'hibernateEnabled': 0}),
            ac=0,
            batt=12,
        )
        self.assertEqual(rc, 2)
        self.assertIn('BATTERY_POLICY_DRIFT:HIBERNATE_DISABLED', rep['alerts'])
        self.assertIn('LOW_BATTERY_ON_DC:12%<=15%', rep['alerts'])
        self.assertEqual(rep['batteryBackstopAction'], 'dry-run-would-hibernate')

    def test_red_tailscale_unattended_off(self):
        rc, rep = self._run_main(
            ['--check'],
            unattended=(['TAILSCALE_UNATTENDED_OFF:ForceDaemon=False'], {'forceDaemon': False}),
        )
        self.assertEqual(rc, 2)
        self.assertIn('UNATTENDED_REMOTE:TAILSCALE_UNATTENDED_OFF:ForceDaemon=False', rep['alerts'])

    def test_task_mode_writes_and_clears_alert_file(self):
        with tempfile.TemporaryDirectory() as td:
            rc1, _ = self._run_main(['--task', '--state-dir', td], violations=[r'C:\fake'])
            self.assertEqual(rc1, 0)
            self.assertTrue((pathlib.Path(td) / 'latest.json').is_file())
            self.assertTrue((pathlib.Path(td) / 'ALERT-STUDY-HEALTH.json').is_file())

            rc2, _ = self._run_main(['--task', '--state-dir', td])
            self.assertEqual(rc2, 0)
            self.assertTrue((pathlib.Path(td) / 'latest.json').is_file())
            self.assertFalse((pathlib.Path(td) / 'ALERT-STUDY-HEALTH.json').exists())

    def test_red_hibernate_not_ready_alert(self):
        rc, rep = self._run_main(
            ['--check'],
            hib_ready=(['SHUTDOWN_PRIVILEGE_FAILED:1314'], {'pwrHibernateAllowed': True, 'hiberfilExists': True, 'shutdownPrivilegeOk': False, 'shutdownPrivilegeErr': 1314}),
        )
        self.assertEqual(rc, 2)
        self.assertIn('HIBERNATE_NOT_READY:SHUTDOWN_PRIVILEGE_FAILED:1314', rep['alerts'])

    def test_emergency_hibernate_enables_privilege_and_falls_back_to_shutdown_h(self):
        # Case A: SetSuspendState succeeds after enabling SeShutdownPrivilege
        with mock.patch.object(mod, 'enable_shutdown_privilege', return_value=(True, 0, False)) as m_priv, \
             mock.patch.object(mod.powrprof, 'SetSuspendState', return_value=1) as m_susp, \
             mock.patch.object(mod.subprocess, 'run') as m_sub:
            res = mod.invoke_emergency_hibernate()
        self.assertTrue(m_priv.called)
        m_susp.assert_called_once_with(True, False, False)
        self.assertFalse(m_sub.called)
        self.assertEqual(res['method'], 'SetSuspendState')
        self.assertTrue(res['ok'])

        # Case B: SetSuspendState fails -> falls back to shutdown.exe /h
        fake_proc = mock.MagicMock(returncode=0)
        with mock.patch.object(mod, 'enable_shutdown_privilege', return_value=(True, 0, False)), \
             mock.patch.object(mod.powrprof, 'SetSuspendState', return_value=0), \
             mock.patch.object(mod.subprocess, 'run', return_value=fake_proc) as m_sub2:
            res2 = mod.invoke_emergency_hibernate()
        m_sub2.assert_called_once()
        self.assertEqual(m_sub2.call_args[0][0], ['shutdown.exe', '/h'])
        self.assertEqual(res2['method'], 'shutdown-h-fallback')
        self.assertTrue(res2['ok'])

    def test_unattended_auto_heal_enables_force_daemon(self):
        prefs_calls = iter([
            mock.MagicMock(returncode=0, stdout=b'{"ForceDaemon": false, "WantRunning": true}'),
            mock.MagicMock(returncode=0, stdout=b'{"ForceDaemon": true, "WantRunning": true}'),
        ])
        def fake_run(cmd, **kwargs):
            if cmd[:2] == ['sc', 'query']:
                return mock.MagicMock(returncode=0, stdout=b'STATE : 4 RUNNING')
            if cmd[1:3] == ['debug', 'prefs']:
                return next(prefs_calls)
            if cmd[1:3] == ['set', '--unattended']:
                return mock.MagicMock(returncode=0, stdout=b'')
            if cmd[1:3] == ['status', '--json']:
                return mock.MagicMock(returncode=0, stdout=b'{"BackendState":"Running","Self":{"Online":true}}')
            return mock.MagicMock(returncode=0, stdout=b'')

        with mock.patch.object(mod, 'read_reg_dword', return_value=2), \
             mock.patch.object(mod.subprocess, 'run', side_effect=fake_run) as m_run:
            issues, details = mod.check_unattended_remote(auto_heal=True)
        self.assertEqual(issues, [])
        self.assertTrue(details['forceDaemon'])
        self.assertTrue(details['unattendedHealed'])
        self.assertTrue(any(call[0][0][1:3] == ['set', '--unattended'] for call in m_run.call_args_list))


if __name__ == '__main__':
    unittest.main(verbosity=2)
