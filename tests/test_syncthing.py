"""Test the Syncthing apply and pairing helper against a fake local Syncthing."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/groundwork-syncthing.py'
spec = importlib.util.spec_from_file_location('groundwork_syncthing', SCRIPT)
gs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gs)
REAL_LISTENING = gs.listening_on_gui

API_KEY = 'fixture-api-key-not-real'
ME = 'AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-GGGGGGG-AAAAAAA'
PEER = 'HHHHHHH-IIIIIII-JJJJJJJ-KKKKKKK-LLLLLLL-MMMMMMM-NNNNNNN-OOOOOOO'
V4 = '100.101.102.103'
V6 = 'fd7a:115c:a1e0::1234'

CONFIG_XML = '''<configuration version="51">
    <device id="%s" name="mini" compression="metadata"></device>
    <gui enabled="true" tls="false" debugging="false">
        <address>127.0.0.1:8384</address>
        <apikey>%s</apikey>
    </gui>
    <options>
        <listenAddress>default</listenAddress>
        <globalAnnounceEnabled>true</globalAnnounceEnabled>
        <localAnnounceEnabled>true</localAnnounceEnabled>
        <relaysEnabled>true</relaysEnabled>
        <natEnabled>true</natEnabled>
        <urAccepted>-1</urAccepted>
    </options>
</configuration>
''' % (ME, API_KEY)

SYNCTHING = '''#!/bin/bash
case "$1" in
  --version) echo "${FAKE_SYNCTHING_VERSION:-syncthing v2.1.7 \\"Hafnium Hornet\\" (go1.25 linux-arm64)}" ;;
  device-id)
    # The ID comes from the config the service reads, which the helper selects with XDG_STATE_HOME.
    if [ "$XDG_STATE_HOME" = "${FAKE_STATE_EXPECTED:-$XDG_STATE_HOME}" ]; then echo "%(me)s"; else echo "%(other)s"; fi ;;
  generate)
    [ "${STNODEFAULTFOLDER:-}" = 1 ] || { echo "generate would create ~/Sync" >&2; exit 1; }
    mkdir -p "$XDG_STATE_HOME/syncthing"
    cp "$FAKE_CONFIG_TEMPLATE" "$XDG_STATE_HOME/syncthing/config.xml"
    chmod 600 "$XDG_STATE_HOME/syncthing/config.xml"
    : > "$XDG_STATE_HOME/syncthing/key.pem"; chmod 600 "$XDG_STATE_HOME/syncthing/key.pem"
    ;;
esac
''' % {'me': ME, 'other': 'ZZZZZZZ-YYYYYYY-XXXXXXX-WWWWWWW-VVVVVVV-UUUUUUU-TTTTTTT-SSSSSSS'}

SYSTEMCTL = '''#!/bin/bash
echo "$*" >> "$FAKE_STATE/systemctl.log"
shift  # --user
case "$1" in
  is-active) [ -e "$FAKE_STATE/active" ] ;;
  enable) touch "$FAKE_STATE/active" ;;
  show-environment) cat "$FAKE_STATE/manager-env" 2>/dev/null; exit 0 ;;
  show) cat "$FAKE_STATE/unit-show" 2>/dev/null; exit 0 ;;
esac
'''

TAILSCALE = '''#!/bin/bash
if [ "$1" = status ]; then
  echo "{\\"BackendState\\":\\"${FAKE_TS_STATE:-Running}\\",\\"Self\\":{\\"Online\\":true}}"
  exit 0
fi
case "$2" in
  -4) [ -n "${FAKE_TS4:-}" ] && echo "$FAKE_TS4" || exit 1 ;;
  -6) [ -n "${FAKE_TS6:-}" ] && echo "$FAKE_TS6" || exit 1 ;;
esac
'''


class FakeSyncthing:
    """Just enough of the REST API; remembers every write."""

    def __init__(self, key=API_KEY):
        self.key = key
        self.folders = {}
        self.devices = {}
        self.options = {'listenAddresses': ['default'], 'relaysEnabled': True, 'globalAnnounceEnabled': True,
                        'localAnnounceEnabled': True, 'natEnabled': True}
        self.gui = {'address': '127.0.0.1:8384', 'user': 'jason', 'password': 'hash'}
        self.browse = []
        self.version = 'v2.1.7'
        self.listener_errors = {}
        self.status_override = None
        self.start_time = 'boot-1'
        self.reset_refused = False
        self.on_reset = None
        self.on_folder_post = None
        self.redirect_to = None
        self.db_status = {}
        self.db_completion = {}
        self.connections = {}
        self.localchanged = {}
        self.db_files = {}
        self.writes = []
        self.requests = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, status, body=None):
                data = json.dumps(body).encode() if body is not None else b''
                self.send_response(status)
                if status == 302:
                    self.send_header('Location', fake.redirect_to)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def handle_any(self, method):
                path = self.path
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                if self.headers.get('X-API-Key') != fake.key:
                    return self.respond(403)
                fake.requests.append((method, path, body))
                if method != 'GET':
                    fake.writes.append((method, path, body))
                status, payload = fake.route(method, path, body)
                self.respond(status, payload)

            def do_GET(self):
                self.handle_any('GET')

            def do_POST(self):
                self.handle_any('POST')

            def do_PUT(self):
                self.handle_any('PUT')

            def do_PATCH(self):
                self.handle_any('PATCH')

        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.address = '127.0.0.1:%d' % self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def load_options(self, path):
        options = gs.ET.parse(path).getroot().find('options')
        self.options['listenAddresses'] = [e.text for e in options.findall('listenAddress')]
        for name in gs.OPTION_FLAGS:
            self.options[name] = options.findtext(name) == 'true'

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def route(self, method, path, body):
        if path == '/rest/system/version':
            return 200, {'version': self.version}
        if path.startswith('/rest/db/status'):
            folder_id = gs.urllib.parse.parse_qs(gs.urllib.parse.urlsplit(path).query).get('folder', [''])[0]
            if folder_id in self.db_status:
                return 200, self.db_status[folder_id]
            return 200, {'state': 'idle', 'needTotalItems': 0, 'pullErrors': 0, 'globalFiles': 0}
        if path.startswith('/rest/db/completion'):
            folder_id = gs.urllib.parse.parse_qs(gs.urllib.parse.urlsplit(path).query).get('folder', [''])[0]
            return 200, dict({'completion': 100}, **self.db_completion.get(folder_id, {}))
        if path == '/rest/system/connections':
            return 200, {'connections': self.connections}
        if path.startswith('/rest/db/localchanged'):
            qs = gs.urllib.parse.parse_qs(gs.urllib.parse.urlsplit(path).query)
            folder_id = qs.get('folder', [''])[0]
            page = int(qs.get('page', ['1'])[0])
            perpage = int(qs.get('perpage', ['65536'])[0])
            items = self.localchanged.get(folder_id, [])
            start = (page - 1) * perpage
            return 200, {'page': page, 'perpage': perpage, 'files': items[start:start + perpage]}
        if path.startswith('/rest/db/file'):
            qs = gs.urllib.parse.parse_qs(gs.urllib.parse.urlsplit(path).query)
            folder_id = qs.get('folder', [''])[0]
            filename = qs.get('file', [''])[0]
            return 200, self.db_files.get((folder_id, filename), {'global': {'name': ''}})
        if path == '/rest/system/status':
            listeners = self.status_override if self.status_override is not None else {
                url: {'error': self.listener_errors.get(url)} for url in self.options['listenAddresses']}
            return 200, {'myID': ME, 'startTime': self.start_time, 'connectionServiceStatus': listeners}
        if path == '/rest/redirect':
            return 302, None
        if path == '/rest/config/defaults/folder':
            return 200, {'id': '', 'label': '', 'path': '~', 'type': 'sendreceive', 'paused': False, 'devices': [],
                         'versioning': {'type': '', 'params': {}, 'cleanupIntervalS': 3600, 'fsPath': '', 'fsType': 'basic'}}
        if path == '/rest/config/defaults/device':
            return 200, {'deviceID': '', 'name': '', 'addresses': ['dynamic'], 'allowedNetworks': [],
                         'introducedBy': '', 'encryptionPassword': '', 'paused': False}
        if path == '/rest/config/options':
            if method == 'PATCH':
                self.options.update(body)
                return 200, None
            return 200, self.options
        if path == '/rest/config/gui':
            if method == 'PATCH':
                self.gui.update(body)
                return 200, None
            return 200, self.gui
        if path.startswith('/rest/db/browse'):
            # Real Syncthing answers an error, not an empty list, for a folder it does not have.
            if 'folder=groundwork-shared' not in path or 'groundwork-shared' not in self.folders:
                return 500, None
            return 200, self.browse if 'prefix=FreeTube' in path else []
        if path.startswith('/rest/system/reset'):
            if self.reset_refused:
                return 500, None
            if self.on_reset:
                self.on_reset()
            self.browse = []
            self.start_time = 'boot-2'
            return 200, None
        for kind, store, key in (('folders', self.folders, 'id'), ('devices', self.devices, 'deviceID')):
            base = '/rest/config/' + kind
            if path == base and method == 'GET':
                return 200, list(store.values())
            if path == base and method == 'POST':
                if kind == 'folders' and self.on_folder_post:
                    self.on_folder_post(body)
                store[body[key]] = body
                return 200, None
            if path.startswith(base + '/'):
                item = path[len(base) + 1:]
                if method == 'GET':
                    return (200, store[item]) if item in store else (404, None)
                if method == 'PUT':
                    store[item] = body
                    return 200, None
                if method == 'PATCH':
                    store[item] = self.merge(store[item], body)
                    return 200, None
        return 404, None

    @staticmethod
    def merge(base, patch_body):
        result = dict(base)
        for key, value in patch_body.items():
            result[key] = FakeSyncthing.merge(result[key], value) if isinstance(value, dict) and isinstance(result.get(key), dict) else value
        return result


class SyncthingCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='groundwork-syncthing-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / 'home'
        self.state = self.root / 'fake-state'
        self.bin = self.root / 'bin'
        for path in (self.home, self.state, self.bin):
            path.mkdir()
        for name, text in (('syncthing', SYNCTHING), ('systemctl', SYSTEMCTL), ('tailscale', TAILSCALE)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        (self.root / 'config.xml').write_text(CONFIG_XML)
        self.server = FakeSyncthing()
        self.addCleanup(self.server.close)
        env = {'HOME': str(self.home), 'XDG_STATE_HOME': str(self.home / '.local/state'),
               'XDG_CONFIG_HOME': str(self.home / '.config'), 'XDG_RUNTIME_DIR': str(self.root),
               'PATH': f'{self.bin}:/usr/bin:/bin', 'FAKE_STATE': str(self.state),
               'FAKE_CONFIG_TEMPLATE': str(self.root / 'config.xml'), 'FAKE_TS4': V4}
        patcher = patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop('STGUIADDRESS', None)
        for target, value in (('GUI_ADDRESS', self.server.address), ('listening_on_gui', lambda: True), ('has_terminal', lambda: False)):
            patch.object(gs, target, value).start()
        original = gs.systemctl
        self.at_enable = None
        self.real_listening = REAL_LISTENING
        real_wait = gs.wait_for
        patch.object(gs, 'wait_for', lambda check, seconds, pause=0.5: real_wait(check, min(seconds, 0.3), 0.02)).start()

        def systemctl(*args, **kwargs):
            if args[:1] == ('enable',) and self.config.exists():
                self.at_enable = (self.config.read_text(), dict(self.server.folders), list(self.systemctl_log()))
            result = original(*args, **kwargs)
            if args[:1] == ('enable',):
                # The started process reads the options the helper wrote.
                self.server.load_options(gs.config_dir() / 'config.xml')
            return result
        patch.object(gs, 'systemctl', systemctl).start()
        self.addCleanup(patch.stopall)
        self.config = self.home / '.local/state/syncthing/config.xml'

    def systemctl_log(self):
        log = self.state / 'systemctl.log'
        return log.read_text().splitlines() if log.exists() else []

    def seed_config(self, text=CONFIG_XML):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(text.replace('127.0.0.1:8384', self.server.address))
        self.config.chmod(0o600)
        (self.config.parent / 'key.pem').write_text('')
        (self.config.parent / 'key.pem').chmod(0o600)

    def mark_active(self):
        (self.state / 'active').touch()

    def run_apply(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = gs.main(['apply'])
        return code, out.getvalue() + err.getvalue()


class VersionAndAddressTests(SyncthingCase):
    def test_versions_older_than_2_1_2_are_refused(self):
        for text in ('syncthing v2.1.1 "x"', 'syncthing v1.30.0 "x"'):
            with self.assertRaises(gs.SyncthingError):
                gs.require_supported(gs.parse_version(text))
        gs.require_supported(gs.parse_version('syncthing v2.1.2 "x"'))
        gs.require_supported(gs.parse_version('syncthing v2.10.0 "x"'))

    def test_listen_list_has_loopback_and_tailnet_only(self):
        self.assertEqual(gs.listen_addresses(V4, None), [
            'tcp://127.0.0.1:22000', f'tcp://{V4}:22000', f'quic://{V4}:22000'])
        self.assertEqual(gs.listen_addresses(V4, V6)[3:], [f'tcp://[{V6}]:22000', f'quic://[{V6}]:22000'])

    def test_non_tailnet_addresses_are_not_accepted(self):
        os.environ['FAKE_TS4'] = '192.168.1.5'
        with self.assertRaises(gs.Waiting):
            gs.tailscale_addresses()
        del os.environ['FAKE_TS4']
        with self.assertRaises(gs.Waiting):
            gs.tailscale_addresses()
        os.environ.update(FAKE_TS4=V4, FAKE_TS6='2001:db8::1')
        self.assertEqual(gs.tailscale_addresses(), (V4, None))

    def test_config_directory_prefers_the_new_path(self):
        self.assertEqual(gs.config_dir(), self.home / '.local/state/syncthing')
        old = self.home / '.config/syncthing'
        old.mkdir(parents=True)
        (old / 'config.xml').write_text('<configuration/>')
        self.assertEqual(gs.config_dir(), old)
        self.seed_config()
        self.assertEqual(gs.config_dir(), self.home / '.local/state/syncthing')


class FileTests(SyncthingCase):
    def test_parent_ignores_freetube_first_and_keeps_other_lines(self):
        shared = self.home / 'Shared'
        shared.mkdir()
        (shared / '.stignore').write_text('!keep\n/FreeTube\n*.tmp\n')
        gs.ensure_directories()
        self.assertEqual((shared / '.stignore').read_text(), '/FreeTube\n!keep\n*.tmp\n')
        self.assertEqual((shared / 'FreeTube/.stignore').read_text(), '*~\n')
        before = (shared / '.stignore').stat().st_mtime_ns
        gs.ensure_directories()
        self.assertEqual((shared / '.stignore').stat().st_mtime_ns, before)

    def test_listen_edit_replaces_default_and_disables_the_four_flags(self):
        self.seed_config()
        addresses = gs.listen_addresses(V4, V6)
        self.assertTrue(gs.edit_options_xml(self.config, addresses))
        text = self.config.read_text()
        self.assertNotIn('>default<', text)
        self.assertEqual(text.count('<listenAddress>'), 5)
        for flag in gs.OPTION_FLAGS:
            self.assertIn(f'<{flag}>false</{flag}>', text)
        self.assertIn('<urAccepted>-1</urAccepted>', text)
        self.assertEqual(oct(self.config.stat().st_mode & 0o777), '0o600')
        self.assertFalse(gs.edit_options_xml(self.config, addresses))

    def test_dropin_sets_stnodefaultfolder_once(self):
        self.assertTrue(gs.ensure_dropin())
        self.assertFalse(gs.ensure_dropin())
        text = gs.dropin_path().read_text()
        self.assertIn('Environment=STNODEFAULTFOLDER=1', text)
        self.assertNotIn('STGUIADDRESS', text)


class ApplyTests(SyncthingCase):
    def test_fresh_machine_generates_binds_to_the_tailnet_then_starts(self):
        os.environ['FAKE_TS6'] = V6
        code, output = self.run_apply()
        self.assertEqual(code, 0, output)
        # The unit started only after the config carried the tailnet list.
        text = self.config.read_text()
        self.assertNotIn('>default<', text)
        self.assertIn(f'<listenAddress>quic://[{V6}]:22000</listenAddress>', text)
        self.assertIn('--user enable --now syncthing.service', self.systemctl_log())
        # At the moment of the first start the config already carried the tailnet
        # list and the four flags, no folder existed yet, and no restart was needed.
        before, folders_then, log_then = self.at_enable
        self.assertNotIn('>default<', before)
        for flag in gs.OPTION_FLAGS:
            self.assertIn(f'<{flag}>false</{flag}>', before)
        self.assertEqual(folders_then, {})
        self.assertEqual([line for line in self.systemctl_log() if 'restart' in line], [])
        self.assertFalse((self.home / 'Sync').exists())
        folders = self.server.folders
        self.assertEqual(sorted(folders), ['groundwork-freetube', 'groundwork-shared'])
        self.assertEqual(folders['groundwork-shared']['path'], str(self.home / 'Shared'))
        self.assertEqual(folders['groundwork-shared']['label'], 'Shared')
        self.assertEqual(folders['groundwork-freetube']['path'], str(self.home / 'Shared/FreeTube'))
        self.assertEqual(folders['groundwork-freetube']['versioning']['type'], 'trashcan')
        self.assertEqual(folders['groundwork-freetube']['versioning']['params'], {'cleanoutDays': '0'})
        self.assertNotEqual(folders['groundwork-shared']['versioning'].get('type'), 'trashcan')
        self.assertEqual([entry['deviceID'] for entry in folders['groundwork-shared']['devices']], [ME])
        self.assertTrue(all(not folder['paused'] for folder in folders.values()))
        self.assertTrue((self.home / '.local/bin/groundwork-syncthing').is_file())
        self.assertIn('syncthing-pair', (self.home / '.local/bin/groundwork').read_text())
        self.assertNotIn(API_KEY, output)

    def test_tailscale_down_on_a_new_machine_starts_nothing(self):
        del os.environ['FAKE_TS4']
        code, output = self.run_apply()
        self.assertEqual(code, gs.EXIT_WAITING, output)
        self.assertEqual([line for line in self.systemctl_log() if 'enable' in line or 'daemon-reload' in line], [])
        self.assertFalse(self.config.exists())
        self.assertEqual(self.server.writes, [])

    def test_service_override_stops_before_starting(self):
        os.environ['STGUIADDRESS'] = '0.0.0.0:8384'
        with self.assertRaises(gs.SyncthingError):
            gs.apply()
        self.assertEqual([line for line in self.systemctl_log() if 'enable' in line], [])

    def test_unit_with_gui_address_flag_is_refused(self):
        (self.state / 'unit-show').write_text('ExecStart={ path=/usr/bin/syncthing ; argv[]=/usr/bin/syncthing serve --gui-address=0.0.0.0:8384 }\n')
        with self.assertRaises(gs.SyncthingError):
            gs.apply()
        self.assertEqual([line for line in self.systemctl_log() if 'enable' in line], [])

    def test_old_binary_is_refused_before_any_change(self):
        os.environ['FAKE_SYNCTHING_VERSION'] = 'syncthing v2.1.1 "x"'
        with self.assertRaises(gs.SyncthingError):
            gs.apply()
        self.assertFalse((self.home / '.local/bin').exists())
        self.assertFalse((self.home / 'Shared').exists())

    def test_serving_machine_gets_a_patch_and_one_restart_only_when_the_list_changed(self):
        self.seed_config()
        self.mark_active()
        self.server.options['listenAddresses'] = ['default']
        code, output = self.run_apply()
        self.assertEqual(code, 0, output)
        patches = [body for method, path, body in self.server.writes if path == '/rest/config/options']
        self.assertEqual(len(patches), 1)
        self.assertEqual(patches[0]['listenAddresses'], gs.listen_addresses(V4, None))
        for flag in gs.OPTION_FLAGS:
            self.assertIs(patches[0][flag], False)
        self.assertEqual([line for line in self.systemctl_log() if line.startswith('--user restart')], ['--user restart syncthing.service'])
        self.server.writes.clear()
        (self.state / 'systemctl.log').unlink()
        code, output = self.run_apply()
        self.assertEqual(code, 0, output)
        self.assertEqual([w for w in self.server.writes if w[1].startswith('/rest/config/options')], [])
        self.assertEqual([line for line in self.systemctl_log() if 'restart' in line], [])

    def test_serving_machine_without_a_tailscale_address_keeps_its_list(self):
        self.seed_config()
        self.mark_active()
        kept = ['tcp://127.0.0.1:22000', 'tcp://100.1.1.1:22000']
        self.server.options.update(listenAddresses=kept, relaysEnabled=True)
        del os.environ['FAKE_TS4']
        code, output = self.run_apply()
        self.assertEqual(code, gs.EXIT_WAITING, output)
        patch_bodies = [body for method, path, body in self.server.writes if path == '/rest/config/options']
        self.assertEqual(patch_bodies, [{name: False for name in gs.OPTION_FLAGS}])
        self.assertEqual(self.server.options['listenAddresses'], kept)
        self.assertEqual([line for line in self.systemctl_log() if 'restart' in line], [])

    def test_gui_address_is_written_back_with_only_the_address(self):
        self.seed_config()
        self.mark_active()
        self.server.gui['address'] = '0.0.0.0:8384'
        self.run_apply()
        self.assertIn(('PATCH', '/rest/config/gui', {'address': gs.GUI_ADDRESS}), self.server.writes)
        self.assertEqual(self.server.gui['user'], 'jason')
        self.assertFalse([w for w in self.server.writes if w[0] == 'PUT' and w[1] == '/rest/config/gui'])

    def test_later_apply_leaves_existing_folders_alone_and_never_unpauses(self):
        self.seed_config()
        self.mark_active()
        self.run_apply()
        for folder in self.server.folders.values():
            folder['paused'] = True
        self.server.folders['groundwork-freetube']['type'] = 'receiveonly'
        self.server.writes.clear()
        code, output = self.run_apply()
        self.assertEqual(code, 0, output)
        self.assertEqual([w for w in self.server.writes if 'folders' in w[1]], [])
        self.assertTrue(all(f['paused'] for f in self.server.folders.values()))

    def test_apply_quiet_unchanged_suppresses_static_reminders_when_no_changes(self):
        self.seed_config()
        self.mark_active()
        # First apply creates folders (changed=True), so reminders print even with quiet_unchanged.
        first_out = io.StringIO()
        with contextlib.redirect_stdout(first_out):
            code = gs.apply(quiet_unchanged=True)
        self.assertEqual(code, 0, first_out.getvalue())
        self.assertIn('Pair with another machine using:', first_out.getvalue())

        # Second apply makes zero changes, so quiet_unchanged suppresses static reminders.
        second_out = io.StringIO()
        with contextlib.redirect_stdout(second_out):
            code = gs.apply(quiet_unchanged=True)
        self.assertEqual(code, 0, second_out.getvalue())
        self.assertEqual(second_out.getvalue(), '')

        # Without quiet_unchanged (initial setup / standalone), reminders still print.
        default_out = io.StringIO()
        with contextlib.redirect_stdout(default_out):
            code = gs.apply()
        self.assertEqual(code, 0, default_out.getvalue())
        self.assertIn('Pair with another machine using:', default_out.getvalue())

    def test_freetube_versioning_is_restored_with_a_versioning_only_patch(self):
        self.seed_config()
        self.mark_active()
        self.run_apply()
        self.server.folders['groundwork-freetube']['versioning'] = {'type': '', 'params': {}}
        self.server.folders['groundwork-shared']['versioning'] = {'type': 'simple', 'params': {'keep': '5'}}
        self.server.writes.clear()
        self.run_apply()
        writes = [w for w in self.server.writes if 'folders' in w[1]]
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0][:2], ('PATCH', '/rest/config/folders/groundwork-freetube'))
        self.assertEqual(set(writes[0][2]), {'versioning'})
        self.assertEqual(self.server.folders['groundwork-shared']['versioning']['type'], 'simple')

    def test_a_moved_folder_is_reported_and_not_retargeted(self):
        self.seed_config()
        self.mark_active()
        self.run_apply()
        self.server.folders['groundwork-shared']['path'] = '/elsewhere'
        self.server.writes.clear()
        with self.assertRaises(gs.SyncthingError) as caught:
            gs.apply()
        self.assertIn('/elsewhere', str(caught.exception))
        self.assertEqual([w for w in self.server.writes if 'folders/groundwork-shared' in w[1]], [])

    def test_a_parent_that_already_indexed_freetube_is_rebuilt_without_other_devices(self):
        self.seed_config()
        self.mark_active()
        self.run_apply()
        self.server.folders['groundwork-shared']['devices'].append({'deviceID': PEER})
        self.server.browse = [{'name': 'history.db'}]
        self.server.writes.clear()
        code, output = self.run_apply()
        self.assertEqual(code, 0, output)
        order = [(m, p.split('?')[0]) for m, p, _ in self.server.writes]
        self.assertEqual(order.index(('PUT', '/rest/config/folders/groundwork-shared')) < order.index(('POST', '/rest/system/reset')), True)
        self.assertEqual([d['deviceID'] for d in self.server.folders['groundwork-shared']['devices']], [ME])
        self.assertTrue((self.home / 'Shared/.stignore').read_text().startswith('/FreeTube\n'))


class ReviewRepairTests(SyncthingCase):
    """Cases a fake that always agrees would hide."""

    def test_running_daemon_older_than_2_1_2_is_refused_before_any_write(self):
        self.seed_config()
        self.mark_active()
        self.server.version = 'v2.1.1'
        self.server.folders['groundwork-freetube'] = {
            'id': 'groundwork-freetube', 'path': str(self.home / 'Shared/FreeTube'), 'versioning': {'type': ''}, 'paused': True}
        with self.assertRaises(gs.SyncthingError):
            gs.apply()
        self.assertEqual(self.server.writes, [])
        with self.assertRaises(gs.SyncthingError):
            gs.pair_add(PEER, 'macbook', 'macbook.tailnet.example')
        self.assertEqual(self.server.writes, [])

    def test_state_home_follows_the_user_manager_not_this_shell(self):
        other = self.root / 'manager-state'
        (self.state / 'manager-env').write_text(f'XDG_STATE_HOME={other}\n')
        self.assertEqual(gs.config_dir(), other / 'syncthing')
        code, output = self.run_apply()
        self.assertEqual(code, 0, output)
        self.assertTrue((other / 'syncthing/config.xml').exists())
        self.assertFalse(self.config.exists())

    def test_a_different_syncthing_on_path_is_refused(self):
        unit = self.root / 'unit-bin'
        unit.write_text('#!/bin/sh\n')
        unit.chmod(0o755)
        (self.state / 'unit-show').write_text(f'ExecStart={{ path={unit} ; argv[]={unit} serve }}\n')
        with self.assertRaises(gs.SyncthingError) as caught:
            gs.syncthing_command()
        self.assertIn('two peers', str(caught.exception))

    def test_a_service_that_does_not_answer_is_stopped_and_disabled(self):
        with patch.object(gs, 'wait_for_api', side_effect=gs.SyncthingError('no answer')):
            with self.assertRaises(gs.SyncthingError) as caught:
                gs.apply()
        self.assertIn('--user disable --now syncthing.service', self.systemctl_log())
        self.assertIn('stopped and disabled', str(caught.exception))

    def test_a_listener_that_failed_to_bind_is_not_finished(self):
        self.seed_config()
        self.mark_active()
        self.server.options['listenAddresses'] = gs.listen_addresses(V4, None)
        self.server.listener_errors = {f'quic://{V4}:22000': 'bind: cannot assign requested address'}
        with self.assertRaises(gs.SyncthingError):
            gs.apply()

    def test_equal_config_but_wrong_running_listeners_restarts_once(self):
        # An earlier run died between the PATCH and the restart.
        self.seed_config()
        self.mark_active()
        self.server.options['listenAddresses'] = gs.listen_addresses(V4, None)
        for flag in gs.OPTION_FLAGS:
            self.server.options[flag] = False
        self.server.status_override = {'default': {'error': None}}
        with self.assertRaises(gs.SyncthingError):
            gs.apply()
        self.assertEqual([line for line in self.systemctl_log() if 'restart' in line], ['--user restart syncthing.service'])

    def test_stopped_tailscale_is_waiting_even_if_it_prints_an_address(self):
        os.environ['FAKE_TS_STATE'] = 'Stopped'
        with self.assertRaises(gs.Waiting):
            gs.tailscale_addresses()
        code, _ = self.run_apply()
        self.assertEqual(code, gs.EXIT_WAITING)

    def test_environment_file_override_is_refused(self):
        override = self.root / 'syncthing.env'
        override.write_text('STGUIADDRESS=0.0.0.0:8384\n')
        (self.state / 'unit-show').write_text(f'EnvironmentFiles={override} (ignore_errors=no)\n')
        with self.assertRaises(gs.SyncthingError):
            gs.apply()
        self.assertEqual([line for line in self.systemctl_log() if 'enable' in line], [])

    def test_gui_socket_check_reads_the_real_socket_and_its_owner(self):
        self.assertTrue(self.real_listening())
        with patch.object(os, 'getuid', return_value=os.getuid() + 1):
            self.assertFalse(self.real_listening())
        patch.object(gs, 'GUI_ADDRESS', '127.0.0.1:1').start()
        self.assertFalse(self.real_listening())

    def test_the_api_key_never_follows_a_redirect(self):
        other = FakeSyncthing()
        self.addCleanup(other.close)
        self.server.redirect_to = f'http://{other.address}/rest/system/status'
        with self.assertRaises(gs.ApiError) as caught:
            gs.Api(API_KEY, 'http://' + self.server.address).get('/rest/redirect')
        self.assertEqual(caught.exception.status, 302)
        self.assertEqual(other.requests, [])

    def test_pair_add_writes_the_ignore_files_before_it_creates_missing_folders(self):
        self.seed_config()
        self.mark_active()
        seen = []
        self.server.on_folder_post = lambda body: seen.append(
            ((self.home / 'Shared/.stignore').read_text(), (self.home / 'Shared/FreeTube/.stignore').read_text()))
        with contextlib.redirect_stdout(io.StringIO()):
            gs.pair_add(PEER, 'macbook', 'macbook.tailnet.example')
        self.assertEqual(len(seen), 2)
        self.assertTrue(all(first.startswith('/FreeTube\n') and second == '*~\n' for first, second in seen))
        self.assertEqual(sorted(self.server.folders), ['groundwork-freetube', 'groundwork-shared'])

    def test_reset_waits_for_the_restart_and_announces_the_removal_first(self):
        self.seed_config()
        self.mark_active()
        self.run_apply()
        self.server.browse = [{'name': 'history.db'}]
        self.server.requests.clear()
        out = io.StringIO()
        announced = []
        self.server.on_reset = lambda: announced.append('Pair again' in out.getvalue())
        with contextlib.redirect_stdout(out):
            gs.apply()
        self.assertEqual(announced, [True])
        paths = [path.split('?')[0] for _, path, _ in self.server.requests]
        last_status = len(paths) - 1 - paths[::-1].index('/rest/db/status')
        self.assertGreater(last_status, paths.index('/rest/system/reset'))
        self.assertEqual(self.server.start_time, 'boot-2')

    def test_a_refused_reset_names_the_manual_step_and_leaves_no_peers(self):
        self.seed_config()
        self.mark_active()
        self.run_apply()
        self.server.folders['groundwork-shared']['devices'].append({'deviceID': PEER})
        self.server.browse = [{'name': 'history.db'}]
        self.server.reset_refused = True
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(gs.SyncthingError) as caught:
                gs.apply()
        self.assertIn('Pause Shared in the GUI', str(caught.exception))
        self.assertEqual([d['deviceID'] for d in self.server.folders['groundwork-shared']['devices']], [ME])

    def test_a_missing_parent_folder_is_not_browsed(self):
        self.seed_config()
        self.mark_active()
        gs.separate_freetube_from_parent(gs.Api(API_KEY))
        self.assertEqual([path for _, path, _ in self.server.requests if 'browse' in path], [])

    def test_the_key_is_not_sent_to_a_socket_another_user_owns(self):
        self.seed_config()
        patch.object(gs, 'listening_on_gui', lambda: False).start()
        with self.assertRaises(gs.SyncthingError):
            gs.wait_for_api(gs.Api(API_KEY))
        self.assertEqual(self.server.requests, [])

    def test_a_unit_that_pins_its_own_state_directory_is_refused_before_start(self):
        (self.state / 'unit-show').write_text('Environment=STHOME=/somewhere/else\n')
        with self.assertRaises(gs.SyncthingError) as caught:
            gs.apply()
        self.assertIn('own state directory', str(caught.exception))
        self.assertEqual([line for line in self.systemctl_log() if 'enable' in line], [])

    def test_a_commented_override_in_an_environment_file_is_not_an_override(self):
        override = self.root / 'syncthing.env'
        override.write_text('# STGUIADDRESS=0.0.0.0:8384\nOTHER=1\n')
        (self.state / 'unit-show').write_text(f'EnvironmentFiles={override} (ignore_errors=no)\n')
        self.assertIsNone(gs.gui_override())

    def test_show_reads_the_id_from_the_services_state_directory(self):
        (self.state / 'manager-env').write_text(f'XDG_STATE_HOME={self.root / "manager-state"}\n')
        # The shell's XDG_STATE_HOME differs, so only the helper's override yields ME.
        os.environ['FAKE_STATE_EXPECTED'] = str(self.root / 'manager-state')
        self.assertEqual(gs.device_id_from_binary(), ME)


class ReviewRoundThreeTests(SyncthingCase):
    def reset_scenario(self):
        self.seed_config()
        self.mark_active()
        self.run_apply()
        self.server.browse = [{'name': 'history.db'}]

    def test_a_reset_that_does_not_restart_still_waits_and_proceeds(self):
        self.reset_scenario()
        self.server.start_time = 'boot-1'
        # The fake bumps startTime on reset; simulate a Syncthing that does not restart.
        original = self.server.route

        def route(method, path, body):
            result = original(method, path, body)
            if path.startswith('/rest/system/reset'):
                self.server.start_time = 'boot-1'
            return result
        self.server.route = route
        with contextlib.redirect_stdout(io.StringIO()):
            gs.apply()
        self.assertEqual(self.server.browse, [])

    def test_an_error_from_the_old_process_is_not_a_restart(self):
        api = gs.Api(API_KEY)
        with patch.object(api, 'get', side_effect=gs.ApiError(503, '/rest/system/status')):
            self.assertFalse(gs.restarted_since(api, 'boot-1'))
        with patch.object(api, 'get', side_effect=gs.SyncthingError('Cannot reach')):
            self.assertTrue(gs.restarted_since(api, 'boot-1'))

    def test_restart_and_idle_checks_send_no_key_to_a_foreign_socket(self):
        patch.object(gs, 'listening_on_gui', lambda: False).start()
        api = gs.Api(API_KEY)
        self.assertTrue(gs.restarted_since(api, 'boot-1'))
        self.assertFalse(gs.folder_idle(api))
        self.assertEqual(self.server.requests, [])

    def test_a_paused_folder_counts_as_done_scanning_for_the_manual_recovery_rerun(self):
        self.reset_scenario()
        original = self.server.route

        def route(method, path, body):
            if path.startswith('/rest/db/status'):
                return 200, {'state': 'paused'}
            return original(method, path, body)
        self.server.route = route
        with contextlib.redirect_stdout(io.StringIO()):
            gs.apply()
        self.assertEqual(self.server.browse, [])

    def test_pinned_state_is_found_in_every_place_a_unit_can_set_it(self):
        env = self.root / 'syncthing.env'
        env.write_text('STCONFDIR=/x\n')
        for text in ('Environment=XDG_STATE_HOME=/x\n', 'ExecStart={ argv[]=/usr/bin/syncthing serve --home=/x }\n',
                     f'EnvironmentFiles={env} (ignore_errors=no)\n'):
            (self.state / 'unit-show').write_text(text)
            self.assertTrue(gs.state_pinned(), text)
        (self.state / 'unit-show').unlink()
        (self.state / 'manager-env').write_text('STHOME=/x\n')
        self.assertTrue(gs.state_pinned())

    def test_ordinary_paths_that_contain_home_are_not_a_pinned_state(self):
        (self.state / 'unit-show').write_text('ExecStart={ argv[]=/usr/bin/syncthing serve --data=/srv/my-home --no-browser }\n')
        self.assertIsNone(gs.state_pinned())
        # The manager's own XDG_STATE_HOME is followed, not refused.
        (self.state / 'manager-env').write_text('XDG_STATE_HOME=/somewhere\n')
        self.assertIsNone(gs.state_pinned())


class PairTests(SyncthingCase):
    def ready(self):
        self.seed_config()
        self.mark_active()
        self.run_apply()
        self.server.writes.clear()

    def add(self, **override):
        values = dict(device_id=PEER, name='macbook', magicdns='macbook.tailnet.example')
        values.update(override)
        with contextlib.redirect_stdout(io.StringIO()):
            return gs.pair_add(**values)

    def test_show_prints_only_the_device_id(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(gs.main(['pair', 'show']), 0)
        self.assertEqual(out.getvalue(), ME + '\n')

    def test_add_creates_the_device_and_shares_both_folders(self):
        self.ready()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(gs.pair_add(PEER, 'macbook', 'macbook.tailnet.example'), 0)
        device = self.server.devices[PEER]
        self.assertEqual(device['addresses'], ['tcp://macbook.tailnet.example:22000', 'quic://macbook.tailnet.example:22000'])
        self.assertEqual(device['allowedNetworks'], ['100.64.0.0/10', 'fd7a:115c:a1e0::/48'])
        self.assertEqual(device['name'], 'macbook')
        for folder in self.server.folders.values():
            self.assertEqual([d['deviceID'] for d in folder['devices']], [ME, PEER])
        self.assertIn('Shared', out.getvalue())
        self.assertIn('FreeTube', out.getvalue())
        self.assertNotIn(API_KEY, out.getvalue())

    def test_second_add_with_the_same_arguments_writes_nothing(self):
        self.ready()
        self.add()
        self.server.writes.clear()
        self.assertEqual(self.add(), 0)
        self.assertEqual(self.server.writes, [])

    def test_changed_magicdns_updates_only_the_device_fields(self):
        self.ready()
        self.add()
        self.server.devices[PEER]['paused'] = True
        self.server.writes.clear()
        self.add(magicdns='new.tailnet.example')
        puts = [w for w in self.server.writes if w[0] == 'PUT']
        self.assertEqual([w[1] for w in puts], ['/rest/config/devices/' + PEER])
        self.assertTrue(self.server.devices[PEER]['paused'])
        self.assertEqual(self.server.devices[PEER]['addresses'][0], 'tcp://new.tailnet.example:22000')
        self.assertEqual([w for w in self.server.writes if 'folders' in w[1]], [])

    def test_a_paused_folder_stays_paused_when_a_device_is_added(self):
        self.ready()
        self.server.folders['groundwork-freetube']['paused'] = True
        self.add()
        self.assertTrue(self.server.folders['groundwork-freetube']['paused'])
        self.assertFalse(self.server.folders['groundwork-shared']['paused'])

    def test_bad_input_is_rejected_before_any_write(self):
        self.ready()
        for override in ({'device_id': 'not-an-id'}, {'device_id': ME}, {'magicdns': 'bad host!'}, {'name': ''}):
            with self.assertRaises(gs.SyncthingError):
                self.add(**override)
        self.assertEqual(self.server.writes, [])

    def test_a_moved_folder_stops_the_pairing(self):
        self.ready()
        self.server.folders['groundwork-shared']['path'] = '/elsewhere'
        with self.assertRaises(gs.SyncthingError):
            self.add()
        self.assertEqual([w for w in self.server.writes if 'folders' in w[1]], [])

    def test_stopped_service_prints_the_start_command_and_fails(self):
        self.seed_config()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.add(), 1)
        self.assertIn('systemctl --user enable --now syncthing.service', err.getvalue())
        self.assertEqual(self.server.requests, [])

    def test_loose_config_permissions_are_refused(self):
        self.ready()
        self.config.chmod(0o644)
        with self.assertRaises(gs.SyncthingError):
            self.add()
        self.config.chmod(0o600)
        (self.config.parent / 'key.pem').chmod(0o640)
        with self.assertRaises(gs.SyncthingError):
            self.add()
        self.assertEqual(self.server.writes, [])

    def test_old_binary_is_refused(self):
        self.ready()
        os.environ['FAKE_SYNCTHING_VERSION'] = 'syncthing v2.1.1 "x"'
        with self.assertRaises(gs.SyncthingError):
            self.add()
        with self.assertRaises(gs.SyncthingError):
            gs.pair_show()
        self.assertEqual(self.server.writes, [])

    def test_usage_errors_do_not_touch_anything(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for args in (['pair'], ['pair', 'add', '--name', 'x'], ['pair', 'add', '--device-id', PEER, '--device-id', PEER]):
                self.assertEqual(gs.main(args), 64)
        self.assertEqual(self.server.requests, [])


class ObsidianVaultTests(SyncthingCase):
    """Contract tests for groundwork-obsidian (core/docs/syncthing.md, issue #115)."""

    def make_vault(self, relative='Documents/Obsidian/Notes'):
        vault = self.home / relative
        (vault / '.obsidian').mkdir(parents=True, exist_ok=True)
        (vault / 'welcome.md').write_text('secret note body must never be printed\n', encoding='utf-8')
        return vault

    def ready(self):
        self.seed_config()
        self.mark_active()
        self.run_apply()
        self.server.writes.clear()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = gs.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_obsidian_vault_cli_saves_none_clear_and_validates_paths(self):
        vault = self.make_vault()
        code, out, err = self.run_cli('pair', 'obsidian-vault', str(vault))
        self.assertEqual(code, 0, err)
        self.assertEqual(gs.read_obsidian_vault(), str(vault))
        state_file = gs.obsidian_state_path()
        self.assertEqual(oct(state_file.stat().st_mode & 0o777), '0o600')
        self.assertEqual(self.server.writes, [])

        # --none and --clear
        code, _, err = self.run_cli('pair', 'obsidian-vault', '--none')
        self.assertEqual(code, 0, err)
        self.assertEqual(gs.read_obsidian_vault(), 'none')
        code, _, err = self.run_cli('pair', 'obsidian-vault', '--clear')
        self.assertEqual(code, 0, err)
        self.assertIsNone(gs.read_obsidian_vault())

        # Invalid paths are rejected without saving or creating directories
        outside = self.root / 'outside-vault'
        (outside / '.obsidian').mkdir(parents=True)
        shared_child = self.home / 'Shared' / 'Vault'
        (shared_child / '.obsidian').mkdir(parents=True)
        symlink_to_shared = self.home / 'Documents' / 'LinkShared'
        symlink_to_shared.parent.mkdir(parents=True, exist_ok=True)
        symlink_to_shared.symlink_to(shared_child)
        icloud = self.home / 'Library' / 'Mobile Documents' / 'iCloud~md~obsidian' / 'Notes'
        (icloud / '.obsidian').mkdir(parents=True)
        symlink_to_icloud = self.home / 'Documents' / 'LinkICloud'
        symlink_to_icloud.symlink_to(icloud)
        no_obsidian = self.home / 'Documents' / 'PlainDir'
        no_obsidian.mkdir(parents=True)
        regular_file = self.home / 'Documents' / 'not-a-dir'
        regular_file.write_text('x')
        missing = self.home / 'Documents' / 'DoesNotExist'
        other_folder = self.home / 'Projects'
        (other_folder / 'SubVault' / '.obsidian').mkdir(parents=True)
        self.ready()
        self.server.folders['other-folder'] = {'id': 'other-folder', 'path': str(other_folder)}

        bad_candidates = [
            'relative/vault',
            str(self.home),
            str(outside),
            str(self.home / 'Shared'),
            str(shared_child),
            str(symlink_to_shared),
            str(icloud),
            str(symlink_to_icloud),
            str(no_obsidian),
            str(regular_file),
            str(missing),
            str(other_folder / 'SubVault'),
        ]
        for candidate in bad_candidates:
            with self.subTest(candidate=candidate):
                with self.assertRaises(gs.SyncthingError):
                    gs.pair_obsidian_vault([candidate])
        self.assertIsNone(gs.read_obsidian_vault())
        self.assertFalse(missing.exists())

    def test_apply_never_adds_obsidian_but_repairs_stignore_and_versioning_only(self):
        vault = self.make_vault()
        gs.save_obsidian_vault(str(vault))
        self.seed_config()
        self.mark_active()
        code, output = self.run_apply()
        self.assertEqual(code, 0, output)
        self.assertNotIn('groundwork-obsidian', self.server.folders)

        # Existing groundwork-obsidian: apply repairs .stignore and versioning only
        (vault / '.stignore').write_text('!keep.md\n/.obsidian/cache\ncustom-ignore\n', encoding='utf-8')
        self.server.folders['groundwork-obsidian'] = {
            'id': 'groundwork-obsidian',
            'label': 'Obsidian',
            'path': str(vault),
            'type': 'receiveonly',
            'paused': True,
            'devices': [{'deviceID': ME}],
            'versioning': {'type': '', 'params': {}},
        }
        self.server.writes.clear()
        code, output = self.run_apply()
        self.assertEqual(code, 0, output)
        self.assertEqual(
            (vault / '.stignore').read_text(encoding='utf-8').splitlines(),
            ['/.obsidian/workspace.json', '/.obsidian/workspace-mobile.json', '/.obsidian/cache', '!keep.md', 'custom-ignore'],
        )
        folder_writes = [w for w in self.server.writes if 'groundwork-obsidian' in w[1]]
        self.assertEqual(len(folder_writes), 1)
        self.assertEqual(folder_writes[0][:2], ('PATCH', '/rest/config/folders/groundwork-obsidian'))
        self.assertEqual(set(folder_writes[0][2]), {'versioning'})
        self.assertEqual(self.server.folders['groundwork-obsidian']['type'], 'receiveonly')
        self.assertTrue(self.server.folders['groundwork-obsidian']['paused'])

        # Path mismatch stops apply without retargeting
        self.server.folders['groundwork-obsidian']['path'] = str(self.home / 'OtherVault')
        self.server.writes.clear()
        with self.assertRaises(gs.SyncthingError) as caught:
            gs.apply()
        self.assertIn('OtherVault', str(caught.exception))
        self.assertIn(str(vault), str(caught.exception))
        self.assertEqual([w for w in self.server.writes if 'groundwork-obsidian' in w[1]], [])

    def test_apply_skips_missing_vault_without_creating_it(self):
        missing = self.home / 'Documents' / 'MissingVault'
        gs.save_obsidian_vault(str(missing))
        self.seed_config()
        self.mark_active()
        code, output = self.run_apply()
        self.assertEqual(code, 0, output)
        self.assertIn(str(missing), output)
        self.assertFalse(missing.exists())
        self.assertNotIn('groundwork-obsidian', self.server.folders)

    def test_pair_add_writes_stignore_before_post_and_creates_receiveonly(self):
        vault = self.make_vault()
        gs.save_obsidian_vault(str(vault))
        self.ready()
        seen_stignore_at_post = []

        def on_post(body):
            if body['id'] == 'groundwork-obsidian':
                stignore = vault / '.stignore'
                seen_stignore_at_post.append(stignore.read_text(encoding='utf-8').splitlines() if stignore.exists() else None)

        self.server.on_folder_post = on_post
        code, out, err = self.run_cli('pair', 'add', '--device-id', PEER, '--name', 'mac', '--magicdns', 'mac.tailnet.example')
        self.assertEqual(code, 0, err)
        self.assertEqual(seen_stignore_at_post, [list(gs.OBSIDIAN_IGNORES)])
        folder = self.server.folders['groundwork-obsidian']
        self.assertEqual(folder['label'], 'Obsidian')
        self.assertEqual(folder['path'], str(vault))
        self.assertEqual(folder['type'], 'receiveonly')
        self.assertEqual(folder['versioning']['type'], 'trashcan')
        self.assertEqual(folder['versioning']['params'], {'cleanoutDays': '0'})
        self.assertEqual([d['deviceID'] for d in folder['devices']], [ME, PEER])
        self.assertIs(self.server.devices[PEER]['autoAcceptFolders'], False)
        self.assertIs(self.server.devices[PEER]['introducer'], False)
        self.assertIn('Obsidian', out)
        self.assertIn('obsidian-promote', out)
        self.assertNotIn(API_KEY, out + err)

        # Second add with same peer writes nothing and preserves paused/type
        folder['paused'] = True
        self.server.writes.clear()
        code, _, err = self.run_cli('pair', 'add', '--device-id', PEER, '--name', 'mac', '--magicdns', 'mac.tailnet.example')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.server.writes, [])
        self.assertTrue(folder['paused'])
        self.assertEqual(folder['type'], 'receiveonly')

        # Adding a second peer appends without changing type or paused
        peer2 = 'PPPPPPP-QQQQQQQ-RRRRRRR-SSSSSSS-TTTTTTT-UUUUUUU-VVVVVVV-WWWWWWW'
        code, _, err = self.run_cli('pair', 'add', '--device-id', peer2, '--name', 'laptop', '--magicdns', 'laptop.tailnet.example')
        self.assertEqual(code, 0, err)
        self.assertEqual([d['deviceID'] for d in self.server.folders['groundwork-obsidian']['devices']], [ME, PEER, peer2])
        self.assertEqual(self.server.folders['groundwork-obsidian']['type'], 'receiveonly')
        self.assertTrue(self.server.folders['groundwork-obsidian']['paused'])

        # Path mismatch stops pairing without retargeting
        self.server.folders['groundwork-obsidian']['path'] = str(self.home / 'MovedVault')
        self.server.writes.clear()
        with self.assertRaises(gs.SyncthingError) as caught:
            gs.pair_add(PEER, 'mac', 'mac.tailnet.example')
        self.assertIn('MovedVault', str(caught.exception))
        self.assertEqual([w for w in self.server.writes if 'groundwork-obsidian' in w[1]], [])

    def test_pair_add_skips_obsidian_when_unset_none_or_missing_and_continues(self):
        self.ready()
        # Unset without terminal
        with patch.object(gs, 'has_terminal', return_value=False):
            code, out, err = self.run_cli('pair', 'add', '--device-id', PEER, '--name', 'mac', '--magicdns', 'mac.tailnet.example')
        self.assertEqual(code, 0, err)
        self.assertIn('obsidian-vault', out)
        self.assertIsNone(gs.read_obsidian_vault())
        self.assertNotIn('groundwork-obsidian', self.server.folders)
        self.assertIn('groundwork-shared', self.server.folders)

        # Saved none
        gs.save_obsidian_vault('none')
        code, out, err = self.run_cli('pair', 'add', '--device-id', PEER, '--name', 'mac', '--magicdns', 'mac.tailnet.example')
        self.assertEqual(code, 0, err)
        self.assertNotIn('groundwork-obsidian', self.server.folders)

        # Missing vault on disk: report-only skip, never creates, leaves existing folder alone
        missing = self.home / 'Documents' / 'GoneVault'
        gs.save_obsidian_vault(str(missing))
        existing_folder = {'id': 'groundwork-obsidian', 'path': str(missing), 'type': 'receiveonly', 'devices': [{'deviceID': ME}]}
        self.server.folders['groundwork-obsidian'] = dict(existing_folder)
        self.server.writes.clear()
        code, out, err = self.run_cli('pair', 'add', '--device-id', PEER, '--name', 'mac', '--magicdns', 'mac.tailnet.example')
        self.assertEqual(code, 0, err)
        self.assertIn(str(missing), out)
        self.assertFalse(missing.exists())
        self.assertEqual(self.server.folders['groundwork-obsidian'], existing_folder)

    def test_pair_add_prompts_when_terminal_and_unset(self):
        vault = self.make_vault()
        self.ready()
        with patch.object(gs, 'has_terminal', return_value=True), patch('builtins.input', return_value=str(vault)):
            code, out, err = self.run_cli('pair', 'add', '--device-id', PEER, '--name', 'mac', '--magicdns', 'mac.tailnet.example')
        self.assertEqual(code, 0, err)
        self.assertEqual(gs.read_obsidian_vault(), str(vault))
        self.assertEqual(self.server.folders['groundwork-obsidian']['type'], 'receiveonly')

    def _setup_paired_obsidian(self, global_files=0):
        vault = self.make_vault()
        gs.save_obsidian_vault(str(vault))
        self.ready()
        self.run_cli('pair', 'add', '--device-id', PEER, '--name', 'mac', '--magicdns', 'mac.tailnet.example')
        self.server.connections[PEER] = {'connected': True}
        self.server.db_status['groundwork-obsidian'] = {
            'state': 'idle', 'needTotalItems': 0, 'pullErrors': 0, 'globalFiles': global_files,
        }
        self.server.db_completion['groundwork-obsidian'] = {'completion': 100}
        self.server.writes.clear()
        return vault

    def test_obsidian_promote_empty_or_local_only_deletions_promotes_without_prompt(self):
        self._setup_paired_obsidian(global_files=5)
        self.server.localchanged['groundwork-obsidian'] = [
            {'name': 'local-gone.md', 'deleted': True},
        ]
        self.server.db_files[('groundwork-obsidian', 'local-gone.md')] = {'global': {'name': ''}}
        with patch.object(gs, 'has_terminal', return_value=False):
            code, out, err = self.run_cli('pair', 'obsidian-promote')
        self.assertEqual(code, 0, err)
        self.assertIn('0 new, 0 changed, 0 deleted', out)
        self.assertNotIn('local-gone.md', out)
        self.assertEqual(self.server.writes, [('PATCH', '/rest/config/folders/groundwork-obsidian', {'type': 'sendreceive'})])
        self.assertFalse(any('/rest/db/revert' in path for _, path, _ in self.server.requests))

        # Already sendreceive exits 0 and writes nothing
        self.server.writes.clear()
        code, out, err = self.run_cli('pair', 'obsidian-promote')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.server.writes, [])

    def test_obsidian_promote_paginates_classifies_and_requires_typed_yes(self):
        self._setup_paired_obsidian(global_files=0)
        peer2 = 'PPPPPPP-QQQQQQQ-RRRRRRR-SSSSSSS-TTTTTTT-UUUUUUU-VVVVVVV-WWWWWWW'
        self.server.devices[peer2] = {'deviceID': peer2, 'name': 'sleeping-laptop'}
        self.server.folders['groundwork-obsidian']['devices'].append({'deviceID': peer2})
        self.server.connections[peer2] = {'connected': False}

        self.server.localchanged['groundwork-obsidian'] = [
            {'name': 'welcome.md', 'deleted': False},
            {'name': 'edited.md', 'deleted': False},
            {'name': 'removed.md', 'deleted': True},
            {'name': 'local-only-del.md', 'deleted': True},
        ]
        self.server.db_files[('groundwork-obsidian', 'welcome.md')] = {'global': {'name': 'welcome.md', 'deleted': False, 'invalid': True}}
        self.server.db_files[('groundwork-obsidian', 'edited.md')] = {'global': {'name': 'edited.md', 'deleted': False, 'invalid': False}}
        self.server.db_files[('groundwork-obsidian', 'removed.md')] = {'global': {'name': 'removed.md', 'deleted': False, 'invalid': False}}
        self.server.db_files[('groundwork-obsidian', 'local-only-del.md')] = {'global': {'name': 'local-only-del.md', 'deleted': True, 'invalid': False}}

        with patch.object(gs, 'LOCALCHANGED_PERPAGE', 2):
            # No terminal -> stays receiveonly
            with patch.object(gs, 'has_terminal', return_value=False):
                code, out, err = self.run_cli('pair', 'obsidian-promote')
            self.assertEqual(code, 1)
            self.assertIn('Not connected: sleeping-laptop', out)
            self.assertIn('1 new, 1 changed, 1 deleted', out)
            self.assertIn('welcome.md', out)
            self.assertIn('edited.md', out)
            self.assertIn('removed.md', out)
            self.assertNotIn('local-only-del.md', out)
            self.assertNotIn('secret note body', out)
            self.assertIn('becomes the source', out)
            self.assertEqual(self.server.folders['groundwork-obsidian']['type'], 'receiveonly')

            # 'y' is NOT accepted; only typed 'yes' promotes
            with patch.object(gs, 'has_terminal', return_value=True), patch('builtins.input', return_value='y'):
                code, _, _ = self.run_cli('pair', 'obsidian-promote')
            self.assertEqual(code, 1)
            self.assertEqual(self.server.folders['groundwork-obsidian']['type'], 'receiveonly')

            # globalFiles > 0 warns about merging two vaults, and typed 'yes' promotes
            self.server.db_status['groundwork-obsidian']['globalFiles'] = 12
            with patch.object(gs, 'has_terminal', return_value=True), patch('builtins.input', return_value='yes'):
                code, out, err = self.run_cli('pair', 'obsidian-promote')
            self.assertEqual(code, 0, err)
            self.assertIn('merges two vaults', out)
            self.assertEqual(self.server.folders['groundwork-obsidian']['type'], 'sendreceive')
            self.assertEqual(self.server.writes, [('PATCH', '/rest/config/folders/groundwork-obsidian', {'type': 'sendreceive'})])

    def test_obsidian_promote_blocks_on_incomplete_unidle_or_no_connected_peer(self):
        self._setup_paired_obsidian()
        self.server.db_completion['groundwork-obsidian'] = {'completion': 90}
        with self.assertRaises(gs.SyncthingError):
            gs.pair_obsidian_promote()
        self.server.db_completion['groundwork-obsidian'] = {'completion': 100}

        self.server.db_status['groundwork-obsidian']['state'] = 'scanning'
        with self.assertRaises(gs.SyncthingError):
            gs.pair_obsidian_promote()
        self.server.db_status['groundwork-obsidian']['state'] = 'idle'

        self.server.db_status['groundwork-obsidian']['pullErrors'] = 1
        with self.assertRaises(gs.SyncthingError):
            gs.pair_obsidian_promote()
        self.server.db_status['groundwork-obsidian']['pullErrors'] = 0

        # Missing or None needTotalItems / pullErrors must fail closed
        for omitted in ('needTotalItems', 'pullErrors'):
            with self.subTest(omitted=omitted):
                saved_status = dict(self.server.db_status['groundwork-obsidian'])
                del self.server.db_status['groundwork-obsidian'][omitted]
                with self.assertRaises(gs.SyncthingError):
                    gs.pair_obsidian_promote()
                self.server.db_status['groundwork-obsidian'][omitted] = None
                with self.assertRaises(gs.SyncthingError):
                    gs.pair_obsidian_promote()
                self.server.db_status['groundwork-obsidian'] = saved_status

        self.server.connections[PEER] = {'connected': False}
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(gs.SyncthingError):
            gs.pair_obsidian_promote()
        self.assertIn('Not connected: mac', out.getvalue())
        self.assertEqual(self.server.writes, [])

    def test_status_and_doctor_report_obsidian_folder_state(self):
        # Unset
        problems, summary = gs.report(os.environ)
        self.assertEqual(problems, [])
        self.assertIn('not configured', summary)

        # Disabled (none)
        gs.save_obsidian_vault('none')
        problems, summary = gs.report(os.environ)
        self.assertEqual(problems, [])
        self.assertIn('disabled (none)', summary)

        # Missing vault -> problem
        missing = self.home / 'Documents' / 'NoVault'
        gs.save_obsidian_vault(str(missing))
        problems, _ = gs.report(os.environ)
        self.assertEqual(len(problems), 1)
        self.assertIn(str(missing), problems[0])
        code, out, _ = self.run_cli('pair', 'status')
        self.assertEqual(code, 1)
        self.assertIn(str(missing), out)

        # Ready (valid vault, paired receiveonly, then promoted sendreceive)
        vault = self._setup_paired_obsidian()
        problems, summary = gs.report(os.environ)
        self.assertEqual(problems, [])
        self.assertIn('receiveonly', summary)
        self.assertIn(str(vault), summary)
        code, out, _ = self.run_cli('status')
        self.assertEqual(code, 0)
        self.assertIn('receiveonly', out)

        self.server.folders['groundwork-obsidian']['type'] = 'sendreceive'
        problems, summary = gs.report(os.environ)
        self.assertEqual(problems, [])
        self.assertIn('sendreceive', summary)

        # Path mismatch -> problem
        self.server.folders['groundwork-obsidian']['path'] = str(self.home / 'WrongVault')
        problems, _ = gs.report(os.environ)
        self.assertEqual(len(problems), 1)
        self.assertIn('WrongVault', problems[0])

    def test_report_fails_closed_when_active_service_api_or_config_unreadable(self):
        vault = self.make_vault()
        gs.save_obsidian_vault(str(vault))
        self.seed_config()
        self.mark_active()

        # Case 1: Active service, GUI not listening on 127.0.0.1:8384
        with patch.object(gs, 'listening_on_gui', return_value=False):
            problems, summary = gs.report(os.environ)
        self.assertEqual(summary, '')
        self.assertEqual(len(problems), 1)
        self.assertIn('not listening', problems[0])
        self.assertNotIn(API_KEY, problems[0])

        # Case 2: Active service, config.xml has wrong permissions (0644)
        self.config.chmod(0o644)
        problems, summary = gs.report(os.environ)
        self.assertEqual(summary, '')
        self.assertEqual(len(problems), 1)
        self.assertIn('0600', problems[0])
        self.assertNotIn(API_KEY, problems[0])
        self.config.chmod(0o600)

        # Case 3: Active service, REST API rejects key (403)
        self.server.key = 'different-key'
        problems, summary = gs.report(os.environ)
        self.assertEqual(summary, '')
        self.assertEqual(len(problems), 1)
        self.assertIn('403', problems[0])
        self.assertNotIn(API_KEY, problems[0])
        self.assertNotIn('different-key', problems[0])
        code, out, _ = self.run_cli('pair', 'status')
        self.assertEqual(code, 1)
        self.assertIn('403', out)
        self.assertNotIn(API_KEY, out)

    def test_doctor_main_includes_syncthing_section_and_handles_errors(self):
        doctor_path = Path(__file__).resolve().parents[1] / 'scripts/groundwork-doctor.py'
        doctor_spec = importlib.util.spec_from_file_location('groundwork_doctor_test', doctor_path)
        doctor = importlib.util.module_from_spec(doctor_spec)
        doctor_spec.loader.exec_module(doctor)

        # Healthy state through groundwork-doctor.main()
        gs.save_obsidian_vault('none')
        env = dict(os.environ)
        with patch.object(doctor, 'host_tool_problems', return_value=[]), \
             patch.object(doctor, 'temp_storage', return_value=([], 'ok')), \
             patch.object(doctor, 'antigravity_report', return_value=None), \
             patch.object(doctor, 'rex_report', return_value=None), \
             patch.object(doctor, 'remmina_report', return_value=([], 'ok')), \
             patch.object(doctor, 't3_indexeddb_report', return_value=None), \
             patch.object(doctor, 'git_credential_report', return_value=None), \
             patch.object(doctor, 'host_health_report', return_value=None), \
             patch.object(doctor, 'agent_slice_report', return_value=None), \
             patch.object(doctor, 'elf_16k_report', return_value=None), \
             patch.object(doctor, 'docker_btrfs_report', return_value=None), \
             patch.object(doctor, 'ddc_i2c_report', return_value=None), \
             patch.object(doctor, 'storage_report', return_value=('', False)), \
             patch.object(doctor, 'agent_host_report', return_value=('', False)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status = doctor.main([], env)
            self.assertEqual(status, 0, out.getvalue())
            self.assertIn('Syncthing: ok (groundwork-obsidian: disabled (none))', out.getvalue())

            brief_out = io.StringIO()
            with contextlib.redirect_stdout(brief_out):
                brief_status = doctor.main(['--brief'], env)
            self.assertEqual((brief_status, brief_out.getvalue()), (0, ''))

            # Problem state through groundwork-doctor.main() and --brief
            missing = self.home / 'Documents' / 'DoctorMissingVault'
            gs.save_obsidian_vault(str(missing))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status = doctor.main([], env)
            self.assertEqual(status, 1, out.getvalue())
            self.assertIn('Syncthing: 1 problem', out.getvalue())
            self.assertIn(str(missing), out.getvalue())

            brief_out = io.StringIO()
            with contextlib.redirect_stdout(brief_out):
                brief_status = doctor.main(['--brief'], env)
            self.assertEqual(brief_status, 0)
            self.assertIn(f'Syncthing: groundwork-obsidian skipped:', brief_out.getvalue())
            self.assertIn(str(missing), brief_out.getvalue())

            # SyncthingError / OSError from report() is caught cleanly
            def boom(_env):
                raise OSError('disk read failed')

            real_exec = importlib.util.spec_from_file_location
            def patched_spec(name, location, *a, **kw):
                s = real_exec(name, location, *a, **kw)
                orig_load = s.loader.exec_module
                def load_and_break(mod):
                    orig_load(mod)
                    mod.report = boom
                s.loader.exec_module = load_and_break
                return s

            with patch.object(doctor.importlib.util, 'spec_from_file_location', side_effect=patched_spec):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    status = doctor.main([], env)
            self.assertEqual(status, 1)
            self.assertIn('The check could not run: disk read failed', out.getvalue())


class SourceTests(unittest.TestCase):
    def test_no_device_id_or_key_lives_in_the_repo_script(self):
        text = SCRIPT.read_text()
        self.assertNotRegex(text, r'(?:[A-Z2-7]{7}-){7}[A-Z2-7]{7}')
        # The Tailscale range itself (100.64.0.0/10) is policy, not an address.
        self.assertNotRegex(text, r'\b100\.\d+\.\d+\.\d+(?!/|\d)')


if __name__ == '__main__':
    unittest.main()
