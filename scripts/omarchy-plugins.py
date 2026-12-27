#!/usr/bin/env python3
"""Apply the shared Omarchy shell-plugin list. This file names no plugin ids."""
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import re
import shlex
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.parse


DEFAULT_LIST_URL = 'https://raw.githubusercontent.com/jasondockery/groundwork-core/main/omarchy/plugins.json'
LIST_DEADLINE_SECONDS = 20
MAX_BYTES = 1_048_576
MAX_REDIRECTS = 5
SCHEMA_VERSIONS = {1, 2}
# Omarchy's Util.barSections order, which decides what a scan finds first.
BAR_SECTIONS = ('left', 'centerBegin', 'center', 'centerEnd', 'right', 'tray')
SECTIONS = set(BAR_SECTIONS)
ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')
ARCH_RE = re.compile(r'^[A-Za-z0-9_]+$')
REPO_ROOT = Path(__file__).resolve().parent.parent
TRACKPAD_FILES = (
    ('mouse.lua', 'mouse'),
    ('omacontrol.lua', 'omacontrol'),
)


class ListError(Exception):
    """The plugin document or an exclusion file is not usable."""


class FetchError(Exception):
    """The plugin document could not be downloaded."""


class UnsupportedSection(Exception):
    """This entry's bar section is not one Omarchy Mac can enable."""

    def __init__(self, plugin_id):
        super().__init__(plugin_id)
        self.plugin_id = plugin_id


REDIRECT_HOSTS = ('raw.githubusercontent.com', 'objects.githubusercontent.com', 'github.com')


def flat(message):
    return ' '.join(str(message).split())[:240]


def say(message):
    text = flat(message)
    if text:
        print(text, flush=True)


def warn(message):
    text = flat(message)
    if text:
        print(text, file=sys.stderr, flush=True)


def parse_args(argv):
    if argv == []:
        return False
    if argv == ['--update']:
        return True
    print('Usage: omarchy-plugins.py [--update]', file=sys.stderr)
    raise SystemExit(2)


def state_dir():
    base = os.environ.get('XDG_STATE_HOME', '').strip()
    root = Path(base) if base else Path.home() / '.local/state'
    return root / 'groundwork'


def config_dir():
    base = os.environ.get('XDG_CONFIG_HOME', '').strip()
    root = Path(base) if base else Path.home() / '.config'
    return root / 'groundwork'


def plugins_root():
    return Path.home() / '.config/omarchy/plugins'


def refuse_symlinks(path):
    for candidate in [*path.parents, path]:
        if candidate.is_symlink():
            raise OSError(f'Refusing a symbolic link at {candidate}')


def atomic_write(path, text):
    refuse_symlinks(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not path.is_file():
        raise OSError(f'Refusing to replace {path}')
    fd, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as output:
            output.write(text)
            os.fchmod(output.fileno(), 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def dump_json(value):
    return json.dumps(value, indent=2, sort_keys=True) + '\n'


def read_private_json(path):
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or not path.is_file():
        raise OSError(f'Refusing {path}')
    if path.stat().st_size > MAX_BYTES:
        raise ListError('plugin list is too large')
    return json.loads(path.read_text(encoding='utf-8'))


def valid_plugin_id(value):
    """Any plugin id, including one Omarchy ships."""
    return type(value) is str and len(value) <= 200 and bool(ID_RE.fullmatch(value)) and '..' not in value


def valid_id(value):
    """A cloned plugin id. Omarchy reserves the omarchy. prefix for its own."""
    return valid_plugin_id(value) and not value.startswith('omarchy.')


def valid_reason(value):
    return type(value) is str and bool(value.strip()) and len(value) <= 500 and '\n' not in value and '\r' not in value


def valid_repo(url):
    if type(url) is not str or len(url) > 300 or any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        return False
    parts = urllib.parse.urlsplit(url)
    if (parts.scheme != 'https' or parts.netloc != 'github.com' or parts.username or parts.password
            or parts.query or parts.fragment):
        return False
    segments = parts.path.split('/')
    # urlsplit keeps a leading empty segment for an absolute path.
    if len(segments) != 3 or segments[0] != '' or '' in segments[1:]:
        return False
    owner, repo = segments[1], segments[2]
    if repo.endswith('.git'):
        repo = repo[:-4]
    if not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?', owner):
        return False
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,100}', repo) or '..' in repo or repo.startswith('.'):
        return False
    return True


def valid_setup_command(command):
    if type(command) is not str or not command or len(command) > 200:
        return False
    if command.startswith('/') or '\\' in command or '\n' in command or '\0' in command:
        return False
    parts = command.split('/')
    return bool(parts) and all(part not in ('', '.', '..') for part in parts)


def validate_setup(value):
    if type(value) is not dict:
        raise ListError('plugin setup command is invalid')
    command = value.get('command')
    if not valid_setup_command(command):
        raise ListError('plugin setup command is invalid')
    needs_sudo = value.get('needsSudo', False)
    if type(needs_sudo) is not bool:
        raise ListError('plugin setup needsSudo must be a boolean')
    return {'command': command, 'needsSudo': needs_sudo}


def validate_plugin(value, version):
    if type(value) is not dict:
        raise ListError('invalid plugin id')
    built_in = value.get('builtIn', False)
    if type(built_in) is not bool or (built_in and version < 2):
        raise ListError('plugin builtIn needs schemaVersion 2')
    if built_in:
        # A built-in ships with Omarchy: no checkout to clone, update, or set up.
        if not valid_plugin_id(value.get('id')):
            raise ListError('invalid plugin id')
        if 'repo' in value or 'setup' in value:
            raise ListError('a built-in plugin has no repo or setup')
    elif not valid_id(value.get('id')):
        raise ListError('invalid plugin id')
    elif not valid_repo(value.get('repo')):
        raise ListError('plugin repo must be an https GitHub URL')
    if not valid_reason(value.get('reason')):
        raise ListError('plugin reason is missing')
    plugin = {'id': value['id'], 'reason': value['reason']}
    if built_in:
        plugin['builtIn'] = True
    else:
        plugin['repo'] = value['repo']
    if 'batch' in value:
        if type(value['batch']) is not int or value['batch'] < 0:
            raise ListError('plugin batch must be an integer')
        plugin['batch'] = value['batch']
    if 'arch' in value:
        arch = value['arch']
        if type(arch) is not list or not arch or any(type(item) is not str or not ARCH_RE.fullmatch(item) for item in arch):
            raise ListError('plugin arch is invalid')
        plugin['arch'] = list(arch)
    if 'section' in value and value['section'] not in SECTIONS:
        raise UnsupportedSection(value['id'])
    if 'section' in value:
        plugin['section'] = value['section']
    if 'setup' in value:
        plugin['setup'] = validate_setup(value['setup'])
    if version >= 2 and 'replaces' in value:
        replaces = value['replaces']
        if (type(replaces) is not list or not replaces or any(not valid_plugin_id(item) for item in replaces)
                or len(replaces) != len(set(replaces)) or value['id'] in replaces):
            raise ListError('plugin replaces is invalid')
        plugin['replaces'] = list(replaces)
    return plugin


def validate_retired(value, version):
    allowed = valid_plugin_id if version >= 2 else valid_id
    if type(value) is not dict or not allowed(value.get('id')):
        raise ListError('invalid plugin id')
    if not valid_reason(value.get('reason')):
        raise ListError('plugin reason is missing')
    return {'id': value['id'], 'reason': value['reason']}


def validate_list(data):
    if type(data) is not dict or type(data.get('schemaVersion')) is not int or data['schemaVersion'] not in SCHEMA_VERSIONS:
        raise ListError('unsupported schemaVersion')
    version = data['schemaVersion']
    plugins = data.get('plugins')
    retired = data.get('retired')
    if type(plugins) is not list:
        raise ListError('plugins must be a list')
    if type(retired) is not list:
        raise ListError('retired must be a list')
    normalized_plugins = []
    skipped_sections = []
    seen = []
    for item in plugins:
        try:
            plugin = validate_plugin(item, version)
        except UnsupportedSection as error:
            skipped_sections.append(error.plugin_id)
            seen.append(error.plugin_id)
            continue
        normalized_plugins.append(plugin)
        seen.append(plugin['id'])
    normalized_retired = [validate_retired(item, version) for item in retired]
    retired_ids = [item['id'] for item in normalized_retired]
    if len(seen) != len(set(seen)) or len(retired_ids) != len(set(retired_ids)):
        raise ListError('plugin id is duplicated')
    if set(seen) & set(retired_ids):
        raise ListError('plugin id is in both plugins and retired')
    document = {'schemaVersion': version, 'plugins': normalized_plugins, 'retired': normalized_retired}
    if skipped_sections:
        document['skippedSections'] = skipped_sections
    return document


def parse_list(raw):
    if len(raw.encode('utf-8')) > MAX_BYTES:
        raise ListError('plugin list is too large')
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ListError('plugin list is not valid JSON') from error
    return validate_list(data)


def https_url(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password:
        raise ListError('plugin list URL must use https')
    return parts


def arm(sock, deadline):
    """Bound the next socket read by the time left on the download deadline."""
    left = deadline - time.monotonic()
    if sock is None or left <= 0:
        raise TimeoutError('plugin list download exceeded its deadline')
    sock.settimeout(left)


def read_bounded(response, sock, deadline, limit):
    chunks = []
    total = 0
    while total <= limit and not response.isclosed():
        arm(sock, deadline)
        chunk = response.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise ListError('plugin list is too large')
        chunks.append(chunk)
    return b''.join(chunks)


def discard_bounded(response, sock, deadline):
    remaining = 65536
    while remaining > 0 and not response.isclosed():
        arm(sock, deadline)
        chunk = response.read(min(8192, remaining))
        if not chunk:
            break
        remaining -= len(chunk)


def allowed_redirect(started_host, target):
    parts = urllib.parse.urlsplit(target)
    if parts.scheme != 'https':
        raise ListError('rejected a non-https redirect')
    host = (parts.hostname or '').lower()
    if host not in {started_host.lower(), *REDIRECT_HOSTS}:
        raise ListError('rejected a redirect to a different host')


def fetch_https(url, deadline):
    current = url
    started = https_url(url).hostname.lower()
    for _redirect in range(MAX_REDIRECTS + 1):
        parts = https_url(current)
        path = parts.path or '/'
        if parts.query:
            path += '?' + parts.query
        leftover = deadline - time.monotonic()
        if leftover <= 0:
            raise FetchError('plugin list download exceeded its deadline')
        connection = http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=leftover,
                                                  context=ssl.create_default_context())
        response = None
        try:
            connection.request('GET', path, headers={
                'User-Agent': 'groundwork-omarchy-plugins',
                'Accept': 'application/json',
                'Connection': 'close',
            })
            # A Connection: close response clears connection.sock before the body
            # is read. Keep this socket and bound every later read by it.
            sock = connection.sock
            arm(sock, deadline)
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader('Location')
                if not location:
                    raise FetchError('plugin list redirect is missing a location')
                target = urllib.parse.urljoin(current, location)
                allowed_redirect(started, target)
                discard_bounded(response, sock, deadline)
                current = target
                continue
            if response.status != 200:
                discard_bounded(response, sock, deadline)
                raise FetchError(f'plugin list download failed with HTTP {response.status}')
            return read_bounded(response, sock, deadline, MAX_BYTES)
        except ListError:
            raise
        except (TimeoutError, socket.timeout) as error:
            raise FetchError('plugin list download exceeded its deadline') from error
        except http.client.HTTPException as error:
            raise FetchError('plugin list download failed') from error
        except OSError as error:
            raise FetchError('plugin list download failed') from error
        finally:
            if response is not None:
                response.close()
            connection.close()
    raise FetchError('plugin list redirected too many times')


def cache_path():
    return state_dir() / 'omarchy-plugins.json'


def record_path():
    return state_dir() / 'omarchy-plugins-installed.json'


def load_cache():
    try:
        data = read_private_json(cache_path())
    except (OSError, ListError, json.JSONDecodeError, UnicodeError):
        return None
    if data is None:
        return None
    try:
        return validate_list(data)
    except ListError:
        return None


def load_source():
    source = os.environ.get('GROUNDWORK_PLUGIN_LIST', '').strip() or DEFAULT_LIST_URL
    if '://' in source:
        body = fetch_https(source, time.monotonic() + LIST_DEADLINE_SECONDS)
        try:
            text = body.decode('utf-8')
        except UnicodeError as error:
            raise ListError('plugin list is not valid JSON') from error
        return parse_list(text)
    path = Path(source)
    try:
        data = read_private_json(path)
    except OSError as error:
        raise FetchError('plugin list is missing') from error
    except (json.JSONDecodeError, UnicodeError) as error:
        raise ListError('plugin list is not valid JSON') from error
    if data is None:
        raise FetchError('plugin list is missing')
    try:
        return validate_list(data)
    except ListError:
        raise
    except (json.JSONDecodeError, UnicodeError) as error:
        raise ListError('plugin list is not valid JSON') from error


def resolve_document():
    cached = load_cache()
    try:
        document = load_source()
    except ListError as error:
        if cached is not None:
            return cached, False, f'Omarchy plugin list is invalid ({flat(error)}); using the saved copy.'
        return None, False, f'Omarchy plugin list is invalid ({flat(error)}); nothing changed.'
    except FetchError:
        if cached is not None:
            return cached, False, 'Omarchy plugin list is unavailable; using the saved copy.'
        return None, False, 'Omarchy plugin list is unavailable; nothing changed.'
    return document, True, None


def describe_changes(previous, document):
    old_plugins = {item['id']: item for item in previous['plugins']} if previous else {}
    old_retired = [item['id'] for item in previous['retired']] if previous else []
    added = [item['id'] for item in document['plugins'] if item['id'] not in old_plugins]
    dropped = [item['id'] for item in old_plugins.values() if item['id'] not in {plugin['id'] for plugin in document['plugins']}]
    repo_changed, section_changed, setup_changed = [], [], []
    for item in document['plugins']:
        old = old_plugins.get(item['id'])
        if not old:
            continue
        if item.get('repo') != old.get('repo'):
            repo_changed.append(item['id'])
        if item.get('section') != old.get('section'):
            section_changed.append(item['id'])
        if item.get('setup') != old.get('setup'):
            setup_changed.append(item['id'])
    new_retired = [item['id'] for item in document['retired']]
    retired = [item for item in new_retired if item not in old_retired]
    restored = [item for item in old_retired if item not in new_retired]
    parts = []
    for label, values in (('add', added), ('drop', dropped), ('repo', repo_changed),
                          ('section', section_changed), ('setup', setup_changed),
                          ('retire', retired), ('restore', restored)):
        if values:
            parts.append(label + ' ' + ', '.join(values))
    return '; '.join(parts)


def parse_exclusions(data):
    if type(data) is list:
        items = data
    elif (type(data) is dict and type(data.get('schemaVersion')) is int and data['schemaVersion'] == 1
            and type(data.get('exclusions')) is list and set(data) <= {'schemaVersion', 'exclusions'}):
        items = data['exclusions']
    else:
        raise ListError('exclusions must be a schemaVersion 1 object')
    found = {}
    for item in items:
        if type(item) is not dict or set(item) != {'id', 'reason'} or not valid_plugin_id(item.get('id')) or not valid_reason(item.get('reason')):
            raise ListError('each exclusion needs an id and a reason')
        if item['id'] in found:
            raise ListError('plugin id is duplicated')
        found[item['id']] = item['reason']
    return found


def load_exclusions():
    found = {}
    for path in (REPO_ROOT / 'omarchy-plugins.exclude.json', config_dir() / 'omarchy-plugins.exclude.json'):
        try:
            data = read_private_json(path)
        except (OSError, ListError, json.JSONDecodeError, UnicodeError) as error:
            raise ListError(f'Omarchy plugin exclusions in {path} are invalid; plugin changes were skipped.') from error
        if data is None:
            continue
        try:
            found.update(parse_exclusions(data))
        except ListError as error:
            raise ListError(f'Omarchy plugin exclusions in {path} are invalid; plugin changes were skipped.') from error
    return found


def clean_placements(value, replaced):
    """Validate the bar slots stored for replaced ids, in capture order.

    Raises ListError when malformed, or when a slot names an id that is not in
    `replaced`.
    """
    if value is None:
        return []
    if type(value) is not list:
        raise ListError('Omarchy plugin install record is invalid; plugin changes were skipped.')
    clean = []
    seen = set()
    for slot in value:
        if (type(slot) is not dict or set(slot) != {'id', 'section', 'index'} or not valid_plugin_id(slot['id'])
                or slot['id'] in seen or slot['id'] not in (replaced or [])
                or slot['section'] not in SECTIONS or type(slot['index']) is not int or slot['index'] < 0):
            raise ListError('Omarchy plugin install record is invalid; plugin changes were skipped.')
        seen.add(slot['id'])
        clean.append({'id': slot['id'], 'section': slot['section'], 'index': slot['index']})
    return clean


def clean_marks(entry, replaced, placed):
    """Validate the marks that say which replaced ids this layer turned off itself.

    `disabledHere` lists ids whose own disable this layer ran and saw succeed.
    `disabling` lists ids it saw on and was about to disable (saved just
    before the disable). Each is a list of distinct ids from `replaced`, and no
    id is in both; a record that holds `disabling` also holds `disabledHere`.
    A record from an applier before these marks has neither. There an id with
    a stored slot counts as disabled here, because only this layer's own
    successful disable stores a slot, and an id without one does not, so the
    user's state wins when in doubt. Returns the marks to keep, or raises ListError.
    """
    ids = set(replaced or [])
    if 'disabledHere' not in entry and 'disabling' not in entry:
        return {'disabledHere': sorted(slot['id'] for slot in placed)} if ids else {}
    marks = {}
    for key in ('disabledHere', 'disabling'):
        value = entry.get(key, [])
        if (type(value) is not list or any(not valid_plugin_id(item) or item not in ids for item in value)
                or len(set(value)) != len(value)):
            raise ListError('Omarchy plugin install record is invalid; plugin changes were skipped.')
        marks[key] = sorted(value)
    if 'disabledHere' not in entry or set(marks['disabledHere']) & set(marks['disabling']):
        raise ListError('Omarchy plugin install record is invalid; plugin changes were skipped.')
    if not ids:
        return {}
    if not marks['disabling']:
        del marks['disabling']
    return marks


def bar_slot(plugin_id):
    """The {section, index} a widget holds in the user's bar layout, or None.

    The shell only uses shell.json when it parses to an object with
    `version: 1`; otherwise it runs on defaults and the file says nothing about
    where the widget sits.
    """
    try:
        data = json.loads((Path.home() / '.config/omarchy/shell.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if type(data) is not dict or data.get('version') != 1 or type(data.get('bar')) is not dict:
        return None
    layout = data['bar'].get('layout')
    if type(layout) is not dict:
        return None
    for section in BAR_SECTIONS:
        entries = layout.get(section)
        if type(entries) is not list:
            continue
        for index, entry in enumerate(entries):
            if entry == plugin_id or (type(entry) is dict and entry.get('id') == plugin_id):
                return {'section': section, 'index': index}
    return None


def wait_until_off_the_bar(plugin_id):
    """Give the shell a moment to write the layout that no longer holds the widget."""
    deadline = time.monotonic() + 2
    while bar_slot(plugin_id) is not None and time.monotonic() < deadline:
        time.sleep(0.1)


def load_record():
    path = record_path()
    try:
        data = read_private_json(path)
    except (OSError, ListError, json.JSONDecodeError, UnicodeError) as error:
        raise ListError(f'Omarchy plugin install record is invalid; plugin changes were skipped ({flat(error)}).') from error
    if data is None:
        return {'schemaVersion': 1, 'plugins': {}, 'noticedRetired': []}
    plugins = data.get('plugins')
    if type(data) is not dict or type(data.get('schemaVersion')) is not int or data['schemaVersion'] != 1 or type(plugins) is not dict:
        raise ListError('Omarchy plugin install record is invalid; plugin changes were skipped.')
    noticed = data.get('noticedRetired', [])
    if type(noticed) is not list or any(not valid_plugin_id(item) for item in noticed):
        raise ListError('Omarchy plugin install record is invalid; plugin changes were skipped.')
    clean = {}
    for plugin_id, entry in plugins.items():
        if type(entry) is not dict or type(entry.get('builtIn', False)) is not bool:
            raise ListError('Omarchy plugin install record is invalid; plugin changes were skipped.')
        replaced = entry.get('replaced')
        if replaced is not None and (type(replaced) is not list or any(not valid_plugin_id(other) for other in replaced)):
            raise ListError('Omarchy plugin install record is invalid; plugin changes were skipped.')
        placed = clean_placements(entry.get('replacedAt'), replaced)
        marks = clean_marks(entry, replaced, placed)
        if entry.get('builtIn'):
            here = entry.get('enabledHere', False)
            if (not valid_plugin_id(plugin_id) or type(here) is not bool
                    or set(entry) - {'builtIn', 'replaced', 'replacedAt', 'disabledHere', 'disabling', 'enabledHere'}):
                raise ListError('Omarchy plugin install record is invalid; plugin changes were skipped.')
            clean[plugin_id] = {'builtIn': True}
            if here:
                clean[plugin_id]['enabledHere'] = True
            if replaced:
                clean[plugin_id]['replaced'] = sorted(set(replaced))
            if placed:
                clean[plugin_id]['replacedAt'] = placed
            clean[plugin_id].update(marks)
            continue
        if not valid_id(plugin_id) or not valid_repo(entry.get('repo')):
            raise ListError('Omarchy plugin install record is invalid; plugin changes were skipped.')
        item = {'repo': entry['repo']}
        if replaced:
            item['replaced'] = sorted(set(replaced))
        if placed:
            item['replacedAt'] = placed
        item.update(marks)
        pending = entry.get('enablePending', False)
        if type(pending) is not bool:
            raise ListError('Omarchy plugin install record is invalid; plugin changes were skipped.')
        if pending:
            item['enablePending'] = True
        tries = entry.get('enableTries')
        if tries is not None:
            if type(tries) is not int or not 1 <= tries <= 9 or not pending:
                raise ListError('Omarchy plugin install record is invalid; plugin changes were skipped.')
            item['enableTries'] = tries
        rejected = entry.get('rejected', False)
        if type(rejected) is not bool or (rejected and (pending or replaced or marks)):
            raise ListError('Omarchy plugin install record is invalid; plugin changes were skipped.')
        if rejected:
            item['rejected'] = True
        setup = entry.get('setup')
        if setup is not None:
            if (type(setup) is not dict or not valid_setup_command(setup.get('command'))
                    or type(setup.get('needsSudo')) is not bool):
                raise ListError('Omarchy plugin install record is invalid; plugin changes were skipped.')
            head = setup.get('head')
            if head is not None and (type(head) is not str or not re.fullmatch(r'[0-9a-fA-F]{4,64}', head)):
                raise ListError('Omarchy plugin install record is invalid; plugin changes were skipped.')
            setup_pending = setup.get('pending', False)
            if type(setup_pending) is not bool:
                raise ListError('Omarchy plugin install record is invalid; plugin changes were skipped.')
            item['setup'] = {'command': setup['command'], 'needsSudo': setup['needsSudo'], 'head': head}
            if setup_pending:
                item['setup']['pending'] = True
        clean[plugin_id] = item
    return {'schemaVersion': 1, 'plugins': clean, 'noticedRetired': list(noticed)}


def save_json(path, value):
    text = dump_json(value)
    try:
        current = path.read_text(encoding='utf-8') if path.is_file() and not path.is_symlink() else None
    except OSError:
        current = None
    if current == text:
        return
    atomic_write(path, text)


STOP_SIGNALS = {signal.SIGINT, signal.SIGTERM, signal.SIGHUP}


@contextmanager
def _trap_termination_signals():
    """Turn SIGTERM/SIGHUP into KeyboardInterrupt while isolating a child PGID."""
    def cancelled(signum, _frame):
        raise KeyboardInterrupt(signum)
    previous = {}
    try:
        for signum in (signal.SIGTERM, signal.SIGHUP):
            if signal.getsignal(signum) is signal.SIG_DFL:
                previous[signum] = signal.signal(signum, cancelled)
    except ValueError:
        pass
    try:
        yield
    finally:
        for signum, handler in previous.items():
            try:
                signal.signal(signum, handler)
            except ValueError:
                pass


def _kill_process_group(pid):
    """Freeze then force-kill a subprocess's entire process group."""
    for sig in (signal.SIGSTOP, signal.SIGKILL):
        try:
            os.killpg(pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            pass


def _foreground(fd, group):
    previous = signal.signal(signal.SIGTTOU, signal.SIG_IGN)
    try:
        os.tcsetpgrp(fd, group)
    except OSError:
        pass
    finally:
        signal.signal(signal.SIGTTOU, previous)


def _run_bounded(argv, timeout, capture=True, env=None, keep_session=False):
    """Run argv in its own process group and reap the whole group on timeout/interrupt."""
    terminal = None
    original_group = None
    if keep_session and not capture:
        try:
            terminal = os.open('/dev/tty', os.O_RDWR | os.O_CLOEXEC)
        except OSError:
            terminal = None
        if terminal is not None:
            try:
                original_group = os.tcgetpgrp(terminal)
            except OSError:
                os.close(terminal)
                terminal = None
                original_group = None
            else:
                if original_group != os.getpgrp():
                    os.close(terminal)
                    raise OSError('Run in the foreground of your terminal so interactive plugin setup can use it.')
    group_opts = {'process_group': 0} if keep_session else {'start_new_session': True}
    process = None
    with _trap_termination_signals():
        try:
            process = subprocess.Popen(
                argv,
                stdout=subprocess.PIPE if capture else None,
                stderr=subprocess.PIPE if capture else None,
                text=True,
                env=env,
                **group_opts,
            )
            if terminal is not None:
                _foreground(terminal, process.pid)
                try:
                    os.killpg(process.pid, signal.SIGCONT)
                except OSError:
                    pass
            try:
                stdout, stderr = process.communicate(timeout=timeout)
            except BaseException as error:
                held = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
                try:
                    _kill_process_group(process.pid)
                    try:
                        process.kill()
                    except OSError:
                        pass
                    try:
                        out, err = process.communicate(timeout=1)
                    except Exception:
                        out, err = None, None
                finally:
                    signal.pthread_sigmask(signal.SIG_SETMASK, held)
                if isinstance(error, subprocess.TimeoutExpired):
                    raise subprocess.TimeoutExpired(argv, timeout, output=out, stderr=err) from None
                raise
            if not capture and process.returncode in (
                -signal.SIGINT, -signal.SIGTERM, -signal.SIGHUP, 130, 143, 129
            ):
                raise KeyboardInterrupt(
                    abs(process.returncode) if process.returncode < 0 else process.returncode - 128
                )
            return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
        finally:
            if terminal is not None:
                held = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
                try:
                    if original_group is not None:
                        _foreground(terminal, original_group)
                    os.close(terminal)
                finally:
                    signal.pthread_sigmask(signal.SIG_SETMASK, held)


def machine_arch():
    try:
        result = _run_bounded(['uname', '-m'], timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    arch = result.stdout.strip()
    if not ARCH_RE.fullmatch(arch):
        return None
    return arch


def shell_is_running():
    try:
        result = _run_bounded(['omarchy-shell', 'shell', 'ping'], timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout.strip() == 'ok'


def plugin_states():
    """Map each plugin the running shell knows to (enabled, firstParty), or None."""
    outcome = run_omarchy(['plugin', 'list', '--json'], 30)
    if command_failed(outcome):
        return None
    try:
        data = json.loads(outcome.stdout)
    except json.JSONDecodeError:
        return None
    if type(data) is not list:
        return None
    states = {}
    for item in data:
        if type(item) is dict and valid_plugin_id(item.get('id')):
            states[item['id']] = (item.get('enabled') is True, item.get('firstParty') is True)
    return states


def git_head(directory):
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
    env.pop('GIT_DIR', None)
    env.pop('GIT_WORK_TREE', None)
    try:
        result = _run_bounded(['git', '-C', str(directory), 'rev-parse', 'HEAD'],
                              timeout=10, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    head = result.stdout.strip()
    if result.returncode != 0 or not re.fullmatch(r'[0-9a-fA-F]{4,64}', head):
        return None
    return head


def run_omarchy(args, timeout):
    try:
        return _run_bounded(['omarchy', *args], timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        return error


def command_failed(outcome):
    return isinstance(outcome, Exception) or outcome.returncode != 0


def failure_text(outcome):
    if isinstance(outcome, Exception):
        return flat(outcome)
    detail = (outcome.stderr or outcome.stdout or '').strip().splitlines()
    return flat(detail[0]) if detail else f'exit {outcome.returncode}'


def known_wait():
    """Seconds to wait for the running shell to list a plugin after a rescan."""
    try:
        return max(0.0, float(os.environ.get('GROUNDWORK_PLUGIN_RESCAN_WAIT', '10')))
    except ValueError:
        return 10.0


# Ids the running shell never listed, so they could not be enabled this run.
NOT_LISTED = []
# Runs (the first and its retries) a checkout may wait for the shell to list it.
ENABLE_TRY_LIMIT = 3
# Set once a wait for the shell's listing ran out in this run.
WAIT_STATE = {'timed_out': False}
# Plugins that used up their tries; rejected at the end of the run if the shell is healthy.
REJECT_CANDIDATES = []


def wait_until_listed(plugin_id):
    """Rescan once, then poll until the shell lists a plugin. False when it never does.

    `omarchy plugin add` asks the shell to rescan but does not wait for it, so
    `omarchy plugin enable` can run before the shell lists the new checkout and
    refuse it as not known. Each rescan reloads every panel and widget, so ask
    once and only poll afterwards. A listing that cannot be read is not a reason
    to hold back: enable reports its own error.
    """
    if WAIT_STATE['timed_out']:
        # One wait already ran out this run: later checkouts get a single look.
        known = plugin_states()
        return known is None or plugin_id in known
    deadline = time.monotonic() + known_wait()
    try:
        _run_bounded(['omarchy-shell', 'shell', 'rescanPlugins'], timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        pass
    while True:
        known = plugin_states()
        if known is None or plugin_id in known:
            return True
        if time.monotonic() >= deadline:
            WAIT_STATE['timed_out'] = True
            return False
        time.sleep(0.2)


def is_unknown_failure(outcome):
    return not isinstance(outcome, Exception) and 'is not known' in (outcome.stderr or outcome.stdout or '')


def enable_cloned(item):
    """Enable a cloned plugin, giving the shell time to list a fresh checkout.

    Returns None on success, 'unlisted' when the shell never listed it, and the
    failure text otherwise. A plugin the shell never lists does not hold back the
    entries after it: each one is added and tried on its own.
    """
    plugin_id = item['id']
    outcome = run_omarchy(enable_command(item), 60)
    if is_unknown_failure(outcome):
        if wait_until_listed(plugin_id):
            outcome = run_omarchy(enable_command(item), 60)
        if is_unknown_failure(outcome):
            NOT_LISTED.append(plugin_id)
            return 'unlisted'
    if command_failed(outcome):
        return failure_text(outcome)
    return None


def plugin_path(plugin_id):
    return plugins_root() / plugin_id


def path_exists(path):
    return path.exists() or path.is_symlink()


def manifest_id(directory):
    path = directory / 'manifest.json'
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return None
    if type(data) is not dict or not valid_id(data.get('id')):
        return None
    return data['id']


def have_tty():
    return sys.stdin.isatty() and sys.stdout.isatty()


def command_line(executable):
    """The setup command a person runs in their own session."""
    return shlex.quote(str(executable))


def setup_executable(directory, command):
    current = directory
    if current.is_symlink() or not current.is_dir():
        raise OSError(f'Refusing setup outside {directory}')
    for part in command.split('/'):
        current = current / part
        if current.is_symlink():
            raise OSError(f'Refusing a symbolic link at {current}')
    if not current.is_file():
        raise OSError(f'Setup command is missing: {current}')
    resolved = current.resolve()
    root = directory.resolve()
    if resolved != root and root not in resolved.parents:
        raise OSError(f'Refusing setup outside {directory}')
    return current


def sudo_ready(state):
    if state['ready'] is not None:
        return state['ready']
    if os.geteuid() == 0:
        state['ready'] = True
        return True
    try:
        probe = subprocess.run(['sudo', '-n', 'true'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        probe = None
    if probe is not None and probe.returncode == 0:
        state['ready'] = True
        return True
    if not have_tty():
        state['ready'] = False
        return False
    tty = None
    try:
        tty = os.open('/dev/tty', os.O_RDWR)
    except OSError:
        tty = None
    try:
        if tty is None:
            result = subprocess.run(['sudo', '-v'], timeout=300)
        else:
            result = subprocess.run(['sudo', '-v'], stdin=tty, stdout=tty, stderr=tty, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        state['ready'] = False
        return False
    finally:
        if tty is not None:
            os.close(tty)
    state['ready'] = result.returncode == 0
    return state['ready']


def setup_due(entry, recorded, head_moved, current_head):
    setup = entry.get('setup')
    if not setup or recorded is None:
        return False
    done = recorded.get('setup')
    if type(done) is not dict or done.get('pending') is True:
        return True
    if done.get('command') != setup['command'] or done.get('needsSudo') is not setup['needsSudo']:
        return True
    return bool(head_moved and done.get('head') != current_head)


def store_setup(recorded, setup, directory, pending):
    stored = {
        'command': setup['command'],
        'needsSudo': setup['needsSudo'],
        'head': git_head(directory),
    }
    if pending:
        stored['pending'] = True
    recorded['setup'] = stored


def perform_setup(entry, directory, recorded, sudo_state):
    setup = entry['setup']
    try:
        executable = setup_executable(directory, setup['command'])
    except OSError as error:
        say(f"Omarchy plugin {entry['id']} setup failed: {flat(error)}.")
        store_setup(recorded, setup, directory, pending=True)
        return
    line = command_line(executable)
    if not have_tty() or (setup['needsSudo'] and not sudo_ready(sudo_state)):
        say(f"Omarchy plugin {entry['id']} setup was deferred; run it in a terminal: {line}")
        store_setup(recorded, setup, directory, pending=True)
        return
    # Prime sudo above, then run as the current user. The script's own sudo
    # calls reuse the warm timestamp instead of owning the checkout as root.
    try:
        result = _run_bounded([str(executable)], timeout=300, capture=False, keep_session=True)
    except (OSError, subprocess.TimeoutExpired) as error:
        say(f"Omarchy plugin {entry['id']} setup failed: {flat(error)}.")
        store_setup(recorded, setup, directory, pending=True)
        return
    if result.returncode != 0:
        say(f"Omarchy plugin {entry['id']} setup failed: exit {result.returncode}.")
        store_setup(recorded, setup, directory, pending=True)
        return
    store_setup(recorded, setup, directory, pending=False)


def save_record(record):
    record['plugins'] = dict(sorted(record['plugins'].items()))
    noticed = sorted(set(record.get('noticedRetired') or []))
    record['noticedRetired'] = noticed
    payload = {'schemaVersion': 1, 'plugins': record['plugins']}
    if noticed:
        payload['noticedRetired'] = noticed
    save_json(record_path(), payload)


def enable_command(item):
    command = ['plugin', 'enable', item['id']]
    if 'section' in item:
        command.extend(['--section', item['section']])
    return command


def drop_record(record, plugin_id):
    """Forget a checkout this layer added, unless its record holds replaced ids.

    This layer never gives replaced ids to a record that still waits for
    enable, but an earlier applier could. Such a record stays until
    restore_dropped restores or hands over its ids, so no widget loses its owner.
    """
    current = record['plugins'].get(plugin_id)
    if current is None or current.get('replaced'):
        return
    record['plugins'].pop(plugin_id, None)
    save_record(record)


def remove_checkout(plugin_id):
    """Remove a checkout this run just added. True when the directory is gone."""
    if not valid_id(plugin_id):
        say(f'Omarchy plugin {plugin_id} remove failed: invalid id.')
        return False
    outcome = run_omarchy(['plugin', 'remove', plugin_id, '--yes'], 60)
    if not path_exists(plugin_path(plugin_id)):
        if command_failed(outcome):
            say(f'Omarchy plugin {plugin_id} remove failed: {failure_text(outcome)}.')
        return True
    if command_failed(outcome):
        say(f'Omarchy plugin {plugin_id} remove failed: {failure_text(outcome)}.')
    else:
        say(f'Omarchy plugin {plugin_id} remove failed: the plugin directory is still present.')
    return False


def hold_for_enable_retry(record, plugin_id, repo):
    """Clear a checkout this run just added so enable can be retried.

    If the directory is gone after remove, drop the record even when remove
    exits non-zero. Rescan can do that. If the directory remains, remember
    enablePending and retry enable only. A directory that was already present
    before this run is never removed.
    """
    if remove_checkout(plugin_id):
        drop_record(record, plugin_id)
        return
    remember(record, plugin_id, repo, enable_pending=True)


def added_name(outcome):
    if isinstance(outcome, Exception):
        return ''
    match = re.search(r'^Added (\S+) into ', outcome.stdout or '', re.MULTILINE)
    return match.group(1) if match else ''


def reject_mismatch(plugin_id, outcome, directory, created):
    """Remove a checkout whose manifest id is not the list id. True when rejected."""
    added = added_name(outcome)
    if added and added != plugin_id:
        say(f'Omarchy plugin {plugin_id} manifest id is {added}; removed.')
        if valid_id(added):
            remove_checkout(added)
        if created and added != plugin_id:
            remove_checkout(plugin_id)
        return True
    if not directory.is_dir() or directory.is_symlink():
        return False
    actual = manifest_id(directory)
    if actual == plugin_id:
        return False
    say(f'Omarchy plugin {plugin_id} manifest id is {actual or "unreadable"}; removed.')
    remove_checkout(plugin_id)
    return True


def install_checked_out(record, item, directory, sudo_state, pending_first):
    """Enable a checkout this run created, then run setup when it is due."""
    if pending_first:
        remember(record, item['id'], item['repo'], enable_pending=True)
    failure = enable_cloned(item)
    if failure == 'unlisted':
        # The checkout is fine; keep it and retry enable on the next run.
        remember(record, item['id'], item['repo'], enable_pending=True)['enableTries'] = 1
        save_record(record)
        return
    if failure:
        say(f"Omarchy plugin {item['id']} enable failed: {failure}.")
        hold_for_enable_retry(record, item['id'], item['repo'])
        return
    recorded = remember(record, item['id'], item['repo'])
    if item.get('setup') and setup_due(item, recorded, False, git_head(directory)):
        perform_setup(item, directory, recorded, sudo_state)
        save_record(record)


def remember(record, plugin_id, repo, enable_pending=False):
    current = record['plugins'].get(plugin_id, {})
    current['repo'] = repo
    if enable_pending:
        current['enablePending'] = True
    else:
        current.pop('enablePending', None)
        current.pop('enableTries', None)
    record['plugins'][plugin_id] = current
    save_record(record)
    return record['plugins'][plugin_id]


def apply_plugins(updating):
    try:
        exclusions = load_exclusions()
    except ListError as error:
        say(error)
        return
    try:
        record = load_record()
    except ListError as error:
        say(error)
        return
    document, fresh, notice = resolve_document()
    if notice:
        say(notice)
    if document is None:
        return
    for plugin_id in document.get('skippedSections', []):
        say(f'Omarchy plugin {plugin_id} was skipped; section must be left, centerBegin, center, centerEnd, tray, or right.')
    if fresh:
        changes = describe_changes(load_cache(), document)
        if changes:
            say(f'Omarchy plugin list changes: {changes}.')
        cached = {
            'schemaVersion': document['schemaVersion'],
            'plugins': document['plugins'],
            'retired': document['retired'],
        }
        try:
            save_json(cache_path(), cached)
        except OSError as error:
            say(f'Omarchy plugin list cache was not written: {flat(error)}.')
    arch_skipped = []
    unknown_arch = []
    excluded = []
    selected = []
    needs_machine = any('arch' in item for item in document['plugins'])
    machine = machine_arch() if needs_machine else None
    if needs_machine and machine is None:
        say('Omarchy plugin architecture could not be read; architecture-specific plugins were skipped.')
    for item in document['plugins']:
        if item['id'] in exclusions:
            excluded.append(item['id'])
            continue
        allowed = item.get('arch')
        if allowed is not None and machine not in allowed:
            arch_skipped.append(item['id'])
            if machine is None:
                unknown_arch.append(item)
            continue
        selected.append(item)
    parts = []
    if arch_skipped:
        parts.append('arch ' + ', '.join(arch_skipped))
    if excluded:
        parts.append('excluded ' + ', '.join(excluded))
    rejected = [item['id'] for item in selected
                if record['plugins'].get(item['id'], {}).get('rejected')
                and record['plugins'][item['id']].get('repo') == item['repo']]
    if rejected:
        parts.append('rejected by the shell ' + ', '.join(rejected))
    if parts:
        say('Skipped Omarchy plugins: ' + '; '.join(parts) + '.')

    retired_ids = {item['id'] for item in document['retired']}
    shell_state = {'value': None}

    def shell_up():
        if shell_state['value'] is None:
            shell_state['value'] = shell_is_running()
        return shell_state['value']

    deferred = []
    listing = {'value': None}

    def states():
        if listing['value'] is None and shell_up():
            listing['value'] = plugin_states()
            # Settle interrupted disables first, so every step that holds a
            # complete listing sees only confirmed marks.
            if listing_ready(listing['value']):
                settle_disabling(record, listing['value'])
        return listing['value']

    # A disable interrupted on an earlier run is settled before anything reads the marks.
    if any(holder.get('disabling') for holder in record['plugins'].values()):
        states()

    # Which listed entries still replace each id. An arch-limited entry counts
    # when this machine's architecture could not be read, so that gap never undoes a swap.
    claims = {}
    for item in [*selected, *unknown_arch]:
        if item['id'] not in retired_ids:
            for other in item.get('replaces', []):
                claims.setdefault(other, []).append(item['id'])
    installed_by_groundwork = set(record['plugins'])
    for item in document['retired']:
        plugin_id = item['id']
        recorded = record['plugins'].get(plugin_id)
        if recorded is None:
            continue
        needs_shell = bool(recorded.get('replaced')) or bool(recorded.get('builtIn') and recorded.get('enabledHere')) \
            or (not recorded.get('builtIn') and path_exists(plugin_path(plugin_id)))
        if needs_shell and not shell_up():
            deferred.append(plugin_id)
            continue
        if recorded.get('replaced') and states() is None:
            deferred.append(plugin_id)
            continue
        if recorded.get('builtIn'):
            if recorded.get('enabledHere'):
                known = states()
                if known is None:
                    deferred.append(plugin_id)
                    continue
                if known.get(plugin_id, (False, False))[0]:
                    outcome = run_omarchy(['plugin', 'disable', plugin_id], 60)
                    listing['value'] = None
                    if command_failed(outcome):
                        say(f'Omarchy plugin {plugin_id} disable failed: {failure_text(outcome)}.')
                        continue
        elif path_exists(plugin_path(plugin_id)):
            outcome = run_omarchy(['plugin', 'remove', plugin_id, '--yes'], 60)
            listing['value'] = None
            if command_failed(outcome):
                say(f'Omarchy plugin {plugin_id} remove failed: {failure_text(outcome)}.')
                continue
        outcome = restore_replaced(record, plugin_id, states, listing, claims, exclusions) if recorded.get('replaced') else DONE
        if outcome != DONE:
            if outcome == DEFERRED:
                deferred.append(plugin_id)
            continue
        record['plugins'].pop(plugin_id, None)
        save_record(record)
    restore_dropped(record, claims, retired_ids, exclusions, states, listing, deferred, shell_up)
    already_noticed = set(record.get('noticedRetired', []))
    pending_notice = []
    for item in document['retired']:
        plugin_id = item['id']
        if plugin_id in installed_by_groundwork or plugin_id in already_noticed:
            continue
        if not path_exists(plugin_path(plugin_id)):
            continue
        pending_notice.append(plugin_id)
    if pending_notice:
        say('Omarchy plugins retired in the shared list were not installed by this layer and were left in place: ' + ', '.join(pending_notice) + '.')
        record['noticedRetired'] = [*already_noticed, *pending_notice]
        save_record(record)

    sudo_state = {'ready': None}
    for item in selected:
        if item['id'] in retired_ids:
            continue
        if item.get('builtIn'):
            if item['id'] in record['plugins']:
                continue
            if not shell_up():
                deferred.append(item['id'])
                continue
            if apply_builtin(record, item, states):
                listing['value'] = None
            continue
        install_plugin(record, item, updating, shell_up, deferred, sudo_state)
        listing['value'] = None
    for item in selected:
        if item.get('replaces') and item['id'] not in retired_ids:
            apply_replacements(record, item, states, exclusions)
    if deferred:
        say('Omarchy shell is not running; deferred plugin changes: ' + ', '.join(deferred) + '.')
    reject_unlisted(record)
    if NOT_LISTED:
        say(f'{len(NOT_LISTED)} plugin(s) not installed or enabled: the shell did not list them after a rescan. '
            'Run omarchy-restart-shell, then update-all again.')


def reject_unlisted(record):
    """Remember plugins the shell never listed, once the shell proves it lists others.

    A rejected plugin keeps a record with no checkout, so no later run clones it
    again until its list entry changes. When the shell lists no other third-party
    plugin, it may be the shell that is broken, so nothing is rejected.
    """
    if not REJECT_CANDIDATES:
        return
    known = plugin_states()
    ids = {item['id'] for item in REJECT_CANDIDATES}
    if known is None or not any(not first_party for plugin_id, (_, first_party) in known.items() if plugin_id not in ids):
        return
    for item in REJECT_CANDIDATES:
        plugin_id = item['id']
        if not remove_checkout(plugin_id):
            continue
        record['plugins'][plugin_id] = {'repo': item['repo'], 'rejected': True}
        save_record(record)
        if plugin_id in NOT_LISTED:
            NOT_LISTED.remove(plugin_id)
        say(f'Omarchy plugin {plugin_id} was rejected: the shell never listed it. It stays uninstalled until its list entry changes.')


def apply_builtin(record, item, states):
    """Enable an unrecorded built-in once. True when this run enabled it.

    A recorded built-in is never enabled again, so a widget the user turned
    off stays off. One that is already on keeps its placement.
    """
    plugin_id = item['id']
    known = states()
    if known is None:
        say(f'Omarchy plugin {plugin_id} was skipped; the shell did not list its plugins.')
        return False
    if plugin_id not in known or not known[plugin_id][1]:
        say(f'Omarchy plugin {plugin_id} is not built into this Omarchy; skipped.')
        return False
    enabled = False
    if not known[plugin_id][0]:
        outcome = run_omarchy(enable_command(item), 60)
        if command_failed(outcome):
            say(f'Omarchy plugin {plugin_id} enable failed: {failure_text(outcome)}.')
            return False
        enabled = True
    record['plugins'][plugin_id] = {'builtIn': True}
    if enabled:
        record['plugins'][plugin_id]['enabledHere'] = True
    save_record(record)
    return enabled


DONE, FAILED, DEFERRED = 'done', 'failed', 'deferred'


def listing_ready(known):
    """True when the shell's plugin listing looks complete enough to prune against.

    While the shell starts, its listing can be empty or partial. Omarchy always
    ships first-party plugins, so a listing without any is not trusted.
    """
    return known is not None and any(first_party for _enabled, first_party in known.values())


def applied(record, plugin_id):
    """True when this layer recorded plugin_id and its enable finished."""
    held = record['plugins'].get(plugin_id)
    return held is not None and not held.get('enablePending') and not held.get('rejected')


def takes_over(record, plugin_id, other, known, exclusions):
    """True when plugin_id would disable `other` itself now, so it may hold that swap.

    The same test apply_replacements makes: an applied record, listed on by the
    shell, for an id the user has not excluded.
    """
    return applied(record, plugin_id) and other not in exclusions and known.get(plugin_id, (False, False))[0]


def restore_order(record, owner_id, ids):
    """(id, slot) pairs to undo, slotted ids first and then the rest.

    A slot comes from the owner's record, else from another record that keeps
    one (only a record an earlier applier wrote holds an id twice). Each
    record's slots go in reverse capture order, so every index meets the layout
    it was measured against, and default placements come last so they cannot
    shift an exact slot.
    """
    order = []
    seen = set()
    for holder in [owner_id, *sorted(holder for holder in record['plugins'] if holder != owner_id)]:
        for slot in reversed(record['plugins'][holder].get('replacedAt', [])):
            if slot['id'] in ids and slot['id'] not in seen:
                seen.add(slot['id'])
                order.append((slot['id'], slot))
    order += [(other, None) for other in ids if other not in seen]
    return order


MARKS = ('disabledHere', 'disabling')


def tidy(holder):
    """Keep a record's slots and marks inside its `replaced` list.

    `disabledHere` is always written beside a non-empty `replaced`, even when
    empty, so a later load can tell this record from one written before the marks.
    """
    keep = set(holder.get('replaced') or [])
    if not keep:
        for key in ('replaced', 'replacedAt', *MARKS):
            holder.pop(key, None)
        return
    slots = [slot for slot in holder.get('replacedAt', []) if slot['id'] in keep]
    if slots:
        holder['replacedAt'] = slots
    else:
        holder.pop('replacedAt', None)
    holder['disabledHere'] = sorted(set(holder.get('disabledHere', [])) & keep)
    disabling = sorted((set(holder.get('disabling', [])) & keep) - set(holder['disabledHere']))
    if disabling:
        holder['disabling'] = disabling
    else:
        holder.pop('disabling', None)


def hold(holder, plugin_id, slot=None, mark=None):
    """Add an id to a record's `replaced` list, with its slot and, when given, one mark."""
    holder['replaced'] = sorted({*holder.get('replaced', []), plugin_id})
    if slot and not any(entry['id'] == plugin_id for entry in holder.get('replacedAt', [])):
        holder['replacedAt'] = [*holder.get('replacedAt', []),
                                {'id': plugin_id, 'section': slot['section'], 'index': slot['index']}]
    if mark:
        for key in MARKS:
            ids = set(holder.get(key, [])) - {plugin_id}
            holder[key] = sorted(ids | {plugin_id}) if key == mark else sorted(ids)
    tidy(holder)


def release(holder, plugin_id):
    """Remove an id, its slot, and its marks from one record."""
    holder['replaced'] = [other for other in holder.get('replaced', []) if other != plugin_id]
    tidy(holder)


def disabled_here(record, plugin_id):
    """True when a record shows this layer's own disable turned plugin_id off."""
    return any(plugin_id in holder.get('disabledHere', []) for holder in record['plugins'].values())


def settle_disabling(record, known):
    """Finish what an interrupted disable left, against a complete shell listing.

    An id marked `disabling` was seen on just before this layer's own disable.
    Seen off now, that disable ran, so it is marked disabled here. Seen on, or
    no longer listed, the disable never took effect, so the id is let go of
    and the swap is due again.
    """
    changed = False
    for holder in record['plugins'].values():
        for other in list(holder.get('disabling', [])):
            changed = True
            if other in known and not known[other][0]:
                hold(holder, other, mark='disabledHere')
            else:
                release(holder, other)
    if changed:
        save_record(record)


def prune_replaced(record, plugin_id, keep=None):
    """Drop an id, its slot, and its marks from every record except `keep`."""
    for holder_id, holder in record['plugins'].items():
        if holder_id != keep:
            release(holder, plugin_id)
    save_record(record)


def hand_over(record, plugin_id, slot, target_id):
    """Move an id, with its slot and mark, to the record of an entry that still replaces it."""
    mark = 'disabledHere' if disabled_here(record, plugin_id) else None
    hold(record['plugins'][target_id], plugin_id, slot, mark)
    prune_replaced(record, plugin_id, keep=target_id)


def restore_replaced(record, owner_id, states, listing, claims, exclusions, ids=None,
                     reason='its replacement was retired'):
    """Undo the swaps one record lets go of: DONE, FAILED (an enable failed) or DEFERRED.

    An id moves, with its slot and mark, to another listed entry that takes it
    over (see takes_over). Every other id that this layer's own disable turned
    off (disabled_here) is turned on again in its stored slot when the shell
    lists it off, then pruned from every record, even when a listed entry that
    has not applied yet replaces it: that entry has done nothing, and when it
    applies it disables the widget once and measures the slot again. So no
    widget this layer turned off is left without a record that holds it. An id
    that was already off when it was recorded is only pruned, so a widget the
    user turned off stays off. The record is saved after each id, so an
    interruption keeps only what is left.
    """
    owner = record['plugins'][owner_id]
    if not [other for other in owner.get('replaced', []) if ids is None or other in ids]:
        return DONE
    known = states()
    if not listing_ready(known):
        return DEFERRED
    # Read the ids after the listing, which settles any interrupted disable.
    replaced = [other for other in owner.get('replaced', []) if ids is None or other in ids]
    status = DONE
    for other, slot in restore_order(record, owner_id, replaced):
        heirs = [claimant for claimant in claims.get(other, [])
                 if claimant != owner_id and takes_over(record, claimant, other, known, exclusions)]
        if heirs:
            hand_over(record, other, slot, heirs[0])
            continue
        # A widget the user turned back on, one the shell no longer lists, or one
        # that was already off before the swap is only pruned.
        if other in known and not known[other][0] and disabled_here(record, other):
            command = ['plugin', 'enable', other]
            if slot:
                command.extend(['--section', slot['section'], '--index', str(slot['index'])])
            outcome = run_omarchy(command, 60)
            listing['value'] = None
            if command_failed(outcome):
                say(f'Omarchy plugin {other} enable failed: {failure_text(outcome)}.')
                status = FAILED
                continue
            say(f'Omarchy plugin {other} was enabled again; {reason}.')
        prune_replaced(record, other)
    return status


def restore_dropped(record, claims, retired_ids, exclusions, states, listing, deferred, shell_up):
    """Undo swaps the current list no longer asks of the record that holds them.

    Covers an entry that drops a replaced id, an entry that left the list
    without being retired, a replacing plugin the user excluded, and one that
    does not apply on this machine's architecture. A record still waiting for
    enable never made a swap, so any id it holds (from an earlier applier) is
    let go of too.
    """
    for plugin_id, recorded in list(record['plugins'].items()):
        if plugin_id in retired_ids or not recorded.get('replaced'):
            continue
        stale = {other for other in recorded['replaced']
                 if not applied(record, plugin_id) or plugin_id not in claims.get(other, [])}
        if not stale:
            continue
        if not shell_up():
            deferred.append(plugin_id)
            continue
        if restore_replaced(record, plugin_id, states, listing, claims, exclusions, stale,
                            'the list no longer replaces it') == DEFERRED:
            deferred.append(plugin_id)


def apply_replacements(record, item, states, exclusions):
    """Disable each plugin this entry replaces, once, after this layer enabled it."""
    if not applied(record, item['id']):
        return
    recorded = record['plugins'][item['id']]
    done = set(recorded.get('replaced', []))
    due = [other for other in item['replaces'] if other not in done]
    if not due:
        return
    known = states()
    # A replacement the user turned off leaves the original in place.
    if known is None or not known.get(item['id'], (False, False))[0]:
        return
    adopted = False
    for other in due:
        if other in exclusions:
            continue
        # An id another record holds stays there, even after the user turned it
        # back on, so each swap has one owner; it moves here only if that record lets go.
        if any(other in holder.get('replaced', []) for holder_id, holder in record['plugins'].items()
               if holder_id != item['id']):
            continue
        if known.get(other, (False, False))[0]:
            # Read the state again right before this layer's own disable, so the
            # intent below is written only for a widget seen on a moment ago.
            current = plugin_states()
            if not listing_ready(current) or other not in current:
                continue
            if current[other][0]:
                disable_replaced(record, recorded, item['id'], other)
                continue
        # Off or unlisted, and held by no record: hold it without a mark, so the
        # swap is not repeated and an undo leaves the widget as the user has it.
        hold(recorded, other)
        adopted = True
    if adopted:
        save_record(record)


def disable_replaced(record, recorded, replacer_id, other):
    """Disable one replaced widget this layer just saw on, and mark it as its own.

    The id, its slot, and a `disabling` mark are saved before the disable, so an
    interruption after the disable still shows this layer turned the widget off.
    The mark becomes `disabledHere` once the disable succeeds. A failed disable
    keeps the `disabling` mark, because the command may have turned the widget
    off before it failed; the next run settles it (settle_disabling): off means
    this layer's command did it, on means the swap is tried again.
    """
    slot = bar_slot(other)
    hold(recorded, other, slot, mark='disabling')
    save_record(record)
    outcome = run_omarchy(['plugin', 'disable', other], 60)
    if command_failed(outcome):
        say(f'Omarchy plugin {other} disable failed: {failure_text(outcome)}.')
        return
    say(f'Omarchy plugin {other} was disabled; {replacer_id} replaces it.')
    if slot:
        wait_until_off_the_bar(other)
    hold(recorded, other, mark='disabledHere')
    save_record(record)


def install_plugin(record, item, updating, shell_up, deferred, sudo_state):
    """Install, update, and set up one cloned plugin."""
    plugin_id = item['id']
    directory = plugin_path(plugin_id)
    recorded = record['plugins'].get(plugin_id)
    head_moved = False
    if directory.is_symlink():
        say(f'Omarchy plugin {plugin_id} was not changed; its path is a symbolic link.')
        return
    if recorded is not None and recorded.get('rejected'):
        if recorded.get('repo') == item['repo']:
            return
        # The list entry changed, so the shell gets another chance at it.
        record['plugins'].pop(plugin_id, None)
        save_record(record)
        recorded = None
    if path_exists(directory):
        pending = bool(recorded and recorded.get('enablePending'))
        if updating or pending:
            if not shell_up():
                deferred.append(plugin_id)
            else:
                if updating:
                    before = git_head(directory)
                    outcome = run_omarchy(['plugin', 'update', plugin_id, '--yes'], 180)
                    after = git_head(directory)
                    head_moved = before is not None and after is not None and before != after
                    if command_failed(outcome):
                        say(f'Omarchy plugin {plugin_id} update failed: {failure_text(outcome)}.')
                if pending:
                    failure = enable_cloned(item)
                    if failure == 'unlisted':
                        tries = recorded.get('enableTries', 1) + 1
                        recorded['enableTries'] = min(tries, ENABLE_TRY_LIMIT)
                        save_record(record)
                        if tries >= ENABLE_TRY_LIMIT:
                            REJECT_CANDIDATES.append(item)
                    elif failure:
                        say(f'Omarchy plugin {plugin_id} enable failed: {failure}.')
                    else:
                        recorded.pop('enablePending', None)
                        recorded.pop('enableTries', None)
                        save_record(record)
        if recorded is not None and not recorded.get('enablePending') and item.get('setup'):
            current_head = git_head(directory)
            if setup_due(item, recorded, head_moved, current_head):
                perform_setup(item, directory, recorded, sudo_state)
                save_record(record)
        return
    if recorded is not None and recorded.get('enablePending'):
        drop_record(record, plugin_id)
        recorded = None
    elif recorded is not None:
        say(f'Omarchy plugin {plugin_id} was removed locally; leaving it uninstalled.')
        return
    if not shell_up():
        deferred.append(plugin_id)
        return
    existed = path_exists(directory)
    outcome = run_omarchy(['plugin', 'add', item['repo'], '--yes'], 180)
    created = (not existed) and directory.is_dir() and not directory.is_symlink()
    if command_failed(outcome):
        say(f'Omarchy plugin {plugin_id} add failed: {failure_text(outcome)}.')
        if reject_mismatch(plugin_id, outcome, directory, created) or not created:
            return
        install_checked_out(record, item, directory, sudo_state, pending_first=True)
        return
    if reject_mismatch(plugin_id, outcome, directory, created):
        return
    if directory.is_symlink() or not directory.is_dir():
        say(f'Omarchy plugin {plugin_id} add failed: the plugin directory is missing.')
        return
    install_checked_out(record, item, directory, sudo_state, pending_first=False)


def strip_lua_comments(text):
    output = []
    index = 0
    length = len(text)
    while index < length:
        if text.startswith('--[[', index):
            end = text.find(']]', index + 4)
            output.append('\n')
            index = length if end < 0 else end + 2
            continue
        if text.startswith('--', index):
            end = text.find('\n', index)
            index = length if end < 0 else end
            continue
        quote = text[index]
        if quote in ('"', "'"):
            output.append(quote)
            index += 1
            while index < length:
                output.append(text[index])
                if text[index] == '\\':
                    index += 1
                    if index < length:
                        output.append(text[index])
                    index += 1
                    continue
                if text[index] == quote:
                    index += 1
                    break
                index += 1
            continue
        output.append(text[index])
        index += 1
    return ''.join(output)


def read_lua(path):
    try:
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            return None
        return path.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return None


def touchpad_natural_scroll(path):
    text = read_lua(path)
    if text is None:
        return None
    cleaned = strip_lua_comments(text)
    found = None
    for match in re.finditer(r'(?<![\w.])touchpad\s*=\s*\{', cleaned):
        depth = 0
        body = None
        for index in range(match.end() - 1, len(cleaned)):
            if cleaned[index] == '{':
                depth += 1
            elif cleaned[index] == '}':
                depth -= 1
                if depth == 0:
                    body = cleaned[match.end():index]
                    break
        if body is None:
            continue
        values = re.findall(r'(?<![\w.])natural_scroll\s*=\s*(true|false)\b', body)
        if values:
            found = values[-1] == 'true'
    return found


def require_order(path):
    text = read_lua(path)
    if text is None:
        return []
    return re.findall(r"""require\s*(?:\(\s*)?['"]hypr\.(mouse|omacontrol)['"]\s*\)?""", strip_lua_comments(text))


def warn_trackpad():
    stowed = REPO_ROOT / 'packages/hypr/.config/hypr/input.lua'
    if read_lua(stowed) is None:
        return
    # Omarchy's input.lua already sets natural_scroll = false. A stowed file
    # that omits the key keeps that upstream value.
    base = touchpad_natural_scroll(stowed)
    if base is None:
        base = False
    hypr = Path.home() / '.config/hypr'
    differing = []
    for filename, module_name in TRACKPAD_FILES:
        path = hypr / filename
        value = touchpad_natural_scroll(path)
        if value is not None and value != base:
            differing.append((module_name, path))
    if not differing:
        return
    order = require_order(hypr / 'hyprland.lua')
    ranked = [(order.index(module_name), path) for module_name, path in differing if module_name in order]
    if not ranked:
        listed = ', '.join(str(path) for _module_name, path in differing)
        verb = 'is' if len(differing) == 1 else 'are'
        warn(f'Warning: {listed} {verb} not loaded by hyprland.lua; the stowed input.lua still applies.')
        return
    winner = sorted(ranked)[-1][1]
    warn(f'Warning: {winner} sets touchpad.natural_scroll differently from the stowed input.lua and wins.')


def main(argv):
    updating = parse_args(argv)
    try:
        apply_plugins(updating)
    except Exception as error:
        warn(f'Omarchy plugins could not be applied: {flat(error)}.')
    try:
        warn_trackpad()
    except Exception as error:
        warn(f'Omarchy trackpad check failed: {flat(error)}.')
    return 0


if __name__ == '__main__':
    def _cancelled(signum, _frame):
        raise KeyboardInterrupt(signum)
    for _name in ('SIGINT', 'SIGTERM', 'SIGHUP'):
        signal.signal(getattr(signal, _name), _cancelled)
    try:
        sys.exit(main(sys.argv[1:]))
    except BrokenPipeError:
        sys.exit(0)
    except KeyboardInterrupt as error:
        signum = error.args[0] if error.args and isinstance(error.args[0], int) else signal.SIGINT
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)
        sys.exit(128 + signum)
