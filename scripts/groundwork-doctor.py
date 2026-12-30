#!/usr/bin/env python3
# Groundwork doctor (decision 0021)
"""Check this machine for problems with a known fix and print that fix. Changes nothing.

  groundwork-doctor [--brief]

Checks:
  host tools  lsof, ps with `-o lstart=`, rg, jq, shellcheck, ssh, and git, the
              binaries common scripts and test harnesses assume (issue #130).
              Each missing tool is printed with the exact command that installs it.
  temp storage  /tmp's backing (tmpfs or disk), the tmp.mount mask (or that its
              state is unknown), a reboot still pending after the mask, an
              /etc/fstab /tmp line or a custom /etc/systemd/system/tmp.mount
              unit (setup skips the mask for either), upstream tmpfiles ageing
              of /tmp and a masked systemd-tmpfiles-clean.timer, and the scratch roots
              omarchy.json names (decision 0022, issue #138). A checkout without
              the temp-storage helper reports that gap.
  antigravity agy from the antigravity-cli package (issue 162). Missing agy is
              reported when the setup choice is on. When the feed version is in
              antigravity-cli-rejected.json for this page size, that line says
              the version was refused and does not suggest installing it. A
              version older than 1.5.1 cannot satisfy T3 Code's Antigravity
              provider. 1.5.1 through 1.5.11 still runs; 1.5.12 or newer is
              recommended. The probe is `agy --version` only.
              `--without-antigravity` skips this check.
  rex         rex server/CLI, little-arms desktop client, ~/.config/rex/init.lua,
              and the user systemd service when systemd --user is active (issue 164).
              `--without-rex` skips this check.
  remmina     remmina binary, its VNC plugin (/usr/lib/remmina/plugins/remmina-plugin-vnc.so),
              and libvncserver (/usr/lib/libvncclient.so*) for controlling remote Macs
              over Tailscale (issue #173). Read-only; never launches remmina.
  t3 code     read-only aggregate disk usage of ~/.config/t3code-v2/IndexedDB
              without opening the database (issue #170). Warns when it exceeds
              512 MiB and points to the safe `thread` object store recovery step.
              Skipped when T3 Code's IndexedDB directory is absent.
  syncthing   read-only groundwork-obsidian folder state from
              scripts/groundwork-syncthing.py (issue #115). Skipped when neither
              syncthing nor syncthing.json is present.
  github https owner-routed GitHub HTTPS credentials via
              core/git-credential/check-github-https.sh --root ~/code --root
              ~/worktrees, plus verifying that the Groundwork owner-routed gh
              wrapper is installed at ~/.local/state/omarchy/agent-accounts/bin/gh
              and is first on PATH (issues #187, #191). Skipped when
              github-https.gitconfig is absent and no mapped gh account is
              logged in.
  storage     TRIM through LUKS and the plocate prune drop-in (decision 0023).
              Each gap is printed with the command that fixes it. A directory
              property cannot choose a zstd level, so that check does not set
              one. A checkout without the storage helper reports that gap.
              Nothing here enables discards, starts a timer, or sets a property.
              --help and bad usage do not need either helper.
  agent host  agent-host sysctl (64 MiB / 256 MiB dirty writeback and
              vfs_cache_pressure=50), USB BDI 64 MiB cap and external NVMe
              scheduler udev rules (excluding Apple ANS2 nvme-apple), lazy
              docker.socket boot activation, and /etc/docker/daemon.json log
              rotation (decision 0027, issue #213). Skipped when
              `--without-agent-tuning` is saved in omarchy.json.
  host health read-only warnings for kernel log floods (>10/min in the last
              10 minutes), /tmp top-level entry buildup (>100,000 entries,
              bounded scan), failed systemd --user units, unpackaged
              /usr/local/bin/asahi-fanctl, and stray git checkouts/worktrees
              under ~/.cache. Each probe skips gracefully when its host tool or
              subsystem is unavailable.

--brief prints only problems, one line each, and nothing when every check
passes. update-all runs it that way, after the update, next to its other reports.

Exit status: 0 when every check passes (or with --brief), 1 when a check
fails, 2 for bad usage.
"""
import argparse
from collections import Counter
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

# (command, Arch package, install command). Setup and update-all install lsof
# and shellcheck; Omarchy ships the rest. shellcheck has no aarch64 build in
# Arch Linux ARM or the Omarchy feed (checked 2026-11-03), so it comes from the
# AUR's shellcheck-bin, upstream's static release. See decision 0021.
HOST_TOOLS = (
    ('lsof', 'lsof', 'sudo pacman -S --needed lsof'),
    ('ps', 'procps-ng', 'sudo pacman -S --needed procps-ng'),
    ('rg', 'ripgrep', 'sudo pacman -S --needed ripgrep'),
    ('jq', 'jq', 'sudo pacman -S --needed jq'),
    ('shellcheck', 'shellcheck-bin', 'omarchy pkg aur add shellcheck-bin'),
    ('ssh', 'openssh', 'sudo pacman -S --needed openssh'),
    ('git', 'git', 'sudo pacman -S --needed git'),
)
PS_PROBE_SECONDS = 5
# T3 Code's Antigravity provider needs agy 1.5.1. 1.5.12 or newer is what
# current Omarchy feeds ship and what this layer recommends (issue 162).
AGY_MINIMUM = (1, 5, 1)
AGY_RECOMMENDED = (1, 5, 12)
AGY_PROBE_SECONDS = 5
AGY_VERSION = re.compile(r'(\d+)\.(\d+)\.(\d+)')
T3_INDEXEDDB_WARN_BYTES = 512 * 1024 * 1024
REMMINA_VNC_PLUGIN = Path('usr/lib/remmina/plugins/remmina-plugin-vnc.so')
REMMINA_VNC_LIB_DIR = Path('usr/lib')
REMMINA_VNC_LIB_GLOB = 'libvncclient.so*'
HOST_HEALTH_PROBE_SECONDS = 5
KERNEL_LOG_WINDOW_MINUTES = 10
KERNEL_LOG_FLOOD_MAX_COUNT = 100
TMP_ENTRY_WARN_THRESHOLD = 100_000
ASAHI_FANCTL_RELPATH = Path('usr/local/bin/asahi-fanctl')
CACHE_GIT_ALLOWLIST = frozenset({
    'yay', 'paru', 'pre-commit', 'uv', 'pip', 'cargo', 'go', 'Homebrew', 'nvim', 'tmux',
})
CACHE_GIT_ALLOWLIST_LOWER = frozenset(name.lower() for name in CACHE_GIT_ALLOWLIST)
CACHE_SCAN_LIMIT = 10_000
SYSLOG_KERNEL_PREFIX = re.compile(r'^[A-Z][a-z]{2}\s+\d+\s+\d{2}:\d{2}:\d{2}\s+\S+\s+kernel:\s*')
KERNEL_TIMESTAMP_PREFIX = re.compile(r'^\[\s*\d+\.\d+\]\s*')
HEX_TOKEN = re.compile(r'0x[0-9a-fA-F]+')
INT_TOKEN = re.compile(r'\b\d+\b')


def load_storage():
    """The storage helper beside this script, or None when this checkout does not have it."""
    path = Path(__file__).with_name('groundwork-storage.py')
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location('groundwork_storage', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


STORAGE = load_storage()


def load_agent_host():
    """The agent-host helper beside this script, or None when this checkout does not have it."""
    path = Path(__file__).with_name('groundwork-agent-host.py')
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location('groundwork_agent_host', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


AGENT_HOST = load_agent_host()


def ps_supports_lstart(ps, environ):
    """True when this ps prints a start time for `-o lstart=` (procps-ng does; busybox does not)."""
    try:
        result = subprocess.run([ps, '-o', 'lstart=', '-p', str(os.getpid())], env=environ,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                errors='replace', timeout=PS_PROBE_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout.strip() != ''


def host_tool_problems(environ):
    """One line per missing or unusable host tool; empty when all are present."""
    path = environ.get('PATH', '')
    problems = []
    for command, package, install in HOST_TOOLS:
        found = shutil.which(command, path=path)
        if not found:
            problems.append(f'{command} is missing ({package}). Install it with: {install}')
        elif command == 'ps' and not ps_supports_lstart(found, environ):
            problems.append(f'{found} does not support `ps -o lstart=`, which lock-liveness checks read. '
                            f'Install {package} with: {install}')
    return problems


def antigravity_opted_out(environ):
    """True only when omarchy.json saves antigravity as false. A missing or broken file stays on."""
    home = environ.get('HOME') or ''
    if not home:
        return False
    config_home = environ.get('XDG_CONFIG_HOME') or str(Path(home) / '.config')
    path = Path(config_home) / 'groundwork' / 'omarchy.json'
    try:
        if path.is_symlink() or not path.is_file():
            return False
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError):
        return False
    return isinstance(value, dict) and value.get('antigravity') is False


def parse_agy_version(text):
    """The first x.y.z in `text`, or None."""
    match = AGY_VERSION.search(text or '')
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


def read_agy_version(agy, environ):
    """Version tuple from `agy --version`, or None when it cannot be read.

    stdin is closed and the wait is bounded. This does not pass --help.
    """
    try:
        result = subprocess.run([agy, '--version'], env=environ, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, errors='replace',
                                timeout=AGY_PROBE_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return parse_agy_version(result.stdout + '\n' + result.stderr)


def antigravity_state_dir(environ):
    state_home = environ.get('XDG_STATE_HOME') or ''
    if not state_home:
        home = environ.get('HOME') or ''
        if not home:
            return None
        state_home = str(Path(home) / '.local' / 'state')
    return Path(state_home) / 'groundwork'


def antigravity_cli_feed_version(environ):
    """Version `pacman -Si antigravity-cli` offers, or None when it cannot be read."""
    probe = dict(environ)
    probe['LC_ALL'] = 'C'
    try:
        result = subprocess.run(['pacman', '-Si', 'antigravity-cli'], env=probe,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                errors='replace', timeout=AGY_PROBE_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        key, _, value = line.partition(':')
        if key.strip() == 'Version' and value.strip():
            return value.strip()
    return None


def refused_antigravity_cli_version(environ):
    """The feed version remembered as refused for this page size, or None."""
    version = antigravity_cli_feed_version(environ)
    if not version:
        return None
    state = antigravity_state_dir(environ)
    if state is None:
        return None
    path = state / 'antigravity-cli-rejected.json'
    try:
        if path.is_symlink() or not path.is_file():
            return None
        document = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError):
        return None
    if not isinstance(document, dict):
        return None
    try:
        page = str(os.sysconf('SC_PAGESIZE'))
    except (OSError, ValueError, AttributeError):
        return None
    versions = document.get(page)
    if not isinstance(versions, list):
        return None
    if any(item == version for item in versions if isinstance(item, str)):
        return version
    return None


def antigravity_report(environ):
    """(problems, summary), or None when Antigravity is opted out."""
    if antigravity_opted_out(environ):
        return None
    found = shutil.which('agy', path=environ.get('PATH', ''))
    if not found:
        refused = refused_antigravity_cli_version(environ)
        if refused:
            return ([f'agy is missing (antigravity-cli). {refused} was refused for this kernel\'s '
                     'page size. Wait for another version in the feed.'], '')
        return (['agy is missing (antigravity-cli). Install it with: omarchy-install-ai-cli agy'], '')
    version = read_agy_version(found, environ)
    if version is None:
        return ([f'{found} is installed but its version could not be read from agy --version.'], '')
    rendered = '.'.join(str(part) for part in version)
    if version < AGY_MINIMUM:
        return ([f'agy {rendered} is older than 1.5.1, which T3 Code\'s Antigravity provider needs. '
                 'Update it with: omarchy update'], '')
    if version < AGY_RECOMMENDED:
        return ([f'agy {rendered} runs, and 1.5.12 or newer is recommended. Update it with: omarchy update'], '')
    return ([], f'agy {rendered}')


def rex_report(environ):
    """(problems, summary) from scripts/groundwork-rex.py, or None when opted out."""
    path = Path(__file__).resolve().parent / 'groundwork-rex.py'
    if not path.is_file():
        return ['groundwork-rex.py is missing from this checkout.'], ''
    spec = importlib.util.spec_from_file_location('groundwork_rex', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.report(environ)


def remmina_system_root(environ):
    """GROUNDWORK_TEST_ROOT relocates system paths, only with GROUNDWORK_TESTING=1."""
    relocated = environ.get('GROUNDWORK_TEST_ROOT')
    if not relocated:
        return Path('/')
    if environ.get('GROUNDWORK_TESTING') != '1':
        return None
    return Path(relocated)


def _has_vnc_client_lib(lib_dir):
    """True when libvncclient.so* exists as a file under lib_dir."""
    if not lib_dir.is_dir():
        return False
    try:
        for candidate in lib_dir.glob(REMMINA_VNC_LIB_GLOB):
            if candidate.is_file():
                return True
    except OSError:
        return False
    return False


def remmina_report(environ):
    """(problems, summary) for Remmina and its VNC backend (issue #173). Read-only."""
    root = remmina_system_root(environ)
    if root is None:
        return (['GROUNDWORK_TEST_ROOT is a test-only variable. Unset it and rerun.'], '')
    problems = []
    remmina_bin = shutil.which('remmina', path=environ.get('PATH', ''))
    if not remmina_bin:
        problems.append('remmina is missing (remmina). Install it with: omarchy pkg add remmina')
    else:
        plugin = root / REMMINA_VNC_PLUGIN
        if not plugin.is_file():
            problems.append(
                'Remmina VNC plugin (/usr/lib/remmina/plugins/remmina-plugin-vnc.so) is missing. '
                'Reinstall it with: sudo pacman -S remmina'
            )
    if not _has_vnc_client_lib(root / REMMINA_VNC_LIB_DIR):
        problems.append(
            'libvncserver is missing (/usr/lib/libvncclient.so* not found; needed by Remmina VNC). '
            'Install it with: omarchy pkg add libvncserver'
        )
    if problems:
        return (problems, '')
    return ([], 'remmina, VNC plugin, libvncserver')


def _human_bytes(n):
    value = float(n)
    for unit in ('B', 'KiB', 'MiB', 'GiB'):
        if value < 1024 or unit == 'GiB':
            return f'{value:.0f} {unit}' if unit == 'B' else f'{value:.1f} {unit}'
        value /= 1024


def _tree_size(path):
    """Aggregate byte size under path without following symlinks or opening files."""
    total = 0
    stack = [str(path)]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def t3_indexeddb_path(environ):
    """Path to ~/.config/t3code-v2/IndexedDB (respecting XDG_CONFIG_HOME), or None."""
    config_home = environ.get('XDG_CONFIG_HOME') or ''
    if not config_home:
        home = environ.get('HOME') or ''
        if not home:
            return None
        config_home = str(Path(home) / '.config')
    return Path(config_home) / 't3code-v2' / 'IndexedDB'


def t3_indexeddb_report(environ, warn_bytes=None):
    """(problems, summary) for T3 Code's IndexedDB directory, or None when absent.

    Read-only: walks directory entries and stats file sizes on disk without
    opening the IndexedDB database or modifying any files.
    """
    if warn_bytes is None:
        warn_bytes = T3_INDEXEDDB_WARN_BYTES
    path = t3_indexeddb_path(environ)
    if path is None or path.is_symlink() or not path.is_dir():
        return None
    size = _tree_size(path)
    rendered = _human_bytes(size)
    if size > warn_bytes:
        limit = _human_bytes(warn_bytes)
        return ([
            f'IndexedDB at {path} is {rendered} (over {limit}). '
            'First confirm affected threads are synced and accessible from the server, '
            'then in DevTools -> Application -> IndexedDB -> t3code:connection-runtime '
            'select only the `thread` object store -> Clear object store and reload. '
            'Never delete the whole t3code:connection-runtime database or '
            '~/.config/t3code-v2/IndexedDB (the `catalog` store holds connection profiles and tokens).'
        ], '')
    return ([], f'IndexedDB {rendered}')


def temp_storage(environ):
    """(problems, summary) from scripts/groundwork-tmp.py, which sits next to this file."""
    path = Path(__file__).resolve().parent / 'groundwork-tmp.py'
    if not path.is_file():
        return ['groundwork-tmp.py is missing from this checkout.'], ''
    spec = importlib.util.spec_from_file_location('groundwork_tmp', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        return module.report(environ)
    except (module.TmpError, OSError) as error:
        return [f'The check could not run: {error}'], ''


def syncthing_report(environ):
    """(problems, summary) from scripts/groundwork-syncthing.py, or None when absent."""
    path = Path(__file__).resolve().parent / 'groundwork-syncthing.py'
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location('groundwork_syncthing_doctor', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        return module.report(environ)
    except (module.SyncthingError, OSError) as error:
        return [f'The check could not run: {error}'], ''


def _normalize_kernel_message(line):
    """Return (group_key, display_sample) for a journalctl -k line, or (None, None) if blank."""
    body = SYSLOG_KERNEL_PREFIX.sub('', line.strip())
    body = KERNEL_TIMESTAMP_PREFIX.sub('', body).strip()
    if not body:
        return None, None
    collapsed = ' '.join(body.split())
    key = INT_TOKEN.sub('<n>', HEX_TOKEN.sub('<hex>', collapsed))
    sample = collapsed if len(collapsed) <= 120 else collapsed[:117] + '...'
    return key, sample


def kernel_log_flood_check(environ, max_count=None):
    """Return list of warnings (empty when healthy), or None when journalctl is unavailable."""
    if max_count is None:
        max_count = KERNEL_LOG_FLOOD_MAX_COUNT
    journalctl = shutil.which('journalctl', path=environ.get('PATH', ''))
    if not journalctl:
        return None
    try:
        result = subprocess.run(
            [journalctl, '-k', '--since', f'-{KERNEL_LOG_WINDOW_MINUTES} min', '--no-pager', '-q'],
            env=environ, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            errors='replace', timeout=HOST_HEALTH_PROBE_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    counts = Counter()
    samples = {}
    for line in result.stdout.splitlines():
        key, sample = _normalize_kernel_message(line)
        if key is None:
            continue
        counts[key] += 1
        samples.setdefault(key, sample)
    if not counts:
        return []
    top_key, top_count = counts.most_common(1)[0]
    if top_count > max_count:
        rate = top_count / KERNEL_LOG_WINDOW_MINUTES
        return [
            f'WARN: kernel log flood detected ({top_count} occurrences in '
            f'{KERNEL_LOG_WINDOW_MINUTES} min, {rate:.1f}/min): {samples[top_key]}'
        ]
    return []


def tmp_entry_buildup_check(root, threshold=None):
    """Return list of warnings (empty when healthy), or None when /tmp is absent or unreadable."""
    if threshold is None:
        threshold = TMP_ENTRY_WARN_THRESHOLD
    tmp_dir = root / 'tmp'
    if tmp_dir.is_symlink() or not tmp_dir.is_dir():
        return None
    count = 0
    try:
        with os.scandir(tmp_dir) as entries:
            for _ in entries:
                count += 1
                if count > threshold:
                    break
    except OSError:
        return None
    if count > threshold:
        return [
            f'WARN: /tmp has over {threshold:,} top-level entries (stopped scan at {count:,}); '
            'clean stale temporary files or check systemd-tmpfiles-clean.timer.'
        ]
    return []


def failed_user_units_check(environ):
    """Return list of warnings (empty when healthy), or None when systemd --user is unavailable."""
    systemctl = shutil.which('systemctl', path=environ.get('PATH', ''))
    if not systemctl:
        return None
    try:
        result = subprocess.run(
            [systemctl, '--user', '--failed', '--plain', '--no-legend', '--no-pager'],
            env=environ, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            errors='replace', timeout=HOST_HEALTH_PROBE_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    units = []
    for line in result.stdout.splitlines():
        parts = line.split()
        if parts:
            units.append(parts[0])
    if not units:
        return []
    preview = ', '.join(units[:5])
    if len(units) > 5:
        preview += f', +{len(units) - 5} more'
    noun = 'unit' if len(units) == 1 else 'units'
    return [
        f'WARN: {len(units)} failed systemd --user {noun}: {preview}. '
        'Inspect with: systemctl --user status <unit>'
    ]


def unpackaged_asahi_fanctl_check(root, environ):
    """Warn if /usr/local/bin/asahi-fanctl exists and is not owned by any pacman package."""
    fanctl = root / ASAHI_FANCTL_RELPATH
    if not (fanctl.exists() or fanctl.is_symlink()):
        return None
    pacman = shutil.which('pacman', path=environ.get('PATH', ''))
    if pacman:
        try:
            result = subprocess.run(
                [pacman, '-Qo', '/usr/local/bin/asahi-fanctl'],
                env=environ, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                errors='replace', timeout=HOST_HEALTH_PROBE_SECONDS,
            )
            if result.returncode == 0:
                return []
        except (OSError, subprocess.TimeoutExpired):
            pass
    return [
        'WARN: /usr/local/bin/asahi-fanctl is present and not owned by any pacman package. '
        'Replace it with packaged aurora-fanctl or remove /usr/local/bin/asahi-fanctl.'
    ]


def cache_dir_path(environ):
    """Path to ~/.cache (respecting XDG_CACHE_HOME), or None."""
    cache_home = environ.get('XDG_CACHE_HOME') or ''
    if not cache_home:
        home = environ.get('HOME') or ''
        if not home:
            return None
        cache_home = str(Path(home) / '.cache')
    return Path(cache_home)


def cache_git_checkouts_check(environ, scan_limit=None):
    """Warn on top-level ~/.cache/<name> entries that are stray git checkouts/worktrees."""
    if scan_limit is None:
        scan_limit = CACHE_SCAN_LIMIT
    cache_dir = cache_dir_path(environ)
    if cache_dir is None or cache_dir.is_symlink() or not cache_dir.is_dir():
        return None
    found = []
    scanned = 0
    try:
        with os.scandir(cache_dir) as entries:
            for entry in entries:
                scanned += 1
                if scanned > scan_limit:
                    break
                if entry.name.lower() in CACHE_GIT_ALLOWLIST_LOWER:
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if os.path.lexists(os.path.join(entry.path, '.git')):
                    found.append(entry.name)
    except OSError:
        return None
    if not found:
        return []
    found.sort()
    preview = ', '.join(f'{cache_dir}/{name}' for name in found[:5])
    if len(found) > 5:
        preview += f', +{len(found) - 5} more'
    noun = 'checkout' if len(found) == 1 else 'checkouts'
    return [
        f'WARN: {len(found)} stray git {noun} under cache directory (bypasses worktree cleanup): '
        f'{preview}. Move active work under ~/code or remove stale cache checkouts.'
    ]


def host_health_report(environ, kernel_max_count=None, tmp_threshold=None):
    """(problems, summary) for read-only host-health checks, or None when all probes skip."""
    root = remmina_system_root(environ)
    if root is None:
        return (['GROUNDWORK_TEST_ROOT is a test-only variable. Unset it and rerun.'], '')
    problems = []
    checked = []
    probes = (
        ('kernel log', kernel_log_flood_check(environ, max_count=kernel_max_count)),
        ('/tmp entries', tmp_entry_buildup_check(root, threshold=tmp_threshold)),
        ('user units', failed_user_units_check(environ)),
        ('asahi-fanctl', unpackaged_asahi_fanctl_check(root, environ)),
        ('cache checkouts', cache_git_checkouts_check(environ)),
    )
    for label, result in probes:
        if result is None:
            continue
        checked.append(label)
        problems.extend(result)
    if problems:
        return (problems, '')
    if not checked:
        return None
    return ([], ', '.join(checked))


def git_credential_report(environ):
    """(problems, summary) from scripts/groundwork-git-credential.py, or None when absent."""
    path = Path(__file__).resolve().parent / 'groundwork-git-credential.py'
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location('groundwork_git_credential_doctor', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        return module.report(environ)
    except OSError as error:
        return [f'The check could not run: {error}'], ''


def agent_host_report(environ, brief, deadline=None):
    """(text, failed). Skipped cleanly when agent_tuning is opted out in omarchy.json."""
    if AGENT_HOST is None:
        line = 'groundwork-agent-host.py is missing from this checkout.'
        if brief:
            return f'Agent-host tuning: {line}\n', True
        return f'Agent-host tuning: 1 problem\n  {line}\n', True
    if AGENT_HOST.agent_tuning_opted_out(environ):
        return '', False
    machine = AGENT_HOST.machine_from(environ)
    if machine is None:
        return '', False
    if machine is AGENT_HOST.REFUSED:
        line = 'GROUNDWORK_AGENT_HOST_ROOT, GROUNDWORK_TEST_ROOT, and INSTALL_FIXTURE are test-only. Unset them and rerun.'
        if brief:
            return f'Agent-host tuning: {line}\n', True
        return f'Agent-host tuning: 1 problem\n  {line}\n', True
    machine.deadline = deadline if deadline is not None else AGENT_HOST.Deadline(AGENT_HOST.DOCTOR_SECONDS)
    return AGENT_HOST.format_report(AGENT_HOST.gather(machine), brief=brief)


def storage_report(environ, brief, deadline=None):
    """(text, failed). A missing helper is a reported problem, not a traceback."""
    if STORAGE is None:
        line = 'groundwork-storage.py is missing from this checkout.'
        if brief:
            return f'Storage defaults: {line}\n', True
        return f'Storage defaults: 1 problem\n  {line}\n', True
    machine = STORAGE.machine_from(environ)
    if machine is None:
        return '', False
    if machine is STORAGE.REFUSED:
        line = 'GROUNDWORK_STORAGE_ROOT and INSTALL_FIXTURE are test-only. Unset them and rerun.'
        if brief:
            return f'Storage defaults: {line}\n', True
        return f'Storage defaults: 1 problem\n  {line}\n', True
    if deadline is None:
        machine.deadline = STORAGE.Deadline(STORAGE.DOCTOR_SECONDS)
    else:
        machine.deadline = deadline
    return STORAGE.format_report(STORAGE.gather(machine), brief=brief)


def main(argv=None, environ=None):
    parser = argparse.ArgumentParser(prog='groundwork-doctor',
                                     description='Check this machine and print the fix for each problem. Changes nothing.')
    parser.add_argument('--brief', action='store_true', help='print only problems, one line each; exit 0 unless usage is wrong')
    args = parser.parse_args(argv)
    environ = dict(os.environ if environ is None else environ)
    names = ', '.join('ps -o lstart=' if command == 'ps' else command for command, _, _ in HOST_TOOLS)
    sections = [('Host tools', host_tool_problems(environ), names), ('Temp storage', *temp_storage(environ))]
    antigravity = antigravity_report(environ)
    if antigravity is not None:
        sections.append(('Antigravity', *antigravity))
    rex = rex_report(environ)
    if rex is not None:
        sections.append(('Rex', *rex))
    sections.append(('Remmina', *remmina_report(environ)))
    t3_indexeddb = t3_indexeddb_report(environ)
    if t3_indexeddb is not None:
        sections.append(('T3 Code', *t3_indexeddb))
    syncthing = syncthing_report(environ)
    if syncthing is not None:
        sections.append(('Syncthing', *syncthing))
    git_credential = git_credential_report(environ)
    if git_credential is not None:
        sections.append(('GitHub HTTPS', *git_credential))
    host_health = host_health_report(environ)
    if host_health is not None:
        sections.append(('Host health', *host_health))
    status = 0
    for label, problems, summary in sections:
        if args.brief:
            for line in problems:
                print(f'{label}: {line}')
        elif problems:
            status = 1
            print(f'{label}: {len(problems)} problem{"s" if len(problems) != 1 else ""}')
            for line in problems:
                print(f'  {line}')
        else:
            print(f'{label}: ok ({summary})')
    # Share one bounded deadline across storage and agent-host probes so
    # doctor --brief stays comfortably inside update-all's 15-second budget.
    shared_deadline = None
    if STORAGE is not None:
        shared_deadline = STORAGE.Deadline(STORAGE.DOCTOR_SECONDS)
    elif AGENT_HOST is not None:
        shared_deadline = AGENT_HOST.Deadline(AGENT_HOST.DOCTOR_SECONDS)
    storage_text, storage_failed = storage_report(environ, brief=args.brief, deadline=shared_deadline)
    if storage_text:
        print(storage_text, end='')
    if storage_failed and not args.brief:
        status = 1
    agent_host_text, agent_host_failed = agent_host_report(environ, brief=args.brief, deadline=shared_deadline)
    if agent_host_text:
        print(agent_host_text, end='')
    if agent_host_failed and not args.brief:
        status = 1
    return status


if __name__ == '__main__':
    sys.exit(main())
