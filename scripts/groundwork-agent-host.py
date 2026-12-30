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
AGENT_SLICE_MARKER = '# Managed by groundwork-omarchy-mac-arm64'
CONFIG_DIR = Path(__file__).resolve().parent.parent / 'config'

AGENT_SLICE_NAME = 'app-agents.slice'
AGENT_SLICE_RELATIVE = Path('systemd/user') / AGENT_SLICE_NAME
AGENT_SLICE_TEMPLATE = CONFIG_DIR / AGENT_SLICE_NAME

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
TRUSTED_BTRFS_BIN = Path('usr/bin/btrfs')
TRUSTED_DOCKER_BINS = (Path('usr/bin/docker'), Path('usr/bin/dockerd'))
DOCKER_VAR_LIB_PARENT_RELATIVE = Path('var/lib')
DOCKER_VAR_LIB_RELATIVE = Path('var/lib/docker')
BTRFS_SUBVOL_INODE = 256
TRUSTED_PYTHON_BIN = '/usr/bin/python3'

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


def _has_agent_slice_marker(text):
    lines = text.splitlines()
    return bool(lines) and lines[0].strip().startswith(AGENT_SLICE_MARKER)


def user_config_base(environ):
    """Return Path to XDG_CONFIG_HOME (or ~/.config), or None when HOME is unset."""
    config_home = environ.get('XDG_CONFIG_HOME') or ''
    if config_home:
        return Path(config_home)
    home = environ.get('HOME') or ''
    if not home:
        return None
    return Path(home) / '.config'


def agent_slice_state(environ, template=None):
    """Inspect ~/.config/systemd/user/app-agents.slice using component-wise os.lstat.

    Returns one of: 'bad-template', 'no-home', 'symlink', 'not-dir', 'not-regular',
    'unreadable', 'missing', 'user-override', 'differs', 'ok'.
    """
    tmpl = AGENT_SLICE_TEMPLATE if template is None else Path(template)
    try:
        expected = tmpl.read_text(encoding='utf-8')
    except OSError:
        return 'bad-template'
    config_base = user_config_base(environ)
    if config_base is None:
        return 'no-home'
    try:
        base_st = os.lstat(config_base)
    except FileNotFoundError:
        return 'missing'
    except PermissionError:
        return 'unreadable'
    except OSError:
        return 'unreadable'
    if stat.S_ISLNK(base_st.st_mode):
        return 'symlink'
    if not stat.S_ISDIR(base_st.st_mode):
        return 'not-dir'
    kind, _ = inspect_path(config_base, AGENT_SLICE_RELATIVE)
    if kind in ('symlink', 'not-dir', 'not-regular', 'unreadable', 'missing'):
        return kind
    if kind == 'error':
        return 'unreadable'
    dest = config_base / AGENT_SLICE_RELATIVE
    try:
        current = dest.read_text(encoding='utf-8')
    except PermissionError:
        return 'unreadable'
    except (OSError, UnicodeError):
        return 'user-override'
    if not _has_agent_slice_marker(current):
        return 'user-override'
    if current != expected:
        return 'differs'
    return 'ok'


def _user_systemd_active(environ, run=None):
    """Best-effort check for an active systemd --user manager."""
    runtime_dir = environ.get('XDG_RUNTIME_DIR') or ''
    if runtime_dir:
        sock = Path(runtime_dir) / 'systemd' / 'private'
        try:
            if stat.S_ISSOCK(os.lstat(sock).st_mode):
                return True
        except OSError:
            pass
    systemctl = shutil.which('systemctl', path=environ.get('PATH', ''))
    if not systemctl:
        return False
    if run is not None:
        try:
            res = run(['systemctl', '--user', 'show-environment'], sudo=False, timeout=PROBE_SECONDS)
            return res.returncode == 0
        except FileNotFoundError:
            return False
    res = run_process([systemctl, '--user', 'show-environment'], PROBE_SECONDS, environ)
    return res.returncode == 0


def apply_agent_slice(environ, run=None, template=None):
    """Install ~/.config/systemd/user/app-agents.slice without sudo (decision 0028).

    Skips when agent_tuning is opted out in omarchy.json. Never follows symlinks
    and never overwrites a user-customized file lacking AGENT_SLICE_MARKER.
    Reloads systemd --user best-effort when the user bus is active.
    """
    if agent_tuning_opted_out(environ):
        return 0
    tmpl = AGENT_SLICE_TEMPLATE if template is None else Path(template)
    state = agent_slice_state(environ, template=tmpl)
    if state in ('ok', 'user-override', 'no-home'):
        return 0
    if state == 'bad-template':
        print('The app-agents.slice template is missing from the checkout, so it was not written.',
              file=sys.stderr)
        return 1
    if state in ('symlink', 'not-dir', 'not-regular', 'unreadable'):
        print(f'Refusing {state} for app-agents.slice; left untouched.', file=sys.stderr)
        return 1
    config_base = user_config_base(environ)
    if config_base is None:
        return 0
    # Ensure XDG_CONFIG_HOME itself exists without following a symlink.
    try:
        base_st = os.lstat(config_base)
        if stat.S_ISLNK(base_st.st_mode) or not stat.S_ISDIR(base_st.st_mode):
            print(f'Refusing non-directory or symlink at {config_base}; left untouched.', file=sys.stderr)
            return 1
    except FileNotFoundError:
        config_base.mkdir(parents=True, mode=0o755, exist_ok=True)
    except OSError as error:
        print(f'Could not inspect {config_base}: {error}', file=sys.stderr)
        return 1
    expected = tmpl.read_text(encoding='utf-8')
    try:
        atomic_write_under_root(config_base, AGENT_SLICE_RELATIVE, expected, preserve_mode=False)
    except (OSError, ValueError) as error:
        print(f'Could not install app-agents.slice: {error}', file=sys.stderr)
        return 1
    # Best-effort reload when the user systemd bus is active.
    if _user_systemd_active(environ, run=run):
        if run is not None:
            try:
                run(['systemctl', '--user', 'daemon-reload'], sudo=False, timeout=PROBE_SECONDS)
            except FileNotFoundError:
                pass
        else:
            systemctl = shutil.which('systemctl', path=environ.get('PATH', ''))
            if systemctl:
                run_process([systemctl, '--user', 'daemon-reload'], PROBE_SECONDS, environ)
    return 0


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


def trusted_python_for_sudo():
    """Prefer system /usr/bin/python3 over sys.executable when re-invoking under sudo."""
    if os.path.isfile(TRUSTED_PYTHON_BIN) and os.access(TRUSTED_PYTHON_BIN, os.X_OK):
        return TRUSTED_PYTHON_BIN
    return sys.executable


def _unescape_mountinfo_path(raw):
    """Decode octal escapes (e.g. \\040) used in /proc/self/mountinfo mount points."""
    out = []
    i = 0
    n = len(raw)
    while i < n:
        if raw[i] == '\\' and i + 3 < n and all(c in '01234567' for c in raw[i + 1:i + 4]):
            out.append(chr(int(raw[i + 1:i + 4], 8)))
            i += 4
        else:
            out.append(raw[i])
            i += 1
    return ''.join(out)


def _read_mountinfo(machine):
    """Return list of (mount_point, fstype) from /proc/self/mountinfo under machine.root, or None."""
    mountinfo = machine.path('proc/self/mountinfo')
    try:
        raw = mountinfo.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    mounts = []
    for line in raw.splitlines():
        before, sep, after = line.partition(' - ')
        if not sep:
            continue
        left = before.split()
        right = after.split()
        if len(left) < 5 or not right:
            continue
        mp = _unescape_mountinfo_path(left[4])
        fstype = right[0]
        mounts.append((mp, fstype))
    return mounts


def _mount_fstype_for(mounts, target):
    """Longest-prefix mountpoint match for `target` in parsed mountinfo.

    Later entries at the same mountpoint win (matching Linux overmount semantics,
    e.g. btrfs mounted over rootfs at `/`).
    """
    norm_target = '/' if not target.rstrip('/') else target.rstrip('/')
    best_len = -1
    best_fs = None
    for mp, fstype in mounts:
        norm_mp = '/' if not mp.rstrip('/') else mp.rstrip('/')
        if norm_target == norm_mp or norm_mp == '/' or norm_target.startswith(norm_mp + '/'):
            if len(norm_mp) >= best_len:
                best_len = len(norm_mp)
                best_fs = fstype
    return best_fs


def _docker_binary_present(machine):
    for rel in TRUSTED_DOCKER_BINS:
        kind, st = inspect_path(machine.root, rel)
        if kind == 'regular' and (st.st_mode & 0o111) != 0:
            return True
    return False


def _unit_is_inactive(machine, unit):
    result, missing = probe(machine, ['systemctl', 'is-active', unit])
    if missing or result.returncode == 124:
        return False
    state = result.stdout.strip()
    return state in ('inactive', 'dead', 'failed')


def docker_btrfs_state(machine):
    """Inspect /var/lib/docker Btrfs subvolume isolation without mutating anything.

    Returns one of:
      'not-applicable', 'not-btrfs', 'symlink', 'not-dir', 'unreadable',
      'isolated-subvolume', 'isolated-mount', 'absent',
      'empty-dir-inactive', 'empty-dir-docker-active', 'populated-dir'.
    """
    if not _docker_binary_present(machine):
        return 'not-applicable'
    btrfs_kind, btrfs_st = inspect_path(machine.root, TRUSTED_BTRFS_BIN)
    if btrfs_kind != 'regular' or (btrfs_st.st_mode & 0o111) == 0:
        return 'not-applicable'
    mounts = _read_mountinfo(machine)
    is_docker_mount = False
    if mounts is not None:
        if _mount_fstype_for(mounts, '/var/lib') != 'btrfs':
            return 'not-btrfs'
        is_docker_mount = any(mp == '/var/lib/docker' for mp, _ in mounts)
    else:
        try:
            is_live = machine.root.resolve() == Path('/').resolve()
        except OSError:
            is_live = False
        if not is_live:
            return 'not-btrfs'
        res, missing = probe(machine, ['stat', '-f', '-c', '%T', '/var/lib'])
        if missing or res.returncode != 0 or res.stdout.strip() != 'btrfs':
            return 'not-btrfs'
    parent_kind = inspect_dir(machine.root, DOCKER_VAR_LIB_PARENT_RELATIVE)
    if parent_kind == 'symlink':
        return 'symlink'
    if parent_kind in ('not-dir', 'missing'):
        return 'not-dir'
    if parent_kind in ('unreadable', 'error'):
        return 'unreadable'
    docker_path = machine.path(DOCKER_VAR_LIB_RELATIVE)
    try:
        st = os.lstat(docker_path)
    except FileNotFoundError:
        return 'absent'
    except PermissionError:
        return 'unreadable'
    except OSError:
        return 'unreadable'
    if stat.S_ISLNK(st.st_mode):
        return 'symlink'
    if not stat.S_ISDIR(st.st_mode):
        return 'not-dir'
    if is_docker_mount:
        return 'isolated-mount'
    if st.st_ino == BTRFS_SUBVOL_INODE:
        return 'isolated-subvolume'
    try:
        entries = os.listdir(docker_path)
    except PermissionError:
        # os.lstat already proved this is an unisolated plain directory on Btrfs
        # (not a mountpoint and st_ino != 256), typically 0710 root:root from dockerd.
        return 'unisolated-dir-unreadable'
    except OSError:
        return 'unisolated-dir-unreadable'
    if entries:
        return 'populated-dir'
    if _unit_is_inactive(machine, 'docker.service') and _unit_is_inactive(machine, 'docker.socket'):
        return 'empty-dir-inactive'
    return 'empty-dir-docker-active'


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
        'docker_btrfs': docker_btrfs_state(machine),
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
    if state.get('docker_btrfs') in ('absent', 'empty-dir-inactive'):
        actions.append(('docker-btrfs', None, INSTALL_SECONDS))
    if state['docker_installed']:
        if state['docker_daemon'] in ('missing', 'needs-log-opts'):
            actions.append(('docker-daemon', None, INSTALL_SECONDS))
        units = state['docker_units']
        if units['status'] == 'needs-change':
            if units['enable_socket']:
                actions.append(('docker-socket', ['systemctl', 'enable', '--now', 'docker.socket'], INSTALL_SECONDS))
            if units['disable_service']:
                actions.append(('docker-service', ['systemctl', 'disable', 'docker.service'], INSTALL_SECONDS))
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
            [trusted_python_for_sudo(), str(Path(__file__).resolve()), '_write',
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


def _live_docker_units_inactive():
    """Return True only when both docker.service and docker.socket report inactive."""
    systemctl = '/usr/bin/systemctl' if os.path.isfile('/usr/bin/systemctl') else shutil.which('systemctl')
    if not systemctl:
        return False
    for unit in ('docker.service', 'docker.socket'):
        try:
            res = subprocess.run(
                [systemctl, 'is-active', unit],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=PROBE_SECONDS,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        if res.stdout.strip() not in ('inactive', 'dead', 'failed'):
            return False
    return True


def create_docker_btrfs_subvolume_under_root(root, btrfs_bin='/usr/bin/btrfs', check_units_inactive=None):
    """Safely create a nested Btrfs subvolume at `root / var/lib/docker` (mode 0710).

    Never follows symlinks and never removes or modifies a populated directory.
    Re-verifies docker.service and docker.socket inactivity immediately before
    removing an empty directory, and restores the empty directory with its saved
    mode if `btrfs subvolume create` fails.
    """
    root_path = Path(root)
    nofollow = getattr(os, 'O_NOFOLLOW', 0)
    flags = os.O_RDONLY | os.O_DIRECTORY
    dfd = os.open(str(root_path), flags)
    try:
        for part in ('var', 'lib'):
            try:
                next_fd = os.open(part, flags | nofollow, dir_fd=dfd)
            except OSError as error:
                raise OSError(error.errno, f'Refusing missing, symlink, or non-directory parent: {part}') from error
            os.close(dfd)
            dfd = next_fd
        try:
            existing = os.lstat('docker', dir_fd=dfd)
        except FileNotFoundError:
            existing = None
        removed_mode = None
        if existing is not None:
            if stat.S_ISLNK(existing.st_mode) or not stat.S_ISDIR(existing.st_mode):
                raise OSError(errno.ELOOP, 'Refusing symlink or non-directory at var/lib/docker')
            if existing.st_ino == BTRFS_SUBVOL_INODE:
                return 0
            if check_units_inactive is not None:
                units_inactive = check_units_inactive()
            else:
                try:
                    is_live = root_path.resolve() == Path('/').resolve()
                except OSError:
                    is_live = False
                units_inactive = _live_docker_units_inactive() if is_live else True
            if not units_inactive:
                raise OSError(errno.EBUSY, 'Refusing to remove var/lib/docker while Docker units are active or unknown')
            saved_mode = stat.S_IMODE(existing.st_mode)
            # Kernel-atomic rmdir fails with ENOTEMPTY if populated; never deletes data.
            os.rmdir('docker', dir_fd=dfd)
            removed_mode = saved_mode
        dest = str(root_path / 'var' / 'lib' / 'docker')
        try:
            result = subprocess.run(
                [btrfs_bin, 'subvolume', 'create', dest],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=INSTALL_SECONDS,
            )
            if result.returncode != 0:
                detail = result.stderr.strip() or result.stdout.strip()
                raise OSError(errno.EIO, f'btrfs subvolume create failed: {detail}')
        except Exception:
            if removed_mode is not None:
                try:
                    os.mkdir('docker', removed_mode, dir_fd=dfd)
                    restore_fd = os.open('docker', flags | nofollow, dir_fd=dfd)
                    try:
                        os.fchmod(restore_fd, removed_mode)
                    finally:
                        os.close(restore_fd)
                except OSError:
                    pass
            raise
        subvol_fd = os.open('docker', flags | nofollow, dir_fd=dfd)
        try:
            os.fchmod(subvol_fd, 0o710)
        finally:
            os.close(subvol_fd)
    finally:
        os.close(dfd)
    return 0


def install_docker_btrfs_subvolume(machine):
    btrfs_cmd = '/' + str(TRUSTED_BTRFS_BIN)
    return machine.run(
        [trusted_python_for_sudo(), str(Path(__file__).resolve()), '_create_docker_subvol',
         str(machine.root), btrfs_cmd],
        sudo=True, timeout=INSTALL_SECONDS)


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
    if state.get('docker_btrfs') in ('symlink', 'not-dir'):
        print(f'/var/lib/docker ({state["docker_btrfs"]}) was left untouched.', file=sys.stderr)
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
            elif kind == 'docker-btrfs':
                print('Creating nested Btrfs subvolume at /var/lib/docker (mode 0710) for Snapper exclusion.')
                result = install_docker_btrfs_subvolume(machine)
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


def _run_create_docker_subvol_command(args):
    if len(args) != 2:
        print('Usage: groundwork-agent-host _create_docker_subvol ROOT BTRFS_BIN', file=sys.stderr)
        return 64
    root, btrfs_bin = args
    try:
        return create_docker_btrfs_subvolume_under_root(Path(root), btrfs_bin=btrfs_bin)
    except (OSError, subprocess.SubprocessError) as error:
        print(f'Btrfs subvolume creation failed for var/lib/docker: {error}', file=sys.stderr)
        return 1


def main(argv=None, environ=None):
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == '_write':
        return _run_write_command(raw_argv[1:])
    if raw_argv and raw_argv[0] == '_create_docker_subvol':
        return _run_create_docker_subvol_command(raw_argv[1:])
    parser = argparse.ArgumentParser(prog='groundwork-agent-host')
    parser.add_argument('command', choices=('needed', 'apply', 'apply-user'))
    args = parser.parse_args(raw_argv)
    environ = dict(os.environ if environ is None else environ)
    if args.command == 'apply-user':
        try:
            return apply_agent_slice(environ)
        except KeyboardInterrupt:
            print('Stopped. This agent-host step did not finish.', file=sys.stderr)
            return 130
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
