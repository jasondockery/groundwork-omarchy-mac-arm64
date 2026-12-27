"""Omarchy feed watch against fixture sync databases, PATHs, and HOMEs only (issue #18)."""
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
import unittest.mock

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / 'scripts/omarchy-feed-watch.py'
TABLE = REPO / 'omarchy-feed-watch.json'
spec = importlib.util.spec_from_file_location('omarchy_feed_watch', SCRIPT)
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)


def desc(name, version, arch='aarch64'):
    return f'%FILENAME%\n{name}-{version}-{arch}.pkg.tar.zst\n\n%NAME%\n{name}\n\n%VERSION%\n{version}\n\n%ARCH%\n{arch}\n\n'


def write_db(path, packages, mode='w:gz'):
    """A pacman sync database: one <name>-<version>/desc entry per package."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, mode) as db:
        for name, version in packages.items():
            directory = tarfile.TarInfo(f'{name}-{version}')
            directory.type = tarfile.DIRTYPE
            db.addfile(directory)
            data = desc(name, version).encode()
            entry = tarfile.TarInfo(f'{name}-{version}/desc')
            entry.size = len(data)
            db.addfile(entry, io.BytesIO(data))


def executable(path, text='#!/bin/sh\nexit 0\n'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


FIXTURE_TABLE = {
    'schema': 1,
    'apps': [
        {
            'id': 'viewer', 'name': 'Viewer', 'doc': 'docs/apps/viewer.md',
            'groundwork_method': 'user Flatpak org.example.Viewer',
            'probe': {'flatpak': 'org.example.Viewer'},
            'candidates': [
                {'installer': 'omarchy-install-viewer', 'command': 'omarchy-install-viewer --no-launch',
                 'menu': 'Install > Viewer'},
                {'package': 'viewer-bin'},
            ],
            'installer_keywords': ['viewer'],
            'offer': 'Move Viewer to Omarchy.',
            'self_install': {'needed': False, 'evidence': 'feed has viewer-bin', 'checked': '2026-10-01',
                             'recheck': '2026-12-01'},
        },
        {
            'id': 'vault', 'name': 'Vault', 'groundwork_method': 'user Flatpak org.example.Vault',
            'probe': {'flatpak': 'org.example.Vault'}, 'migration_id': 'vault-flatpak',
            'candidates': [
                {'package': 'vault', 'menu': 'Install > Service > Vault',
                 'command': 'cd {repo} && ./install.sh --migrate-to-omarchy-installers'},
            ],
            'installer_keywords': ['vault'],
            'offer': 'Setup moves it with your yes.',
            'self_install': {'needed': False, 'evidence': 'fallback only', 'checked': '2026-10-01', 'recheck': '2026-12-01'},
        },
        {
            'id': 'tube', 'name': 'Tube', 'groundwork_method': 'user Flatpak org.example.Tube',
            'candidates': [{'package': 'tube'}, {'package': 'tube-tool', 'repo': 'extra'}],
            'installer_keywords': ['tube'],
            'offer': 'Omarchy ships Tube now.',
            'self_install': {'needed': True, 'evidence': 'absent on 2026-10-24', 'checked': '2026-10-24',
                             'recheck': '2026-11-30'},
        },
        {
            # Like Cursor: Groundwork already uses Omarchy's package, and only a command that
            # package does not own is reported.
            'id': 'editor', 'name': 'Editor', 'groundwork_method': 'omarchy pkg add editor-bin',
            'probe': {'command': 'editor', 'owner': 'editor-bin'},
            'candidates': [{'package': 'editor-bin', 'menu': 'Install > Editor > Editor',
                            'command': 'omarchy pkg add editor-bin'}],
            'offer': 'This move is manual and is not done for you.',
            'self_install': {'needed': False, 'evidence': 'already Omarchy\'s method', 'checked': '2026-10-31',
                             'recheck': '2026-11-30'},
        },
    ],
}


class FeedWatchFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / 'home'
        self.home.mkdir()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.sync = self.root / 'sync'
        self.state = self.root / 'state/groundwork'
        self.config = self.root / 'config/groundwork/omarchy.json'
        self.table = self.root / 'table.json'
        self.table.write_text(json.dumps(FIXTURE_TABLE))
        write_db(self.sync / 'omarchy.db', {'viewer-bin': '2.0.1-1', 'unrelated': '1-1'})
        write_db(self.sync / 'extra.db', {'other': '1-1'})

    def env(self):
        # Built from scratch: no real HOME, XDG directory, or PATH entry leaks in.
        return {
            'HOME': str(self.home),
            'XDG_STATE_HOME': str(self.root / 'state'),
            'XDG_CONFIG_HOME': str(self.root / 'config'),
            'XDG_CACHE_HOME': str(self.root / 'cache'),
            'XDG_DATA_HOME': str(self.root / 'data'),
            'GNUPGHOME': str(self.root / 'gnupg'),
            'PATH': str(self.bin),
            'LC_ALL': 'C',
        }

    def run_watch(self, *args, today='2026-10-31', extra=()):
        command = [sys.executable, '-B', str(SCRIPT), *args, '--table', str(self.table),
                   '--sync-dir', str(self.sync), '--today', today, *extra]
        return subprocess.run(command, capture_output=True, text=True, env=self.env(), timeout=60)

    def report(self, *extra, today='2026-10-31'):
        result = self.run_watch('report', '--json', today=today, extra=extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        return {app['id']: app for app in json.loads(result.stdout)['apps']}, json.loads(result.stdout)

    def install_flatpak(self, app_id):
        (self.home / '.local/share/flatpak/app' / app_id).mkdir(parents=True)


class DatabaseTests(FeedWatchFixture):
    def test_reads_only_the_wanted_packages_with_their_versions(self):
        found = watch.read_db(self.sync / 'omarchy.db', {'viewer-bin', 'missing'})
        self.assertEqual(found, {'viewer-bin': {'version': '2.0.1-1', 'arch': 'aarch64'}})

    def test_a_name_that_is_a_prefix_of_another_package_does_not_match(self):
        write_db(self.sync / 'omarchy.db', {'viewer-bin-extra': '1-1'})
        self.assertEqual(watch.read_db(self.sync / 'omarchy.db', {'viewer-bin'}), {})

    @unittest.skipUnless('zst' in getattr(tarfile, 'TarFile').OPEN_METH, 'this Python has no zstd tarfile')
    def test_reads_a_zstd_database_like_the_real_feed(self):
        write_db(self.sync / 'omarchy.db', {'viewer-bin': '3-1'}, mode='w:zst')
        self.assertEqual(watch.read_db(self.sync / 'omarchy.db', {'viewer-bin'})['viewer-bin']['version'], '3-1')


class ReportTests(FeedWatchFixture):
    def test_installer_comes_before_the_package_and_names_its_version(self):
        executable(self.bin / 'omarchy-install-viewer')
        self.install_flatpak('org.example.Viewer')
        apps, report = self.report()
        viewer = apps['viewer']
        self.assertTrue(viewer['provided'])
        self.assertEqual([p['how'] for p in viewer['providers']], ['installer', 'package'])
        self.assertEqual(viewer['providers'][1]['version'], '2.0.1-1')
        self.assertEqual(viewer['offer']['command'], 'omarchy-install-viewer --no-launch')
        self.assertFalse(viewer['offer']['dismissed'])
        self.assertFalse(viewer['self_install']['needed'])
        self.assertFalse(report['online'])
        self.assertEqual(report['sources']['omarchy']['via'], 'sync database')

    def test_package_alone_is_offered_with_omarchy_pkg_add(self):
        self.install_flatpak('org.example.Viewer')
        apps, _ = self.report()
        self.assertEqual(apps['viewer']['offer']['command'], 'omarchy pkg add viewer-bin')

    def test_not_provided_offers_nothing_and_keeps_the_self_install(self):
        apps, _ = self.report()
        tube = apps['tube']
        self.assertIs(tube['provided'], False)
        self.assertIsNone(tube['offer'])
        self.assertTrue(tube['self_install']['needed'])
        self.assertFalse(tube['self_install']['recheck_due'])

    def test_a_passed_recheck_date_is_reported_with_its_evidence(self):
        result = self.run_watch('report', today='2026-12-02')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Tube: not provided by Omarchy.', result.stdout)
        self.assertIn('Recheck was due 2026-11-30. Last evidence: absent on 2026-10-24', result.stdout)

    def test_app_not_installed_by_groundwork_here_is_reported_without_an_offer(self):
        apps, _ = self.report()
        self.assertIs(apps['viewer']['installed_by_groundwork'], False)
        self.assertIsNone(apps['viewer']['offer'])
        result = self.run_watch('report')
        self.assertIn('Not installed by Groundwork on this machine, so nothing is offered.', result.stdout)

    def test_a_package_in_another_repo_counts_as_omarchy_pkg(self):
        write_db(self.sync / 'extra.db', {'tube-tool': '5-1'})
        apps, _ = self.report()
        provider = apps['tube']['providers'][0]
        self.assertEqual((provider['repo'], provider['name'], provider['version']), ('extra', 'tube-tool', '5-1'))
        self.assertEqual(apps['tube']['offer']['command'], 'omarchy pkg add tube-tool')

    def test_an_unlisted_installer_matching_a_keyword_is_found_and_a_hidden_one_is_not(self):
        executable(self.bin / 'omarchy-install-tube-app')
        executable(self.bin / 'omarchy-install-tube-helper', '#!/bin/sh\n# omarchy:hidden=true\nexit 0\n')
        apps, _ = self.report()
        self.assertEqual([p['installer'] for p in apps['tube']['providers']], ['omarchy-install-tube-app'])
        self.assertEqual(apps['tube']['offer']['command'], 'omarchy-install-tube-app')

    def test_a_non_executable_installer_does_not_count(self):
        (self.bin / 'omarchy-install-tube').write_text('#!/bin/sh\n')
        apps, _ = self.report()
        self.assertIs(apps['tube']['provided'], False)

    def test_a_menu_package_is_the_package_route_with_its_menu_and_command(self):
        # Omarchy's menu runs a generic helper for it: omarchy-install-and-launch Vault 'vault vault-cli' vault.
        executable(self.bin / 'omarchy-install-and-launch',
                   '#!/bin/sh\n# omarchy:args=<display-name> <packages> <desktop-id>\nexit 0\n')
        self.install_flatpak('org.example.Vault')
        apps, _ = self.report()
        self.assertIs(apps['vault']['provided'], False)
        write_db(self.sync / 'omarchy.db', {'vault': '1-1'})
        apps, _ = self.report()
        vault = apps['vault']
        self.assertEqual([(p['how'], p['name'], p['menu']) for p in vault['providers']],
                         [('package', 'vault', 'Install > Service > Vault')])
        self.assertEqual(vault['routes'], ['package:omarchy/vault'])
        self.assertTrue(vault['offer']['command'].endswith('&& ./install.sh --migrate-to-omarchy-installers'))
        self.assertIn(str(REPO), vault['offer']['command'])
        text = self.run_watch('report').stdout
        self.assertIn('Vault: Omarchy provides omarchy/vault 1-1 (Install > Service > Vault).', text)

    def test_package_list_helpers_are_never_an_apps_installer(self):
        for name in ('omarchy-install-and-launch', 'omarchy-install-app'):
            executable(self.bin / name)
        # Any helper whose header takes a package list is the same kind of helper.
        executable(self.bin / 'omarchy-install-tube-pkgs', '#!/bin/sh\n# omarchy:args=<display-name> <packages>\nexit 0\n')
        executable(self.bin / 'omarchy-install-tube-font', '#!/bin/sh\n# omarchy:args=<name> <package> <family>\nexit 0\n')
        table = json.loads(self.table.read_text())
        table['apps'][2]['installer_keywords'] = ['tube', 'omarchy-install-a']
        self.table.write_text(json.dumps(table))
        apps, _ = self.report()
        self.assertIs(apps['tube']['provided'], False)
        self.assertEqual(apps['tube']['providers'], [])

    def test_a_table_that_lists_a_package_list_helper_is_refused(self):
        table = json.loads(self.table.read_text())
        table['apps'][1]['candidates'] = [{'installer': 'omarchy-install-and-launch'}]
        self.table.write_text(json.dumps(table))
        result = self.run_watch('report')
        self.assertEqual(result.returncode, 1)
        self.assertIn('list the package instead', result.stderr)

    def test_a_migration_declined_at_setup_counts_as_dismissed(self):
        executable(self.bin / 'omarchy-install-and-launch')
        self.install_flatpak('org.example.Vault')
        write_db(self.sync / 'omarchy.db', {'vault': '1-1'})
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps({'declined_migrations': ['vault-flatpak']}))
        apps, _ = self.report()
        self.assertEqual(apps['vault']['offer']['dismissed_by'], 'declined_migrations')
        brief = self.run_watch('report', '--brief')
        self.assertEqual(brief.stdout, '')
        full = self.run_watch('report')
        self.assertIn('declined at setup; ./install.sh --migrate-to-omarchy-installers asks again', full.stdout)

    def test_text_report_names_the_command_and_how_to_dismiss(self):
        executable(self.bin / 'omarchy-install-viewer')
        self.install_flatpak('org.example.Viewer')
        result = self.run_watch('report')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Viewer: Omarchy provides omarchy-install-viewer (installer, Install > Viewer); '
                      'omarchy/viewer-bin 2.0.1-1.', result.stdout)
        self.assertIn('Command: omarchy-install-viewer --no-launch', result.stdout)
        self.assertIn('dismiss viewer', result.stdout)
        self.assertIn('Self-install no longer needed: feed has viewer-bin', result.stdout)

    def test_report_is_the_default_command(self):
        self.assertEqual(self.run_watch('--json').returncode, 0)

    def test_report_writes_nothing(self):
        executable(self.bin / 'omarchy-install-viewer')
        self.install_flatpak('org.example.Viewer')
        before = sorted(p for p in self.root.rglob('*'))
        self.run_watch('report')
        self.run_watch('report', '--json')
        self.assertEqual(sorted(p for p in self.root.rglob('*')), before)

    def test_repo_table_is_quiet_about_t3_on_a_host_set_up_per_decision_0020(self):
        # After the t3-cli switch: the app's CLI is linked, the old bun builds are kept
        # (the switch never deletes them), and Omarchy's installer is on PATH.
        self.table = TABLE
        executable(self.bin / 'omarchy-install-ai-t3-code')
        executable(self.home / '.t3/runtime/versions/0.1.6-nightly.20261031.3977/t3')
        executable(self.home / '.t3/bin/t3')
        (self.home / '.local/bin').mkdir(parents=True)
        (self.home / '.local/bin/t3').symlink_to(self.home / '.t3/bin/t3')
        (self.home / '.local/share/t3code').mkdir(parents=True)
        (self.home / '.local/share/t3code/T3-Code.AppImage').write_text('')
        result = self.run_watch('report', '--brief')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('T3', result.stdout)


class BitwardenProbeTests(FeedWatchFixture):
    def setUp(self):
        super().setUp()
        self.table = TABLE
        write_db(self.sync / 'omarchy.db', {'bitwarden': '2026.10.4-1'})

    def own_bitwarden(self):
        executable(self.bin / 'bitwarden-desktop')
        command = str(self.bin / 'bitwarden-desktop')
        executable(self.bin / 'pacman',
                   '#!/bin/sh\n[ "$1" = -Qoq ] || exit 9\n'
                   f'[ "$2" = {command!r} ] || exit 1\n'
                   'echo bitwarden\n')

    def test_native_package_is_not_offered_when_the_flatpak_dir_remains(self):
        self.own_bitwarden()
        self.install_flatpak('com.bitwarden.desktop')
        result = self.run_watch('report', '--brief')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('Bitwarden', result.stdout)
        self.assertNotIn('bitwarden-desktop', result.stdout)
        apps, _ = self.report()
        self.assertTrue(apps['bitwarden-desktop']['aligned'])
        self.assertIsNone(apps['bitwarden-desktop']['offer'])

    def test_unowned_bitwarden_desktop_wrapper_still_offers_the_flatpak(self):
        executable(self.bin / 'bitwarden-desktop')
        executable(self.bin / 'pacman',
                   '#!/bin/sh\n[ "$1" = -Qoq ] || exit 9\n'
                   'echo "error: No package owns $2" >&2\nexit 1\n')
        self.install_flatpak('com.bitwarden.desktop')
        result = self.run_watch('report', '--brief')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Bitwarden desktop (bitwarden-desktop)', result.stdout)
        apps, _ = self.report()
        self.assertFalse(apps['bitwarden-desktop']['aligned'])
        self.assertIsNotNone(apps['bitwarden-desktop']['offer'])

    def test_user_flatpak_is_still_offered_until_the_package_owns_the_command(self):
        self.install_flatpak('com.bitwarden.desktop')
        result = self.run_watch('report', '--brief')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Bitwarden desktop (bitwarden-desktop)', result.stdout)
        self.assertIn('Groundwork no longer needs its own install', result.stdout)

    def test_skip_migration_suppresses_bitwarden_offer_only_when_requested(self):
        self.install_flatpak('com.bitwarden.desktop')
        # Standalone run without --skip-migration still reports Bitwarden.
        standalone = self.run_watch('report', '--brief')
        self.assertEqual(standalone.returncode, 0, standalone.stderr)
        self.assertIn('Bitwarden desktop (bitwarden-desktop)', standalone.stdout)

        # Suppressing bitwarden-flatpak silences Bitwarden and the brief footer when no other app has an offer.
        suppressed = self.run_watch('report', '--brief', '--skip-migration', 'bitwarden-flatpak')
        self.assertEqual(suppressed.returncode, 0, suppressed.stderr)
        self.assertEqual(suppressed.stdout, '')

        # Full and JSON reports record the suppression reason honestly.
        full = self.run_watch('report', '--skip-migration', 'bitwarden-flatpak')
        self.assertEqual(full.returncode, 0, full.stderr)
        self.assertIn('Offer already reported earlier in this run.', full.stdout)
        raw = self.run_watch('report', '--json', '--skip-migration', 'bitwarden-flatpak')
        self.assertEqual(raw.returncode, 0, raw.stderr)
        apps = {app['id']: app for app in json.loads(raw.stdout)['apps']}
        self.assertTrue(apps['bitwarden-desktop']['offer']['dismissed'])
        self.assertEqual(apps['bitwarden-desktop']['offer']['dismissed_by'], 'already_reported')

        # Other offers still print when only bitwarden-flatpak is skipped.
        write_db(self.sync / 'omarchy.db', {'bitwarden': '2026.10.4-1', 'freetube': '0.23.0-1'})
        self.install_flatpak('io.freetubeapp.FreeTube')
        mixed = self.run_watch('report', '--brief', '--skip-migration', 'bitwarden-flatpak')
        self.assertEqual(mixed.returncode, 0, mixed.stderr)
        self.assertNotIn('Bitwarden desktop', mixed.stdout)
        self.assertIn('FreeTube (freetube)', mixed.stdout)
        self.assertIn('Details and commands:', mixed.stdout)


class ShellcheckProbeTests(FeedWatchFixture):
    def setUp(self):
        super().setUp()
        self.table = TABLE
        write_db(self.sync / 'omarchy.db', {'shellcheck': '0.11.0-1'})

    def fake_pacman(self, qoq_body, q_body):
        executable(self.bin / 'pacman',
                   '#!/bin/sh\n'
                   'case "$1" in\n'
                   f'  -Qoq) {qoq_body} ;;\n'
                   f'  -Q) {q_body} ;;\n'
                   '  *) exit 9 ;;\n'
                   'esac\n')

    def test_shellcheck_owned_by_repo_package_is_aligned_and_quiet(self):
        executable(self.bin / 'shellcheck')
        self.fake_pacman('echo shellcheck', 'echo "error: package \'$2\' was not found" >&2; exit 1')
        apps, _ = self.report()
        self.assertTrue(apps['shellcheck']['aligned'])
        self.assertIsNone(apps['shellcheck']['offer'])
        self.assertNotIn('shellcheck', self.run_watch('report', '--brief').stdout)

    def test_shellcheck_owned_by_aur_package_gets_the_move_offer(self):
        executable(self.bin / 'shellcheck')
        self.fake_pacman('echo shellcheck-bin', 'echo "shellcheck-bin 0.11.0-1"')
        apps, _ = self.report()
        self.assertFalse(apps['shellcheck']['aligned'])
        self.assertIs(apps['shellcheck']['installed_by_groundwork'], True)
        self.assertEqual(apps['shellcheck']['found_owner'], 'shellcheck-bin')
        self.assertIn('omarchy pkg drop shellcheck-bin', apps['shellcheck']['offer']['text'])
        self.assertIn('shellcheck (shellcheck): Omarchy provides omarchy/shellcheck 0.11.0-1',
                      self.run_watch('report', '--brief').stdout)

    def test_unowned_shellcheck_without_aur_package_is_not_offered(self):
        # Installed via mise, cabal, or ~/.local/bin, not Groundwork's shellcheck-bin.
        executable(self.bin / 'shellcheck')
        self.fake_pacman('echo "error: No package owns $2" >&2; exit 1',
                         'echo "error: package \'$2\' was not found" >&2; exit 1')
        apps, _ = self.report()
        self.assertFalse(apps['shellcheck']['aligned'])
        self.assertIs(apps['shellcheck']['installed_by_groundwork'], False)
        self.assertIsNone(apps['shellcheck']['offer'])
        self.assertNotIn('shellcheck', self.run_watch('report', '--brief').stdout)

    def test_unowned_shellcheck_with_aur_package_still_installed_is_offered(self):
        executable(self.bin / 'shellcheck')
        self.fake_pacman('echo "error: No package owns $2" >&2; exit 1',
                         'echo "shellcheck-bin 0.11.0-1"')
        apps, _ = self.report()
        self.assertIs(apps['shellcheck']['installed_by_groundwork'], True)
        self.assertIsNotNone(apps['shellcheck']['offer'])

    def test_pacman_error_or_absence_offers_nothing(self):
        executable(self.bin / 'shellcheck')
        apps, _ = self.report()
        self.assertIs(apps['shellcheck']['installed_by_groundwork'], False)
        self.assertIsNone(apps['shellcheck']['offer'])
        self.fake_pacman('echo "error: No package owns $2" >&2; exit 1',
                         'echo "error: could not open database" >&2; exit 1')
        apps, _ = self.report()
        self.assertIs(apps['shellcheck']['installed_by_groundwork'], False)
        self.assertIsNone(apps['shellcheck']['offer'])


class OwnedCommandTests(FeedWatchFixture):
    def setUp(self):
        super().setUp()
        write_db(self.sync / 'omarchy.db', {'editor-bin': '3.27.22-1'})
        executable(self.bin / 'editor')

    def owner(self, script_body):
        executable(self.bin / 'pacman', '#!/bin/sh\n[ "$1" = -Qoq ] || exit 9\n' + script_body)

    def test_a_command_its_omarchy_package_owns_is_quiet(self):
        self.owner('echo editor-bin\n')
        apps, _ = self.report()
        editor = apps['editor']
        self.assertTrue(editor['aligned'])
        self.assertIsNone(editor['offer'])
        self.assertIn(f"Editor: provided Omarchy's way; {self.bin / 'editor'} belongs to editor-bin. Nothing to move.",
                      self.run_watch('report').stdout)
        self.assertEqual(self.run_watch('report', '--brief').stdout, '')
        self.assertEqual(self.run_watch('dismiss', 'editor').returncode, 0)

    def test_a_command_no_package_owns_gets_the_manual_move_offer(self):
        self.owner('echo "error: No package owns $2" >&2\nexit 1\n')
        apps, _ = self.report()
        editor = apps['editor']
        self.assertFalse(editor['aligned'])
        self.assertIs(editor['installed_by_groundwork'], True)
        self.assertIsNone(editor['found_owner'])
        self.assertEqual(editor['offer']['command'], 'omarchy pkg add editor-bin')
        text = self.run_watch('report').stdout
        self.assertIn(f"Found {self.bin / 'editor'}, owned by no package.", text)
        self.assertIn('Offer: This move is manual and is not done for you. Command: omarchy pkg add editor-bin', text)
        self.assertIn('Editor (editor): Omarchy provides omarchy/editor-bin 3.27.22-1',
                      self.run_watch('report', '--brief').stdout)

    def test_a_command_another_package_owns_is_reported_with_that_owner(self):
        self.owner('echo some-editor-git\n')
        apps, _ = self.report()
        self.assertEqual(apps['editor']['found_owner'], 'some-editor-git')
        self.assertIsNotNone(apps['editor']['offer'])

    def test_without_pacman_ownership_is_unknown_and_nothing_is_offered(self):
        apps, _ = self.report()
        self.assertIsNone(apps['editor']['offer'])
        self.assertFalse(apps['editor']['aligned'])

    def test_a_pacman_error_other_than_no_owner_offers_nothing(self):
        self.owner('echo "error: could not open database" >&2\nexit 1\n')
        apps, _ = self.report()
        self.assertIsNone(apps['editor']['offer'])

    def test_no_command_on_path_offers_nothing(self):
        self.owner('echo "error: No package owns $2" >&2\nexit 1\n')
        (self.bin / 'editor').unlink()
        apps, _ = self.report()
        self.assertIs(apps['editor']['installed_by_groundwork'], False)
        self.assertIsNone(apps['editor']['offer'])


class FallbackTests(FeedWatchFixture):
    def test_missing_database_falls_back_to_pacman_si(self):
        (self.sync / 'omarchy.db').unlink()
        executable(self.bin / 'pacman', '#!/bin/sh\n'
                   'case "$2" in\n'
                   '  omarchy/viewer-bin) printf "Repository      : omarchy\\nName            : viewer-bin\\nVersion         : 9-1\\nArchitecture    : aarch64\\n" ;;\n'
                   '  *) echo "error: package \'$2\' was not found" >&2; exit 1 ;;\n'
                   'esac\n')
        self.install_flatpak('org.example.Viewer')
        apps, report = self.report()
        self.assertEqual(apps['viewer']['providers'][0]['version'], '9-1')
        self.assertEqual(report['sources']['omarchy']['via'], 'pacman -Si')

    def test_without_database_or_pacman_packages_are_unknown(self):
        (self.sync / 'omarchy.db').unlink()
        apps, report = self.report()
        self.assertIsNone(apps['tube']['provided'])
        self.assertEqual(report['sources']['omarchy']['via'], 'unavailable')
        result = self.run_watch('report')
        self.assertIn('Tube: unknown, the package database could not be read.', result.stdout)

    def test_an_unknown_repo_in_pacman_is_unknown_not_absent(self):
        (self.sync / 'extra.db').unlink()
        executable(self.bin / 'pacman', "#!/bin/sh\necho \"error: repository 'extra' does not exist\" >&2\n"
                   "echo \"error: package '$2' was not found\" >&2\nexit 2\n")
        apps, _ = self.report()
        self.assertIsNone(apps['tube']['provided'])

    def test_online_reads_the_downloaded_feed_and_leaves_no_copy(self):
        feed = self.root / 'feed/omarchy.db'
        write_db(feed, {'tube': '0.26.0-1'})
        apps, report = self.report('--online', '--feed-url', feed.as_uri())
        self.assertEqual(apps['tube']['providers'][0]['version'], '0.26.0-1')
        self.assertTrue(report['online'])
        self.assertEqual(report['sources']['omarchy']['via'], 'downloaded')
        self.assertFalse(Path(report['sources']['omarchy']['path']).exists())

    def test_online_download_over_the_size_cap_is_refused_and_not_kept(self):
        feed = self.root / 'feed/omarchy.db'
        write_db(feed, {'tube': '0.26.0-1'}, mode='w')
        result = self.run_watch('report', extra=('--online', '--feed-url', feed.as_uri(), '--max-feed-bytes', '1024'))
        self.assertEqual(result.returncode, 1)
        self.assertIn('larger than 1024 bytes, so it was not read', result.stderr)
        self.assertEqual(result.stdout, '')

    def test_download_cap_also_applies_without_a_length_header(self):
        feed = self.root / 'feed/omarchy.db'
        feed.parent.mkdir(parents=True)
        feed.write_bytes(b'x' * 4096)

        class Response(io.BytesIO):
            headers = {}

        with tempfile.TemporaryDirectory() as directory, \
                unittest.mock.patch.object(watch.urllib.request, 'urlopen', lambda *a, **k: Response(b'x' * 4096)):
            with self.assertRaises(watch.FeedTooLarge):
                watch.download_feed('https://example.invalid/omarchy.db', directory, limit=1000)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_online_failure_exits_nonzero_with_the_url(self):
        result = self.run_watch('report', extra=('--online', '--feed-url', (self.root / 'none.db').as_uri()))
        self.assertEqual(result.returncode, 1)
        self.assertIn('Could not download', result.stderr)


class DismissTests(FeedWatchFixture):
    def setUp(self):
        super().setUp()
        executable(self.bin / 'omarchy-install-viewer')
        self.install_flatpak('org.example.Viewer')

    def test_dismiss_stores_the_routes_in_the_state_dir_only(self):
        home_before = sorted(self.home.rglob('*'))
        result = self.run_watch('dismiss', 'viewer', extra=('--state-dir', str(self.state)))
        self.assertEqual(result.returncode, 0, result.stderr)
        state = json.loads((self.state / 'feed-watch.json').read_text())
        self.assertEqual(state, {'dismissed': {'viewer': ['installer:omarchy-install-viewer',
                                                          'package:omarchy/viewer-bin']}})
        self.assertEqual(sorted(self.home.rglob('*')), home_before)
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), ['feed-watch.json'])

    def test_default_state_dir_follows_xdg_state_home(self):
        self.assertEqual(self.run_watch('dismiss', 'viewer').returncode, 0)
        self.assertTrue((self.root / 'state/groundwork/feed-watch.json').is_file())

    def test_dismissed_offer_is_quiet_in_brief_and_named_in_the_full_report(self):
        brief = self.run_watch('report', '--brief')
        self.assertIn('Viewer (viewer): Omarchy provides omarchy-install-viewer', brief.stdout)
        self.assertIn('dismiss <app>', brief.stdout)
        self.run_watch('dismiss', 'viewer')
        apps, _ = self.report()
        self.assertTrue(apps['viewer']['offer']['dismissed'])
        self.assertEqual(self.run_watch('report', '--brief').stdout, '')
        self.assertIn('undismiss viewer', self.run_watch('report').stdout)

    def test_a_route_omarchy_adds_later_is_offered_again(self):
        self.run_watch('dismiss', 'viewer')
        executable(self.bin / 'omarchy-install-viewer-pro')
        apps, _ = self.report()
        self.assertFalse(apps['viewer']['offer']['dismissed'])

    def test_a_version_bump_does_not_bring_the_offer_back(self):
        self.run_watch('dismiss', 'viewer')
        write_db(self.sync / 'omarchy.db', {'viewer-bin': '2.0.2-1'})
        apps, _ = self.report()
        self.assertTrue(apps['viewer']['offer']['dismissed'])

    def test_undismiss_restores_the_offer(self):
        self.run_watch('dismiss', 'viewer')
        result = self.run_watch('undismiss', 'viewer')
        self.assertEqual(result.returncode, 0, result.stderr)
        apps, _ = self.report()
        self.assertFalse(apps['viewer']['offer']['dismissed'])

    def test_unknown_app_is_refused(self):
        result = self.run_watch('dismiss', 'nope')
        self.assertEqual(result.returncode, 2)
        self.assertIn("No app 'nope'", result.stderr)
        self.assertFalse(self.state.exists())

    def test_nothing_to_dismiss_when_omarchy_does_not_provide_it(self):
        result = self.run_watch('dismiss', 'tube')
        self.assertEqual(result.returncode, 1)
        self.assertIn('nothing to dismiss', result.stderr)
        self.assertFalse(self.state.exists())

    def test_unreadable_state_stops_dismiss_and_only_warns_in_report(self):
        self.state.mkdir(parents=True)
        (self.state / 'feed-watch.json').write_text('{not json')
        result = self.run_watch('dismiss', 'viewer')
        self.assertEqual(result.returncode, 1)
        self.assertEqual((self.state / 'feed-watch.json').read_text(), '{not json')
        report = self.run_watch('report')
        self.assertEqual(report.returncode, 0)
        self.assertIn('Ignoring unreadable dismissals', report.stderr)
        self.assertIn('Command: omarchy-install-viewer --no-launch', report.stdout)


class TableTests(unittest.TestCase):
    def test_repo_table_is_valid_and_its_docs_exist(self):
        apps = watch.load_table(TABLE)
        self.assertTrue(apps)
        for app in apps:
            if app.get('doc'):
                self.assertTrue((REPO / app['doc']).is_file(), app['doc'])
            record = app['self_install']
            self.assertIn('needed', record)
            self.assertRegex(record.get('checked', ''), r'^\d{4}-\d{2}-\d{2}$', app['id'])
            self.assertRegex(record.get('recheck', ''), r'^\d{4}-\d{2}-\d{2}$', app['id'])
            self.assertTrue(record.get('evidence'), app['id'])

    def test_bitwarden_is_its_package_not_the_menus_generic_helper(self):
        bitwarden = {app['id']: app for app in watch.load_table(TABLE)}['bitwarden-desktop']
        self.assertEqual([c.get('package') for c in bitwarden['candidates']], ['bitwarden'])
        self.assertEqual(bitwarden['candidates'][0]['menu'], 'Install > Service > Bitwarden')
        self.assertEqual(bitwarden['probe'], {
            'flatpak': 'com.bitwarden.desktop', 'command': 'bitwarden-desktop', 'owner': 'bitwarden'})

    def test_cursor_is_the_cursor_bin_package_and_only_an_unowned_command_is_reported(self):
        cursor = {app['id']: app for app in watch.load_table(TABLE)}['cursor']
        self.assertEqual(cursor['candidates'], [{'package': 'cursor-bin', 'menu': 'Install > Editor > Cursor',
                                                 'command': 'omarchy pkg add cursor-bin'}])
        self.assertEqual(cursor['probe'], {'command': 'cursor', 'owner': 'cursor-bin'})
        self.assertNotIn('migration_id', cursor)
        self.assertIn('manual', cursor['offer'])

    def test_shellcheck_is_watched_for_a_repository_package_and_lsof_is_not(self):
        table = json.loads(TABLE.read_text())
        shellcheck = {app['id']: app for app in watch.load_table(TABLE)}['shellcheck']
        self.assertEqual({c['package'] for c in shellcheck['candidates']}, {'shellcheck'})
        self.assertEqual(shellcheck['probe'], {
            'package': 'shellcheck-bin', 'command': 'shellcheck', 'owner': 'shellcheck'})
        self.assertEqual(shellcheck['self_install']['recheck'], '2027-01-25')
        self.assertIn('0021-default-host-tools.md', shellcheck['self_install']['evidence'] + shellcheck['doc'])
        self.assertIn('lsof', table['not_watched'])
        self.assertIn('tailscale', table['not_watched'])
        self.assertIn('antigravity', table['not_watched'])
        self.assertIn('little-arms', table['not_watched'])
        self.assertIn('remmina', table['not_watched'])
        self.assertIn('rex', {app['id'] for app in table['apps']})
        self.assertNotIn('shellcheck', table['not_watched'])

    def test_migration_ids_in_the_table_exist_in_apply_layer(self):
        layer = (REPO / 'scripts/apply-layer.sh').read_text()
        for app in watch.load_table(TABLE):
            if 'migration_id' in app:
                self.assertIn(app['migration_id'], layer)

    def test_invalid_table_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'table.json'
            for value in ({'schema': 1, 'apps': [{'id': 'Bad'}]},
                          {'schema': 2, 'apps': []},
                          [],
                          {'schema': 1, 'apps': [{'id': 'a', 'name': 'A', 'groundwork_method': 'm', 'offer': 'o',
                                                  'self_install': {}, 'candidates': [{'installer': 'x', 'package': 'y'}]}]}):
                path.write_text(json.dumps(value))
                with self.assertRaises(watch.TableError):
                    watch.load_table(path)


if __name__ == '__main__':
    unittest.main()
