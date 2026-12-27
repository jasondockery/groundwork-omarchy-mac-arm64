#!/usr/bin/env python3
# Groundwork Omarchy syncthing
"""Apply the Groundwork Syncthing contract on this machine and pair devices.

The contract is groundwork-core/docs/syncthing.md. This file implements the
Omarchy side: the listen-address apply, the two shared folders, and
`groundwork syncthing-pair`. It talks only to the Syncthing on this machine.
The API key is read from the local config.xml and sent as a header to
127.0.0.1; it is never printed, logged, or passed as an argument.
"""
import ipaddress
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET


MARKER = '# Groundwork Omarchy syncthing'
SERVICE = 'syncthing.service'
MINIMUM_VERSION = (2, 1, 2)
GUI_ADDRESS = '127.0.0.1:8384'
SYNC_PORT = 22000
TAILSCALE_V4 = ipaddress.ip_network('100.64.0.0/10')
TAILSCALE_V6 = ipaddress.ip_network('fd7a:115c:a1e0::/48')
ALLOWED_NETWORKS = ['100.64.0.0/10', 'fd7a:115c:a1e0::/48']
SHARED = {'id': 'groundwork-shared', 'label': 'Shared'}
FREETUBE = {'id': 'groundwork-freetube', 'label': 'FreeTube'}
OBSIDIAN = {'id': 'groundwork-obsidian', 'label': 'Obsidian'}
OBSIDIAN_IGNORES = (
    '/.obsidian/workspace.json',
    '/.obsidian/workspace-mobile.json',
    '/.obsidian/cache',
)
OBSIDIAN_NONE = 'none'
LOCALCHANGED_PERPAGE = 65536
DEVICE_ID = re.compile(r'^(?:[A-Z2-7]{7}-){7}[A-Z2-7]{7}$')
HOSTNAME = re.compile(r'^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$')
# Exit status of `apply` when Tailscale has no address yet: retry on the next apply.
EXIT_WAITING = 75


class SyncthingError(Exception):
    pass


class Waiting(Exception):
    pass


class ApiError(SyncthingError):
    def __init__(self, status, path):
        super().__init__(f'Syncthing answered {status} for {path}.')
        self.status = status


def shared_path():
    return str(Path.home() / 'Shared')


def freetube_path():
    return str(Path.home() / 'Shared' / 'FreeTube')


def state_home():
    """The state directory the user service will use, not this shell's guess."""
    shown = systemctl('show-environment', check=False, capture=True)
    if shown.returncode == 0:
        for line in (shown.stdout or '').splitlines():
            if line.startswith('XDG_STATE_HOME=') and line.split('=', 1)[1]:
                return Path(line.split('=', 1)[1])
        return Path.home() / '.local/state'
    return Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')


def config_dir():
    new = state_home() / 'syncthing'
    old = Path.home() / '.config/syncthing'
    # Pre-1.27 path wins only while the new one has no config.
    if (old / 'config.xml').exists() and not (new / 'config.xml').exists():
        return old
    return new


# ---- binary, units, and environment -------------------------------------

def unit_binary():
    shown = systemctl('show', SERVICE, '-p', 'ExecStart', check=False, capture=True)
    match = re.search(r'path=(\S+)', shown.stdout or '')
    return match.group(1) if match and Path(match.group(1)).is_file() else None


def syncthing_command():
    """The binary the user service runs; PATH must not name a different one."""
    unit, found = unit_binary(), shutil.which('syncthing')
    if unit and found and Path(unit).resolve() != Path(found).resolve():
        raise SyncthingError(f'The syncthing on PATH ({found}) is not the one {SERVICE} runs ({unit}). '
                             'Remove the extra copy; two copies would be two peers. Nothing was changed.')
    return unit or 'syncthing'


def syncthing_version():
    try:
        result = subprocess.run([syncthing_command(), '--version'], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as error:
        raise SyncthingError(f'Cannot run syncthing: {error}') from error
    return parse_version(result.stdout)


def parse_version(text):
    match = re.search(r'\bv?(\d+)\.(\d+)\.(\d+)', text or '')
    if not match:
        raise SyncthingError('Cannot read the Syncthing version.')
    return tuple(int(part) for part in match.groups())


def require_supported(version):
    # Through 2.1.1 a folder PATCH reset every omitted field (upstream 10389, 10746).
    if version < MINIMUM_VERSION:
        raise SyncthingError('Syncthing %s is older than 2.1.2. Update the syncthing package; nothing was changed.'
                             % '.'.join(map(str, version)))


def runtime_env():
    # SSH and cron often lack the user manager's variables.
    env = dict(os.environ)
    runtime = Path('/run/user') / str(os.getuid())
    if not env.get('XDG_RUNTIME_DIR') and runtime.is_dir():
        env['XDG_RUNTIME_DIR'] = str(runtime)
    return env


def systemctl(*args, check=True, capture=False):
    return subprocess.run(['systemctl', '--user', *args], env=runtime_env(), check=check, timeout=60,
                          capture_output=capture, text=True)


def service_active():
    return systemctl('is-active', '--quiet', SERVICE, check=False).returncode == 0


def gui_override():
    """Return where STGUIADDRESS or --gui-address is set, or None."""
    if os.environ.get('STGUIADDRESS'):
        return 'the environment of this command'
    shown = systemctl('show-environment', check=False, capture=True)
    if 'STGUIADDRESS=' in (shown.stdout or ''):
        return 'the user service manager environment'
    unit = systemctl('show', SERVICE, '-p', 'Environment', '-p', 'ExecStart', '-p', 'EnvironmentFiles',
                     check=False, capture=True)
    if re.search(r'STGUIADDRESS=|--gui-address', unit.stdout or ''):
        return SERVICE
    for line in (unit.stdout or '').splitlines():
        if line.startswith('EnvironmentFiles='):
            path = line.split('=', 1)[1].split()[0] if line.split('=', 1)[1].split() else ''
            try:
                text = Path(path.lstrip('-')).read_text(errors='replace') if path else ''
                if any(line.lstrip().startswith('STGUIADDRESS') for line in text.splitlines()
                       if not line.lstrip().startswith(('#', ';'))):
                    return path
            except OSError:
                pass
    return None


def state_pinned():
    """Where the unit or the manager chooses a Syncthing home, or None. Groundwork edits the manager's XDG_STATE_HOME."""
    pattern = re.compile(r'XDG_STATE_HOME=|STHOME=|STCONFDIR=|(?<![\w/.-])--home\b|(?<![\w/.-])--config\b')
    unit = systemctl('show', SERVICE, '-p', 'Environment', '-p', 'ExecStart', '-p', 'EnvironmentFiles',
                     check=False, capture=True)
    found = pattern.search(unit.stdout or '')
    if found:
        return found.group(0)
    manager = systemctl('show-environment', check=False, capture=True)
    found = re.search(r'^(STHOME|STCONFDIR)=', manager.stdout or '', re.MULTILINE)
    if found:
        return found.group(0)
    for line in (unit.stdout or '').splitlines():
        if line.startswith('EnvironmentFiles='):
            words = line.split('=', 1)[1].split()
            try:
                text = Path(words[0].lstrip('-')).read_text(errors='replace') if words else ''
            except OSError:
                continue
            for entry in text.splitlines():
                if not entry.lstrip().startswith(('#', ';')) and re.match(r'\s*(XDG_STATE_HOME|STHOME|STCONFDIR)=', entry):
                    return words[0]
    return None


def dropin_path():
    return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'systemd/user/syncthing.service.d/groundwork.conf'


DROPIN = '[Service]\n# The first start otherwise creates ~/Sync. The shared folder is ~/Shared.\nEnvironment=STNODEFAULTFOLDER=1\n'


def atomic_write(path, content, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise SyncthingError('Refusing to replace a symlink: ' + str(path))
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as output:
            os.fchmod(output.fileno(), mode)
            output.write(content)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def ensure_dropin():
    path = dropin_path()
    if path.is_file() and not path.is_symlink() and path.read_text() == DROPIN:
        return False
    atomic_write(path, DROPIN.encode(), 0o644)
    return True


LAUNCHER = f'''#!/usr/bin/env bash
{MARKER}
set -euo pipefail
case "${{1:-}}" in
  syncthing-pair)
    shift
    exec "$HOME/.local/bin/groundwork-syncthing" pair "$@"
    ;;
  *)
    echo "This command only provides syncthing-pair on this machine: groundwork syncthing-pair show|add ..." >&2
    exit 64
    ;;
esac
'''


def install_commands():
    """Copy this helper beside the other Groundwork commands; never replace a foreign file."""
    bin_dir = Path.home() / '.local/bin'
    bin_dir.mkdir(parents=True, exist_ok=True)
    helper = Path(__file__).read_bytes()
    atomic_write_owned(bin_dir / 'groundwork-syncthing', helper)
    try:
        atomic_write_owned(bin_dir / 'groundwork', LAUNCHER.encode())
    except SyncthingError as error:
        print(f'{error} Run the helper as groundwork-syncthing pair ... instead.', file=sys.stderr)


def atomic_write_owned(path, content):
    if path.is_symlink() or (path.exists() and (not path.is_file() or MARKER not in path.read_text(errors='replace'))):
        raise SyncthingError(f'An existing command belongs to another setup: {path}.')
    if path.exists() and path.read_bytes() == content and os.access(path, os.X_OK):
        return
    atomic_write(path, content, 0o755)


# ---- Tailscale ------------------------------------------------------------

def tailscale_ip(flag, network):
    try:
        result = subprocess.run(['tailscale', 'ip', flag], capture_output=True, text=True, timeout=10, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in result.stdout.split():
        try:
            address = ipaddress.ip_address(line)
        except ValueError:
            continue
        if address in network:
            return str(address)
    return None


def tailscale_running():
    # Like screen sharing: an address printed while Tailscale is stopped is not usable.
    try:
        result = subprocess.run(['tailscale', 'status', '--json'], capture_output=True, text=True, timeout=10, check=True)
        state = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return state.get('BackendState') == 'Running' and (state.get('Self') or {}).get('Online') is True


def tailscale_addresses():
    if not tailscale_running():
        raise Waiting()
    v4 = tailscale_ip('-4', TAILSCALE_V4)
    if v4 is None:
        raise Waiting()
    return v4, tailscale_ip('-6', TAILSCALE_V6)


def listen_addresses(v4, v6):
    urls = [f'tcp://127.0.0.1:{SYNC_PORT}', f'tcp://{v4}:{SYNC_PORT}', f'quic://{v4}:{SYNC_PORT}']
    if v6:
        urls += [f'tcp://[{v6}]:{SYNC_PORT}', f'quic://[{v6}]:{SYNC_PORT}']
    return urls


# ---- config.xml -----------------------------------------------------------

OPTION_FLAGS = ('relaysEnabled', 'globalAnnounceEnabled', 'localAnnounceEnabled', 'natEnabled')


def check_private_file(path):
    try:
        info = os.lstat(path)
    except OSError:
        raise SyncthingError(f'{path} is missing. Run groundwork-update first.') from None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
        raise SyncthingError(f'{path} must be a regular file owned by you with mode 0600. Nothing was changed.')


def read_config(path):
    try:
        return ET.parse(path)
    except (OSError, ET.ParseError) as error:
        raise SyncthingError(f'Cannot read {path}: {error}') from error


def read_api_key(path):
    check_private_file(path)
    options = read_config(path).getroot().find('gui')
    key = options.findtext('apikey') if options is not None else None
    if not key:
        raise SyncthingError(f'{path} has no API key.')
    return key.strip()


def gui_tls(path):
    gui = read_config(path).getroot().find('gui')
    return gui is not None and gui.get('tls') == 'true'


def edit_options_xml(path, addresses):
    """Before the first serve, write the overrides into the local config."""
    tree = read_config(path)
    root = tree.getroot()
    options = root.find('options')
    if options is None:
        raise SyncthingError(f'{path} has no options element.')
    present = [element.text for element in options.findall('listenAddress')]
    flags = {name: options.findtext(name) for name in OPTION_FLAGS}
    if set(present) == set(addresses) and all(value == 'false' for value in flags.values()):
        return False
    index = next((position for position, child in enumerate(options) if child.tag == 'listenAddress'), 0)
    for element in options.findall('listenAddress'):
        options.remove(element)
    for offset, address in enumerate(addresses):
        element = ET.Element('listenAddress')
        element.text = address
        options.insert(index + offset, element)
    for name in OPTION_FLAGS:
        element = options.find(name)
        if element is None:
            element = ET.SubElement(options, name)
        element.text = 'false'
    write_config(path, tree)
    return True


def write_config(path, tree):
    ET.indent(tree)
    buffer = io.BytesIO()
    tree.write(buffer, encoding='utf-8', xml_declaration=True)
    atomic_write(path, buffer.getvalue(), 0o600)


def gui_address_in_config(path):
    gui = read_config(path).getroot().find('gui')
    return gui.findtext('address') if gui is not None else None


# ---- REST -----------------------------------------------------------------

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        # The API key must not follow a redirect anywhere.
        return None


class Api:
    def __init__(self, key, base=None):
        self.key = key
        self.base = base or 'http://' + GUI_ADDRESS
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)

    def request(self, method, path, body=None, allow_missing=False):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={'X-API-Key': self.key, 'Content-Type': 'application/json'})
        try:
            with self.opener.open(request, timeout=20) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            if allow_missing and error.code == 404:
                return None
            raise ApiError(error.code, path) from None
        except (urllib.error.URLError, OSError) as error:
            raise SyncthingError(f'Cannot reach Syncthing at {self.base}: {getattr(error, "reason", error)}') from None
        return json.loads(raw) if raw.strip() else None

    def get(self, path, allow_missing=False):
        return self.request('GET', path, allow_missing=allow_missing)

    def post(self, path, body=None):
        return self.request('POST', path, body)

    def put(self, path, body):
        return self.request('PUT', path, body)

    def patch(self, path, body):
        return self.request('PATCH', path, body)


def wait_for(check, seconds, pause=0.5):
    deadline = time.monotonic() + seconds
    while True:
        value = check()
        if value:
            return value
        if time.monotonic() >= deadline:
            return value
        time.sleep(pause)


def wait_for_api(api, seconds=60):
    def ready():
        # Only send the key to a socket this user owns.
        if not listening_on_gui():
            return None
        try:
            return api.get('/rest/system/status')
        except SyncthingError:
            return None
    status = wait_for(ready, seconds)
    if not status:
        raise SyncthingError('Syncthing did not answer on ' + GUI_ADDRESS + '. Check: systemctl --user status ' + SERVICE)
    return status


def require_daemon_supported(api):
    # The binary can be upgraded while an older daemon keeps running.
    require_supported(parse_version((api.get('/rest/system/version') or {}).get('version', '')))


def listening_on_gui():
    host, port = GUI_ADDRESS.rsplit(':', 1)
    token = ''.join(f'{int(part):02X}' for part in reversed(host.split('.'))) + f':{int(port):04X}'
    try:
        lines = Path('/proc/net/tcp').read_text().splitlines()[1:]
    except OSError:
        return False
    # State 0A is LISTEN. Only the exact loopback socket, owned by this user, counts:
    # the API key is sent to it.
    return any(fields[1] == token and fields[3] == '0A' and fields[7] == str(os.getuid())
               for fields in (line.split() for line in lines) if len(fields) > 7)


# ---- folders --------------------------------------------------------------

def own_folder_device(device_id, defaults):
    entry = {key: defaults[key] for key in ('introducedBy', 'encryptionPassword') if key in defaults}
    entry.update(deviceID=device_id)
    entry.setdefault('introducedBy', '')
    entry.setdefault('encryptionPassword', '')
    return entry


def trashcan_current(versioning):
    versioning = versioning or {}
    return versioning.get('type') == 'trashcan' and str((versioning.get('params') or {}).get('cleanoutDays')) == '0'


def trashcan(versioning):
    result = dict(versioning or {})
    result['type'] = 'trashcan'
    result['params'] = dict(result.get('params') or {}, cleanoutDays='0')
    return result


def folder_spec(folder):
    return (shared_path() if folder is SHARED else freetube_path())


def new_folder(api, folder, device_id):
    defaults = api.get('/rest/config/defaults/folder')
    device_defaults = api.get('/rest/config/defaults/device')
    created = dict(defaults, id=folder['id'], label=folder['label'], path=folder_spec(folder), type='sendreceive')
    created['devices'] = [own_folder_device(device_id, device_defaults)]
    if folder is FREETUBE:
        created['versioning'] = trashcan(created.get('versioning'))
    return created


def check_folder_path(folder, current):
    if current.get('path') != folder_spec(folder):
        raise SyncthingError(f"Folder {folder['id']} points at {current.get('path')!r}, not {folder_spec(folder)!r}. "
                             'It was not changed. Move it back or remove it in the GUI, then rerun.')


def ensure_folders(api, device_id):
    changed = False
    for folder in (SHARED, FREETUBE):
        current = api.get('/rest/config/folders/' + folder['id'], allow_missing=True)
        if current is None:
            api.post('/rest/config/folders', new_folder(api, folder, device_id))
            print(f"Created the {folder['label']} folder.")
            changed = True
            continue
        check_folder_path(folder, current)
        # A later apply never PUTs a default folder object over an existing one,
        # and never pauses or resumes it. Only the FreeTube versioning is ours.
        if folder is FREETUBE and not trashcan_current(current.get('versioning')):
            api.patch('/rest/config/folders/' + folder['id'], {'versioning': trashcan(current.get('versioning'))})
            print('Restored trash-can versioning on the FreeTube folder.')
            changed = True
    separate_freetube_from_parent(api)
    reconcile_existing_obsidian(api)
    return changed


def separate_freetube_from_parent(api):
    """groundwork-shared must not have indexed FreeTube's databases."""
    current = api.get('/rest/config/folders/' + SHARED['id'], allow_missing=True)
    if current is None:
        return
    listing = api.get('/rest/db/browse?folder=%s&prefix=FreeTube' % SHARED['id'], allow_missing=True)
    if not listing:
        return
    me = api.get('/rest/system/status')['myID']
    # Un-share first so the rebuilt index is never announced as deletions.
    # Say so before the reset: a rerun after an interruption finds the devices already gone.
    print('Removing other devices from the Shared folder and rebuilding its index without FreeTube. '
          'Pair again with groundwork syncthing-pair add.')
    current['devices'] = [entry for entry in current.get('devices', []) if entry.get('deviceID') == me]
    api.put('/rest/config/folders/' + SHARED['id'], current)
    ensure_stignore(Path(shared_path()) / '.stignore', '/FreeTube', first=True)
    started = (api.get('/rest/system/status') or {}).get('startTime')
    try:
        api.post('/rest/system/reset?folder=' + SHARED['id'])
    except ApiError as error:
        # Syncthing may refuse to reset a folder that is not paused. The contract has
        # the apply never pause groundwork-shared, so a person does it once.
        raise SyncthingError(f'Syncthing refused to reset groundwork-shared ({error.status}). Other devices are already removed '
                             'from it, so nothing leaks. Pause Shared in the GUI (127.0.0.1:8384), rerun groundwork-update, '
                             'then resume it.') from None
    # The reset restarts Syncthing and rescans. An empty browse before then proves nothing.
    # The restart wait is advisory: its result is discarded because /FreeTube is already the
    # first ignore pattern, so a reset that does not restart (startTime unchanged) is tolerated
    # and the idle wait and the second browse are the checks that decide.
    wait_for(lambda: restarted_since(api, started), 30, pause=1)
    wait_for_api(api)
    if not wait_for(lambda: folder_idle(api), 180, pause=1):
        raise SyncthingError('groundwork-shared did not finish rescanning after the reset. Rerun apply to check it again.')
    if api.get('/rest/db/browse?folder=%s&prefix=FreeTube' % SHARED['id'], allow_missing=True):
        raise SyncthingError('groundwork-shared still lists FreeTube files after the reset. Other devices were removed from '
                             'that folder; fix the ignore file at ' + str(Path(shared_path()) / '.stignore') + ' and rerun.')
    print('Rebuilt the Shared index without FreeTube.')


def restarted_since(api, started):
    # Never send the key while the port is free or owned by someone else.
    if not listening_on_gui():
        return True
    try:
        return (api.get('/rest/system/status') or {}).get('startTime') != started
    except ApiError:
        # The old process answering an error is not a restart.
        return False
    except SyncthingError:
        return True


def folder_idle(api):
    if not listening_on_gui():
        return False
    try:
        # A paused folder (the manual recovery step) reports paused and cannot scan.
        return (api.get('/rest/db/status?folder=' + SHARED['id']) or {}).get('state') in ('idle', 'paused')
    except SyncthingError:
        return False


def ensure_stignore(path, pattern, first):
    if path.is_symlink():
        raise SyncthingError('Refusing to use a symlinked ignore file: ' + str(path))
    lines = path.read_text().splitlines() if path.exists() else []
    wanted = [pattern] + [line for line in lines if line != pattern] if first else lines + ([] if pattern in lines else [pattern])
    if wanted == lines:
        return False
    atomic_write(path, ('\n'.join(wanted) + '\n').encode(), 0o644)
    return True


def ensure_obsidian_stignore(vault_path):
    """Write the three anchored Obsidian ignore lines first; keep user lines below."""
    vault = Path(vault_path)
    if not vault.is_dir():
        raise SyncthingError(f'Obsidian vault directory does not exist: {vault_path}')
    path = vault / '.stignore'
    if path.is_symlink():
        raise SyncthingError('Refusing to use a symlinked ignore file: ' + str(path))
    lines = path.read_text(encoding='utf-8').splitlines() if path.exists() else []
    wanted = list(OBSIDIAN_IGNORES) + [line for line in lines if line not in OBSIDIAN_IGNORES]
    if wanted == lines:
        return False
    atomic_write(path, ('\n'.join(wanted) + '\n').encode('utf-8'), 0o644)
    return True


# ---- Obsidian vault state and validation ----------------------------------

def groundwork_state_dir(environ=None):
    env = os.environ if environ is None else environ
    base = (env.get('XDG_STATE_HOME') or '').strip()
    if base:
        return Path(base) / 'groundwork'
    home = env.get('HOME') or str(Path.home())
    return Path(home) / '.local/state/groundwork'


def obsidian_state_path(environ=None):
    return groundwork_state_dir(environ) / 'syncthing.json'


def read_syncthing_state(environ=None):
    path = obsidian_state_path(environ)
    if path.is_symlink():
        raise SyncthingError(f'Refusing a symlinked state file: {path}')
    if not path.exists():
        return {}
    if not path.is_file():
        raise SyncthingError(f'Expected a regular state file: {path}')
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError) as error:
        raise SyncthingError(f'Cannot read {path}: {error}') from error
    if not isinstance(data, dict):
        raise SyncthingError(f'{path} must contain a JSON object.')
    section = data.get('syncthing')
    if section is not None and not isinstance(section, dict):
        raise SyncthingError(f'{path} has an invalid syncthing section.')
    if section is not None and 'obsidian_vault' in section and not isinstance(section['obsidian_vault'], str):
        raise SyncthingError(f'{path} has a non-string syncthing.obsidian_vault value.')
    return data


def read_obsidian_vault(environ=None):
    """Return the saved syncthing.obsidian_vault value, or None if unset."""
    data = read_syncthing_state(environ)
    section = data.get('syncthing') or {}
    return section.get('obsidian_vault')


def save_obsidian_vault(value, environ=None):
    path = obsidian_state_path(environ)
    data = read_syncthing_state(environ)
    section = dict(data.get('syncthing') or {})
    section['obsidian_vault'] = value
    data['syncthing'] = section
    atomic_write(path, (json.dumps(data, indent=2, sort_keys=True) + '\n').encode('utf-8'), 0o600)


def clear_obsidian_vault(environ=None):
    path = obsidian_state_path(environ)
    if not path.exists() and not path.is_symlink():
        return False
    data = read_syncthing_state(environ)
    section = dict(data.get('syncthing') or {})
    if 'obsidian_vault' not in section:
        return False
    del section['obsidian_vault']
    data['syncthing'] = section
    atomic_write(path, (json.dumps(data, indent=2, sort_keys=True) + '\n').encode('utf-8'), 0o600)
    return True


def _norm_real(path_str):
    resolved = os.path.realpath(path_str)
    if sys.platform == 'darwin':
        return os.path.normcase(resolved).lower()
    return os.path.normpath(resolved)


def _is_same_or_inside(child, parent):
    if child == parent:
        return True
    prefix = parent if parent.endswith(os.sep) else parent + os.sep
    return child.startswith(prefix)


def _paths_overlap(a, b):
    return _is_same_or_inside(a, b) or _is_same_or_inside(b, a)


def _expand_with_home(path_str, home):
    if path_str == '~':
        return str(home)
    if path_str.startswith('~/'):
        return str(Path(home) / path_str[2:])
    return path_str


def paths_match_real(first, second, home=None):
    base = Path(home) if home is not None else Path.home()
    return _norm_real(_expand_with_home(first, base)) == _norm_real(_expand_with_home(second, base))


def other_syncthing_folders_from_api(api):
    folders = api.get('/rest/config/folders', allow_missing=True)
    if not isinstance(folders, list):
        return []
    return [folder for folder in folders if isinstance(folder, dict) and folder.get('id') != OBSIDIAN['id']]


def other_syncthing_folders_from_xml(config_path):
    if not config_path.is_file() or config_path.is_symlink():
        return []
    try:
        root = ET.parse(config_path).getroot()
    except (OSError, ET.ParseError):
        return []
    result = []
    for element in root.findall('folder'):
        folder_id = element.get('id') or ''
        folder_path = element.get('path') or ''
        if folder_id != OBSIDIAN['id'] and folder_path:
            result.append({'id': folder_id, 'path': folder_path})
    return result


def obsidian_vault_problem(saved_path, home=None, other_folders=None):
    """Return a plain reason why saved_path cannot be used for groundwork-obsidian, or None."""
    if saved_path is None:
        return 'No Obsidian vault path is saved for this machine.'
    if saved_path == OBSIDIAN_NONE:
        return 'Obsidian vault sync is disabled on this machine (none).'
    if not isinstance(saved_path, str) or not saved_path or '\x00' in saved_path or '\n' in saved_path:
        return f'Saved Obsidian vault path is invalid: {saved_path!r}.'
    if not os.path.isabs(saved_path):
        return f'Saved Obsidian vault path must be absolute: {saved_path}.'
    base = Path(home) if home is not None else Path.home()
    real_home = _norm_real(str(base))
    real_vault = _norm_real(saved_path)
    if real_vault == real_home or not _is_same_or_inside(real_vault, real_home):
        return f'Saved Obsidian vault path must be inside {base} and not the home directory itself: {saved_path}.'
    real_shared = _norm_real(str(base / 'Shared'))
    if _paths_overlap(real_vault, real_shared):
        return f'Saved Obsidian vault path cannot be ~/Shared, inside ~/Shared, or contain ~/Shared: {saved_path}.'
    real_icloud = _norm_real(str(base / 'Library' / 'Mobile Documents'))
    if _is_same_or_inside(real_vault, real_icloud):
        return f'Saved Obsidian vault path cannot be inside iCloud Drive: {saved_path}.'
    for folder in (other_folders or ()):
        other_path = folder.get('path') if isinstance(folder, dict) else None
        other_id = (folder.get('id') if isinstance(folder, dict) else None) or 'another folder'
        if not other_path:
            continue
        real_other = _norm_real(_expand_with_home(other_path, base))
        if _paths_overlap(real_vault, real_other):
            return (f'Saved Obsidian vault path overlaps Syncthing folder {other_id} ({other_path}): '
                    f'{saved_path}.')
    vault = Path(saved_path)
    if not vault.exists():
        return f'Saved Obsidian vault path does not exist: {saved_path}.'
    if not vault.is_dir():
        return f'Saved Obsidian vault path is not a directory: {saved_path}.'
    if not (vault / '.obsidian').is_dir():
        return f'Saved Obsidian vault path has no .obsidian directory: {saved_path}.'
    return None


def obsidian_vault_commands_hint():
    return ('Set or clear it with:\n'
            '  groundwork syncthing-pair obsidian-vault PATH\n'
            '  groundwork syncthing-pair obsidian-vault --none\n'
            '  groundwork syncthing-pair obsidian-vault --clear')


def has_terminal():
    return sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()


def prompt_obsidian_vault(other_folders=None):
    """Ask once when syncthing.obsidian_vault is unset and a terminal is attached."""
    if not has_terminal():
        print('Skipping groundwork-obsidian: no Obsidian vault path is saved and no terminal is attached.')
        print(obsidian_vault_commands_hint())
        return None
    try:
        answer = input('Obsidian vault path to sync with Syncthing '
                       '(absolute path, "none" for no vault, or Enter to skip): ').strip()
    except (EOFError, KeyboardInterrupt):
        print('\nSkipping groundwork-obsidian for now.')
        print(obsidian_vault_commands_hint())
        return None
    if not answer:
        print('Skipping groundwork-obsidian for now.')
        print(obsidian_vault_commands_hint())
        return None
    if answer.lower() == OBSIDIAN_NONE:
        save_obsidian_vault(OBSIDIAN_NONE)
        print('Saved "none" for syncthing.obsidian_vault; groundwork-obsidian will be skipped.')
        return OBSIDIAN_NONE
    candidate = _expand_with_home(answer, Path.home()) if answer.startswith('~') else answer
    problem = obsidian_vault_problem(candidate, other_folders=other_folders)
    if problem:
        print(f'Skipping groundwork-obsidian: {problem}')
        print(obsidian_vault_commands_hint())
        return None
    save_obsidian_vault(candidate)
    print(f'Saved Obsidian vault path: {candidate}')
    return candidate


def reconcile_existing_obsidian(api):
    """Later apply never adds groundwork-obsidian, never changes its type, and never pauses it."""
    saved = read_obsidian_vault()
    current = api.get('/rest/config/folders/' + OBSIDIAN['id'], allow_missing=True)
    if current is None:
        if saved not in (None, OBSIDIAN_NONE):
            problem = obsidian_vault_problem(saved, other_folders=other_syncthing_folders_from_api(api))
            if problem:
                print(f'Skipping groundwork-obsidian: {problem}')
        return
    if saved is None or saved == OBSIDIAN_NONE:
        reason = 'no Obsidian vault path is saved' if saved is None else 'syncthing.obsidian_vault is none'
        print(f'Skipping groundwork-obsidian: {reason}. Leaving the existing folder alone.')
        return
    other_folders = other_syncthing_folders_from_api(api)
    problem = obsidian_vault_problem(saved, other_folders=other_folders)
    if problem:
        print(f'Skipping groundwork-obsidian: {problem} Leaving the existing folder alone.')
        return
    stored_path = current.get('path') or ''
    if not paths_match_real(stored_path, saved):
        raise SyncthingError(f"Folder {OBSIDIAN['id']} points at {stored_path!r}, not saved vault {saved!r}. "
                             'It was not changed or retargeted. Update syncthing.obsidian_vault or fix the folder in the GUI.')
    ensure_obsidian_stignore(saved)
    if not trashcan_current(current.get('versioning')):
        api.patch('/rest/config/folders/' + OBSIDIAN['id'], {'versioning': trashcan(current.get('versioning'))})
        print('Restored trash-can versioning on the Obsidian folder.')


def ensure_directories():
    for path in (Path(shared_path()), Path(freetube_path())):
        path.mkdir(parents=True, exist_ok=True)
    # The parent ignores FreeTube first, so the databases are never published through it.
    # The temp pattern keeps a crash leftover such as history.db~ out of the share.
    # Both files exist before either folder is added and before the first scan.
    ensure_stignore(Path(shared_path()) / '.stignore', '/FreeTube', first=True)
    ensure_stignore(Path(freetube_path()) / '.stignore', '*~', first=False)


# ---- apply ----------------------------------------------------------------

def generate_config(config_path):
    if config_path.exists():
        return
    if service_active():
        raise SyncthingError(f'{SERVICE} is running but {config_path} is missing. Nothing was changed.')
    # Write where the user service will read, not where this shell would.
    env = dict(os.environ, STNODEFAULTFOLDER='1', XDG_STATE_HOME=str(state_home()))
    subprocess.run([syncthing_command(), 'generate'], env=env, check=True, timeout=120, capture_output=True)
    if not config_path.exists():
        raise SyncthingError(f'syncthing generate did not write {config_path}.')


def apply(quiet_unchanged=False):
    changed = False
    require_supported(syncthing_version())
    install_commands()
    try:
        v4, v6 = tailscale_addresses()
    except Waiting:
        v4 = v6 = None
    serving = service_active()
    if v4 is None and not serving:
        print('Syncthing is installed but not started: Tailscale has no address yet. '
              'Sign in with sudo tailscale up --accept-routes --timeout=5m, then rerun groundwork-update.', file=sys.stderr)
        return EXIT_WAITING
    where = gui_override()
    if where:
        raise SyncthingError(f'STGUIADDRESS or --gui-address is set in {where}. Remove it; Syncthing was not started.')
    pinned = state_pinned()
    if pinned:
        raise SyncthingError(f'{SERVICE} sets its own state directory ({pinned}). Groundwork edits the user manager\'s; '
                             'remove the setting or adopt it here first. Syncthing was not started.')
    if ensure_dropin():
        systemctl('daemon-reload')
        changed = True
    config_path = config_dir() / 'config.xml'
    if not config_path.exists():
        changed = True
    generate_config(config_path)
    if gui_tls(config_path):
        raise SyncthingError('The Syncthing GUI uses TLS here; Groundwork talks to http://' + GUI_ADDRESS + '. Nothing more was changed.')
    ensure_directories()
    addresses = listen_addresses(v4, v6) if v4 else None
    if not serving:
        changed = True
        # Never serve on the upstream "default" listen addresses, even briefly.
        if gui_address_in_config(config_path) != GUI_ADDRESS:
            fix_gui_address_xml(config_path)
        edit_options_xml(config_path, addresses)
        systemctl('daemon-reload')
        systemctl('enable', '--now', SERVICE)
    api = Api(read_api_key(config_path))
    try:
        status = wait_for_api(api)
    except SyncthingError:
        if not serving:
            # It may have read a different config directory and be listening on the upstream defaults.
            systemctl('disable', '--now', SERVICE, check=False)
            raise SyncthingError(f'{SERVICE} did not answer with the API key in {config_path}, so it was stopped and disabled. '
                                 'Check which state directory the user service uses, then rerun.') from None
        raise
    require_daemon_supported(api)
    ensure_gui_address(api)
    restart_needed = ensure_options(api, addresses)
    if serving and addresses is not None and not restart_needed and not wait_for(lambda: listeners_match(api, addresses), 10):
        # An earlier run may have stopped between the PATCH and the restart.
        restart_needed = True
    if read_obsidian_vault() is None and has_terminal():
        prompt_obsidian_vault(other_folders=other_syncthing_folders_from_api(api))
    if ensure_folders(api, status['myID']):
        changed = True
    if restart_needed:
        changed = True
        systemctl('restart', SERVICE)
        wait_for_api(api)
    confirm(api, addresses)
    if addresses is None:
        print('Tailscale has no address. Kept the listen addresses already in effect; the next apply retries them.',
              file=sys.stderr)
        return EXIT_WAITING
    if not quiet_unchanged or changed:
        print('Syncthing is running as a user service and shares ~/Shared over the tailnet.')
        print('Pair with another machine using: groundwork syncthing-pair show')
    return 0


def fix_gui_address_xml(path):
    tree = read_config(path)
    gui = tree.getroot().find('gui')
    if gui is None:
        raise SyncthingError(f'{path} has no gui element.')
    address = gui.find('address')
    if address is None:
        address = ET.SubElement(gui, 'address')
    address.text = GUI_ADDRESS
    write_config(path, tree)


def ensure_gui_address(api):
    current = api.get('/rest/config/gui')
    if current.get('address') != GUI_ADDRESS:
        # PUT would clear the password.
        api.patch('/rest/config/gui', {'address': GUI_ADDRESS})


def ensure_options(api, addresses):
    """Return True when the listen list changed and the service must restart."""
    options = api.get('/rest/config/options')
    body = {name: False for name in OPTION_FLAGS if options.get(name) is not False}
    changed = False
    if addresses is not None and set(options.get('listenAddresses') or []) != set(addresses):
        # PATCH replaces the list, so it carries every URL.
        body['listenAddresses'] = addresses
        changed = True
    if body:
        api.patch('/rest/config/options', body)
    return changed


def listeners_match(api, addresses):
    status = api.get('/rest/system/status').get('connectionServiceStatus') or {}
    return set(status) == set(addresses) and all(not (entry or {}).get('error') for entry in status.values())


def confirm(api, addresses):
    where = gui_override()
    if where:
        raise SyncthingError(f'STGUIADDRESS or --gui-address is set in {where}. The step is unfinished until it is removed.')
    if not wait_for(listening_on_gui, 30):
        raise SyncthingError(f'Syncthing is not listening on {GUI_ADDRESS}. The step is unfinished.')
    if addresses is None:
        return
    configured = api.get('/rest/config/options').get('listenAddresses') or []
    if set(configured) != set(addresses):
        raise SyncthingError('Syncthing did not keep the Groundwork listen addresses.')

    if not wait_for(lambda: listeners_match(api, addresses), 30):
        raise SyncthingError('The running Syncthing listeners do not match the Groundwork list, or one failed to bind. '
                             'The step is unfinished.')


# ---- pairing --------------------------------------------------------------

def device_id_from_binary():
    binary = syncthing_command()
    env = dict(os.environ, XDG_STATE_HOME=str(state_home()))
    for command in ([binary, 'device-id'], [binary, '--device-id']):
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=20, env=env)
        except (OSError, subprocess.SubprocessError):
            continue
        found = result.stdout.strip()
        if result.returncode == 0 and DEVICE_ID.match(found):
            return found
    return None


def pair_show():
    require_supported(syncthing_version())
    found = device_id_from_binary()
    if not found:
        raise SyncthingError('Cannot read this machine\'s device ID from the syncthing binary.')
    print(found)
    return 0


def start_hint():
    return 'systemctl --user enable --now ' + SERVICE


def pair_add(device_id, name, magicdns):
    require_supported(syncthing_version())
    if not DEVICE_ID.match(device_id):
        raise SyncthingError('That is not a Syncthing device ID.')
    if not name or len(name) > 64 or any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise SyncthingError('NAME must be 1 to 64 printable characters.')
    if not HOSTNAME.match(magicdns):
        raise SyncthingError('MAGICDNS must be the other machine\'s host name.')
    if not service_active() or not listening_on_gui():
        print('Syncthing is not running on ' + GUI_ADDRESS + '. Start it with: ' + start_hint(), file=sys.stderr)
        return 1
    config_path = config_dir() / 'config.xml'
    check_private_file(config_path)
    check_private_file(config_path.parent / 'key.pem')
    api = Api(read_api_key(config_path))
    require_daemon_supported(api)
    me = api.get('/rest/system/status')['myID']
    if device_id == me:
        raise SyncthingError('That is this machine\'s own device ID. Run add with the other machine\'s ID.')
    # A missing folder is created below with the peer already in it. Its ignore
    # files must exist first, and the parent must not have indexed FreeTube.
    ensure_directories()
    separate_freetube_from_parent(api)
    wanted = {'name': name, 'addresses': [f'tcp://{magicdns}:{SYNC_PORT}', f'quic://{magicdns}:{SYNC_PORT}'],
              'allowedNetworks': ALLOWED_NETWORKS}
    existing = api.get('/rest/config/devices/' + device_id, allow_missing=True)
    if existing is None:
        created = api.get('/rest/config/defaults/device')
        created.update(deviceID=device_id, autoAcceptFolders=False, introducer=False, **wanted)
        api.post('/rest/config/devices', created)
    elif any(existing.get(key) != value for key, value in wanted.items()):
        existing.update(wanted)
        api.put('/rest/config/devices/' + device_id, existing)
    device_defaults = api.get('/rest/config/defaults/device')
    for folder in (SHARED, FREETUBE):
        share_folder(api, folder, device_id, device_defaults, me)
    obsidian_shared, obsidian_type = share_obsidian_folder(api, device_id, device_defaults, me)
    if obsidian_shared:
        print(f"Shared the {SHARED['label']}, {FREETUBE['label']}, and {OBSIDIAN['label']} folders with {name}. "
              'The other machine runs groundwork syncthing-pair add with this machine\'s device ID.')
        if obsidian_type == 'receiveonly':
            print('groundwork-obsidian is receive-only. When ready on the source machine, run: '
                  'groundwork syncthing-pair obsidian-promote')
    else:
        print(f"Shared the {SHARED['label']} and {FREETUBE['label']} folders with {name}. "
              'The other machine runs groundwork syncthing-pair add with this machine\'s device ID.')
    return 0


def new_obsidian_folder(api, vault_path, device_ids, device_defaults):
    defaults = api.get('/rest/config/defaults/folder')
    created = dict(defaults, id=OBSIDIAN['id'], label=OBSIDIAN['label'], path=vault_path, type='receiveonly')
    created['devices'] = [own_folder_device(dev_id, device_defaults) for dev_id in device_ids]
    created['versioning'] = trashcan(created.get('versioning'))
    return created


def share_obsidian_folder(api, device_id, device_defaults, me):
    """Step 7 of pairing: add or share groundwork-obsidian from the saved vault path."""
    other_folders = other_syncthing_folders_from_api(api)
    saved = read_obsidian_vault()
    if saved is None:
        saved = prompt_obsidian_vault(other_folders=other_folders)
        if saved is None:
            return False, None
    if saved == OBSIDIAN_NONE:
        print('Skipping groundwork-obsidian: syncthing.obsidian_vault is none.')
        return False, None
    problem = obsidian_vault_problem(saved, other_folders=other_folders)
    if problem:
        print(f'Skipping groundwork-obsidian: {problem}')
        return False, None
    current = api.get('/rest/config/folders/' + OBSIDIAN['id'], allow_missing=True)
    if current is None:
        # Write .stignore before adding the folder and before the first scan.
        ensure_obsidian_stignore(saved)
        created = new_obsidian_folder(api, saved, (me, device_id), device_defaults)
        api.post('/rest/config/folders', created)
        return True, 'receiveonly'
    stored_path = current.get('path') or ''
    if not paths_match_real(stored_path, saved):
        raise SyncthingError(f"Folder {OBSIDIAN['id']} points at {stored_path!r}, not saved vault {saved!r}. "
                             'It was not changed or retargeted. Update syncthing.obsidian_vault or fix the folder in the GUI.')
    ensure_obsidian_stignore(saved)
    dirty = False
    if device_id not in [entry.get('deviceID') for entry in current.get('devices', [])]:
        current.setdefault('devices', []).append(own_folder_device(device_id, device_defaults))
        dirty = True
    if not trashcan_current(current.get('versioning')):
        current['versioning'] = trashcan(current.get('versioning'))
        dirty = True
    if dirty:
        # The object from this GET, so type and paused state survive.
        api.put('/rest/config/folders/' + OBSIDIAN['id'], current)
    return True, current.get('type')


def share_folder(api, folder, device_id, device_defaults, me):
    current = api.get('/rest/config/folders/' + folder['id'], allow_missing=True)
    if current is None:
        current = new_folder(api, folder, me)
        current['devices'].append(own_folder_device(device_id, device_defaults))
        api.post('/rest/config/folders', current)
        return
    check_folder_path(folder, current)
    dirty = False
    if device_id not in [entry.get('deviceID') for entry in current.get('devices', [])]:
        current.setdefault('devices', []).append(own_folder_device(device_id, device_defaults))
        dirty = True
    if folder is FREETUBE and not trashcan_current(current.get('versioning')):
        current['versioning'] = trashcan(current.get('versioning'))
        dirty = True
    if dirty:
        # The object from the GET, so a paused folder stays paused.
        api.put('/rest/config/folders/' + folder['id'], current)


def _known_other_folders_for_vault_check():
    """Best-effort list of existing non-Obsidian Syncthing folders for obsidian-vault validation."""
    config_path = config_dir() / 'config.xml'
    if service_active() and listening_on_gui():
        try:
            api = Api(read_api_key(config_path))
            folders = other_syncthing_folders_from_api(api)
            if folders:
                return folders
        except SyncthingError:
            pass
    return other_syncthing_folders_from_xml(config_path)


def pair_obsidian_vault(args):
    if len(args) != 1:
        return usage()
    choice = args[0]
    if choice == '--none':
        save_obsidian_vault(OBSIDIAN_NONE)
        print('Saved "none" for syncthing.obsidian_vault. groundwork-obsidian will be skipped.')
        return 0
    if choice == '--clear':
        if clear_obsidian_vault():
            print('Cleared syncthing.obsidian_vault. The next setup or pair add will ask again.')
        else:
            print('syncthing.obsidian_vault was already unset.')
        return 0
    if choice.startswith('-'):
        return usage()
    other_folders = _known_other_folders_for_vault_check()
    problem = obsidian_vault_problem(choice, other_folders=other_folders)
    if problem:
        raise SyncthingError(problem)
    save_obsidian_vault(choice)
    print(f'Saved syncthing.obsidian_vault: {choice}')
    return 0


def _localchanged_entries(api, folder_id):
    """Page through GET /rest/db/localchanged until a page comes back short."""
    entries = []
    page = 1
    while True:
        query = urllib.parse.urlencode({'folder': folder_id, 'page': page, 'perpage': LOCALCHANGED_PERPAGE})
        response = api.get('/rest/db/localchanged?' + query)
        files = (response or {}).get('files') or []
        entries.extend(files)
        if len(files) < LOCALCHANGED_PERPAGE:
            break
        page += 1
    return entries


def pair_obsidian_promote():
    require_supported(syncthing_version())
    where = gui_override()
    if where:
        raise SyncthingError(f'STGUIADDRESS or --gui-address is set in {where}. Remove it and rerun.')
    if not service_active() or not listening_on_gui():
        print('Syncthing is not running on ' + GUI_ADDRESS + '. Start it with: ' + start_hint(), file=sys.stderr)
        return 1
    config_path = config_dir() / 'config.xml'
    check_private_file(config_path)
    check_private_file(config_path.parent / 'key.pem')
    api = Api(read_api_key(config_path))
    require_daemon_supported(api)

    saved = read_obsidian_vault()
    other_folders = other_syncthing_folders_from_api(api)
    problem = obsidian_vault_problem(saved, other_folders=other_folders)
    if problem:
        raise SyncthingError(problem)

    current = api.get('/rest/config/folders/' + OBSIDIAN['id'], allow_missing=True)
    if current is None:
        raise SyncthingError('Folder groundwork-obsidian does not exist yet. Run groundwork syncthing-pair add first.')
    stored_path = current.get('path') or ''
    if not paths_match_real(stored_path, saved):
        raise SyncthingError(f"Folder {OBSIDIAN['id']} points at {stored_path!r}, not saved vault {saved!r}. "
                             'It was not changed or retargeted.')
    folder_type = current.get('type')
    if folder_type == 'sendreceive':
        print('groundwork-obsidian is already sendreceive. Nothing was changed.')
        return 0
    if folder_type != 'receiveonly':
        raise SyncthingError(f"groundwork-obsidian has type {folder_type!r}, expected 'receiveonly'.")

    completion = api.get('/rest/db/completion?folder=' + OBSIDIAN['id']) or {}
    if float(completion.get('completion', 0)) != 100.0:
        raise SyncthingError(f"groundwork-obsidian is not up to date yet (completion {completion.get('completion')}%). "
                             'Wait until local completion is 100%, then rerun.')
    db_status = api.get('/rest/db/status?folder=' + OBSIDIAN['id']) or {}
    need_total_items = db_status.get('needTotalItems')
    pull_errors = db_status.get('pullErrors')
    if (db_status.get('state') != 'idle'
            or isinstance(need_total_items, bool) or need_total_items != 0
            or isinstance(pull_errors, bool) or pull_errors != 0):
        raise SyncthingError(
            f"groundwork-obsidian is not ready (state={db_status.get('state')!r}, "
            f"needTotalItems={need_total_items!r}, pullErrors={pull_errors!r}). "
            'Wait until it is idle with no needed items or pull errors, then rerun.'
        )

    me = api.get('/rest/system/status')['myID']
    peers = [entry.get('deviceID') for entry in current.get('devices', [])
             if entry.get('deviceID') and entry.get('deviceID') != me]
    connections = (api.get('/rest/system/connections') or {}).get('connections') or {}
    device_list = api.get('/rest/config/devices', allow_missing=True) or []
    device_names = {entry.get('deviceID'): entry.get('name') or entry.get('deviceID')
                    for entry in device_list if isinstance(entry, dict)}
    connected_peers = []
    disconnected_names = []
    for peer_id in peers:
        if (connections.get(peer_id) or {}).get('connected') is True:
            connected_peers.append(peer_id)
        else:
            disconnected_names.append(device_names.get(peer_id, peer_id))
    for disconnected in disconnected_names:
        print(f'Not connected: {disconnected}')
    if not connected_peers:
        raise SyncthingError('No other device sharing groundwork-obsidian is connected. '
                             'Connect at least one paired peer and rerun.')

    new_files = []
    changed_files = []
    deleted_files = []
    for entry in _localchanged_entries(api, OBSIDIAN['id']):
        name = entry.get('name')
        if not name:
            continue
        deleted = bool(entry.get('deleted'))
        query = urllib.parse.urlencode({'folder': OBSIDIAN['id'], 'file': name})
        info = api.get('/rest/db/file?' + query) or {}
        global_info = info.get('global') or {}
        live_copy = bool(global_info.get('name')) and not global_info.get('deleted') and not global_info.get('invalid')
        if not deleted and not live_copy:
            new_files.append(name)
        elif not deleted and live_copy:
            changed_files.append(name)
        elif deleted and live_copy:
            deleted_files.append(name)
        # Local-only deletion (deleted and no live copy): excluded from counts and prompt.

    print(f'Local changes in groundwork-obsidian: {len(new_files)} new, '
          f'{len(changed_files)} changed, {len(deleted_files)} deleted.')
    for label, items in (('New', new_files), ('Changed', changed_files), ('Deleted', deleted_files)):
        for item in items:
            print(f'  {label}: {item}')

    if not new_files and not changed_files and not deleted_files:
        api.patch('/rest/config/folders/' + OBSIDIAN['id'], {'type': 'sendreceive'})
        print('Promoted groundwork-obsidian to sendreceive.')
        return 0

    print('Promoting sends these local changes to every machine sharing groundwork-obsidian:')
    print('  - New files are added on every machine.')
    print('  - Changed files replace that note on every machine.')
    print('  - Deleted files delete that note on every machine.')
    print('Each machine keeps one copy of any file it loses in its own trash can (.stversions).')
    print('Concurrent edits become *.sync-conflict-* copies (older mtime renamed) and reach every machine.')
    global_files = int(db_status.get('globalFiles') or 0)
    if global_files > 0:
        print('Another machine is already a source (globalFiles > 0): promoting merges two vaults.')
    else:
        print('This machine becomes the source (globalFiles is 0). Confirm no other machine has been promoted yet.')

    if not has_terminal():
        print('No terminal is attached; leaving groundwork-obsidian receive-only. '
              'Run groundwork syncthing-pair obsidian-promote interactively to confirm.', file=sys.stderr)
        return 1
    try:
        answer = input('Type "yes" to promote groundwork-obsidian to sendreceive: ').strip()
    except (EOFError, KeyboardInterrupt):
        print('\nLeaving groundwork-obsidian receive-only.', file=sys.stderr)
        return 1
    if answer.lower() != 'yes':
        print('Leaving groundwork-obsidian receive-only.')
        return 1
    api.patch('/rest/config/folders/' + OBSIDIAN['id'], {'type': 'sendreceive'})
    print('Promoted groundwork-obsidian to sendreceive.')
    return 0


# ---- status and doctor report ---------------------------------------------

def _env_systemctl(environ, *args):
    env = dict(environ)
    runtime = Path('/run/user') / str(os.getuid())
    if not env.get('XDG_RUNTIME_DIR') and runtime.is_dir():
        env['XDG_RUNTIME_DIR'] = str(runtime)
    try:
        return subprocess.run(['systemctl', '--user', *args], env=env, check=False,
                              timeout=15, capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError):
        return None


def _env_state_home(environ):
    shown = _env_systemctl(environ, 'show-environment')
    if shown is not None and shown.returncode == 0:
        for line in (shown.stdout or '').splitlines():
            if line.startswith('XDG_STATE_HOME=') and line.split('=', 1)[1]:
                return Path(line.split('=', 1)[1])
        return Path(environ.get('HOME') or Path.home()) / '.local/state'
    return Path(environ.get('XDG_STATE_HOME') or Path(environ.get('HOME') or Path.home()) / '.local/state')


def _env_config_dir(environ):
    home = Path(environ.get('HOME') or Path.home())
    new = _env_state_home(environ) / 'syncthing'
    old = home / '.config/syncthing'
    if (old / 'config.xml').exists() and not (new / 'config.xml').exists():
        return old
    return new


def _env_service_active(environ):
    result = _env_systemctl(environ, 'is-active', '--quiet', SERVICE)
    return result is not None and result.returncode == 0


def _obsidian_stignore_missing(vault_path):
    path = Path(vault_path) / '.stignore'
    if path.is_symlink():
        return ['symlinked .stignore']
    if not path.is_file():
        return list(OBSIDIAN_IGNORES)
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except OSError:
        return list(OBSIDIAN_IGNORES)
    if lines[:len(OBSIDIAN_IGNORES)] == list(OBSIDIAN_IGNORES):
        return []
    missing = [pattern for pattern in OBSIDIAN_IGNORES if pattern not in lines[:len(OBSIDIAN_IGNORES)]]
    return missing or ['ignore order']


def report(environ):
    """(problems, summary) for groundwork-doctor, or None when Syncthing is absent in this env.

    Read-only: never writes files, never starts Syncthing, never prints API keys.
    """
    env = dict(os.environ if environ is None else environ)
    state_file = obsidian_state_path(env)
    syncthing_bin = shutil.which('syncthing', path=env.get('PATH', ''))
    if not syncthing_bin and not state_file.exists() and not state_file.is_symlink():
        return None

    home = Path(env.get('HOME') or Path.home())
    try:
        saved = read_obsidian_vault(env)
    except SyncthingError as error:
        return ([f'groundwork-obsidian state error: {error}'], '')

    api = None
    api_problem = None
    active = _env_service_active(env)
    if active:
        if not listening_on_gui():
            api_problem = f'{SERVICE} is active, but Syncthing GUI is not listening on {GUI_ADDRESS}.'
        else:
            config_path = _env_config_dir(env) / 'config.xml'
            try:
                api = Api(read_api_key(config_path))
            except SyncthingError as error:
                api_problem = f'{SERVICE} is active, but Syncthing config/API could not be read: {error}'

    other_folders = []
    obsidian_folder = None
    if api is not None:
        try:
            other_folders = other_syncthing_folders_from_api(api)
            obsidian_folder = api.get('/rest/config/folders/' + OBSIDIAN['id'], allow_missing=True)
        except SyncthingError as error:
            api = None
            api_problem = f'{SERVICE} is active, but Syncthing API could not be queried: {error}'
    if not other_folders:
        other_folders = other_syncthing_folders_from_xml(_env_config_dir(env) / 'config.xml')

    if saved is None:
        if api_problem:
            return ([api_problem], '')
        if obsidian_folder is not None:
            return ([], f"groundwork-obsidian: {obsidian_folder.get('type', 'unknown')} (syncthing.obsidian_vault unset)")
        return ([], 'groundwork-obsidian: not configured (run groundwork syncthing-pair obsidian-vault PATH or --none)')
    if saved == OBSIDIAN_NONE:
        if api_problem:
            return ([api_problem], '')
        return ([], 'groundwork-obsidian: disabled (none)')

    problems = []
    if api_problem:
        problems.append(api_problem)
    problem = obsidian_vault_problem(saved, home=home, other_folders=other_folders)
    if problem:
        problems.append(f'groundwork-obsidian skipped: {problem}')
    if problems:
        return (problems, '')

    if obsidian_folder is not None:
        stored_path = obsidian_folder.get('path') or ''
        if not paths_match_real(stored_path, saved, home=home):
            problems.append(
                f"groundwork-obsidian points at {stored_path!r}, not saved vault {saved!r}. "
                'Update syncthing.obsidian_vault or fix the folder in the GUI.'
            )
        if not trashcan_current(obsidian_folder.get('versioning')):
            problems.append('groundwork-obsidian does not have trash-can versioning (cleanoutDays 0). Run groundwork-update.')
        missing_ignores = _obsidian_stignore_missing(saved)
        if missing_ignores:
            problems.append(f'groundwork-obsidian .stignore is missing required rules at {saved}/.stignore. Run groundwork-update.')
        if problems:
            return (problems, '')
        folder_type = obsidian_folder.get('type') or 'unknown'
        paused = ', paused' if obsidian_folder.get('paused') else ''
        if folder_type == 'receiveonly':
            return ([], f'groundwork-obsidian: receiveonly{paused} at {saved} (run groundwork syncthing-pair obsidian-promote when ready)')
        return ([], f'groundwork-obsidian: {folder_type}{paused} at {saved}')

    if not active:
        return ([], f'groundwork-obsidian: saved at {saved} (syncthing service not running)')
    return ([], f'groundwork-obsidian: ready at {saved} (not added yet; run groundwork syncthing-pair add)')


def pair_status():
    problems, summary = report(os.environ) or ([], 'syncthing is not installed.')
    if problems:
        for line in problems:
            print(line)
        return 1
    print(summary)
    return 0


def usage():
    print('Usage: groundwork syncthing-pair show', file=sys.stderr)
    print('       groundwork syncthing-pair add --device-id DEVICE_ID --name NAME --magicdns MAGICDNS', file=sys.stderr)
    print('       groundwork syncthing-pair obsidian-vault PATH | --none | --clear', file=sys.stderr)
    print('       groundwork syncthing-pair obsidian-promote', file=sys.stderr)
    print('       groundwork syncthing-pair status', file=sys.stderr)
    return 64


def parse_add(args):
    values = {}
    names = {'--device-id': 'device_id', '--name': 'name', '--magicdns': 'magicdns'}
    while args:
        if len(args) < 2 or args[0] not in names or names[args[0]] in values:
            return None
        values[names[args[0]]] = args[1]
        args = args[2:]
    return values if set(values) == set(names.values()) else None


def main(args):
    if args == ['apply']:
        return apply()
    if args == ['apply', '--quiet-unchanged']:
        return apply(quiet_unchanged=True)
    if args == ['status']:
        return pair_status()
    if args[:1] == ['pair']:
        if args[1:] == ['show']:
            return pair_show()
        if args[1:2] == ['add']:
            values = parse_add(args[2:])
            return pair_add(**values) if values else usage()
        if args[1:2] == ['obsidian-vault']:
            return pair_obsidian_vault(args[2:])
        if args[1:] == ['obsidian-promote']:
            return pair_obsidian_promote()
        if args[1:] == ['status']:
            return pair_status()
        return usage()
    print('Use groundwork syncthing-pair, or let install.sh and groundwork-update run apply.', file=sys.stderr)
    return 64


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except Waiting:
        sys.exit(EXIT_WAITING)
    except (KeyError, AttributeError, TypeError) as error:
        print(f'Groundwork Syncthing: Syncthing returned a response this helper did not expect ({error!r}).', file=sys.stderr)
        sys.exit(1)
    except (SyncthingError, OSError, subprocess.SubprocessError, ValueError) as error:
        print(f'Groundwork Syncthing: {error}', file=sys.stderr)
        sys.exit(1)
