#!/usr/bin/env python3
# Agent-host tuning defaults (decision 0027, issue #213).
"""Apply and check agent-host sysctl, udev, and Docker defaults.

  groundwork-agent-host.py needed
  groundwork-agent-host.py apply

`needed` is read-only. It exits 0 when a privileged step is still pending and 1
when everything is already applied, opted out, or preserved as a user override.
`apply` is idempotent. It refuses to change the live machine unless
GROUNDWORK_AGENT_HOST_APPLY=1, which ./install.sh and update-all set.
`groundwork-doctor` imports `gather` and `format_report` and never calls `apply`.
"""
import argparse
import errno
import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

MARKER = '# Managed by Groundwork (decision 0027).'
CONFIG_DIR = Path(__file__).resolve().parent.parent / 'config'

SYSCTL_NAME = '99-zzz-groundwork-agent-host.conf'
SYSCTL_RELATIVE = Path('etc/sysctl.d') / SYSCTL_NAME
SYSCTL_TEMPLATE = CONFIG_DIR / SYSCTL_NAME
SYSCTL_MANAGED_KEYS = frozenset({
    'vm.dirty_background_bytes',
    'vm.dirty_bytes',
    'vm.vfs_cache_pressure',
})
SYSCTL_CONFLICT_KEYS = SYSCTL_MANAGED_KEYS | frozenset({
    'vm.dirty_ratio',
    'vm.dirty_background_ratio',
})
OMARCHY_SYSCTL_PREFIXES = ('99-omarchy-', '99-zz-omarchy-', 'zz-omarchy-')
TRUSTED_SYSCTL_BIN = Path('usr/bin/sysctl')
TRUSTED_SYSTEMD_SYSCTL_BIN = Path('usr/lib/systemd/systemd-sysctl')

USB_BDI_NAME = '99-groundwork-usb-bdi.rules'
USB_BDI_RELATIVE = Path('etc/udev/rules.d') / USB_BDI_NAME
USB_BDI_TEMPLATE = CONFIG_DIR / USB_BDI_NAME

NVME_SCHED_NAME = '70-groundwork-nvme-scheduler.rules'
NVME_SCHED_RELATIVE = Path('etc/udev/rules.d') / NVME_SCHED_NAME
NVME_SCHED_TEMPLATE = CONFIG_DIR / NVME_SCHED_NAME

DOCKER_DAEMON_RELATIVE = Path('etc/docker/daemon.json')
DOCKER_CUSTOM_SERVICE_RELATIVE = Path('etc/systemd/system/docker.service')
DOCKER_DEFAULT_LOG_DRIVER = 'json-file'
DOCKER_DEFAULT_LOG_OPTS = {'max-size': '20m', 'max-file': '3'}

PROBE_SECONDS = 10
INSTALL_SECONDS = 30
DOCTOR_SECONDS = 8
HOST_BIN_PREFIXES = (
    '/bin/', '/sbin/', '/usr/bin/', '/usr/sbin/', '/usr/local/bin/', '/usr/local/sbin/',
    '/opt/homebrew/bin/', '/run/',
)
RECOGNIZED_UNIT_STATES = {
    'enabled', 'enabled-runtime', 'disabled', 'masked', 'masked-runtime', 'static',
    'indirect', 'alias', 'linked', 'linked-runtime', 'generated', 'transient',
}
REFUSED = object()


class Result:
    def __init__(self, returncode, stdout='', stderr=''):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class Deadline:
    """A shared clock for one doctor pass. Apply does not set one."""

    def __init__(self, seconds):
        self.ends = time.monotonic() + seconds

    def remaining(self):
        return self.ends - time.monotonic()


class Machine:
    def __init__(self, environ, root, run, allow_live=False, real_commands=False):
        self.environ = environ
        self.root = Path(root)
        self.run = run
        self.allow_live = allow_live
        self.real_commands = real_commands

    def path(self, relative):
        return self.root / relative


def inspect_path(root, relative):
    """Walk every path component of `relative` under `root` with os.lstat.

    Returns (kind, st) where kind is one of:
    - 'symlink': any parent component or the leaf is a symlink
    - 'not-dir': an intermediate component exists and is not a directory
    - 'unreadable': PermissionError (EACCES/EPERM) on any component
    - 'error': other OSError on any component
    - 'missing': the leaf or an intermediate directory does not exist
    - 'regular': leaf exists and is a regular file (st is its lstat_result)
    - 'not-regular': leaf exists and is neither symlink nor regular file
    """
    current = Path(root)
    parts = Path(relative).parts
    if not parts or any(part in ('', '.', '..') or '/' in part for part in parts):
        return 'error', None
    for idx, part in enumerate(parts):
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            return 'missing', None
        except PermissionError:
            return 'unreadable', None
        except OSError:
            return 'error', None
        if stat.S_ISLNK(st.st_mode):
            return 'symlink', st
        is_last = idx == len(parts) - 1
        if not is_last:
            if not stat.S_ISDIR(st.st_mode):
                return 'not-dir', st
        else:
            if stat.S_ISREG(st.st_mode):
                return 'regular', st
            return 'not-regular', st
    return 'missing', None


def inspect_dir(root, relative):
    """Walk every path component of directory `relative` under `root` with os.lstat.

    Returns one of: 'dir', 'missing', 'symlink', 'not-dir', 'unreadable', 'error'.
    """
    current = Path(root)
    parts = Path(relative).parts
    if not parts or any(part in ('', '.', '..') or '/' in part for part in parts):
        return 'error'
    for part in parts:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            return 'missing'
        except PermissionError:
            return 'unreadable'
        except OSError:
            return 'error'
        if stat.S_ISLNK(st.st_mode):
            return 'symlink'
        if not stat.S_ISDIR(st.st_mode):
            return 'not-dir'
    return 'dir'


def agent_host_root(environ):
    """A fixture root is honored only while GROUNDWORK_TESTING=1. Otherwise it is refused."""
    testing = environ.get('GROUNDWORK_TESTING') == '1'
    chosen = (environ.get('GROUNDWORK_AGENT_HOST_ROOT')
              or environ.get('GROUNDWORK_TEST_ROOT')
              or environ.get('INSTALL_FIXTURE'))
    if chosen and not testing:
        return REFUSED
    if chosen:
        return Path(chosen)
    if testing:
        return None
    return Path('/')


def agent_tuning_opted_out(environ):
    """True only when omarchy.json saves agent_tuning as false. Missing, symlinked, or broken stays on."""
    home = environ.get('HOME') or ''
    if not home:
        return False
    config_home = environ.get('XDG_CONFIG_HOME') or str(Path(home) / '.config')
    config_base = Path(config_home)
    try:
        base_st = os.lstat(config_base)
    except OSError:
        return False
    if stat.S_ISLNK(base_st.st_mode) or not stat.S_ISDIR(base_st.st_mode):
        return False
    kind, _ = inspect_path(config_base, Path('groundwork/omarchy.json'))
    if kind != 'regular':
        return False
    path = config_base / 'groundwork' / 'omarchy.json'
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError):
        return False
    return isinstance(value, dict) and value.get('agent_tuning') is False


def unit_file(machine, name):
    for relative in (Path('usr/lib/systemd/system') / name, Path('lib/systemd/system') / name):
        kind, _ = inspect_path(machine.root, relative)
        if kind == 'regular':
            return machine.path(relative)
    return None


def probe(machine, args, timeout=PROBE_SECONDS):
    """(Result or None, missing). missing is True when the command is not installed."""
    budget = getattr(machine, 'deadline', None)
    if budget is not None:
        timeout = min(timeout, budget.remaining())
        if timeout < 0.1:
            return Result(124, '', 'The agent-host check ran out of time.'), False
    try:
        return machine.run(args, sudo=False, timeout=timeout), False
    except FileNotFoundError:
        return None, True


def _has_marker(text):
    lines = text.splitlines()
    return bool(lines) and lines[0].strip() == MARKER


def _parse_sysctl_keys(text):
    keys = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or line.startswith(';'):
            continue
        if '=' not in line:
            continue
        key = line.split('=', 1)[0].strip().lstrip('-').replace('/', '.')
        if key:
            keys.add(key)
    return keys


def _later_user_sysctl_override(machine):
    """Return the first non-Omarchy /etc/sysctl.d/*.conf sorting after SYSCTL_NAME
    that overrides one of SYSCTL_CONFLICT_KEYS, or None."""
    if inspect_dir(machine.root, Path('etc/sysctl.d')) != 'dir':
        return None
    sysctl_dir = machine.path('etc/sysctl.d')
    try:
        names = sorted(p.name for p in sysctl_dir.iterdir() if p.name.endswith('.conf'))
    except OSError:
        return None
    for name in names:
        if name <= SYSCTL_NAME:
            continue
        if any(name.startswith(prefix) for prefix in OMARCHY_SYSCTL_PREFIXES):
            continue
        candidate = sysctl_dir / name
        try:
            st = os.lstat(candidate)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            continue
        try:
            keys = _parse_sysctl_keys(candidate.read_text(encoding='utf-8'))
        except (OSError, UnicodeError):
            continue
        if keys & SYSCTL_CONFLICT_KEYS:
            return name
    return None


def _managed_file_state(machine, relative, template):
    """Inspect a Groundwork-managed config file under machine.root.

    Returns one of: 'bad-template', 'symlink', 'not-dir', 'not-regular',
    'unreadable', 'user-override', 'missing', 'differs', 'unsafe', 'ok'.
    """
    try:
        expected = template.read_text(encoding='utf-8')
    except OSError:
        return 'bad-template'
    kind, st = inspect_path(machine.root, relative)
    if kind in ('symlink', 'not-dir', 'not-regular', 'unreadable'):
        return kind
    if kind == 'error':
        return 'unreadable'
    if kind == 'missing':
        return 'missing'
    path = machine.path(relative)
    try:
        current = path.read_text(encoding='utf-8')
    except PermissionError:
        return 'unreadable'
    except (OSError, UnicodeError):
        return 'user-override'
    if not _has_marker(current):
        return 'user-override'
    if current != expected:
        return 'differs'
    if st.st_mode & 0o022:
        return 'unsafe'
    if machine.root.resolve() == Path('/').resolve() and st.st_uid != 0:
        return 'unsafe'
    return 'ok'


def sysctl_state(machine):
    """Return (state, override_name)."""
    state = _managed_file_state(machine, SYSCTL_RELATIVE, SYSCTL_TEMPLATE)
    if state in ('bad-template', 'symlink', 'not-dir', 'not-regular', 'unreadable', 'user-override', 'unsafe'):
        return state, None
    override = _later_user_sysctl_override(machine)
    if override is not None:
        return 'user-dropin-override', override
    return state, None


def unit_enabled_state(machine, unit):
    result, missing = probe(machine, ['systemctl', 'is-enabled', unit])
    if missing:
        return 'missing'
    if result.returncode == 124:
        return 'timed-out'
    text = result.stdout.strip()
    if text in ('enabled', 'enabled-runtime') and result.returncode == 0:
        return text
    if text in RECOGNIZED_UNIT_STATES - {'enabled', 'enabled-runtime'}:
        return text
    return 'unknown'


def _has_custom_docker_service(machine):
    """True when /etc/systemd/system/docker.service is a custom unit (not a /dev/null mask)."""
    parent_kind = inspect_dir(machine.root, Path('etc/systemd/system'))
    if parent_kind == 'missing':
        return False
    if parent_kind in ('unreadable', 'error'):
        return True
    if parent_kind != 'dir':
        return True
    path = machine.path(DOCKER_CUSTOM_SERVICE_RELATIVE)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        try:
            target = os.readlink(path)
        except OSError:
            return True
        return target != '/dev/null'
    return True


def docker_units_state(machine):
    """Return dict describing docker.socket / docker.service enablement."""
    if _has_custom_docker_service(machine):
        return {
            'status': 'custom-unit',
            'socket': '',
            'service': '',
            'enable_socket': False,
            'disable_service': False,
        }
    socket_state = unit_enabled_state(machine, 'docker.socket')
    service_state = unit_enabled_state(machine, 'docker.service')
    if socket_state == 'missing' or service_state == 'missing':
        return {
            'status': 'systemctl-missing',
            'socket': socket_state,
            'service': service_state,
            'enable_socket': False,
            'disable_service': False,
        }
    if socket_state in ('timed-out', 'unknown') or service_state in ('timed-out', 'unknown'):
        return {
            'status': 'probe-failed',
            'socket': socket_state,
            'service': service_state,
            'enable_socket': False,
            'disable_service': False,
        }
    if socket_state in ('masked', 'masked-runtime') or service_state in ('masked', 'masked-runtime'):
        return {
            'status': 'masked',
            'socket': socket_state,
            'service': service_state,
            'enable_socket': False,
            'disable_service': False,
        }
    enable_socket = socket_state == 'disabled'
    disable_service = service_state == 'enabled'
    status = 'needs-change' if (enable_socket or disable_service) else 'ok'
    return {
        'status': status,
        'socket': socket_state,
        'service': service_state,
        'enable_socket': enable_socket,
        'disable_service': disable_service,
    }


def docker_daemon_json_state(machine):
    """Inspect /etc/docker/daemon.json using component-wise os.lstat.

    Returns one of: 'symlink', 'not-dir', 'not-regular', 'missing',
    'unreadable', 'invalid-json', 'ok-preserved', 'needs-log-opts'.
    """
    kind, _ = inspect_path(machine.root, DOCKER_DAEMON_RELATIVE)
    if kind in ('symlink', 'not-dir', 'not-regular', 'missing', 'unreadable'):
        return kind
    if kind == 'error':
        return 'unreadable'
    path = machine.path(DOCKER_DAEMON_RELATIVE)
    try:
        raw = path.read_text(encoding='utf-8')
    except PermissionError:
        return 'unreadable'
    except (OSError, UnicodeError):
        return 'invalid-json'
    try:
        data = json.loads(raw)
    except ValueError:
        return 'invalid-json'
    if not isinstance(data, dict):
        return 'invalid-json'
    if 'log-driver' in data or 'log-opts' in data:
        return 'ok-preserved'
    return 'needs-log-opts'


def gather(machine):
    sysctl_status, sysctl_override = sysctl_state(machine)
    usb_bdi_status = _managed_file_state(machine, USB_BDI_RELATIVE, USB_BDI_TEMPLATE)
    nvme_sched_status = _managed_file_state(machine, NVME_SCHED_RELATIVE, NVME_SCHED_TEMPLATE)
    docker_installed = (
        unit_file(machine, 'docker.service') is not None
        and unit_file(machine, 'docker.socket') is not None
    )
    if docker_installed:
        docker_units = docker_units_state(machine)
        docker_daemon = docker_daemon_json_state(machine)
    else:
        docker_units = {
            'status': 'not-installed',
            'socket': '',
            'service': '',
            'enable_socket': False,
            'disable_service': False,
        }
        docker_daemon = 'not-installed'
    return {
        'sysctl': sysctl_status,
        'sysctl_override': sysctl_override,
        'usb_bdi': usb_bdi_status,
        'nvme_sched': nvme_sched_status,
        'docker_installed': docker_installed,
        'docker_units': docker_units,
        'docker_daemon': docker_daemon,
    }


def _file_problems(state_value, label, dest_path):
    if state_value == 'bad-template':
        return [f'the {label} template is missing from the checkout, so /{dest_path} was not written.']
    if state_value == 'symlink':
        return [f'/{dest_path} (or a parent directory) is a symlink and was left untouched.']
    if state_value in ('not-dir', 'not-regular'):
        return [f'/{dest_path} (or a parent directory) is not a regular path and was left untouched.']
    if state_value == 'unreadable':
        return [f'/{dest_path} could not be read without root and was left untouched.']
    if state_value == 'missing':
        return [f'/{dest_path} is not installed. Rerun update-all or ./install.sh.']
    if state_value == 'differs':
        return [f'/{dest_path} differs from the Groundwork template. Rerun update-all or ./install.sh.']
    if state_value == 'unsafe':
        return [f'/{dest_path} is group-writable, world-writable, or not owned by root. Rerun update-all.']
    return []


def sysctl_problems(state):
    return _file_problems(state['sysctl'], 'agent-host sysctl', SYSCTL_RELATIVE)


def sysctl_ok_line(state):
    if state['sysctl'] == 'user-override':
        return f'ok (user override preserved at /{SYSCTL_RELATIVE})'
    if state['sysctl'] == 'user-dropin-override':
        return f'ok (user override preserved in /etc/sysctl.d/{state["sysctl_override"]})'
    return 'ok (dirty_background_bytes=64 MiB, dirty_bytes=256 MiB, vfs_cache_pressure=50)'


def udev_problems(state):
    problems = []
    problems.extend(_file_problems(state['usb_bdi'], 'USB BDI udev rule', USB_BDI_RELATIVE))
    problems.extend(_file_problems(state['nvme_sched'], 'NVMe scheduler udev rule', NVME_SCHED_RELATIVE))
    return problems


def udev_ok_line(state):
    notes = []
    if state['usb_bdi'] == 'user-override':
        notes.append(f'USB BDI user override preserved at /{USB_BDI_RELATIVE}')
    else:
        notes.append('USB BDI capped at 64 MiB (strict_limit=1)')
    if state['nvme_sched'] == 'user-override':
        notes.append(f'NVMe scheduler user override preserved at /{NVME_SCHED_RELATIVE}')
    else:
        notes.append('external NVMe scheduler=none (Apple ANS2 nvme-apple left to omarchy-mac)')
    return f'ok ({"; ".join(notes)})'


def docker_problems(state):
    if not state['docker_installed']:
        return []
    problems = []
    units = state['docker_units']
    if units['status'] == 'systemctl-missing':
        problems.append('systemctl is missing, so docker.socket and docker.service were not checked.')
    elif units['status'] == 'probe-failed':
        problems.append('systemctl did not show whether docker.socket and docker.service are enabled.')
    elif units['status'] == 'needs-change':
        if units['enable_socket']:
            problems.append('docker.socket is disabled. Enable it with: sudo systemctl enable --now docker.socket')
        if units['disable_service']:
            problems.append('docker.service starts eagerly at boot. Switch to lazy socket activation with: sudo systemctl disable docker.service')
    daemon = state['docker_daemon']
    if daemon == 'symlink':
        problems.append('/etc/docker/daemon.json (or a parent directory) is a symlink and was left untouched.')
    elif daemon in ('not-dir', 'not-regular'):
        problems.append('/etc/docker/daemon.json (or a parent directory) is not a regular file and was left untouched.')
    elif daemon == 'invalid-json':
        problems.append('/etc/docker/daemon.json is not a valid JSON object and was left untouched.')
    elif daemon == 'missing':
        problems.append('/etc/docker/daemon.json is absent (no default container log rotation). Rerun update-all or ./install.sh.')
    elif daemon == 'needs-log-opts':
        problems.append('/etc/docker/daemon.json has no log-driver or log-opts configured. Rerun update-all or ./install.sh.')
    return problems


def docker_ok_line(state):
    if not state['docker_installed']:
        return 'ok (docker not installed; skipped)'
    parts = []
    units = state['docker_units']
    if units['status'] == 'custom-unit':
        parts.append('custom /etc/systemd/system/docker.service preserved')
    elif units['status'] == 'masked':
        parts.append('masked docker unit preserved')
    else:
        parts.append('lazy docker.socket activation')
    daemon = state['docker_daemon']
    if daemon == 'unreadable':
        parts.append('/etc/docker/daemon.json unreadable without root')
    else:
        parts.append('log rotation configured in /etc/docker/daemon.json')
    return f'ok ({"; ".join(parts)})'


def sections(state):
    return (
        ('Agent-host sysctl', sysctl_problems(state), sysctl_ok_line(state)),
        ('Agent-host udev', udev_problems(state), udev_ok_line(state)),
        ('Agent-host Docker', docker_problems(state), docker_ok_line(state)),
    )


def format_report(state, brief=False):
    chunks = []
    failed = False
    for title, problems, ok in sections(state):
        if problems:
            failed = True
            if brief:
                chunks.extend(f'{title}: {problem}' for problem in problems)
            else:
                noun = 'problem' if len(problems) == 1 else 'problems'
                chunks.append(f'{title}: {len(problems)} {noun}')
                chunks.extend(f'  {problem}' for problem in problems)
        elif not brief:
            chunks.append(f'{title}: {ok}')
    return '\n'.join(chunks) + ('\n' if chunks else ''), failed


def privileged_actions(state):
    """Pending privileged steps. Empty when everything is applied or preserved."""
    actions = []
    if state['sysctl'] in ('missing', 'differs', 'unsafe'):
        actions.append(('sysctl', None, INSTALL_SECONDS))
    if state['usb_bdi'] in ('missing', 'differs', 'unsafe'):
        actions.append(('usb-bdi', None, INSTALL_SECONDS))
    if state['nvme_sched'] in ('missing', 'differs', 'unsafe'):
        actions.append(('nvme-sched', None, INSTALL_SECONDS))
    if state['docker_installed']:
        units = state['docker_units']
        if units['status'] == 'needs-change':
            if units['enable_socket']:
                actions.append(('docker-socket', ['systemctl', 'enable', '--now', 'docker.socket'], INSTALL_SECONDS))
            if units['disable_service']:
                actions.append(('docker-service', ['systemctl', 'disable', 'docker.service'], INSTALL_SECONDS))
        if state['docker_daemon'] in ('missing', 'needs-log-opts'):
            actions.append(('docker-daemon', None, INSTALL_SECONDS))
    return actions


def blocking_probe_failures(state):
    reasons = []
    if state['docker_installed'] and state['docker_units']['status'] == 'probe-failed':
        reasons.append('systemctl did not show whether docker.socket and docker.service are enabled, so Docker units were not changed.')
    return reasons


def mutations_allowed(machine):
    """Real commands may change a machine only when the root is /."""
    if not machine.real_commands:
        return True
    try:
        return machine.root.resolve() == Path('/').resolve()
    except OSError:
        return False


def terminal_available():
    try:
        fd = os.open('/dev/tty', os.O_RDWR)
    except OSError:
        return False
    os.close(fd)
    return True


def stop_child(process, group):
    try:
        if group:
            for sig in (signal.SIGSTOP, signal.SIGKILL):
                try:
                    os.killpg(process.pid, sig)
                except ProcessLookupError:
                    return
        else:
            process.kill()
    except ProcessLookupError:
        return
    except PermissionError:
        print('Could not stop a privileged child; it may still be running.', file=sys.stderr)
        return
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass


def finished_code(process):
    code = process.returncode
    if code is None:
        return 1
    if code < 0:
        return 128 - code
    return code


def is_host_binary(path):
    """True for a system binary. A fixture root must not run one."""
    try:
        resolved = str(Path(path).resolve())
    except OSError:
        return True
    return any(resolved == prefix[:-1] or resolved.startswith(prefix) for prefix in HOST_BIN_PREFIXES)


def run_process(command, timeout, environ, keep_session=False):
    process = None
    try:
        if keep_session:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, env=environ, process_group=0)
        else:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, env=environ, start_new_session=True)
        stdout, stderr = process.communicate(timeout=timeout)
        return Result(finished_code(process), stdout, stderr)
    except subprocess.TimeoutExpired:
        stop_child(process, group=True)
        return Result(124, '', f'Timed out after {timeout} seconds.')
    except KeyboardInterrupt:
        if process is not None:
            stop_child(process, group=True)
        return Result(130, '', 'Stopped.')


def default_run(environ, root):
    path = environ.get('PATH', os.defpath)
    try:
        fixture = Path(root).resolve() != Path('/').resolve()
    except OSError:
        fixture = True

    def consider(binary, label):
        if binary is None or (fixture and is_host_binary(binary)):
            raise FileNotFoundError(label)
        return binary

    def run(args, sudo=False, timeout=PROBE_SECONDS):
        if sudo and os.geteuid() != 0:
            command = [consider(shutil.which('sudo', path=path), 'sudo')]
            if not terminal_available():
                command.append('-n')
            command.extend(args)
        else:
            if Path(args[0]).is_absolute():
                command = [consider(args[0], args[0]), *args[1:]]
            else:
                command = [consider(shutil.which(args[0], path=path), args[0]), *args[1:]]
        keep_session = sudo and terminal_available()
        return run_process(command, timeout, environ, keep_session=keep_session)

    return run


def machine_from(environ, run=None, allow_live=False):
    root = agent_host_root(environ)
    if root is None:
        return None
    if root is REFUSED:
        return REFUSED
    return Machine(environ, root, run or default_run(environ, root), allow_live=allow_live,
                   real_commands=run is None)


def needs_privilege(machine):
    if machine is None or machine is REFUSED:
        return False
    if agent_tuning_opted_out(machine.environ):
        return False
    return bool(privileged_actions(gather(machine)))


def quoted(args, sudo):
    rendered = ' '.join(shlex.quote(arg) for arg in args)
    return f'sudo {rendered}' if sudo else rendered


def atomic_write_under_root(root, relative, content, preserve_mode=False):
    """Atomically write `content` to `root / relative` without following symlinks.

    Creates missing parent directories with mode 0755 (and root:root when running
    as root). Refuses any symlink or non-directory parent and any symlink or
    non-regular leaf. When `preserve_mode` is True and the leaf already exists,
    preserves its existing owner, group, and permission bits; otherwise writes
    0644 root:root. Replaces the target atomically via os.replace without
    unlinking the existing file first.
    """
    parts = Path(relative).parts
    if not parts or any(part in ('', '.', '..') or '/' in part for part in parts):
        raise ValueError(f'Unsafe relative path: {relative}')
    parents, leaf = parts[:-1], parts[-1]
    flags = os.O_RDONLY | os.O_DIRECTORY
    nofollow = getattr(os, 'O_NOFOLLOW', 0)
    dfd = os.open(str(root), flags)
    try:
        for part in parents:
            try:
                next_fd = os.open(part, flags | nofollow, dir_fd=dfd)
            except FileNotFoundError:
                os.mkdir(part, 0o755, dir_fd=dfd)
                next_fd = os.open(part, flags | nofollow, dir_fd=dfd)
                if os.geteuid() == 0:
                    os.fchown(next_fd, 0, 0)
                os.fchmod(next_fd, 0o755)
            except OSError as error:
                if error.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise OSError(error.errno, f'Refusing symlink or non-directory parent: {part}') from error
                raise
            os.close(dfd)
            dfd = next_fd

        target_mode = 0o644
        target_uid = 0
        target_gid = 0
        try:
            existing = os.lstat(leaf, dir_fd=dfd)
        except FileNotFoundError:
            existing = None
        if existing is not None:
            if stat.S_ISLNK(existing.st_mode) or not stat.S_ISREG(existing.st_mode):
                raise OSError(errno.ELOOP, f'Refusing symlink or non-regular target: {leaf}')
            if preserve_mode:
                target_mode = stat.S_IMODE(existing.st_mode)
                target_uid = existing.st_uid
                target_gid = existing.st_gid

        tmp_name = f'.{leaf}.groundwork-{os.getpid()}-{secrets.token_hex(6)}'
        tmp_fd = os.open(
            tmp_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow,
            target_mode,
            dir_fd=dfd,
        )
        try:
            data = content.encode('utf-8')
            view = memoryview(data)
            while view:
                written = os.write(tmp_fd, view)
                view = view[written:]
            os.fchmod(tmp_fd, target_mode)
            if os.geteuid() == 0:
                os.fchown(tmp_fd, target_uid, target_gid)
            os.fsync(tmp_fd)
        except Exception:
            os.close(tmp_fd)
            try:
                os.unlink(tmp_name, dir_fd=dfd)
            except OSError:
                pass
            raise
        os.close(tmp_fd)
        try:
            os.replace(tmp_name, leaf, src_dir_fd=dfd, dst_dir_fd=dfd)
        except Exception:
            try:
                os.unlink(tmp_name, dir_fd=dfd)
            except OSError:
                pass
            raise
    finally:
        os.close(dfd)


def _install_text(machine, content, relative, prefix, preserve_mode=False):
    handle = tempfile.NamedTemporaryFile('w', encoding='utf-8', prefix=prefix, delete=False)
    try:
        handle.write(content)
        handle.close()
        mode_flag = 'preserve' if preserve_mode else '0644'
        return machine.run(
            [sys.executable, str(Path(__file__).resolve()), '_write',
             str(machine.root), str(relative), handle.name, mode_flag],
            sudo=True, timeout=INSTALL_SECONDS)
    finally:
        handle.close()
        if os.path.exists(handle.name):
            os.unlink(handle.name)


def _sysctl_reload_command(machine, dest):
    """Return a fixed trusted reload command under machine.root, or None."""
    kind, _ = inspect_path(machine.root, TRUSTED_SYSCTL_BIN)
    if kind == 'regular':
        return ['/' + str(TRUSTED_SYSCTL_BIN), '--load', dest]
    kind, _ = inspect_path(machine.root, TRUSTED_SYSTEMD_SYSCTL_BIN)
    if kind == 'regular':
        return ['/' + str(TRUSTED_SYSTEMD_SYSCTL_BIN), dest]
    return None


def install_sysctl(machine):
    content = SYSCTL_TEMPLATE.read_text(encoding='utf-8')
    result = _install_text(machine, content, SYSCTL_RELATIVE, 'groundwork-sysctl-')
    if result.returncode != 0:
        return result
    dest = str(machine.path(SYSCTL_RELATIVE))
    cmd = _sysctl_reload_command(machine, dest)
    if cmd is None:
        return Result(1, '', f'Neither /{TRUSTED_SYSCTL_BIN} nor /{TRUSTED_SYSTEMD_SYSCTL_BIN} is installed.')
    return machine.run(cmd, sudo=True, timeout=INSTALL_SECONDS)


def install_docker_daemon_json(machine):
    kind, _ = inspect_path(machine.root, DOCKER_DAEMON_RELATIVE)
    if kind in ('symlink', 'not-dir', 'not-regular', 'unreadable', 'error'):
        return Result(1, '', f'Refusing {kind} at /{DOCKER_DAEMON_RELATIVE}.')
    destination = machine.path(DOCKER_DAEMON_RELATIVE)
    preserve_mode = False
    if kind == 'regular':
        preserve_mode = True
        try:
            data = json.loads(destination.read_text(encoding='utf-8'))
        except (OSError, UnicodeError, ValueError) as error:
            return Result(1, '', f'/{DOCKER_DAEMON_RELATIVE} could not be read or parsed: {error}')
        if not isinstance(data, dict):
            return Result(1, '', f'/{DOCKER_DAEMON_RELATIVE} is not a JSON object.')
        if 'log-driver' in data or 'log-opts' in data:
            return Result(0, '')
        merged = dict(data)
        merged['log-driver'] = DOCKER_DEFAULT_LOG_DRIVER
        merged['log-opts'] = dict(DOCKER_DEFAULT_LOG_OPTS)
    else:
        merged = {
            'log-driver': DOCKER_DEFAULT_LOG_DRIVER,
            'log-opts': dict(DOCKER_DEFAULT_LOG_OPTS),
        }
    content = json.dumps(merged, indent=2) + '\n'
    return _install_text(machine, content, DOCKER_DAEMON_RELATIVE, 'groundwork-docker-',
                         preserve_mode=preserve_mode)


def apply_agent_host(machine):
    """Return 0 when every applicable step is done. A test root never needs allow_live."""
    if machine is None:
        return 0
    if machine is REFUSED:
        print('GROUNDWORK_AGENT_HOST_ROOT, GROUNDWORK_TEST_ROOT, and INSTALL_FIXTURE are test-only. '
              'Unset them and rerun; nothing was changed.', file=sys.stderr)
        return 64
    if agent_tuning_opted_out(machine.environ):
        return 0
    if machine.root.resolve() == Path('/').resolve() and not machine.allow_live:
        print('Refusing to apply agent-host tuning on this machine without GROUNDWORK_AGENT_HOST_APPLY=1. '
              'Run ./install.sh or update-all.', file=sys.stderr)
        return 1
    state = gather(machine)
    failed = False
    for reason in blocking_probe_failures(state):
        print(reason, file=sys.stderr)
        failed = True
    for key, label in (('sysctl', 'agent-host sysctl'), ('usb_bdi', 'USB BDI udev rule'),
                       ('nvme_sched', 'NVMe scheduler udev rule')):
        if state[key] == 'bad-template':
            print(f'The {label} template is missing from the checkout, so it was not written.', file=sys.stderr)
            failed = True
        elif state[key] in ('symlink', 'not-dir', 'not-regular', 'unreadable'):
            print(f'Refusing {state[key]} for {label}; left untouched.', file=sys.stderr)
            failed = True
    if state['docker_installed'] and state['docker_daemon'] in ('symlink', 'not-dir', 'not-regular', 'invalid-json'):
        print(f'/etc/docker/daemon.json ({state["docker_daemon"]}) was left untouched.', file=sys.stderr)
        failed = True
    actions = privileged_actions(state)
    if actions and not mutations_allowed(machine):
        print('Agent-host commands are not run when the root is a fixture. Nothing was changed.',
              file=sys.stderr)
        return 64
    udev_changed = False
    docker_socket_failed = False
    for kind, command, timeout in actions:
        if kind == 'docker-service' and docker_socket_failed:
            print('Leaving docker.service enabled because docker.socket could not be enabled.', file=sys.stderr)
            failed = True
            continue
        try:
            if kind == 'sysctl':
                print('Applying agent-host sysctl tuning (64 MiB / 256 MiB dirty writeback, vfs_cache_pressure=50).')
                result = install_sysctl(machine)
            elif kind == 'usb-bdi':
                print('Installing USB BDI writeback cap udev rule (64 MiB, strict_limit=1).')
                result = _install_text(
                    machine, USB_BDI_TEMPLATE.read_text(encoding='utf-8'),
                    USB_BDI_RELATIVE, 'groundwork-usb-bdi-')
                if result.returncode == 0:
                    udev_changed = True
            elif kind == 'nvme-sched':
                print('Installing external NVMe scheduler udev rule (none, excluding Apple ANS2 nvme-apple).')
                result = _install_text(
                    machine, NVME_SCHED_TEMPLATE.read_text(encoding='utf-8'),
                    NVME_SCHED_RELATIVE, 'groundwork-nvme-sched-')
                if result.returncode == 0:
                    udev_changed = True
            elif kind == 'docker-daemon':
                print('Configuring default Docker json-file log rotation (20m x 3) in /etc/docker/daemon.json.')
                result = install_docker_daemon_json(machine)
            else:
                print(f'Running: {quoted(command, sudo=True)}', flush=True)
                result = machine.run(command, sudo=True, timeout=timeout)
        except FileNotFoundError as error:
            print(f'{kind} was not applied. {error} is missing.', file=sys.stderr)
            failed = True
            if kind == 'docker-socket':
                docker_socket_failed = True
            continue
        if result.returncode == 130:
            print('Stopped. This agent-host step did not finish.', file=sys.stderr)
            return 130
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            extra = f' Run: {quoted(command, sudo=True)}.' if command else ''
            print(f'{kind} was not applied.{extra} {detail}'.rstrip(), file=sys.stderr)
            failed = True
            if kind == 'docker-socket':
                docker_socket_failed = True
    if udev_changed:
        try:
            reload_result = machine.run(['udevadm', 'control', '--reload'], sudo=True, timeout=INSTALL_SECONDS)
            if reload_result.returncode != 0:
                detail = reload_result.stderr.strip() or reload_result.stdout.strip()
                print(f'udevadm control --reload failed. {detail}'.rstrip(), file=sys.stderr)
                failed = True
        except FileNotFoundError as error:
            print(f'udev rules were not reloaded. {error} is missing.', file=sys.stderr)
            failed = True
    return 1 if failed else 0


def _run_write_command(args):
    if len(args) != 4 or args[3] not in ('0644', 'preserve'):
        print('Usage: groundwork-agent-host _write ROOT RELATIVE SOURCE (0644|preserve)', file=sys.stderr)
        return 64
    root, relative, source_path, mode_flag = args
    try:
        content = Path(source_path).read_text(encoding='utf-8')
        atomic_write_under_root(Path(root), Path(relative), content, preserve_mode=(mode_flag == 'preserve'))
    except (OSError, UnicodeError, ValueError) as error:
        print(f'Atomic write failed for {relative}: {error}', file=sys.stderr)
        return 1
    return 0


def main(argv=None, environ=None):
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == '_write':
        return _run_write_command(raw_argv[1:])
    parser = argparse.ArgumentParser(prog='groundwork-agent-host')
    parser.add_argument('command', choices=('needed', 'apply'))
    args = parser.parse_args(raw_argv)
    environ = dict(os.environ if environ is None else environ)
    allow_live = environ.get('GROUNDWORK_AGENT_HOST_APPLY') == '1' and args.command == 'apply'
    machine = machine_from(environ, allow_live=allow_live)
    if machine is REFUSED:
        print('GROUNDWORK_AGENT_HOST_ROOT, GROUNDWORK_TEST_ROOT, and INSTALL_FIXTURE are test-only. '
              'Unset them and rerun; nothing was changed.', file=sys.stderr)
        return 64
    if args.command == 'needed':
        return 0 if needs_privilege(machine) else 1
    try:
        return apply_agent_host(machine)
    except KeyboardInterrupt:
        print('Stopped. This agent-host step did not finish.', file=sys.stderr)
        return 130


if __name__ == '__main__':
    sys.exit(main())
