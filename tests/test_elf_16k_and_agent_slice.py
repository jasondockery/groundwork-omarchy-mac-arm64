"""Tests for ADR 0028: per-agent app-agents.slice OOM isolation and 16 KiB ELF doctor scanner."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
AGENT_HOST_SCRIPT = REPO / 'scripts/groundwork-agent-host.py'
DOCTOR_SCRIPT = REPO / 'scripts/groundwork-doctor.py'
UPDATE_SCRIPT = REPO / 'scripts/groundwork-update.py'
AGENT_RUN_SCRIPT = REPO / 'scripts/groundwork-agent-run'
SLICE_TEMPLATE = REPO / 'config/app-agents.slice'


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


agent_host = _load('groundwork_agent_host_0028', AGENT_HOST_SCRIPT)
doctor = _load('groundwork_doctor_0028', DOCTOR_SCRIPT)
updater = _load('groundwork_update_0028', UPDATE_SCRIPT)


def build_elf64(segments, *, ei_class=2, ei_data=1, e_type=3, e_machine=183,
                e_phentsize=56, phoff=64):
    """Build a minimal synthetic ELF64 binary with the given (p_type, p_offset, p_vaddr, p_align) tuples."""
    e_ident = b'\x7fELF' + bytes([ei_class, ei_data, 1, 0]) + bytes(8)
    ehdr = struct.pack(
        '<16sHHIQQQIHHHHHH',
        e_ident,
        e_type,
        e_machine,
        1,
        0,
        phoff if segments else 0,
        0,
        0,
        64,
        e_phentsize,
        len(segments),
        64,
        0,
        0,
    )
    pad = b'\x00' * max(0, phoff - len(ehdr)) if segments else b''
    phdrs = bytearray()
    for p_type, p_offset, p_vaddr, p_align in segments:
        entry = struct.pack('<IIQQQQQQ', p_type, 5, p_offset, p_vaddr, p_vaddr, 0x100, 0x100, p_align)
        if e_phentsize > len(entry):
            entry += b'\x00' * (e_phentsize - len(entry))
        phdrs.extend(entry)
    return ehdr + pad + bytes(phdrs)


def write_exec(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o755)
    return path


class AgentRunWrapperTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='groundwork-agent-run-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        # Hermetic PATH: only expose minimal POSIX utilities so ambient
        # /usr/bin/systemctl or /usr/bin/systemd-run on Linux hosts never leak.
        for tool in ('bash', 'cat', 'echo', 'env', 'printf'):
            resolved = shutil.which(tool)
            if resolved:
                (self.bin / tool).symlink_to(resolved)

    def _stub(self, name, body):
        path = self.bin / name
        path.write_text(body, encoding='utf-8')
        path.chmod(0o755)
        return path

    def _run(self, args, extra_env=None):
        env = {'PATH': str(self.bin), 'HOME': str(self.root)}
        if extra_env:
            env.update(extra_env)
        bash = shutil.which('bash') or '/bin/bash'
        return subprocess.run(
            [bash, str(AGENT_RUN_SCRIPT), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_help_unknown_and_missing_command(self):
        res = self._run(['--help'])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('app-agents.slice', res.stdout)

        res_h = self._run(['-h'])
        self.assertEqual(res_h.returncode, 0, res_h.stderr)

        empty = self._run([])
        self.assertEqual(empty.returncode, 2)
        self.assertIn('missing command', empty.stderr)

        dash_only = self._run(['--'])
        self.assertEqual(dash_only.returncode, 2)
        self.assertIn('missing command', dash_only.stderr)

        bad_opt = self._run(['--bogus', 'echo', 'hi'])
        self.assertEqual(bad_opt.returncode, 2)
        self.assertIn('unknown option', bad_opt.stderr)

    def test_fallback_exec_when_systemd_run_unavailable(self):
        # Empty bin dir on PATH (with /usr/bin:/bin for printf/echo, no systemd-run).
        res = self._run(['--', '/bin/echo', 'hello-fallback'])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), 'hello-fallback')

        chk = self._run(['--check'])
        self.assertEqual(chk.returncode, 1)
        self.assertIn('unavailable', chk.stdout)

    def test_systemd_run_used_when_bus_reachable_via_systemctl(self):
        self._stub('systemctl', '#!/bin/sh\n[ "$1" = --user ] && [ "$2" = show-environment ] && exit 0\nexit 1\n')
        self._stub('systemd-run', '#!/bin/sh\nprintf "ARGS:%s\\n" "$*"\n')

        chk = self._run(['--check'])
        self.assertEqual(chk.returncode, 0, chk.stderr)
        self.assertIn('active', chk.stdout)

        res = self._run(['--', 'echo', '-n', 'ok'])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            res.stdout.strip(),
            'ARGS:--user --scope --quiet --collect --expand-environment=no --slice=app-agents.slice -- echo -n ok',
        )

    def test_systemd_run_used_when_private_socket_present(self):
        short_tmp = tempfile.TemporaryDirectory(dir='/tmp', prefix='gw-')
        self.addCleanup(short_tmp.cleanup)
        runtime = Path(short_tmp.name)
        sock_dir = runtime / 'systemd'
        sock_dir.mkdir(parents=True)
        sock_path = sock_dir / 'private'
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(srv.close)
        srv.bind(str(sock_path))

        self._stub('systemd-run', '#!/bin/sh\nprintf "SOCK:%s\\n" "$*"\n')
        res = self._run(['echo', 'via-sock'], extra_env={'XDG_RUNTIME_DIR': str(runtime)})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            res.stdout.strip(),
            'SOCK:--user --scope --quiet --collect --expand-environment=no --slice=app-agents.slice -- echo via-sock',
        )

    def test_fallback_when_systemd_run_present_but_bus_unreachable(self):
        self._stub('systemctl', '#!/bin/sh\nexit 1\n')
        self._stub('systemd-run', '#!/bin/sh\necho SHOULD_NOT_RUN >&2\nexit 99\n')
        res = self._run(['/bin/echo', 'direct-exec'])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), 'direct-exec')

    def test_stale_socket_with_dead_systemctl_falls_back_to_exec(self):
        short_tmp = tempfile.TemporaryDirectory(dir='/tmp', prefix='gw-')
        self.addCleanup(short_tmp.cleanup)
        runtime = Path(short_tmp.name)
        sock_dir = runtime / 'systemd'
        sock_dir.mkdir(parents=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(srv.close)
        srv.bind(str(sock_dir / 'private'))

        self._stub('systemctl', '#!/bin/sh\nexit 1\n')
        self._stub('systemd-run', '#!/bin/sh\necho SHOULD_NOT_RUN >&2\nexit 99\n')
        res = self._run(['/bin/echo', 'stale-fallback'], extra_env={'XDG_RUNTIME_DIR': str(runtime)})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), 'stale-fallback')


class AgentSliceInstallAndDoctorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='groundwork-agent-slice-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.config_home = self.home / '.config'
        self.env = {
            'HOME': str(self.home),
            'XDG_CONFIG_HOME': str(self.config_home),
            'PATH': '/nonexistent',
        }

    def test_slice_template_contents(self):
        text = SLICE_TEMPLATE.read_text(encoding='utf-8')
        self.assertTrue(text.splitlines()[0].startswith('# Managed by groundwork-omarchy-mac-arm64'))
        for expected in (
            'Description=Groundwork AI agent and background build workload slice',
            'Before=slices.target',
            'MemoryAccounting=yes',
            'CPUAccounting=yes',
            'IOAccounting=yes',
            'CPUWeight=50',
            'IOWeight=50',
            'MemoryHigh=75%',
            'MemoryMax=85%',
            'MemorySwapMax=50%',
            'ManagedOOMMemoryPressure=kill',
            'ManagedOOMMemoryPressureLimit=60%',
        ):
            self.assertIn(expected, text)

    def test_apply_installs_updates_and_reloads_when_bus_active(self):
        calls = []

        def fake_run(args, sudo=False, timeout=10):
            calls.append((sudo, list(args)))
            return agent_host.Result(0, '')

        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        sc = bin_dir / 'systemctl'
        sc.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
        sc.chmod(0o755)
        env = dict(self.env, PATH=str(bin_dir))

        self.assertEqual(agent_host.apply_agent_slice(env, run=fake_run), 0)
        dest = self.config_home / 'systemd/user/app-agents.slice'
        self.assertTrue(dest.is_file())
        self.assertEqual(dest.read_text(encoding='utf-8'), SLICE_TEMPLATE.read_text(encoding='utf-8'))
        self.assertIn((False, ['systemctl', '--user', 'daemon-reload']), calls)

        # Idempotent second run makes no extra calls.
        calls.clear()
        self.assertEqual(agent_host.apply_agent_slice(env, run=fake_run), 0)
        self.assertEqual(calls, [])

        # Managed file that drifted is updated cleanly.
        dest.write_text('# Managed by groundwork-omarchy-mac-arm64 (old)\n[Slice]\nMemoryMax=90%\n', encoding='utf-8')
        self.assertEqual(agent_host.agent_slice_state(env), 'differs')
        self.assertEqual(agent_host.apply_agent_slice(env, run=fake_run), 0)
        self.assertEqual(dest.read_text(encoding='utf-8'), SLICE_TEMPLATE.read_text(encoding='utf-8'))

    def test_preserves_user_customized_slice_without_marker(self):
        dest = self.config_home / 'systemd/user/app-agents.slice'
        dest.parent.mkdir(parents=True)
        custom = '[Slice]\nMemoryMax=50%\n'
        dest.write_text(custom, encoding='utf-8')

        self.assertEqual(agent_host.agent_slice_state(self.env), 'user-override')
        self.assertEqual(agent_host.apply_agent_slice(self.env), 0)
        self.assertEqual(dest.read_text(encoding='utf-8'), custom)

        # Doctor reports user override preserved when runner is also present.
        runner = self.home / '.local/bin/groundwork-agent-run'
        write_exec(runner, b'#!/bin/sh\nexit 0\n')
        problems, summary = doctor.agent_slice_report(self.env)
        self.assertEqual(problems, [])
        self.assertIn('user override preserved', summary)
        self.assertIn('groundwork-agent-run', summary)

    def test_refuses_symlinks_on_leaf_and_parents(self):
        outside = self.root / 'outside.slice'
        outside.write_text('keep-me\n', encoding='utf-8')
        dest = self.config_home / 'systemd/user/app-agents.slice'
        dest.parent.mkdir(parents=True)
        dest.symlink_to(outside)

        self.assertEqual(agent_host.agent_slice_state(self.env), 'symlink')
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(agent_host.apply_agent_slice(self.env), 1)
        self.assertEqual(outside.read_text(encoding='utf-8'), 'keep-me\n')

        # Symlinked parent directory (systemd/user -> outside_dir).
        dest.unlink()
        dest.parent.rmdir()
        outside_dir = self.root / 'outside_dir'
        outside_dir.mkdir()
        (self.config_home / 'systemd/user').symlink_to(outside_dir)
        self.assertEqual(agent_host.agent_slice_state(self.env), 'symlink')
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(agent_host.apply_agent_slice(self.env), 1)
        self.assertFalse((outside_dir / 'app-agents.slice').exists())

    def test_respects_agent_tuning_opt_out(self):
        cfg = self.config_home / 'groundwork/omarchy.json'
        cfg.parent.mkdir(parents=True)
        cfg.write_text(json.dumps({'schema': 1, 'agent_tuning': False}) + '\n', encoding='utf-8')

        self.assertEqual(agent_host.apply_agent_slice(self.env), 0)
        self.assertFalse((self.config_home / 'systemd/user/app-agents.slice').exists())
        self.assertIsNone(doctor.agent_slice_report(self.env))

    def test_doctor_reports_missing_and_ok_states(self):
        # Neither systemd/user nor artifacts -> None (skipped).
        self.assertIsNone(doctor.agent_slice_report(self.env))

        # systemd/user exists but both artifacts missing -> 2 problems.
        (self.config_home / 'systemd/user').mkdir(parents=True)
        problems, summary = doctor.agent_slice_report(self.env)
        self.assertEqual(summary, '')
        self.assertEqual(len(problems), 2)
        self.assertTrue(any('app-agents.slice' in p for p in problems))
        self.assertTrue(any('groundwork-agent-run' in p for p in problems))

        # Install both -> ok.
        self.assertEqual(agent_host.apply_agent_slice(self.env), 0)
        write_exec(self.home / '.local/bin/groundwork-agent-run', b'#!/bin/sh\nexit 0\n')
        problems, summary = doctor.agent_slice_report(self.env)
        self.assertEqual(problems, [])
        self.assertEqual(summary, 'app-agents.slice, groundwork-agent-run')

    def test_apply_layer_incomplete_checkout_guard_and_wiring(self):
        apply_text = (REPO / 'scripts/apply-layer.sh').read_text(encoding='utf-8')
        self.assertIn('config/app-agents.slice', apply_text)
        self.assertIn('scripts/groundwork-agent-run', apply_text)
        self.assertIn('groundwork-agent-host.py" apply-user', apply_text)

    def test_register_agent_run_launcher_and_foreign_preservation(self):
        old_home = os.environ.get('HOME')
        os.environ['HOME'] = str(self.home)
        try:
            updater.register_agent_run(REPO)
            launcher = self.home / '.local/bin/groundwork-agent-run'
            self.assertTrue(launcher.is_file())
            text = launcher.read_text(encoding='utf-8')
            self.assertIn('scripts/groundwork-agent-run', text)
            self.assertTrue(os.access(launcher, os.X_OK))

            # Foreign command is preserved untouched.
            foreign = '#!/bin/sh\necho foreign\n'
            launcher.write_text(foreign, encoding='utf-8')
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                updater.register_agent_run(REPO)
            self.assertEqual(launcher.read_text(encoding='utf-8'), foreign)
            self.assertIn('belongs to another setup', stderr.getvalue())
        finally:
            if old_home is None:
                os.environ.pop('HOME', None)
            else:
                os.environ['HOME'] = old_home


class Elf16kDoctorScannerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='groundwork-elf16k-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()

    def test_skips_on_4k_page_size(self):
        bad_elf = build_elf64([(1, 0x1000, 0x1000, 0x1000)])
        write_exec(self.home / '.local/bin/badtool', bad_elf)
        self.assertIsNone(doctor.elf_16k_report(home=self.home, page_size=4096))

    def test_ok_for_16k_and_64k_aligned_aarch64_binaries_across_roots(self):
        ok_16k = build_elf64([(1, 0x0, 0x0, 0x4000), (1, 0x4000, 0x4000, 0x4000)], e_type=3)
        ok_64k = build_elf64([(1, 0x0, 0x400000, 0x10000)], e_type=2)
        ok_zero_aligned = build_elf64([(1, 0x4000, 0x8000, 0)], e_type=3)

        write_exec(self.home / '.local/bin/tool1', ok_16k)
        write_exec(self.home / '.cargo/bin/tool2', ok_64k)
        write_exec(self.home / '.bun/bin/tool3', ok_zero_aligned)
        write_exec(self.home / '.local/share/mise/installs/node/26.0.0/bin/node', ok_16k)

        problems, summary = doctor.elf_16k_report(home=self.home, page_size=16384)
        self.assertEqual(problems, [])
        self.assertEqual(summary, '4 aarch64 ELF64 binaries checked')

    def test_flags_misaligned_p_align_and_misaligned_vaddr_offset(self):
        bad_4k = build_elf64([(1, 0x0, 0x0, 0x10000), (1, 0x1000, 0x1000, 0x1000)], e_type=3)
        bad_zero = build_elf64([(1, 0x1000, 0x2000, 0)], e_type=2)
        # Even with p_align=0x10000, (p_vaddr - p_offset) & 0x3fff != 0 cannot map on 16 KiB pages.
        bad_vaddr_offset = build_elf64([(1, 0x1000, 0x2000, 0x10000)], e_type=3)

        p1 = write_exec(self.home / '.cargo/bin/bad-rust', bad_4k)
        p2 = write_exec(self.home / '.local/share/mise/installs/foo/1.0/bin/bad-zero', bad_zero)
        p3 = write_exec(self.home / '.bun/bin/bad-vaddr', bad_vaddr_offset)

        problems, summary = doctor.elf_16k_report(home=self.home, page_size=16384)
        self.assertEqual(summary, '')
        self.assertEqual(len(problems), 3)
        joined = '\n'.join(problems)
        self.assertIn(str(p1), joined)
        self.assertIn('0x1000', joined)
        self.assertIn(str(p2), joined)
        self.assertIn('(p_vaddr - p_offset) is not 16 KiB aligned', joined)
        self.assertIn(str(p3), joined)
        self.assertIn('(p_vaddr - p_offset) is not 0x10000 aligned', joined)
        self.assertIn('-Wl,-z,max-page-size=16384', joined)
        self.assertIn('JEMALLOC_SYS_WITH_LG_PAGE=14', joined)

    def test_ignores_scripts_x86_64_nonexec_et_rel_and_oversized_phdrs(self):
        write_exec(self.home / '.local/bin/script.sh', b'#!/bin/sh\necho hi\n')
        # x86_64 (e_machine=62) with 4K p_align should be ignored.
        write_exec(self.home / '.local/bin/x86tool', build_elf64([(1, 0, 0, 0x1000)], e_machine=62))
        # 32-bit ELF should be ignored.
        write_exec(self.home / '.local/bin/elf32', build_elf64([(1, 0, 0, 0x1000)], ei_class=1))
        # ET_REL (e_type=1) should be ignored.
        write_exec(self.home / '.local/bin/obj.o', build_elf64([(1, 0, 0, 0x1000)], e_type=1))
        # Non-executable bad ELF should be ignored.
        nonexec = self.home / '.local/bin/notexec'
        nonexec.write_bytes(build_elf64([(1, 0, 0, 0x1000)]))
        nonexec.chmod(0o644)
        # Truncated file should be ignored.
        write_exec(self.home / '.local/bin/short', b'\x7fELF\x02\x01')

        self.assertIsNone(doctor.elf_16k_report(home=self.home, page_size=16384))

    def test_never_traverses_symlinks_and_respects_bounds_and_deadline(self):
        outside = self.root / 'outside'
        outside_bin = write_exec(outside / 'evil', build_elf64([(1, 0, 0, 0x1000)]))

        # Symlinked directory ~/.cargo/bin -> outside
        (self.home / '.cargo').mkdir(parents=True)
        (self.home / '.cargo/bin').symlink_to(outside)

        # Symlinked binary inside real ~/.local/bin
        (self.home / '.local/bin').mkdir(parents=True)
        (self.home / '.local/bin/link-evil').symlink_to(outside_bin)

        self.assertIsNone(doctor.elf_16k_report(home=self.home, page_size=16384))

        # Bounded max_binaries stops scanning at limit.
        ok_elf = build_elf64([(1, 0, 0, 0x10000)])
        for i in range(5):
            write_exec(self.home / '.local/bin' / f'a{i}', ok_elf)
        write_exec(self.home / '.local/bin/z_bad', build_elf64([(1, 0, 0, 0x1000)]))
        problems, summary = doctor.elf_16k_report(home=self.home, page_size=16384, max_binaries=3)
        self.assertEqual(problems, [])
        self.assertEqual(summary, '3 aarch64 ELF64 binaries checked')

        # Expired deadline stops immediately.
        expired = agent_host.Deadline(-1)
        self.assertIsNone(doctor.elf_16k_report(home=self.home, page_size=16384, deadline=expired))

    def test_e_phoff_overflow_and_p_align_one_handling(self):
        # e_phoff >= 2**63 must not raise OverflowError in os.pread.
        e_ident = b'\x7fELF' + bytes([2, 1, 1, 0]) + bytes(8)
        overflow_ehdr = struct.pack(
            '<16sHHIQQQIHHHHHH',
            e_ident, 3, 183, 1, 0, (1 << 63) + 64, 0, 0, 64, 56, 1, 64, 0, 0,
        )
        write_exec(self.home / '.local/bin/overflow-phoff', overflow_ehdr)

        # p_align == 1 with 16 KiB-aligned (p_vaddr - p_offset) passes.
        write_exec(self.home / '.local/bin/align-one-ok', build_elf64([(1, 0x4000, 0x8000, 1)], e_type=3))
        problems, summary = doctor.elf_16k_report(home=self.home, page_size=16384)
        self.assertEqual(problems, [])
        self.assertEqual(summary, '2 aarch64 ELF64 binaries checked')

        # p_align == 1 with misaligned (p_vaddr - p_offset) is flagged.
        bad_one = write_exec(self.home / '.local/bin/align-one-bad', build_elf64([(1, 0x1000, 0x2000, 1)], e_type=3))
        problems, summary = doctor.elf_16k_report(home=self.home, page_size=16384)
        self.assertEqual(summary, '')
        self.assertEqual(len(problems), 1)
        self.assertIn(str(bad_one), problems[0])


class DockerBtrfsAndDdcDoctorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='groundwork-btrfs-ddc-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / 'root'
        self.home = Path(self.temp.name).resolve() / 'home'
        self.root.mkdir()
        self.home.mkdir()

    def _seed_btrfs_docker_host(self, *, mountinfo_extra='', docker_active=False):
        write_exec(self.root / 'usr/bin/docker', b'#!/bin/sh\nexit 0\n')
        write_exec(self.root / 'usr/bin/btrfs', b'#!/bin/sh\nmkdir -p "$3"\n')
        (self.root / 'var/lib').mkdir(parents=True, exist_ok=True)
        mi = self.root / 'proc/self/mountinfo'
        mi.parent.mkdir(parents=True, exist_ok=True)
        mi.write_text(
            '22 1 0:21 / / rw,relatime - btrfs /dev/mapper/root rw,compress=zstd:1\n' + mountinfo_extra,
            encoding='utf-8',
        )
        state = 'active' if docker_active else 'inactive'

        def fake_run(args, sudo=False, timeout=10):
            if args[:2] == ['systemctl', 'is-active']:
                return agent_host.Result(0 if docker_active else 3, state + '\n')
            if len(args) >= 5 and args[2] == '_create_docker_subvol':
                btrfs_stub = str(self.root / 'usr/bin/btrfs')
                rc = agent_host.create_docker_btrfs_subvolume_under_root(Path(args[3]), btrfs_bin=btrfs_stub)
                return agent_host.Result(rc, '')
            return agent_host.Result(0, '')

        env = {
            'HOME': str(self.home),
            'PATH': '/nonexistent',
            'GROUNDWORK_TESTING': '1',
            'GROUNDWORK_AGENT_HOST_ROOT': str(self.root),
        }
        return agent_host.Machine(env, self.root, fake_run, allow_live=False), env

    def test_docker_btrfs_creates_subvol_when_absent_or_empty_inactive_and_never_touches_populated(self):
        # 1. Absent /var/lib/docker -> auto-created with mode 0710.
        machine, env = self._seed_btrfs_docker_host(docker_active=False)
        self.assertEqual(agent_host.docker_btrfs_state(machine), 'absent')
        self.assertEqual(
            agent_host.create_docker_btrfs_subvolume_under_root(self.root, btrfs_bin=str(self.root / 'usr/bin/btrfs')),
            0,
        )
        docker_dir = self.root / 'var/lib/docker'
        self.assertTrue(docker_dir.is_dir())
        self.assertEqual(os.lstat(docker_dir).st_mode & 0o777, 0o710)

        # 2. Empty plain dir with Docker inactive -> eligible and recreated.
        self.assertEqual(agent_host.docker_btrfs_state(machine), 'empty-dir-inactive')
        self.assertEqual(
            agent_host.create_docker_btrfs_subvolume_under_root(self.root, btrfs_bin=str(self.root / 'usr/bin/btrfs')),
            0,
        )
        self.assertEqual(os.lstat(docker_dir).st_mode & 0o777, 0o710)

        # 3. Empty plain dir while Docker is active -> left untouched.
        active_machine, _ = self._seed_btrfs_docker_host(docker_active=True)
        self.assertEqual(agent_host.docker_btrfs_state(active_machine), 'empty-dir-docker-active')

        # 4. Populated plain dir -> NEVER modified, apply does not fail, doctor emits advisory info.
        sentinel = docker_dir / 'volumes'
        sentinel.mkdir()
        (sentinel / 'keep.txt').write_text('data\n', encoding='utf-8')
        self.assertEqual(agent_host.docker_btrfs_state(machine), 'populated-dir')
        self.assertFalse(any(a[0] == 'docker-btrfs' for a in agent_host.privileged_actions(agent_host.gather(machine))))
        with self.assertRaises(OSError):
            agent_host.create_docker_btrfs_subvolume_under_root(self.root, btrfs_bin=str(self.root / 'usr/bin/btrfs'))
        self.assertEqual((sentinel / 'keep.txt').read_text(encoding='utf-8'), 'data\n')

        problems, summary = doctor.docker_btrfs_report(env)
        self.assertEqual(problems, [])
        self.assertTrue(summary.startswith('info: '))
        self.assertIn('Snapper', summary)

        # 5. Distinct mountpoint in mountinfo -> isolated-mount (ok).
        mount_machine, _ = self._seed_btrfs_docker_host(
            mountinfo_extra='23 22 0:22 / /var/lib/docker rw,relatime - btrfs /dev/mapper/root rw\n',
        )
        self.assertEqual(agent_host.docker_btrfs_state(mount_machine), 'isolated-mount')

        # 6. Symlink at /var/lib/docker -> fails closed.
        outside = self.root / 'outside_docker'
        outside.mkdir()
        (sentinel / 'keep.txt').unlink()
        sentinel.rmdir()
        docker_dir.rmdir()
        docker_dir.symlink_to(outside)
        self.assertEqual(agent_host.docker_btrfs_state(machine), 'symlink')
        with self.assertRaises(OSError):
            agent_host.create_docker_btrfs_subvolume_under_root(self.root, btrfs_bin=str(self.root / 'usr/bin/btrfs'))

    def test_ddc_i2c_doctor_check_silent_when_absent_or_accessible_and_warns_when_restricted(self):
        # No sysfs i2c adapters -> None.
        self.assertIsNone(doctor.ddc_i2c_report(root=self.root))

        # Apple DCP adapter with inaccessible /dev/i2c-3 -> non-blocking info hint.
        adapter = self.root / 'sys/bus/i2c/devices/i2c-3'
        adapter.mkdir(parents=True)
        (adapter / 'name').write_text('apple-drm dcp-ddc\n', encoding='utf-8')
        dev_node = self.root / 'dev/i2c-3'
        dev_node.parent.mkdir(parents=True)
        dev_node.write_bytes(b'')
        dev_node.chmod(0o000)
        self.addCleanup(lambda: dev_node.chmod(0o600) if dev_node.exists() else None)

        problems, summary = doctor.ddc_i2c_report(root=self.root)
        self.assertEqual(problems, [])
        self.assertTrue(summary.startswith('info: '))
        self.assertIn('/dev/i2c-3', summary)
        self.assertIn('uaccess', summary)

        # Adding a *ddc*i2c*.rules udev rule silences the hint.
        rule = self.root / 'etc/udev/rules.d/60-ddc-i2c.rules'
        rule.parent.mkdir(parents=True)
        rule.write_text('SUBSYSTEM=="i2c-dev", KERNEL=="i2c-[0-9]*", TAG+="uaccess"\n', encoding='utf-8')
        self.assertIsNone(doctor.ddc_i2c_report(root=self.root))
        rule.unlink()

        # User-accessible /dev/i2c-3 also stays silent.
        dev_node.chmod(0o660)
        self.assertIsNone(doctor.ddc_i2c_report(root=self.root))

    def test_mountinfo_overmount_unreadable_docker_dir_and_failed_btrfs_restore(self):
        # Overmounted btrfs on / wins over earlier rootfs entry at /.
        mounts = [('/', 'rootfs'), ('/', 'btrfs')]
        self.assertEqual(agent_host._mount_fstype_for(mounts, '/var/lib'), 'btrfs')

        # Unreadable 0710-like plain /var/lib/docker on Btrfs: no sudo action, doctor emits Snapper info.
        machine, env = self._seed_btrfs_docker_host(docker_active=False)
        docker_dir = self.root / 'var/lib/docker'
        docker_dir.mkdir(mode=0o710)
        docker_dir.chmod(0o000)
        self.addCleanup(lambda: docker_dir.chmod(0o755) if docker_dir.exists() else None)
        self.assertEqual(agent_host.docker_btrfs_state(machine), 'unisolated-dir-unreadable')
        self.assertFalse(any(a[0] == 'docker-btrfs' for a in agent_host.privileged_actions(agent_host.gather(machine))))
        problems, summary = doctor.docker_btrfs_report(env)
        self.assertEqual(problems, [])
        self.assertTrue(summary.startswith('info: '))
        self.assertIn('Snapper', summary)

        # Failed `btrfs subvolume create` after rmdir restores the empty directory with saved mode.
        docker_dir.chmod(0o710)
        failing_btrfs = write_exec(self.root / 'usr/bin/btrfs-fail', b'#!/bin/sh\nexit 1\n')
        with self.assertRaises(OSError):
            agent_host.create_docker_btrfs_subvolume_under_root(
                self.root, btrfs_bin=str(failing_btrfs), check_units_inactive=lambda: True,
            )
        self.assertTrue(docker_dir.is_dir())
        self.assertEqual(os.lstat(docker_dir).st_mode & 0o777, 0o710)


if __name__ == '__main__':
    unittest.main()
