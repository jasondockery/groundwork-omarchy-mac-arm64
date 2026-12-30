"""groundwork-doctor's host-tools check (decision 0021, issue #130).

Every run uses a private PATH of stub binaries and a private system root with
/tmp already on disk, so the host's own tools, /tmp, and the LUKS root never
decide a result. The temp-storage findings are in test_tmp_on_disk.
"""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest import mock
import unittest

import test_tmp_on_disk

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / 'scripts/groundwork-doctor.py'
spec = importlib.util.spec_from_file_location('groundwork_doctor', SCRIPT)
doctor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(doctor)

TOOLS = ('lsof', 'ps', 'rg', 'jq', 'shellcheck', 'ssh', 'git')
# procps-ng prints a start time for `ps -o lstart= -p PID`.
PROCPS_PS = '#!/bin/sh\n[ "$1" = -o ] && [ "$2" = lstart= ] && { echo "Tue Nov  3 21:38:13 2026"; exit 0; }\nexit 0\n'
# busybox ps rejects the lstart format.
TEMP_OK = '/tmp on btrfs, tmp.mount masked (/tmp on disk on), tmpfiles ages /tmp after 10d, 0 scratch roots'
BUSYBOX_PS = '#!/bin/sh\necho "ps: bad -o argument \'lstart\'" >&2\nexit 1\n'


class HostToolsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='groundwork-doctor-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        for name in TOOLS:
            self.stub(name, PROCPS_PS if name == 'ps' else '#!/bin/sh\nexit 0\n')
        self.stub('agy', '#!/bin/sh\nif [ "$1" = --version ]; then echo 1.5.12; exit 0; fi\nexit 0\n')
        self.stub('rex', '#!/bin/sh\nif [ "$1" = version ]; then echo "rex 0.1.0"; exit 0; fi\nexit 0\n')
        self.stub('little-arms', '#!/bin/sh\nexit 0\n')
        self.stub('remmina', '#!/bin/sh\nexit 0\n')
        home = self.root / 'home'
        home.mkdir()
        rex_cfg = home / '.config/rex/init.lua'
        rex_cfg.parent.mkdir(parents=True, exist_ok=True)
        rex_cfg.write_text('-- fixture\n')
        system = self.root / 'system'
        test_tmp_on_disk.seed_system(system)
        vnc_plugin = system / 'usr/lib/remmina/plugins/remmina-plugin-vnc.so'
        vnc_plugin.parent.mkdir(parents=True, exist_ok=True)
        vnc_plugin.write_bytes(b'\x7fELF' + bytes(16))
        vnc_lib = system / 'usr/lib/libvncclient.so.1'
        vnc_lib.parent.mkdir(parents=True, exist_ok=True)
        vnc_lib.write_bytes(b'\x7fELF' + bytes(16))
        for rel, tmpl in (
            (doctor.AGENT_HOST.SYSCTL_RELATIVE, doctor.AGENT_HOST.SYSCTL_TEMPLATE),
            (doctor.AGENT_HOST.USB_BDI_RELATIVE, doctor.AGENT_HOST.USB_BDI_TEMPLATE),
            (doctor.AGENT_HOST.NVME_SCHED_RELATIVE, doctor.AGENT_HOST.NVME_SCHED_TEMPLATE),
        ):
            dest = system / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(tmpl.read_text(encoding='utf-8'), encoding='utf-8')
            dest.chmod(0o644)
        test_tmp_on_disk.fake_systemctl(self.bin)
        self.environ = {
            'PATH': str(self.bin), 'HOME': str(home), 'GROUNDWORK_TESTING': '1',
            'GROUNDWORK_TEST_ROOT': str(system), 'GROUNDWORK_STORAGE_ROOT': str(self.root),
        }
        self.install_storage_stubs(home)
        for key, sub in (('XDG_CONFIG_HOME', '.config'), ('XDG_STATE_HOME', '.local/state'),
                         ('XDG_CACHE_HOME', '.cache'), ('XDG_DATA_HOME', '.local/share'),
                         ('GNUPGHOME', '.gnupg')):
            self.environ[key] = str(home / sub)

    def stub(self, name, body):
        path = self.bin / name
        path.write_text(body)
        path.chmod(0o755)

    def install_storage_stubs(self, home):
        """A healthy storage fixture so host-tool tests do not read this machine."""
        for relative in ('.t3/worktrees', 'code', '.cache'):
            (home / relative).mkdir(parents=True)
        unit = self.root / 'usr/lib/systemd/system'
        unit.mkdir(parents=True)
        (unit / 'fstrim.timer').write_text('[Timer]\n')
        (unit / 'plocate-updatedb.service').write_text('[Service]\nExecStart=/usr/bin/updatedb\n')
        rendered = doctor.STORAGE.render_dropin(doctor.STORAGE.TEMPLATE.read_text(encoding='utf-8'), str(home))
        dropin = self.root / doctor.STORAGE.DROPIN_RELATIVE
        dropin.parent.mkdir(parents=True)
        dropin.write_text(rendered)
        dropin.chmod(0o644)
        self.stub('findmnt', '#!/bin/sh\n[ "$3" = FSTYPE ] && { echo btrfs; exit 0; }\n'
                              '[ "$1" = -n ] && [ "$4" = / ] && echo "/dev/mapper/root compress=zstd:3"\n')
        self.stub('lsblk', '#!/bin/sh\ncase "$2" in TYPE) echo crypt ;; DISC-GRAN) echo 512B ;; esac\n')
        systemctl = test_tmp_on_disk.FAKE_SYSTEMCTL
        extra = (
            "if sys.argv[1:] == ['is-enabled', 'fstrim.timer']:\n"
            "    print('enabled')\n"
            "    sys.exit(0)\n"
            "if sys.argv[1:4] == ['show', '-p', 'DropInPaths']:\n"
            "    print(os.environ['GROUNDWORK_STORAGE_ROOT'] + "
            "'/etc/systemd/system/plocate-updatedb.service.d/groundwork-prunes.conf')\n"
            "    sys.exit(0)\n"
        )
        needle = "if sys.argv[1:] != ['is-enabled', 'tmp.mount']:"
        self.assertIn(needle, systemctl)
        self.stub('systemctl', systemctl.replace(needle, extra + needle, 1))
        self.stub('btrfs', '#!/bin/sh\necho "btrfs must not be used" >&2\nexit 1\n')

    def storage_ok(self):
        home = self.environ['HOME']
        storage = doctor.STORAGE
        return (f'TRIM through LUKS: {storage.TRIM_OK}\n'
                f'Locate index: {storage.locate_ok(home)}\n'
                f'Compression: {storage.COMPRESSION_OK}\n'
                'Agent-host sysctl: ok (dirty_background_bytes=64 MiB, dirty_bytes=256 MiB, vfs_cache_pressure=50)\n'
                'Agent-host udev: ok (USB BDI capped at 64 MiB (strict_limit=1); external NVMe scheduler=none (Apple ANS2 nvme-apple left to omarchy-mac))\n'
                'Agent-host Docker: ok (docker not installed; skipped)\n')

    def doctor(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = doctor.main(list(args), self.environ)
        return status, output.getvalue()

    def test_all_present_passes(self):
        status, text = self.doctor()
        self.assertEqual(status, 0)
        self.assertEqual(text, 'Host tools: ok (lsof, ps -o lstart=, rg, jq, shellcheck, ssh, git)\n'
                               f'Temp storage: ok ({TEMP_OK})\n'
                               'Antigravity: ok (agy 1.5.12)\n'
                               'Rex: ok (rex 0.1.0, little-arms)\n'
                               'Remmina: ok (remmina, VNC plugin, libvncserver)\n'
                               'Host health: ok (cache checkouts)\n' + self.storage_ok())
        self.assertEqual(self.doctor('--brief'), (0, ''))

    def test_each_missing_tool_names_its_install_line(self):
        expected = {
            'lsof': 'sudo pacman -S --needed lsof',
            'ps': 'sudo pacman -S --needed procps-ng',
            'rg': 'sudo pacman -S --needed ripgrep',
            'jq': 'sudo pacman -S --needed jq',
            'shellcheck': 'omarchy pkg aur add shellcheck-bin',
            'ssh': 'sudo pacman -S --needed openssh',
            'git': 'sudo pacman -S --needed git',
        }
        self.assertEqual(set(expected), set(TOOLS))
        for name, install in expected.items():
            with self.subTest(name=name):
                body = (self.bin / name).read_text()
                (self.bin / name).unlink()
                try:
                    status, text = self.doctor()
                    self.assertEqual(status, 1)
                    self.assertIn(f'{name} is missing', text)
                    self.assertIn(f'Install it with: {install}', text)
                    self.assertIn('Host tools: 1 problem\n', text)
                finally:
                    self.stub(name, body)

    def test_lsof_missing_is_reported_and_fails(self):
        (self.bin / 'lsof').unlink()
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertEqual(text, 'Host tools: 1 problem\n'
                               '  lsof is missing (lsof). Install it with: sudo pacman -S --needed lsof\n'
                               f'Temp storage: ok ({TEMP_OK})\n'
                               'Antigravity: ok (agy 1.5.12)\n'
                               'Rex: ok (rex 0.1.0, little-arms)\n'
                               'Remmina: ok (remmina, VNC plugin, libvncserver)\n'
                               'Host health: ok (cache checkouts)\n'
                               + self.storage_ok())

    def test_several_missing_tools_are_each_listed(self):
        (self.bin / 'lsof').unlink()
        (self.bin / 'shellcheck').unlink()
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn('Host tools: 2 problems', text)
        self.assertIn('shellcheck is missing (shellcheck-bin). Install it with: omarchy pkg aur add shellcheck-bin', text)

    def test_ps_without_lstart_is_reported(self):
        self.stub('ps', BUSYBOX_PS)
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn('does not support `ps -o lstart=`', text)
        self.assertIn('sudo pacman -S --needed procps-ng', text)

    def test_ps_with_empty_lstart_is_reported(self):
        self.stub('ps', '#!/bin/sh\nexit 0\n')
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn('does not support `ps -o lstart=`', text)

    def test_non_executable_file_counts_as_missing(self):
        (self.bin / 'jq').chmod(0o644)
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn('jq is missing', text)

    def test_brief_prints_one_line_per_problem_and_never_fails(self):
        (self.bin / 'lsof').unlink()
        self.stub('ps', BUSYBOX_PS)
        status, text = self.doctor('--brief')
        self.assertEqual(status, 0)
        lines = text.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(line.startswith('Host tools: ') for line in lines))
        self.assertIn('sudo pacman -S --needed lsof', lines[0])

    def test_command_line_uses_the_given_path(self):
        (self.bin / 'git').unlink()
        result = subprocess.run([sys.executable, str(SCRIPT)], env=self.environ,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('git is missing (git). Install it with: sudo pacman -S --needed git', result.stdout)
        self.stub('git', '#!/bin/sh\nexit 0\n')
        result = subprocess.run([sys.executable, str(SCRIPT), '--brief'], env=self.environ,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual((result.returncode, result.stdout), (0, ''), result.stderr)

    def test_help_and_unknown_do_not_need_the_storage_helper(self):
        """A checkout that has the doctor but not the storage sibling still answers usage."""
        alone = self.root / 'alone'
        alone.mkdir()
        script = alone / 'groundwork-doctor.py'
        script.write_text(SCRIPT.read_text())
        script.chmod(0o755)
        help_result = subprocess.run([sys.executable, str(script), '--help'],
                                     capture_output=True, text=True, timeout=10)
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn('groundwork-doctor', help_result.stdout)
        self.assertNotIn('Traceback', help_result.stderr)
        unknown = subprocess.run([sys.executable, str(script), '--nope'],
                                 capture_output=True, text=True, timeout=10)
        self.assertEqual(unknown.returncode, 2, unknown.stderr)
        self.assertNotIn('Traceback', unknown.stderr)
        alone_env = {
            'PATH': str(self.bin),
            'HOME': self.environ['HOME'],
            'GROUNDWORK_TESTING': '1',
            'GROUNDWORK_TEST_ROOT': str(self.root / 'system'),
        }
        check = subprocess.run([sys.executable, str(script)],
                               env=alone_env,
                               capture_output=True, text=True, timeout=10)
        self.assertEqual(check.returncode, 1, check.stderr)
        self.assertIn('groundwork-storage.py is missing from this checkout.', check.stdout)
        self.assertIn('groundwork-tmp.py is missing from this checkout.', check.stdout)
        self.assertNotIn('Traceback', check.stderr)
        brief = subprocess.run([sys.executable, str(script), '--brief'],
                               env=alone_env,
                               capture_output=True, text=True, timeout=10)
        self.assertEqual(brief.returncode, 0, brief.stderr)
        self.assertEqual(brief.stdout, 'Temp storage: groundwork-tmp.py is missing from this checkout.\n'
                                       'Rex: groundwork-rex.py is missing from this checkout.\n'
                                       'Storage defaults: groundwork-storage.py is missing from this checkout.\n'
                                       'Agent-host tuning: groundwork-agent-host.py is missing from this checkout.\n')

    def test_bad_usage_exits_2(self):
        result = subprocess.run([sys.executable, str(SCRIPT), '--nope'], env=self.environ,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)

    def test_setup_installs_the_tools_omarchy_does_not_ship(self):
        apply = (REPO / 'scripts/apply-layer.sh').read_text()
        self.assertIn('\ninstall_package lsof\n', apply)
        self.assertIn('omarchy pkg aur add shellcheck-bin', apply)
        self.assertIn('obsidian bw readelf lsof; do', apply)
        self.assertIn('sudo -n true 2>/dev/null; then', apply.split('install_shellcheck() {', 1)[1])
        self.assertEqual(dict((c, p) for c, p, _ in doctor.HOST_TOOLS)['shellcheck'], 'shellcheck-bin')

    def test_install_shellcheck_omits_duplicate_fix_only_when_doctor_report_follows(self):
        """update-all runs groundwork-doctor --brief afterwards, so install_shellcheck does not repeat the fix."""
        apply = (REPO / 'scripts/apply-layer.sh').read_text()
        start = apply.index('doctor_report_follows() {')
        end = apply.index('\n}\n', apply.index('install_shellcheck() {', start)) + 2
        functions = apply[start:end]
        (self.bin / 'shellcheck').unlink()
        self.stub('omarchy', '#!/bin/sh\nexit 1\n')
        cases = (
            # (label, updating, update_plugins, skip_reports, sudo_ok, expect_fix_line)
            ('setup-no-sudo', 0, 0, '', False, True),
            ('setup-aur-fail', 0, 0, '', True, True),
            ('layer-update-no-sudo', 1, 0, '', False, True),
            ('layer-update-aur-fail', 1, 0, '', True, True),
            ('update-all-no-sudo', 1, 1, '', False, False),
            ('update-all-skip-0-no-sudo', 1, 1, '0', False, False),
            ('update-all-aur-fail', 1, 1, '', True, False),
            ('update-all-skip-reports-no-sudo', 1, 1, '1', False, True),
            ('update-all-skip-reports-aur-fail', 1, 1, '1', True, True),
        )
        bash = shutil.which('bash')
        self.assertIsNotNone(bash)
        for label, updating, update_plugins, skip_reports, sudo_ok, expect_fix in cases:
            with self.subTest(label):
                self.stub('sudo', f'#!/bin/sh\nexit {0 if sudo_ok else 1}\n')
                env = {'PATH': str(self.bin), 'GROUNDWORK_SKIP_REPORTS': skip_reports}
                script = f'updating={updating}\nupdate_plugins={update_plugins}\n{functions}\ninstall_shellcheck\n'
                result = subprocess.run([bash, '-euo', 'pipefail', '-c', script],
                                        env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                expected_reason = ('shellcheck could not be installed from the AUR' if sudo_ok
                                   else 'shellcheck is missing')
                self.assertIn(expected_reason, result.stderr)
                if expect_fix:
                    self.assertIn('omarchy pkg aur add shellcheck-bin', result.stderr)
                    self.assertNotIn('or run groundwork-doctor.', result.stderr)
                else:
                    self.assertNotIn('omarchy pkg aur add shellcheck-bin', result.stderr)
                    self.assertIn(
                        'The host-tools report at the end of this update names the fix; or run groundwork-doctor.',
                        result.stderr,
                    )

    def agy_version(self, text, status=0):
        self.stub('agy', '#!/bin/sh\n'
                         'if [ "$1" = --version ]; then printf "%s\\n" ' + json_quote(text) + f'; exit {status}; fi\n'
                         'exit 0\n')

    def test_agy_older_than_1_5_1_is_a_problem(self):
        self.agy_version('1.5.0')
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn('agy 1.5.0 is older than 1.5.1', text)
        self.assertIn('omarchy update', text)
        self.assertNotIn('--help', text)

    def test_agy_before_1_5_12_is_recommended_up(self):
        self.agy_version('agy version 1.5.11 (linux-arm64)')
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn('agy 1.5.11 runs, and 1.5.12 or newer is recommended', text)

    def test_agy_1_5_12_and_newer_pass(self):
        self.agy_version('1.5.18')
        status, text = self.doctor()
        self.assertEqual(status, 0)
        self.assertIn('Antigravity: ok (agy 1.5.18)', text)
        self.assertEqual(self.doctor('--brief'), (0, ''))

    def test_missing_agy_names_the_omarchy_installer(self):
        (self.bin / 'agy').unlink()
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn('agy is missing (antigravity-cli). Install it with: omarchy-install-ai-cli agy', text)

    def test_a_refused_feed_version_is_not_an_install_hint(self):
        (self.bin / 'agy').unlink()
        page = str(os.sysconf('SC_PAGESIZE'))
        state = Path(self.environ['XDG_STATE_HOME']) / 'groundwork'
        state.mkdir(parents=True)
        (state / 'antigravity-cli-rejected.json').write_text(json.dumps({page: ['1.5.18-1']}) + '\n')
        self.stub('pacman', '#!/bin/sh\n'
                            'if [ "$1" = -Si ] && [ "$2" = antigravity-cli ]; then\n'
                            '  printf "Version         : 1.5.18-1\\n"\n'
                            '  exit 0\n'
                            'fi\n'
                            'exit 1\n')
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn('1.5.18-1 was refused for this kernel\'s page size', text)
        self.assertIn('Wait for another version in the feed', text)
        self.assertNotIn('omarchy-install-ai-cli agy', text)
        (state / 'antigravity-cli-rejected.json').write_text(json.dumps({page: ['1.5.17-1']}) + '\n')
        status, text = self.doctor()
        self.assertIn('omarchy-install-ai-cli agy', text)

    def test_opt_out_does_not_report_a_missing_agy(self):
        (self.bin / 'agy').unlink()
        config = Path(self.environ['XDG_CONFIG_HOME']) / 'groundwork'
        config.mkdir(parents=True)
        (config / 'omarchy.json').write_text('{"antigravity": false}\n')
        status, text = self.doctor()
        self.assertEqual(status, 0)
        self.assertNotIn('Antigravity:', text)
        self.assertNotIn('agy is missing', text)

    def test_unreadable_agy_version_is_a_problem(self):
        self.stub('agy', '#!/bin/sh\nexit 1\n')
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn('could not be read from agy --version', text)
        self.assertNotIn('--help', text)

    def test_missing_rex_and_little_arms_are_reported(self):
        (self.bin / 'rex').unlink()
        (self.bin / 'little-arms').unlink()
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn('rex is missing', text)
        self.assertIn('https://pkgs.superlogical.com/rex/install.sh', text)
        self.assertIn('little-arms is missing', text)
        self.assertIn('omarchy pkg add little-arms', text)

    def test_rex_opt_out_skips_doctor_section(self):
        (self.bin / 'rex').unlink()
        (self.bin / 'little-arms').unlink()
        config = Path(self.environ['XDG_CONFIG_HOME']) / 'groundwork'
        config.mkdir(parents=True)
        (config / 'omarchy.json').write_text('{"rex": false}\n')
        status, text = self.doctor()
        self.assertEqual(status, 0)
        self.assertNotIn('Rex:', text)
        self.assertNotIn('rex is missing', text)

    def test_t3_indexeddb_absent_is_a_noop(self):
        self.assertIsNone(doctor.t3_indexeddb_report(self.environ))
        status, text = self.doctor()
        self.assertEqual(status, 0)
        self.assertNotIn('T3 Code:', text)
        self.assertEqual(self.doctor('--brief'), (0, ''))

    def test_t3_indexeddb_under_threshold_passes(self):
        db_dir = Path(self.environ['XDG_CONFIG_HOME']) / 't3code-v2' / 'IndexedDB' / 'file__0.indexeddb.leveldb'
        db_dir.mkdir(parents=True)
        (db_dir / '000001.ldb').write_bytes(b'x' * 2048)
        status, text = self.doctor()
        self.assertEqual(status, 0)
        self.assertIn('T3 Code: ok (IndexedDB 2.0 KiB)\n', text)
        self.assertEqual(self.doctor('--brief'), (0, ''))

    def test_t3_indexeddb_at_threshold_passes(self):
        db_dir = Path(self.environ['XDG_CONFIG_HOME']) / 't3code-v2' / 'IndexedDB'
        db_dir.mkdir(parents=True)
        (db_dir / 'data.ldb').write_bytes(b'x' * 1024)
        with mock.patch.object(doctor, 'T3_INDEXEDDB_WARN_BYTES', 1024):
            status, text = self.doctor()
            self.assertEqual(status, 0)
            self.assertIn('T3 Code: ok (IndexedDB 1.0 KiB)\n', text)

    def test_t3_indexeddb_over_threshold_warns_with_safe_recovery(self):
        db_dir = Path(self.environ['XDG_CONFIG_HOME']) / 't3code-v2' / 'IndexedDB' / 'file__0.indexeddb.leveldb'
        db_dir.mkdir(parents=True)
        sample = db_dir / '000001.ldb'
        payload = b'a' * 1536
        sample.write_bytes(payload)
        with mock.patch.object(doctor, 'T3_INDEXEDDB_WARN_BYTES', 1024):
            status, text = self.doctor()
            self.assertEqual(status, 1)
            self.assertIn('T3 Code: 1 problem\n', text)
            self.assertIn('1.5 KiB (over 1.0 KiB)', text)
            self.assertIn('t3code:connection-runtime', text)
            self.assertIn('`thread` object store', text)
            self.assertIn('`catalog` store', text)
            self.assertIn('Never delete the whole t3code:connection-runtime database', text)
            brief_status, brief_text = self.doctor('--brief')
            self.assertEqual(brief_status, 0)
            self.assertEqual(len(brief_text.splitlines()), 1)
            self.assertTrue(brief_text.startswith('T3 Code: IndexedDB at '))
        self.assertEqual(sample.read_bytes(), payload)

    def test_t3_indexeddb_symlinks_are_not_followed(self):
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'huge.bin').write_bytes(b'x' * 4096)
        # Symlinked IndexedDB root itself is skipped.
        t3_dir = Path(self.environ['XDG_CONFIG_HOME']) / 't3code-v2'
        t3_dir.mkdir(parents=True)
        (t3_dir / 'IndexedDB').symlink_to(outside)
        with mock.patch.object(doctor, 'T3_INDEXEDDB_WARN_BYTES', 1024):
            self.assertIsNone(doctor.t3_indexeddb_report(self.environ))
        # Symlinked entry inside a real IndexedDB directory is not followed.
        (t3_dir / 'IndexedDB').unlink()
        db_dir = t3_dir / 'IndexedDB'
        db_dir.mkdir()
        (db_dir / 'link.bin').symlink_to(outside / 'huge.bin')
        (db_dir / 'small.ldb').write_bytes(b'x' * 100)
        with mock.patch.object(doctor, 'T3_INDEXEDDB_WARN_BYTES', 1024):
            problems, summary = doctor.t3_indexeddb_report(self.environ)
            self.assertEqual(problems, [])
            self.assertTrue(summary.startswith('IndexedDB '))

    def test_t3_indexeddb_falls_back_to_home_config_when_xdg_unset(self):
        env = dict(self.environ)
        env.pop('XDG_CONFIG_HOME', None)
        db_dir = Path(env['HOME']) / '.config' / 't3code-v2' / 'IndexedDB'
        db_dir.mkdir(parents=True)
        (db_dir / '000001.ldb').write_bytes(b'x' * 2048)
        problems, summary = doctor.t3_indexeddb_report(env, warn_bytes=4096)
        self.assertEqual(problems, [])
        self.assertEqual(summary, 'IndexedDB 2.0 KiB')

    def test_t3_indexeddb_docs_warn_against_deleting_whole_database(self):
        for rel in ('docs/apps/t3-code.md', 'docs/apps.md'):
            with self.subTest(path=rel):
                text = (REPO / rel).read_text(encoding='utf-8')
                self.assertIn('`thread` object store', text)
                self.assertIn('`catalog` object store', text)
                self.assertIn('Never** delete the whole `t3code:connection-runtime` database', text)

    def test_remmina_missing_is_reported_with_install_command(self):
        (self.bin / 'remmina').unlink()
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn('Remmina: 1 problem\n', text)
        self.assertIn('remmina is missing (remmina). Install it with: omarchy pkg add remmina', text)
        brief_status, brief_text = self.doctor('--brief')
        self.assertEqual(brief_status, 0)
        self.assertEqual(
            brief_text.splitlines(),
            ['Remmina: remmina is missing (remmina). Install it with: omarchy pkg add remmina'],
        )

    def test_remmina_missing_vnc_plugin_is_reported(self):
        (self.root / 'system/usr/lib/remmina/plugins/remmina-plugin-vnc.so').unlink()
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn('Remmina: 1 problem\n', text)
        self.assertIn('Remmina VNC plugin (/usr/lib/remmina/plugins/remmina-plugin-vnc.so) is missing', text)
        self.assertIn('sudo pacman -S remmina', text)

    def test_remmina_missing_libvncserver_is_reported(self):
        (self.root / 'system/usr/lib/libvncclient.so.1').unlink()
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn('Remmina: 1 problem\n', text)
        self.assertIn('libvncserver is missing (/usr/lib/libvncclient.so* not found; needed by Remmina VNC)', text)
        self.assertIn('omarchy pkg add libvncserver', text)

    def test_remmina_doctor_is_read_only_and_never_executes_remmina(self):
        marker = self.root / 'remmina-ran'
        self.stub('remmina', f'#!/bin/sh\ntouch {json_quote(str(marker))}\nexit 99\n')
        status, text = self.doctor()
        self.assertEqual(status, 0)
        self.assertIn('Remmina: ok (remmina, VNC plugin, libvncserver)\n', text)
        self.assertFalse(marker.exists())

    def test_remmina_refuses_test_root_without_testing_flag(self):
        env = dict(self.environ)
        env.pop('GROUNDWORK_TESTING', None)
        problems, summary = doctor.remmina_report(env)
        self.assertEqual(summary, '')
        self.assertEqual(len(problems), 1)
        self.assertIn('GROUNDWORK_TEST_ROOT is a test-only variable', problems[0])


class HostHealthTests(unittest.TestCase):
    def setUp(self):
        self._fixture = HostToolsTests()
        self._fixture.setUp()
        self.addCleanup(self._fixture.doCleanups)
        self.root = self._fixture.root
        self.bin = self._fixture.bin
        self.environ = self._fixture.environ
        self.stub = self._fixture.stub
        self.doctor = self._fixture.doctor

    def test_kernel_log_flood_warns_above_threshold_and_passes_below(self):
        log_file = self.root / 'kernel.log'
        lines = [
            f'Dec 29 01:{i % 10:02d}:{i % 60:02d} host kernel: [123.{i:06d}] apple-dcp: frame {i} dropped'
            for i in range(120)
        ]
        log_file.write_text('\n'.join(lines) + '\n')
        self.stub('journalctl', f'#!/bin/sh\n/bin/cat {json_quote(str(log_file))}\n')
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn('Host health: 1 problem\n', text)
        self.assertIn('WARN: kernel log flood detected (120 occurrences in 10 min, 12.0/min)', text)
        self.assertIn('apple-dcp: frame 0 dropped', text)
        # At threshold (100 occurrences = 10.0/min) is healthy.
        log_file.write_text('\n'.join(lines[:100]) + '\n')
        status, text = self.doctor()
        self.assertEqual(status, 0)
        self.assertIn('Host health: ok (kernel log, cache checkouts)\n', text)
        # Unreadable journalctl (non-zero exit) skips gracefully.
        self.stub('journalctl', '#!/bin/sh\nexit 1\n')
        self.assertIsNone(doctor.kernel_log_flood_check(self.environ))

    def test_tmp_entry_buildup_warns_with_bounded_scan(self):
        tmp_dir = self.root / 'system/tmp'
        tmp_dir.mkdir(parents=True)
        for i in range(12):
            (tmp_dir / f'entry-{i}').touch()
        with mock.patch.object(doctor, 'TMP_ENTRY_WARN_THRESHOLD', 10):
            status, text = self.doctor()
            self.assertEqual(status, 1)
            self.assertIn('WARN: /tmp has over 10 top-level entries (stopped scan at 11)', text)
            brief_status, brief_text = self.doctor('--brief')
            self.assertEqual(brief_status, 0)
            self.assertIn('Host health: WARN: /tmp has over 10 top-level entries', brief_text)
        with mock.patch.object(doctor, 'TMP_ENTRY_WARN_THRESHOLD', 12):
            status, text = self.doctor()
            self.assertEqual(status, 0)
            self.assertIn('Host health: ok (/tmp entries, cache checkouts)\n', text)

    def test_failed_user_units_warns_and_skips_when_bus_unavailable(self):
        systemctl_path = self.bin / 'systemctl'
        base = systemctl_path.read_text()
        extra = (
            "if sys.argv[1:] == ['--user', '--failed', '--plain', '--no-legend', '--no-pager']:\n"
            "    print('groundwork-easyeffects.service loaded failed failed EasyEffects')\n"
            "    print('example-sync.service loaded failed failed Example Sync')\n"
            "    sys.exit(0)\n"
        )
        needle = "if sys.argv[1:] == ['is-enabled', 'fstrim.timer']:"
        self.stub('systemctl', base.replace(needle, extra + needle, 1))
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn(
            'WARN: 2 failed systemd --user units: groundwork-easyeffects.service, example-sync.service.',
            text,
        )
        # Empty failed list passes cleanly.
        empty = (
            "if sys.argv[1:] == ['--user', '--failed', '--plain', '--no-legend', '--no-pager']:\n"
            "    sys.exit(0)\n"
        )
        self.stub('systemctl', base.replace(needle, empty + needle, 1))
        status, text = self.doctor()
        self.assertEqual(status, 0)
        self.assertIn('Host health: ok (user units, cache checkouts)\n', text)

    def test_unpackaged_asahi_fanctl_warns_unless_owned_by_pacman(self):
        fanctl = self.root / 'system/usr/local/bin/asahi-fanctl'
        fanctl.parent.mkdir(parents=True)
        fanctl.write_text('#!/bin/sh\nexit 0\n')
        self.stub('pacman', '#!/bin/sh\nexit 1\n')
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn('WARN: /usr/local/bin/asahi-fanctl is present and not owned by any pacman package', text)
        self.assertIn('aurora-fanctl', text)
        # When pacman -Qo owns it, no warning.
        self.stub('pacman', '#!/bin/sh\nif [ "$1" = -Qo ]; then echo "asahi-fanctl is owned by aurora-fanctl 1.0"; exit 0; fi\nexit 1\n')
        status, text = self.doctor()
        self.assertEqual(status, 0)
        self.assertIn('Host health: ok (asahi-fanctl, cache checkouts)\n', text)

    def test_cache_git_checkouts_warns_on_stray_repos_and_ignores_allowlist(self):
        cache = Path(self.environ['XDG_CACHE_HOME'])
        # Allowlisted tool caches with .git must not warn.
        for allowed in ('yay', 'paru', 'pre-commit', 'uv', 'pip', 'cargo', 'go', 'Homebrew', 'nvim', 'tmux'):
            (cache / allowed / '.git').mkdir(parents=True)
        status, text = self.doctor()
        self.assertEqual(status, 0)
        self.assertIn('Host health: ok (cache checkouts)\n', text)
        # Stray checkout (.git dir) and stray worktree (.git file) warn.
        (cache / 'scratch-checkout' / '.git').mkdir(parents=True)
        (cache / 'scratch-worktree').mkdir(parents=True)
        (cache / 'scratch-worktree' / '.git').write_text('gitdir: /tmp/example\n')
        status, text = self.doctor()
        self.assertEqual(status, 1)
        self.assertIn('WARN: 2 stray git checkouts under cache directory', text)
        self.assertIn('scratch-checkout', text)
        self.assertIn('scratch-worktree', text)
        self.assertNotIn('yay', text.split('Host health:')[1])


def json_quote(text):
    """A single-quoted shell string. The version text is chosen by the test."""
    return "'" + text.replace("'", "'\\''") + "'"


if __name__ == '__main__':
    unittest.main()
