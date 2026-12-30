"""Agent-host sysctl, udev, and Docker defaults (decision 0027, issue #213).

Every command is a stand-in. Nothing here calls sysctl, udevadm, or systemctl
on the machine running the tests.
"""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / 'scripts/groundwork-agent-host.py'
DOCTOR_SCRIPT = REPO / 'scripts/groundwork-doctor.py'
spec = importlib.util.spec_from_file_location('groundwork_agent_host', SCRIPT)
agent_host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent_host)

doctor_spec = importlib.util.spec_from_file_location('groundwork_doctor', DOCTOR_SCRIPT)
doctor = importlib.util.module_from_spec(doctor_spec)
doctor_spec.loader.exec_module(doctor)


class World:
    def __init__(self, root, home, with_docker=True, with_sysctl=True, with_systemd_sysctl=True):
        self.root = Path(root)
        self.home = str(home)
        self.calls = []
        self.docker_socket = 'disabled'
        self.docker_service = 'enabled'
        self.missing = set()
        self.fail = set()
        self.fail_commands = set()
        if with_sysctl:
            p = self.root / agent_host.TRUSTED_SYSCTL_BIN
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('#!/bin/sh\n', encoding='utf-8')
        if with_systemd_sysctl:
            p = self.root / agent_host.TRUSTED_SYSTEMD_SYSCTL_BIN
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('#!/bin/sh\n', encoding='utf-8')
        if with_docker:
            unit = self.root / 'usr/lib/systemd/system'
            unit.mkdir(parents=True, exist_ok=True)
            (unit / 'docker.service').write_text('[Unit]\n', encoding='utf-8')
            (unit / 'docker.socket').write_text('[Socket]\n', encoding='utf-8')

    def run(self, args, sudo=False, timeout=10):
        self.calls.append({'sudo': sudo, 'args': list(args), 'timeout': timeout})
        if args[0] in self.missing:
            raise FileNotFoundError(args[0])
        if args[0] in self.fail or tuple(args) in self.fail_commands:
            return agent_host.Result(1, '', f'{args[0]} failed')
        if len(args) == 7 and args[2] == '_write':
            rc = agent_host._run_write_command(args[3:])
            return agent_host.Result(rc, '', '' if rc == 0 else 'write failed')
        if args[:2] == ['systemctl', 'is-enabled']:
            unit = args[2]
            state = self.docker_socket if unit == 'docker.socket' else self.docker_service
            if state in ('enabled', 'enabled-runtime', 'static', 'indirect'):
                return agent_host.Result(0, state + '\n')
            if state == 'timed-out':
                return agent_host.Result(124, '', 'timed out')
            return agent_host.Result(1, state + '\n')
        if args == ['systemctl', 'enable', '--now', 'docker.socket']:
            self.docker_socket = 'enabled'
            return agent_host.Result(0, '')
        if args == ['systemctl', 'disable', 'docker.service']:
            self.docker_service = 'disabled'
            return agent_host.Result(0, '')
        if args[:2] == ['/usr/bin/sysctl', '--load']:
            return agent_host.Result(0, '')
        if args[0] == '/usr/lib/systemd/systemd-sysctl':
            return agent_host.Result(0, '')
        if args == ['udevadm', 'control', '--reload']:
            return agent_host.Result(0, '')
        raise AssertionError(f'unexpected command: {args!r}')

    def machine(self, allow_live=False, extra_env=None):
        env = {'HOME': self.home, 'PATH': '/nonexistent'}
        if extra_env:
            env.update(extra_env)
        return agent_host.Machine(env, self.root, self.run, allow_live=allow_live)


class AgentHostTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'root'
        self.home = Path(self.temp.name) / 'home'
        self.root.mkdir()
        self.home.mkdir()

    def _seed_managed_files(self):
        for rel, tmpl in (
            (agent_host.SYSCTL_RELATIVE, agent_host.SYSCTL_TEMPLATE),
            (agent_host.USB_BDI_RELATIVE, agent_host.USB_BDI_TEMPLATE),
            (agent_host.NVME_SCHED_RELATIVE, agent_host.NVME_SCHED_TEMPLATE),
        ):
            dest = self.root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(tmpl.read_text(encoding='utf-8'), encoding='utf-8')
            dest.chmod(0o644)

    def test_template_sort_order_and_hardware_scoping(self):
        # Lexicographic sort order: Omarchy NVMe writeback < Groundwork < zz-* drop-ins.
        self.assertLess('99-zz-omarchy-mac-nvme-writeback.conf', agent_host.SYSCTL_NAME)
        self.assertLess('99-omarchy-sysctl.conf', agent_host.SYSCTL_NAME)
        self.assertLess(agent_host.SYSCTL_NAME, 'zz-omarchy-low-memory.conf')
        self.assertLess(agent_host.SYSCTL_NAME, 'zz-user-override.conf')

        sysctl_text = agent_host.SYSCTL_TEMPLATE.read_text(encoding='utf-8')
        self.assertTrue(sysctl_text.startswith(agent_host.MARKER + '\n'))
        self.assertIn('vm.dirty_background_bytes = 67108864', sysctl_text)
        self.assertIn('vm.dirty_bytes = 268435456', sysctl_text)
        self.assertIn('vm.vfs_cache_pressure = 50', sysctl_text)

        usb_text = agent_host.USB_BDI_TEMPLATE.read_text(encoding='utf-8')
        self.assertTrue(usb_text.startswith(agent_host.MARKER + '\n'))
        self.assertIn('SUBSYSTEMS=="usb"', usb_text)
        self.assertIn('TEST=="bdi/max_bytes", ATTR{bdi/max_bytes}="67108864"', usb_text)
        self.assertIn('TEST=="bdi/strict_limit", ATTR{bdi/strict_limit}="1"', usb_text)

        nvme_text = agent_host.NVME_SCHED_TEMPLATE.read_text(encoding='utf-8')
        nvme_rules = '\n'.join(
            line for line in nvme_text.splitlines() if line.strip() and not line.lstrip().startswith('#')
        )
        self.assertTrue(nvme_text.startswith(agent_host.MARKER + '\n'))
        self.assertNotIn('DRIVERS!="nvme-apple"', nvme_rules)
        self.assertIn('DRIVERS=="nvme-apple", GOTO="groundwork_nvme_scheduler_end"', nvme_rules)
        self.assertIn('TEST=="queue/scheduler", ATTR{queue/scheduler}="none"', nvme_rules)
        self.assertIn('LABEL="groundwork_nvme_scheduler_end"', nvme_rules)

    def test_needed_and_apply_idempotent_zero_sudo_on_second_run(self):
        world = World(self.root, self.home, with_docker=True)
        machine = world.machine()

        self.assertTrue(agent_host.needs_privilege(machine))
        world.calls.clear()

        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = agent_host.apply_agent_host(machine)
        self.assertEqual(status, 0, stderr.getvalue())

        # Verify files written and permissions 0644.
        for rel, tmpl in (
            (agent_host.SYSCTL_RELATIVE, agent_host.SYSCTL_TEMPLATE),
            (agent_host.USB_BDI_RELATIVE, agent_host.USB_BDI_TEMPLATE),
            (agent_host.NVME_SCHED_RELATIVE, agent_host.NVME_SCHED_TEMPLATE),
        ):
            dest = self.root / rel
            self.assertEqual(dest.read_text(encoding='utf-8'), tmpl.read_text(encoding='utf-8'))
            self.assertEqual(dest.stat().st_mode & 0o777, 0o644)

        daemon_path = self.root / agent_host.DOCKER_DAEMON_RELATIVE
        daemon = json.loads(daemon_path.read_text(encoding='utf-8'))
        self.assertEqual(daemon, {'log-driver': 'json-file', 'log-opts': {'max-size': '20m', 'max-file': '3'}})
        self.assertEqual(daemon_path.stat().st_mode & 0o777, 0o644)

        # Verify systemctl disable docker.service NEVER uses --now and NEVER calls stop.
        sudo_args = [c['args'] for c in world.calls if c['sudo']]
        self.assertIn(['systemctl', 'enable', '--now', 'docker.socket'], sudo_args)
        self.assertIn(['systemctl', 'disable', 'docker.service'], sudo_args)
        self.assertIn(['udevadm', 'control', '--reload'], sudo_args)
        self.assertIn(['/usr/bin/sysctl', '--load', str(self.root / agent_host.SYSCTL_RELATIVE)], sudo_args)
        for cmd in sudo_args:
            self.assertNotIn('stop', cmd)
            if cmd[:2] == ['systemctl', 'disable']:
                self.assertNotIn('--now', cmd)

        # Second run: needed is False and apply runs zero sudo commands.
        world.calls.clear()
        self.assertFalse(agent_host.needs_privilege(machine))
        world.calls.clear()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(agent_host.apply_agent_host(machine), 0)
        self.assertEqual([c for c in world.calls if c['sudo']], [])

        report, failed = agent_host.format_report(agent_host.gather(machine), brief=False)
        self.assertFalse(failed)
        self.assertIn('Agent-host sysctl: ok', report)
        self.assertIn('Agent-host udev: ok (USB BDI capped at 64 MiB (strict_limit=1)', report)
        self.assertIn('Agent-host Docker: ok (lazy docker.socket activation; log rotation configured in /etc/docker/daemon.json)', report)
        self.assertEqual(agent_host.format_report(agent_host.gather(machine), brief=True), ('', False))

    def test_preserves_omarchy_docker_daemon_json_byte_for_byte(self):
        world = World(self.root, self.home, with_docker=True)
        world.docker_socket = 'enabled'
        world.docker_service = 'disabled'
        omarchy_raw = '{\n  "log-driver": "json-file",\n  "log-opts": {\n    "max-size": "10m",\n    "max-file": "5"\n  },\n  "dns": ["172.17.0.1"],\n  "bip": "172.17.0.1/16"\n}\n'
        daemon_path = self.root / agent_host.DOCKER_DAEMON_RELATIVE
        daemon_path.parent.mkdir(parents=True, exist_ok=True)
        daemon_path.write_text(omarchy_raw, encoding='utf-8')
        self._seed_managed_files()

        machine = world.machine()
        self.assertFalse(agent_host.needs_privilege(machine))
        self.assertEqual(agent_host.apply_agent_host(machine), 0)
        self.assertEqual(daemon_path.read_text(encoding='utf-8'), omarchy_raw)

        report, failed = agent_host.format_report(agent_host.gather(machine), brief=False)
        self.assertFalse(failed)
        self.assertIn('log rotation configured in /etc/docker/daemon.json', report)

    def test_merges_log_opts_into_existing_logless_0600_daemon_json_preserving_mode(self):
        world = World(self.root, self.home, with_docker=True)
        world.docker_socket = 'enabled'
        world.docker_service = 'disabled'
        daemon_path = self.root / agent_host.DOCKER_DAEMON_RELATIVE
        daemon_path.parent.mkdir(parents=True, exist_ok=True)
        daemon_path.write_text(json.dumps({'dns': ['1.1.1.1'], 'bip': '172.17.0.1/16'}) + '\n', encoding='utf-8')
        daemon_path.chmod(0o600)
        self._seed_managed_files()

        machine = world.machine()
        self.assertTrue(agent_host.needs_privilege(machine))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(agent_host.apply_agent_host(machine), 0)
        merged = json.loads(daemon_path.read_text(encoding='utf-8'))
        self.assertEqual(merged['dns'], ['1.1.1.1'])
        self.assertEqual(merged['bip'], '172.17.0.1/16')
        self.assertEqual(merged['log-driver'], 'json-file')
        self.assertEqual(merged['log-opts'], {'max-size': '20m', 'max-file': '3'})
        self.assertEqual(daemon_path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(agent_host.needs_privilege(machine))

    def test_refuses_malformed_and_symlink_daemon_json(self):
        world = World(self.root, self.home, with_docker=True)
        world.docker_socket = 'enabled'
        world.docker_service = 'disabled'
        self._seed_managed_files()

        daemon_path = self.root / agent_host.DOCKER_DAEMON_RELATIVE
        daemon_path.parent.mkdir(parents=True, exist_ok=True)
        daemon_path.write_text('{not json\n', encoding='utf-8')
        machine = world.machine()
        self.assertFalse(agent_host.needs_privilege(machine))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(agent_host.apply_agent_host(machine), 1)
        self.assertEqual(daemon_path.read_text(encoding='utf-8'), '{not json\n')
        text, failed = agent_host.format_report(agent_host.gather(machine))
        self.assertTrue(failed)
        self.assertIn('not a valid JSON object', text)

        # Symlink at leaf fails closed.
        target = self.root / 'other.json'
        target.write_text('{}\n', encoding='utf-8')
        daemon_path.unlink()
        daemon_path.symlink_to(target)
        self.assertFalse(agent_host.needs_privilege(machine))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(agent_host.apply_agent_host(machine), 1)
        self.assertEqual(target.read_text(encoding='utf-8'), '{}\n')
        text, failed = agent_host.format_report(agent_host.gather(machine))
        self.assertTrue(failed)
        self.assertIn('is a symlink', text)

    def test_symlinked_parent_directories_fail_closed(self):
        world = World(self.root, self.home, with_docker=True)
        world.docker_socket = 'enabled'
        world.docker_service = 'disabled'

        real_dir = self.root / 'elsewhere'
        real_dir.mkdir(parents=True)
        etc = self.root / 'etc'
        etc.mkdir(parents=True)
        (etc / 'sysctl.d').symlink_to(real_dir)
        (etc / 'udev').symlink_to(real_dir)
        (etc / 'docker').symlink_to(real_dir)

        machine = world.machine()
        state = agent_host.gather(machine)
        self.assertEqual(state['sysctl'], 'symlink')
        self.assertEqual(state['usb_bdi'], 'symlink')
        self.assertEqual(state['nvme_sched'], 'symlink')
        self.assertEqual(state['docker_daemon'], 'symlink')
        self.assertFalse(agent_host.needs_privilege(machine))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(agent_host.apply_agent_host(machine), 1)
        # Direct atomic_write_under_root also refuses symlinked parent dirs.
        with self.assertRaises(OSError):
            agent_host.atomic_write_under_root(self.root, agent_host.SYSCTL_RELATIVE, 'x\n')
        self.assertEqual(list(real_dir.iterdir()), [])

    def test_unsearchable_etc_docker_returns_unreadable_and_never_clobbers(self):
        world = World(self.root, self.home, with_docker=True)
        world.docker_socket = 'enabled'
        world.docker_service = 'disabled'
        self._seed_managed_files()

        docker_dir = self.root / 'etc/docker'
        docker_dir.mkdir(parents=True)
        daemon_path = docker_dir / 'daemon.json'
        daemon_path.write_text('{"dns": ["1.1.1.1"]}\n', encoding='utf-8')

        # Simulate a root-owned 0700 /etc/docker where lstat on daemon.json raises EACCES.
        real_lstat = os.lstat

        def eacces_on_daemon(path, *args, **kwargs):
            if Path(path) == daemon_path:
                raise PermissionError(13, 'Permission denied', str(path))
            return real_lstat(path, *args, **kwargs)

        machine = world.machine()
        with mock.patch.object(agent_host.os, 'lstat', side_effect=eacces_on_daemon):
            self.assertEqual(agent_host.docker_daemon_json_state(machine), 'unreadable')
            self.assertFalse(agent_host.needs_privilege(machine))
            report, failed = agent_host.format_report(agent_host.gather(machine))
            self.assertFalse(failed)
            self.assertIn('unreadable without root', report)
            res = agent_host.install_docker_daemon_json(machine)
            self.assertEqual(res.returncode, 1)
        self.assertEqual(daemon_path.read_text(encoding='utf-8'), '{"dns": ["1.1.1.1"]}\n')

    def test_docker_socket_failure_gates_disabling_docker_service(self):
        world = World(self.root, self.home, with_docker=True)
        world.fail_commands.add(('systemctl', 'enable', '--now', 'docker.socket'))
        self._seed_managed_files()
        daemon_path = self.root / agent_host.DOCKER_DAEMON_RELATIVE
        daemon_path.parent.mkdir(parents=True, exist_ok=True)
        daemon_path.write_text(json.dumps({'log-driver': 'json-file'}) + '\n', encoding='utf-8')

        machine = world.machine()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            status = agent_host.apply_agent_host(machine)
        self.assertEqual(status, 1)
        self.assertIn('Leaving docker.service enabled because docker.socket could not be enabled', stderr.getvalue())
        self.assertEqual(world.docker_service, 'enabled')
        sudo_args = [c['args'] for c in world.calls if c['sudo']]
        self.assertNotIn(['systemctl', 'disable', 'docker.service'], sudo_args)

    def test_docker_skipped_when_not_installed_and_respects_masked_or_custom_unit(self):
        # Not installed -> skipped cleanly.
        world = World(self.root, self.home, with_docker=False)
        self._seed_managed_files()
        machine = world.machine()
        self.assertFalse(agent_host.needs_privilege(machine))
        report, failed = agent_host.format_report(agent_host.gather(machine))
        self.assertFalse(failed)
        self.assertIn('docker not installed; skipped', report)

        # Masked docker.service -> left untouched.
        world2 = World(self.root, self.home, with_docker=True)
        world2.docker_service = 'masked'
        world2.docker_socket = 'disabled'
        daemon_path = self.root / agent_host.DOCKER_DAEMON_RELATIVE
        daemon_path.parent.mkdir(parents=True, exist_ok=True)
        daemon_path.write_text(json.dumps({'log-driver': 'json-file'}) + '\n', encoding='utf-8')
        m2 = world2.machine()
        self.assertFalse(agent_host.needs_privilege(m2))
        report, failed = agent_host.format_report(agent_host.gather(m2))
        self.assertFalse(failed)
        self.assertIn('masked docker unit preserved', report)

        # Custom /etc/systemd/system/docker.service -> left untouched.
        world3 = World(self.root, self.home, with_docker=True)
        custom = self.root / agent_host.DOCKER_CUSTOM_SERVICE_RELATIVE
        custom.parent.mkdir(parents=True, exist_ok=True)
        custom.write_text('[Service]\nExecStart=/usr/bin/dockerd --custom\n', encoding='utf-8')
        m3 = world3.machine()
        self.assertFalse(agent_host.needs_privilege(m3))
        report, failed = agent_host.format_report(agent_host.gather(m3))
        self.assertFalse(failed)
        self.assertIn('custom /etc/systemd/system/docker.service preserved', report)

    def test_preserves_user_sysctl_and_udev_overrides_ratio_keys_and_unsafe_precedence(self):
        world = World(self.root, self.home, with_docker=False)
        sysctl_dest = self.root / agent_host.SYSCTL_RELATIVE
        sysctl_dest.parent.mkdir(parents=True, exist_ok=True)
        sysctl_dest.write_text('# Custom user tuning\nvm.dirty_bytes = 134217728\n', encoding='utf-8')

        usb_dest = self.root / agent_host.USB_BDI_RELATIVE
        usb_dest.parent.mkdir(parents=True, exist_ok=True)
        usb_dest.write_text('# Custom user USB rule\n', encoding='utf-8')

        nvme_dest = self.root / agent_host.NVME_SCHED_RELATIVE
        nvme_dest.write_text('# Custom user NVMe rule\n', encoding='utf-8')

        machine = world.machine()
        self.assertFalse(agent_host.needs_privilege(machine))
        self.assertEqual(agent_host.apply_agent_host(machine), 0)
        self.assertIn('Custom user tuning', sysctl_dest.read_text(encoding='utf-8'))
        report, failed = agent_host.format_report(agent_host.gather(machine))
        self.assertFalse(failed)
        self.assertIn('user override preserved', report)

        # Later non-Omarchy drop-in setting vm/dirty_ratio (slash syntax) counts as user override.
        sysctl_dest.unlink()
        later = self.root / 'etc/sysctl.d/zz-custom-vm.conf'
        later.write_text('vm/dirty_ratio = 20\n', encoding='utf-8')
        self.assertFalse(agent_host.needs_privilege(machine))
        report, failed = agent_host.format_report(agent_host.gather(machine))
        self.assertFalse(failed)
        self.assertIn('zz-custom-vm.conf', report)

        # An unsafe (world-writable) Groundwork-managed file still reports 'unsafe' even with a later drop-in.
        sysctl_dest.write_text(agent_host.SYSCTL_TEMPLATE.read_text(encoding='utf-8'), encoding='utf-8')
        sysctl_dest.chmod(0o666)
        self.assertEqual(agent_host.sysctl_state(machine), ('unsafe', None))
        sysctl_dest.unlink()
        later.unlink()

        # Omarchy's zz-omarchy-low-memory.conf (vm.swappiness) does NOT count as a user override.
        omarchy_dropin = self.root / 'etc/sysctl.d/zz-omarchy-low-memory.conf'
        omarchy_dropin.write_text('vm.swappiness = 100\n', encoding='utf-8')
        self.assertTrue(agent_host.needs_privilege(machine))

        # Symlink at target fails closed.
        target = self.root / 'target.conf'
        target.write_text('keep\n', encoding='utf-8')
        sysctl_dest.symlink_to(target)
        self.assertFalse(agent_host.needs_privilege(machine))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(agent_host.apply_agent_host(machine), 1)
        self.assertEqual(target.read_text(encoding='utf-8'), 'keep\n')

    def test_sysctl_uses_fixed_trusted_paths_with_systemd_sysctl_fallback(self):
        world = World(self.root, self.home, with_docker=False, with_sysctl=False, with_systemd_sysctl=True)
        machine = world.machine()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(agent_host.apply_agent_host(machine), 0)
        sudo_args = [c['args'] for c in world.calls if c['sudo']]
        self.assertIn(['/usr/lib/systemd/systemd-sysctl', str(self.root / agent_host.SYSCTL_RELATIVE)], sudo_args)

        # Neither trusted binary present fails cleanly without PATH lookup.
        world2 = World(self.root / 'nobin', self.home, with_docker=False, with_sysctl=False, with_systemd_sysctl=False)
        (self.root / 'nobin').mkdir(parents=True, exist_ok=True)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(agent_host.apply_agent_host(world2.machine()), 1)

    def test_opt_out_disables_needed_and_apply_directly_and_rejects_symlinked_config(self):
        world = World(self.root, self.home, with_docker=True)
        cfg = self.home / '.config/groundwork/omarchy.json'
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps({'schema': 1, 'agent_tuning': False}) + '\n', encoding='utf-8')
        extra = {'XDG_CONFIG_HOME': str(self.home / '.config')}
        machine = world.machine(extra_env=extra)

        self.assertFalse(agent_host.needs_privilege(machine))
        self.assertEqual(agent_host.apply_agent_host(machine), 0)
        self.assertEqual(world.calls, [])

        # Symlinked omarchy.json is ignored (stays opted IN).
        real_cfg = self.home / 'elsewhere.json'
        real_cfg.write_text(json.dumps({'schema': 1, 'agent_tuning': False}) + '\n', encoding='utf-8')
        cfg.unlink()
        cfg.symlink_to(real_cfg)
        self.assertFalse(agent_host.agent_tuning_opted_out(machine.environ))
        self.assertTrue(agent_host.needs_privilege(machine))

    def test_fixture_root_refused_without_groundwork_testing_and_live_apply_guard(self):
        env_no_testing = {'PATH': '/nonexistent', 'HOME': str(self.home), 'GROUNDWORK_TEST_ROOT': str(self.root)}
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = agent_host.main(['needed'], environ=env_no_testing)
        self.assertEqual(code, 64)
        self.assertIn('test-only', stderr.getvalue())

        # GROUNDWORK_TESTING=1 with no fixture root is a no-op.
        env_testing_none = {'PATH': '/nonexistent', 'HOME': str(self.home), 'GROUNDWORK_TESTING': '1'}
        self.assertEqual(agent_host.main(['needed'], environ=env_testing_none), 1)
        self.assertEqual(agent_host.main(['apply'], environ=env_testing_none), 0)

        # Live root without GROUNDWORK_AGENT_HOST_APPLY=1 is refused.
        live_machine = agent_host.Machine({'HOME': str(self.home), 'PATH': '/nonexistent'}, Path('/'), lambda *a, **k: agent_host.Result(0), allow_live=False)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(agent_host.apply_agent_host(live_machine), 1)
        self.assertIn('GROUNDWORK_AGENT_HOST_APPLY=1', stderr.getvalue())

    def test_doctor_integration_opt_out_and_cache_git_allowlist_parity(self):
        # Verify CACHE_GIT_ALLOWLIST parity with groundwork-core v0.20.1.
        self.assertEqual(
            doctor.CACHE_GIT_ALLOWLIST,
            frozenset({'yay', 'paru', 'pre-commit', 'uv', 'pip', 'cargo', 'go', 'Homebrew', 'nvim', 'tmux'}),
        )
        cache = self.home / '.cache'
        for name in ('Homebrew', 'nvim', 'tmux'):
            (cache / name / '.git').mkdir(parents=True)
        self.assertEqual(doctor.cache_git_checkouts_check({'HOME': str(self.home), 'XDG_CACHE_HOME': str(cache)}), [])

        # Doctor skips agent_host_report when omarchy.json saves agent_tuning: false.
        cfg = self.home / '.config/groundwork/omarchy.json'
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps({'schema': 1, 'agent_tuning': False}) + '\n', encoding='utf-8')
        env = {
            'HOME': str(self.home),
            'XDG_CONFIG_HOME': str(self.home / '.config'),
            'GROUNDWORK_TESTING': '1',
            'GROUNDWORK_AGENT_HOST_ROOT': str(self.root),
            'PATH': '/nonexistent',
        }
        self.assertEqual(doctor.agent_host_report(env, brief=False), ('', False))

        # When not opted out, doctor reports missing files.
        cfg.unlink()
        text, failed = doctor.agent_host_report(env, brief=False)
        self.assertTrue(failed)
        self.assertIn('Agent-host sysctl: 1 problem', text)
        self.assertIn('Agent-host udev: 2 problems', text)

    def test_apply_layer_help_and_without_agent_tuning_flag(self):
        res = subprocess.run(['bash', str(REPO / 'scripts/apply-layer.sh'), '--help'],
                             capture_output=True, text=True, timeout=10)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('--with-agent-tuning', res.stdout)
        self.assertIn('--without-agent-tuning', res.stdout)

        # Conflicting flags exit 64.
        bad = subprocess.run(['bash', str(REPO / 'scripts/apply-layer.sh'),
                              '--with-agent-tuning', '--without-agent-tuning'],
                             capture_output=True, text=True, timeout=10)
        self.assertEqual(bad.returncode, 64)

    def test_sudo_helper_prefers_usr_bin_python3_over_sys_executable(self):
        with mock.patch.object(agent_host.os.path, 'isfile', return_value=True), \
             mock.patch.object(agent_host.os, 'access', return_value=True):
            self.assertEqual(agent_host.trusted_python_for_sudo(), '/usr/bin/python3')

        with mock.patch.object(agent_host.os.path, 'isfile', return_value=False):
            self.assertEqual(agent_host.trusted_python_for_sudo(), agent_host.sys.executable)

        # Verify _install_text passes /usr/bin/python3 to sudo when available.
        world = World(self.root, self.home, with_docker=False)
        machine = world.machine()
        with mock.patch.object(agent_host.os.path, 'isfile', return_value=True), \
             mock.patch.object(agent_host.os, 'access', return_value=True):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(agent_host.apply_agent_host(machine), 0)
        write_calls = [c['args'] for c in world.calls if c['sudo'] and '_write' in c['args']]
        self.assertTrue(write_calls)
        for args in write_calls:
            self.assertEqual(args[0], '/usr/bin/python3')

    def test_privileged_actions_order_docker_btrfs_and_daemon_before_socket(self):
        state = {
            'sysctl': 'ok',
            'usb_bdi': 'ok',
            'nvme_sched': 'ok',
            'docker_installed': True,
            'docker_units': {
                'status': 'needs-change',
                'socket': 'disabled',
                'service': 'enabled',
                'enable_socket': True,
                'disable_service': True,
            },
            'docker_daemon': 'missing',
            'docker_btrfs': 'absent',
        }
        kinds = [kind for kind, _, _ in agent_host.privileged_actions(state)]
        self.assertEqual(kinds, ['docker-btrfs', 'docker-daemon', 'docker-socket', 'docker-service'])


if __name__ == '__main__':
    unittest.main()
