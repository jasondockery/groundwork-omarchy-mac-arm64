"""Detect-and-offer migrations to Omarchy's own installers (decision 0014).

These reuse the isolated installer fixture from test_install_keyd. Nothing here
runs pacman, flatpak, omarchy, or sudo on the host.
"""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from contextlib import redirect_stdout
import io
from unittest.mock import patch

import test_install_keyd as base
import test_update as update_base


REPO = base.REPO
FLATPAK_UNINSTALL = ['flatpak', '--user', 'uninstall', '--noninteractive', 'com.bitwarden.desktop']
FLATPAK_INSTALL = ['flatpak', '--user', 'install', '--noninteractive', 'flathub', 'com.bitwarden.desktop']
NATIVE_ADD = ['omarchy', 'pkg', 'add', 'bitwarden']
NATIVE_DROP = ['omarchy', 'pkg', 'drop', 'bitwarden']
PROMPT = b'Migrate Bitwarden desktop now? [y/N] '

# Answers each [y/N] prompt in turn. "EOF" sends Ctrl+D at an empty line,
# "INT" sends Ctrl+C, and "WAIT" sends nothing. PTY_STDERR_FILE sends the
# child's stderr to a file, so only stdin and stdout are the terminal.
PTY_HELPER = r"""
import json, os, pty, select, sys, time
answers = json.loads(sys.argv[1])
command = sys.argv[2:]
pid, master = pty.fork()
if pid == 0:
    if os.environ.get("PTY_STDERR_FILE"):
        os.dup2(os.open(os.environ["PTY_STDERR_FILE"], os.O_WRONLY | os.O_CREAT, 0o600), 2)
    os.execvpe(command[0], command, os.environ)
deadline = time.monotonic() + 25
output = b""
seen = 0
status = None
while True:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        os.kill(pid, 15)
        raise SystemExit(124)
    ready, _, _ = select.select([master], [], [], min(0.2, remaining))
    if ready:
        try:
            data = os.read(master, 65536)
        except OSError:
            data = b""
        output += data
        while output.count(b"[y/N] ") > seen:
            seen += 1
            answer = answers.pop(0) if answers else "EOF"
            special = {"EOF": b"\x04", "INT": b"\x03", "WAIT": b""}
            os.write(master, special.get(answer, answer.encode() + b"\n"))
    waited, candidate = os.waitpid(pid, os.WNOHANG)
    if waited == pid:
        status = candidate
        break
try:
    while True:
        data = os.read(master, 65536)
        if not data:
            break
        output += data
except OSError:
    pass
sys.stdout.buffer.write(output)
raise SystemExit(os.WEXITSTATUS(status) if os.WIFEXITED(status) else 124)
"""


class MigrationOfferTests(unittest.TestCase):
    # Same private PATH, home, and fixture stubs as the installer tests.
    setUp = base.InstallKeydTests.setUp
    calls = base.InstallKeydTests.calls
    run_apply_step = base.InstallKeydTests.run_apply_step

    BITWARDEN_STEP = '''
apply_bitwarden_step
register_choices
saved_declines=$declined_migrations
apply_bitwarden_migration_step
save_declined_migrations
if [[ $migrate_requested -eq 1 && $migration_offered -eq 0 ]]; then
  echo "No app has a migration this layer can run. Nothing was migrated."
fi
if [[ $migration_failed -eq 1 ]]; then
  echo "A migration to Omarchy's installer did not finish. The rest of setup was applied and saved. Fix the error above, then rerun." >&2
  exit 1
fi
if [[ $updating -eq 0 && $bitwarden_ready -eq 0 ]]; then
  echo "Bitwarden desktop was not installed."
fi
'''

    def run_bitwarden_step(self, *args, success=True):
        return self.run_apply_step(self.BITWARDEN_STEP, *args, success=success)

    def run_bitwarden_step_in_terminal(self, answers, *args, success=True):
        return self.run_apply_step_in_terminal(answers, self.BITWARDEN_STEP, *args, success=success)

    def run_install(self, *args, success=True):
        result = subprocess.run(['bash', str(REPO / 'install.sh'), *args],
                                env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result

    def run_update(self, success=True):
        result = subprocess.run(['python3', str(REPO / 'scripts/groundwork-update.py'), 'setup', str(REPO), '--update'],
                                env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result

    def run_in_terminal(self, answers, *args, command=None, success=True):
        command = command or ['bash', str(REPO / 'install.sh'), *args]
        result = subprocess.run([sys.executable, '-c', PTY_HELPER, json.dumps(answers), *command],
                                env=self.env, capture_output=True, timeout=30)
        self.assertEqual(result.returncode == 0, success, result.stdout.decode(errors='replace') + result.stderr.decode(errors='replace'))
        self.terminal_status = result.returncode
        return result.stdout.decode(errors='replace')

    def run_apply_step_in_terminal(self, answers, body, *args, success=True, prepare_brave=False):
        env = dict(self.env, GROUNDWORK_APPLY_SOURCE_ONLY='1')
        preamble = f'source "{REPO}/scripts/apply-layer.sh" "$@"\n'
        if prepare_brave:
            preamble += 'trap cleanup EXIT\nprepare_brave_render_sources\n'
        command = ['bash', '-c', preamble + body + '\n', 'apply-step', *args]
        lock_path = self.root / 'home/.local/state/groundwork/update.lock'
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            env['GROUNDWORK_OMARCHY_LOCK_FD'] = str(lock.fileno())
            result = subprocess.run([sys.executable, '-c', PTY_HELPER, json.dumps(answers), *command],
                                    env=env, capture_output=True, timeout=30, pass_fds=(lock.fileno(),))
        self.assertEqual(result.returncode == 0, success, result.stdout.decode(errors='replace') + result.stderr.decode(errors='replace'))
        self.terminal_status = result.returncode
        return result.stdout.decode(errors='replace')

    def reset_calls(self):
        (self.root / 'calls.jsonl').unlink(missing_ok=True)

    def saved(self):
        return json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())

    def seed_bitwarden_flatpak(self):
        (self.root / 'bitwarden-flatpak').touch()
        data = self.root / 'home/.var/app/com.bitwarden.desktop/config/Bitwarden'
        data.mkdir(parents=True)
        (data / 'data.json').write_text('{"fixture": "local Flatpak data"}\n')
        return data / 'data.json'

    def feed_has_native_bitwarden(self, align='0x10000'):
        # pacman -Si bitwarden succeeds, and omarchy pkg add installs a package
        # whose ELF files report this LOAD alignment (0x10000 loads on 16 KiB pages).
        (self.bin / 'pacman').symlink_to(self.bin / 'stub')
        self.env.update(FIXTURE_FEED='bitwarden', FIXTURE_LOAD_ALIGN=align)

    def seed_native_bitwarden_package(self):
        subprocess.run([str(self.bin / 'omarchy'), 'pkg', 'add', 'bitwarden'], env=self.env, check=True, timeout=10)
        self.reset_calls()

    def assert_not_migrated(self):
        calls = self.calls()
        self.assertNotIn(FLATPAK_UNINSTALL, calls)
        self.assertNotIn(NATIVE_ADD, calls)
        self.assertTrue((self.root / 'bitwarden-flatpak').exists())
        self.assertFalse((self.bin / 'bitwarden-desktop').exists())
        self.assertFalse((self.bin / 'bitwarden').exists())

    def assert_migrated(self, data):
        calls = self.calls()
        self.assertIn(NATIVE_ADD, calls)
        self.assertIn(FLATPAK_UNINSTALL, calls)
        # The package is in place before the Flatpak is removed.
        self.assertLess(calls.index(NATIVE_ADD), calls.index(FLATPAK_UNINSTALL))
        self.assertFalse(any(call[0] == 'flatpak' and '--delete-data' in call for call in calls))
        self.assertFalse((self.root / 'bitwarden-flatpak').exists())
        self.assertTrue((self.bin / 'bitwarden-desktop').exists())
        self.assertIn(['pacman', '-Qlq', 'bitwarden'], calls)
        self.assertLess(calls.index(['pacman', '-Qlq', 'bitwarden']), calls.index(FLATPAK_UNINSTALL))
        self.assertEqual(data.read_text(), '{"fixture": "local Flatpak data"}\n')

    # New installs.

    def test_proven_absence_installs_the_flatpak(self):
        (self.bin / 'pacman').symlink_to(self.bin / 'stub')
        result = self.run_bitwarden_step()
        self.assertIn(FLATPAK_INSTALL, self.calls())
        self.assertTrue((self.root / 'bitwarden-flatpak').exists())
        self.assertNotIn('could not be read', result.stderr)

    def test_unknown_feed_query_does_not_install_the_flatpak(self):
        (self.bin / 'pacman').symlink_to(self.bin / 'stub')
        self.env['FIXTURE_PACMAN_SI'] = 'unknown'
        result = self.run_install()
        self.assertNotIn(FLATPAK_INSTALL, self.calls())
        self.assertFalse((self.root / 'bitwarden-flatpak').exists())
        self.assertIn('pacman -Si bitwarden could not be read', result.stderr)
        self.assertIn('Bitwarden desktop was not installed.', result.stdout)
        self.assertIn(['flatpak', '--user', 'install', '--noninteractive', 'flathub', 'io.freetubeapp.FreeTube'], self.calls())

    def test_missing_repository_is_not_a_missing_package(self):
        (self.bin / 'pacman').symlink_to(self.bin / 'stub')
        self.env['FIXTURE_PACMAN_SI'] = 'missing-repo'
        result = self.run_bitwarden_step()
        self.assertNotIn(FLATPAK_INSTALL, self.calls())
        self.assertFalse((self.root / 'bitwarden-flatpak').exists())
        self.assertIn('pacman -Si bitwarden could not be read', result.stderr)

    def test_missing_pacman_does_not_install_the_flatpak(self):
        result = self.run_install()
        self.assertNotIn(FLATPAK_INSTALL, self.calls())
        self.assertFalse((self.root / 'bitwarden-flatpak').exists())
        self.assertIn('pacman -Si bitwarden could not be read', result.stderr)
        self.assertTrue((self.root / 'freetube-flatpak').exists())

    def test_new_install_uses_omarchy_package_when_the_feed_has_it(self):
        self.feed_has_native_bitwarden()
        result = self.run_install()
        calls = self.calls()
        self.assertIn(['pacman', '-Si', 'bitwarden'], calls)
        self.assertIn(NATIVE_ADD, calls)
        self.assertNotIn(FLATPAK_INSTALL, calls)
        self.assertFalse((self.root / 'bitwarden-flatpak').exists())
        self.assertIn(['flatpak', '--user', 'install', '--noninteractive', 'flathub', 'io.freetubeapp.FreeTube'], calls)
        self.assertNotIn('Migrate', result.stdout)

    def test_package_without_its_command_is_dropped_and_the_flatpak_stays_absent(self):
        self.feed_has_native_bitwarden()
        self.env['FIXTURE_BITWARDEN_NO_COMMAND'] = '1'
        result = self.run_bitwarden_step()
        calls = self.calls()
        self.assertIn(NATIVE_ADD, calls)
        self.assertIn(NATIVE_DROP, calls)
        self.assertNotIn(FLATPAK_INSTALL, calls)
        self.assertFalse((self.root / 'pacman-installed/bitwarden').exists())
        self.assertFalse((self.root / 'bitwarden-flatpak').exists())
        self.assertIn('Bitwarden desktop was not installed', result.stderr)
        self.assertIn('Bitwarden desktop was not installed.', result.stdout)
        # The package was just refused, so this run does not offer it back.
        self.assertNotIn('Bitwarden desktop is installed as', result.stdout)
        self.assertNotIn(FLATPAK_UNINSTALL, calls)

    def test_package_without_elf_files_is_dropped_and_the_flatpak_stays_absent(self):
        self.feed_has_native_bitwarden()
        self.env['FIXTURE_BITWARDEN_NO_ELF'] = '1'
        result = self.run_bitwarden_step()
        self.assertIn(NATIVE_DROP, self.calls())
        self.assertNotIn(FLATPAK_INSTALL, self.calls())
        self.assertFalse((self.root / 'bitwarden-flatpak').exists())
        self.assertIn('installed no ELF file', result.stderr)
        self.assertIn('Bitwarden desktop was not installed', result.stderr)

    def test_failed_package_add_leaves_the_flatpak_absent(self):
        self.feed_has_native_bitwarden()
        self.env['FIXTURE_BITWARDEN_ADD_STATUS'] = '1'
        result = self.run_bitwarden_step()
        self.assertIn(NATIVE_ADD, self.calls())
        self.assertNotIn(NATIVE_DROP, self.calls())
        self.assertNotIn(FLATPAK_INSTALL, self.calls())
        self.assertFalse((self.root / 'bitwarden-flatpak').exists())
        self.assertIn('Bitwarden desktop was not installed', result.stderr)
        self.assertNotIn('Bitwarden desktop is installed as', result.stdout)

    def test_misaligned_package_is_dropped_and_the_flatpak_stays_absent(self):
        self.feed_has_native_bitwarden(align='0x800')
        result = self.run_bitwarden_step()
        calls = self.calls()
        self.assertIn(['pacman', '-Qlq', 'bitwarden'], calls)
        self.assertIn(NATIVE_DROP, calls)
        self.assertNotIn(FLATPAK_INSTALL, calls)
        self.assertIn('is not aligned for', result.stderr)
        self.assertIn('Bitwarden desktop was not installed', result.stderr)
        self.assertFalse((self.bin / 'bitwarden-desktop').exists())
        self.assertFalse((self.root / 'bitwarden-flatpak').exists())

    def test_no_native_package_keeps_the_flatpak_and_offers_nothing(self):
        (self.bin / 'pacman').symlink_to(self.bin / 'stub')
        data = self.seed_bitwarden_flatpak()
        result = self.run_bitwarden_step('--migrate-to-omarchy-installers')
        self.assert_not_migrated()
        self.assertNotIn(FLATPAK_INSTALL, self.calls())
        self.assertNotIn('Bitwarden desktop is installed as', result.stdout)
        self.assertIn('Nothing was migrated.', result.stdout)
        self.assertNotIn('declined_migrations', self.saved())
        self.assertTrue(data.exists())

    def test_existing_native_bitwarden_is_reused_without_an_offer(self):
        self.feed_has_native_bitwarden()
        (self.bin / 'bitwarden-desktop').symlink_to(self.bin / 'stub')
        result = self.run_bitwarden_step()
        self.assertNotIn(NATIVE_ADD, self.calls())
        self.assertNotIn(FLATPAK_INSTALL, self.calls())
        self.assertNotIn('Bitwarden desktop is installed as', result.stdout)

    # Detected Flatpak, no consent.

    def test_without_a_terminal_setup_prints_one_notice_and_changes_nothing(self):
        self.feed_has_native_bitwarden()
        self.seed_bitwarden_flatpak()
        result = self.run_bitwarden_step()
        self.assert_not_migrated()
        notices = [line for line in result.stdout.splitlines() if line.startswith('Bitwarden desktop is installed as')]
        self.assertEqual(len(notices), 1, result.stdout)
        self.assertIn('the user Flatpak com.bitwarden.desktop', notices[0])
        self.assertIn("Omarchy's preferred method is Omarchy's bitwarden package (migration bitwarden-flatpak)", notices[0])
        self.assertIn('./install.sh --migrate-to-omarchy-installers', notices[0])
        self.assertNotIn('declined_migrations', self.saved())
        self.assertNotIn(['flatpak', '--user', 'update', '--noninteractive', 'com.bitwarden.desktop'], self.calls())

    def test_update_in_a_terminal_only_reports_and_needs_no_sudo(self):
        self.feed_has_native_bitwarden()
        self.seed_bitwarden_flatpak()
        self.run_install('--without-keyd', '--without-screen-sharing')
        self.reset_calls()
        self.env['FIXTURE_SUDO_CACHED'] = '0'
        output = self.run_in_terminal(
            ['y'], command=['python3', str(REPO / 'scripts/groundwork-update.py'), 'setup', str(REPO), '--update'])
        self.assertNotIn('[y/N]', output)
        self.assertIn('Bitwarden desktop is installed as the user Flatpak', output)
        self.assertIn('sudo was not used', output)
        self.assertFalse(any(call[0] == 'sudo' for call in self.calls()))
        self.assertNotIn(['flatpak', '--user', 'update', '--noninteractive', 'com.bitwarden.desktop'], self.calls())
        self.assert_not_migrated()

    def test_update_records_printed_migration_notice_only_when_printed_and_not_symlink(self):
        self.feed_has_native_bitwarden()
        self.seed_bitwarden_flatpak()
        self.run_install('--without-keyd', '--without-screen-sharing')

        notices_file = self.root / 'migration-notices.txt'
        notices_file.touch()
        env = dict(self.env, GROUNDWORK_MIGRATION_NOTICES_FILE=str(notices_file))
        result = subprocess.run(['python3', str(REPO / 'scripts/groundwork-update.py'), 'setup', str(REPO), '--update'],
                                env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Bitwarden desktop is installed as the user Flatpak com.bitwarden.desktop', result.stdout)
        self.assertIn('./install.sh --migrate-to-omarchy-installers', result.stdout)
        self.assertEqual(notices_file.read_text().splitlines(), ['bitwarden-flatpak'])

        # A symlink at GROUNDWORK_MIGRATION_NOTICES_FILE is never written through.
        target = self.root / 'symlink-target.txt'
        target.write_text('untouched\n')
        link = self.root / 'migration-notices-link.txt'
        link.symlink_to(target)
        env_link = dict(self.env, GROUNDWORK_MIGRATION_NOTICES_FILE=str(link))
        result_link = subprocess.run(['python3', str(REPO / 'scripts/groundwork-update.py'), 'setup', str(REPO), '--update'],
                                     env=env_link, capture_output=True, text=True, timeout=20)
        self.assertEqual(result_link.returncode, 0, result_link.stdout + result_link.stderr)
        self.assertEqual(target.read_text(), 'untouched\n')

        # A declined migration stays quiet during --update and records nothing.
        self.run_in_terminal(['n'])
        notices_file.write_text('')
        declined = subprocess.run(['python3', str(REPO / 'scripts/groundwork-update.py'), 'setup', str(REPO), '--update'],
                                  env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(declined.returncode, 0, declined.stdout + declined.stderr)
        self.assertNotIn('Bitwarden desktop is installed as', declined.stdout)
        self.assertEqual(notices_file.read_text(), '')

    def test_update_rejects_the_migration_flag(self):
        result = subprocess.run(['python3', str(REPO / 'scripts/groundwork-update.py'), 'setup', str(REPO),
                                 '--update', '--migrate-to-omarchy-installers'],
                                env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 64, result.stdout + result.stderr)
        self.assertEqual(self.calls(), [])
        direct = subprocess.run(['bash', str(REPO / 'scripts/apply-layer.sh'), '--update', '--migrate-to-omarchy-installers'],
                                env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(direct.returncode, 64, direct.stdout + direct.stderr)

    # Interactive setup.

    def test_interactive_decline_is_saved_and_not_asked_again(self):
        self.feed_has_native_bitwarden()
        data = self.seed_bitwarden_flatpak()
        output = self.run_bitwarden_step_in_terminal(['n'])
        self.assertEqual(output.count('[y/N]'), 1, output)
        self.assertIn('Setup will not ask again', output)
        self.assertIn('flatpak --user uninstall com.bitwarden.desktop', output)
        self.assert_not_migrated()
        self.assertEqual(self.saved()['declined_migrations'], ['bitwarden-flatpak'])
        self.reset_calls()
        output = self.run_bitwarden_step_in_terminal(['y'])
        self.assertNotIn('[y/N]', output)
        self.assertIn('stays on the user Flatpak com.bitwarden.desktop, as you chose', output)
        self.assert_not_migrated()
        self.assertEqual(self.saved()['declined_migrations'], ['bitwarden-flatpak'])
        # Routine updates stay silent about a declined offer.
        self.reset_calls()
        update = self.run_bitwarden_step('--update')
        self.assertNotIn('Bitwarden desktop', update.stdout)
        self.assertNotIn('Flatpak update', update.stdout)
        self.assertNotIn(['flatpak', '--user', 'update', '--noninteractive', 'com.bitwarden.desktop'], self.calls())
        self.assertEqual(self.saved()['declined_migrations'], ['bitwarden-flatpak'])
        self.assertTrue(data.exists())

    def test_enter_takes_the_default_no(self):
        self.feed_has_native_bitwarden()
        self.seed_bitwarden_flatpak()
        self.run_bitwarden_step_in_terminal([''])
        self.assert_not_migrated()
        self.assertEqual(self.saved()['declined_migrations'], ['bitwarden-flatpak'])

    def test_end_of_input_keeps_the_app_and_is_not_remembered(self):
        self.feed_has_native_bitwarden()
        self.seed_bitwarden_flatpak()
        output = self.run_bitwarden_step_in_terminal(['EOF'])
        self.assertIn('Setup asks again next time', output)
        self.assert_not_migrated()
        self.assertNotIn('declined_migrations', self.saved())

    def test_interrupt_at_the_prompt_stops_without_migrating_or_remembering(self):
        self.feed_has_native_bitwarden()
        self.seed_bitwarden_flatpak()
        # A first setup: its choices and update commands are saved before the prompt.
        output = self.run_in_terminal(['INT'], '--without-keyd', success=False)
        self.assertEqual(self.terminal_status, 130, output)
        self.assertIn('[y/N]', output)
        self.assertIn('Update cancelled', output)
        self.assert_not_migrated()
        self.assertNotIn('declined_migrations', self.saved())
        self.assertFalse(self.saved()['keyd'])
        self.assertTrue((self.root / 'home/.local/bin/groundwork-update').exists())

    def test_unanswered_prompt_times_out_and_keeps_choices(self):
        self.feed_has_native_bitwarden()
        self.seed_bitwarden_flatpak()
        self.env['GROUNDWORK_MIGRATION_PROMPT_SECONDS'] = '1'
        output = self.run_bitwarden_step_in_terminal(['WAIT'], '--without-screen-sharing')
        self.assertIn('No answer within 1 seconds', output)
        self.assertIn('(migration bitwarden-flatpak). To migrate, run:', output)
        self.assert_not_migrated()
        self.assertNotIn('declined_migrations', self.saved())
        self.assertFalse(self.saved()['screen_sharing'])

    def test_too_little_time_left_skips_the_prompt(self):
        self.feed_has_native_bitwarden()
        self.seed_bitwarden_flatpak()
        # Under 300 seconds of the apply deadline left: report instead of asking.
        self.env['GROUNDWORK_TEST_APPLY_DEADLINE_SECONDS'] = '250'
        output = self.run_bitwarden_step_in_terminal(['y'])
        self.assertNotIn('[y/N]', output)
        self.assertIn('Too little of this setup run is left', output)
        self.assertIn('(migration bitwarden-flatpak)', output)
        self.assert_not_migrated()
        self.assertNotIn('declined_migrations', self.saved())

    def test_enough_time_left_still_prompts(self):
        self.feed_has_native_bitwarden()
        self.seed_bitwarden_flatpak()
        self.env['GROUNDWORK_TEST_APPLY_DEADLINE_SECONDS'] = '600'
        output = self.run_bitwarden_step_in_terminal(['n'])
        self.assertIn('[y/N]', output)
        self.assertEqual(self.saved()['declined_migrations'], ['bitwarden-flatpak'])

    def test_prompt_needs_stderr_on_the_terminal_too(self):
        self.feed_has_native_bitwarden()
        self.seed_bitwarden_flatpak()
        self.env['PTY_STDERR_FILE'] = str(self.root / 'stderr.log')
        output = self.run_bitwarden_step_in_terminal(['y'])
        self.assertNotIn('[y/N]', output)
        self.assertIn('(migration bitwarden-flatpak)', output)
        self.assert_not_migrated()

    def test_invalid_answer_is_asked_again(self):
        self.feed_has_native_bitwarden()
        self.seed_bitwarden_flatpak()
        output = self.run_bitwarden_step_in_terminal(['maybe', 'n'])
        self.assertEqual(output.count('[y/N]'), 2, output)
        self.assertIn('Answer y or n.', output)
        self.assert_not_migrated()

    def test_interactive_yes_installs_the_package_then_removes_the_flatpak(self):
        self.feed_has_native_bitwarden()
        data = self.seed_bitwarden_flatpak()
        output = self.run_in_terminal(['y'])
        self.assertIn('Bitwarden now uses Omarchy\'s bitwarden package. Sign in again', output)
        self.assert_migrated(data)
        self.assertNotIn('declined_migrations', self.saved())
        # Nothing is offered once only the package remains.
        self.reset_calls()
        output = self.run_in_terminal(['y'])
        self.assertNotIn('[y/N]', output)
        self.assertNotIn(FLATPAK_UNINSTALL, self.calls())
        self.assertNotIn(FLATPAK_INSTALL, self.calls())

    def test_package_and_flatpak_both_present_removes_only_the_flatpak(self):
        self.feed_has_native_bitwarden()
        data = self.seed_bitwarden_flatpak()
        self.seed_native_bitwarden_package()
        self.run_bitwarden_step('--migrate-to-omarchy-installers')
        self.assertNotIn(NATIVE_ADD, self.calls())
        self.assertIn(FLATPAK_UNINSTALL, self.calls())
        self.assertFalse((self.root / 'bitwarden-flatpak').exists())
        self.assertTrue(data.exists())

    def test_user_wrapper_is_not_the_package(self):
        self.feed_has_native_bitwarden()
        self.seed_bitwarden_flatpak()
        for name in ('bitwarden-desktop', 'bitwarden'):
            with self.subTest(command=name):
                self.reset_calls()
                wrapper = self.root / 'home/.local/bin' / name
                wrapper.parent.mkdir(parents=True, exist_ok=True)
                wrapper.write_text('#!/bin/sh\nexec flatpak run com.bitwarden.desktop "$@"\n')
                wrapper.chmod(0o755)
                try:
                    result = self.run_bitwarden_step('--migrate-to-omarchy-installers', success=False)
                    self.assertIn(f'{wrapper} is not from Omarchy\'s bitwarden package', result.stderr)
                    self.assertNotIn(FLATPAK_UNINSTALL, self.calls())
                    self.assertNotIn(NATIVE_ADD, self.calls())
                    self.assertTrue((self.root / 'bitwarden-flatpak').exists())
                    self.assertTrue(wrapper.exists())
                finally:
                    wrapper.unlink()

    def test_misaligned_package_keeps_the_flatpak_and_drops_only_what_it_added(self):
        self.feed_has_native_bitwarden(align='0x800')
        self.seed_bitwarden_flatpak()
        result = self.run_bitwarden_step('--migrate-to-omarchy-installers', success=False)
        self.assertIn(NATIVE_ADD, self.calls())
        self.assertIn(NATIVE_DROP, self.calls())
        self.assertNotIn(FLATPAK_UNINSTALL, self.calls())
        self.assertTrue((self.root / 'bitwarden-flatpak').exists())
        self.assertIn('the Bitwarden Flatpak was kept unchanged', result.stderr)
        self.assertIn('is not aligned for', result.stderr)

    def rejected(self):
        path = self.root / 'home/.local/state/groundwork/bitwarden-rejected.json'
        return sorted({version for versions in json.loads(path.read_text()).values() for version in versions}) \
            if path.exists() else []

    def test_rejected_version_is_not_offered_retried_or_asked_sudo_for_until_the_feed_changes(self):
        self.feed_has_native_bitwarden(align='0x800')
        result = self.run_install('--without-keyd', '--without-screen-sharing')
        self.assertIn('Remembered bitwarden 2026.10.1-1 as unusable here', result.stderr)
        self.assertIn('Bitwarden desktop was not installed', result.stderr)
        self.assertEqual(self.rejected(), ['2026.10.1-1'])
        self.assertFalse((self.root / 'bitwarden-flatpak').exists())
        self.assertNotIn(FLATPAK_INSTALL, self.calls())
        # The refused version stays quiet: no notice, no package retry, no Flatpak.
        self.reset_calls()
        self.env['FIXTURE_SUDO_CACHED'] = '0'
        result = self.run_update()
        self.assertNotIn('Bitwarden desktop is installed as', result.stdout)
        self.assertNotIn('Bitwarden desktop was not installed', result.stdout + result.stderr)
        self.assertNotIn(NATIVE_ADD, self.calls())
        self.assertNotIn(FLATPAK_INSTALL, self.calls())
        self.assertIn('sudo was not used', result.stdout)
        # A new feed version is installed as the package, still without the Flatpak.
        self.env['FIXTURE_FEED_VERSION'] = '2026.11.1-1'
        self.env['FIXTURE_LOAD_ALIGN'] = '0x10000'
        self.env['FIXTURE_SUDO_CACHED'] = '1'
        self.reset_calls()
        result = self.run_update()
        self.assertIn(NATIVE_ADD, self.calls())
        self.assertNotIn(FLATPAK_INSTALL, self.calls())
        self.assertNotIn('(migration bitwarden-flatpak)', result.stdout)
        self.assertTrue((self.bin / 'bitwarden-desktop').exists())

    def test_rejected_preinstalled_package_stops_the_offer(self):
        self.feed_has_native_bitwarden(align='0x800')
        self.seed_bitwarden_flatpak()
        self.seed_native_bitwarden_package()
        self.run_bitwarden_step('--migrate-to-omarchy-installers', success=False)
        self.assertEqual(self.rejected(), ['2026.10.1-1'])
        self.assertTrue((self.root / 'pacman-installed/bitwarden').exists())
        self.reset_calls()
        result = self.run_bitwarden_step('--migrate-to-omarchy-installers')
        self.assertIn('Nothing was migrated.', result.stdout)
        self.assertNotIn('Bitwarden desktop is installed as', result.stdout)
        self.assertNotIn(FLATPAK_UNINSTALL, self.calls())

    def test_failed_package_add_is_not_remembered(self):
        self.feed_has_native_bitwarden()
        self.env['FIXTURE_BITWARDEN_ADD_STATUS'] = '1'
        self.run_bitwarden_step()
        self.assertEqual(self.rejected(), [])

    def test_command_owned_by_another_package_is_not_the_package(self):
        self.feed_has_native_bitwarden()
        self.seed_bitwarden_flatpak()
        self.seed_native_bitwarden_package()
        owned = self.root / 'pacman-owned'
        owned.write_text(owned.read_text().replace(' bitwarden\n', ' bitwarden-launcher\n'))
        result = self.run_bitwarden_step('--migrate-to-omarchy-installers', success=False)
        self.assertIn("is not from Omarchy's bitwarden package", result.stderr)
        self.assertNotIn(FLATPAK_UNINSTALL, self.calls())
        self.assertTrue((self.root / 'bitwarden-flatpak').exists())

    def test_misaligned_preinstalled_package_is_not_dropped(self):
        self.feed_has_native_bitwarden(align='0x800')
        self.seed_bitwarden_flatpak()
        self.seed_native_bitwarden_package()
        self.run_bitwarden_step('--migrate-to-omarchy-installers', success=False)
        self.assertNotIn(NATIVE_ADD, self.calls())
        self.assertNotIn(NATIVE_DROP, self.calls())
        self.assertNotIn(FLATPAK_UNINSTALL, self.calls())
        self.assertTrue((self.root / 'pacman-installed/bitwarden').exists())

    # Explicit flag.

    def test_flag_migrates_without_a_terminal_and_clears_a_saved_decline(self):
        self.feed_has_native_bitwarden()
        data = self.seed_bitwarden_flatpak()
        self.run_bitwarden_step_in_terminal(['n'])
        self.assertEqual(self.saved()['declined_migrations'], ['bitwarden-flatpak'])
        self.reset_calls()
        result = self.run_bitwarden_step('--migrate-to-omarchy-installers')
        self.assertIn('Migrating Bitwarden desktop', result.stdout)
        self.assert_migrated(data)
        self.assertNotIn('declined_migrations', self.saved())

    def test_flag_with_nothing_to_migrate_leaves_cursor_alone(self):
        self.feed_has_native_bitwarden()
        (self.bin / 'bitwarden-desktop').symlink_to(self.bin / 'stub')
        result = self.run_bitwarden_step('--migrate-to-omarchy-installers')
        self.assertIn('Nothing was migrated.', result.stdout)
        calls = self.calls()
        self.assertFalse(any(call[0] in ('cursor', 'omarchy-install-cursor') for call in calls))
        self.assertFalse(any('cursor-bin' in call and call[:2] != ['pacman', '-Si'] for call in calls))
        self.assertNotIn(FLATPAK_UNINSTALL, calls)

    # Failed migrations keep the Flatpak, still save setup, and exit nonzero.

    def test_running_flatpak_is_not_migrated(self):
        self.feed_has_native_bitwarden()
        self.seed_bitwarden_flatpak()
        self.env['FIXTURE_FLATPAK_RUNNING'] = 'io.freetubeapp.FreeTube\ncom.bitwarden.desktop'
        result = self.run_bitwarden_step('--migrate-to-omarchy-installers', success=False)
        self.assertIn('Quit Bitwarden', result.stderr)
        self.assert_not_migrated()
        self.assertIn('rest of setup was applied and saved', result.stderr)
        self.assertTrue((self.root / 'home/.local/bin/groundwork-update').exists())

    def test_package_failure_keeps_the_flatpak(self):
        self.feed_has_native_bitwarden()
        self.env['FIXTURE_BITWARDEN_ADD_STATUS'] = '1'
        self.seed_bitwarden_flatpak()
        result = self.run_install('--migrate-to-omarchy-installers', success=False)
        self.assertIn(NATIVE_ADD, self.calls())
        self.assertNotIn(FLATPAK_UNINSTALL, self.calls())
        self.assertTrue((self.root / 'bitwarden-flatpak').exists())
        self.assertIn('the Bitwarden Flatpak was kept unchanged', result.stderr)
        self.assertTrue(any(call[0] == 'stow' for call in self.calls()))
        self.assertTrue(self.saved()['keyd'])

    def test_flatpak_ps_failure_refuses_the_migration(self):
        self.feed_has_native_bitwarden()
        self.seed_bitwarden_flatpak()
        self.env['FIXTURE_FLATPAK_PS_STATUS'] = '1'
        result = self.run_bitwarden_step('--migrate-to-omarchy-installers', success=False)
        self.assertIn('flatpak ps failed', result.stderr)
        self.assert_not_migrated()

    def test_uninstall_failure_names_the_command_to_finish(self):
        self.feed_has_native_bitwarden()
        self.seed_bitwarden_flatpak()
        self.env['FIXTURE_FLATPAK_UNINSTALL_STATUS'] = '1'
        result = self.run_bitwarden_step('--migrate-to-omarchy-installers', success=False)
        self.assertIn('Finish with: flatpak --user uninstall com.bitwarden.desktop', result.stderr)
        self.assertTrue((self.root / 'bitwarden-flatpak').exists())

    # Privilege on routine updates.

    def test_update_installs_a_missing_package_with_sudo_only_then(self):
        self.feed_has_native_bitwarden()
        self.run_install('--without-keyd', '--without-screen-sharing')
        self.reset_calls()
        self.env['FIXTURE_SUDO_CACHED'] = '0'
        result = self.run_update()
        self.assertIn('sudo was not used', result.stdout)
        self.assertNotIn(NATIVE_ADD, self.calls())
        # The package was removed outside setup.
        subprocess.run([str(self.bin / 'omarchy'), 'pkg', 'drop', 'bitwarden'], env=self.env, check=True, timeout=10)
        self.assertFalse((self.bin / 'bitwarden-desktop').exists())
        self.reset_calls()
        self.env['FIXTURE_SUDO_CACHED'] = '1'
        result = self.run_update()
        self.assertNotIn('sudo was not used', result.stdout)
        self.assertIn(NATIVE_ADD, self.calls())


class CursorNoticeTests(unittest.TestCase):
    setUp = base.InstallKeydTests.setUp
    calls = base.InstallKeydTests.calls
    run_install = MigrationOfferTests.run_install
    run_apply_step = base.InstallKeydTests.run_apply_step

    def run_cursor_notice_step(self, *args, success=True):
        return self.run_apply_step('apply_cursor_notice_step', *args, success=success, skip_prefs=True)

    def feed(self, owned):
        (self.bin / 'pacman').symlink_to(self.bin / 'stub')
        self.env['FIXTURE_FEED'] = 'cursor-bin'
        if owned:
            (self.root / 'pacman-owned').write_text(str(self.bin / 'cursor') + ' cursor-bin\n')

    def assert_cursor_untouched(self):
        calls = self.calls()
        self.assertFalse(any('cursor-bin' in call and call[:2] != ['pacman', '-Si'] for call in calls))
        self.assertFalse(any(call[0] in ('cursor', 'omarchy-install-cursor') for call in calls))
        self.assertTrue((self.bin / 'cursor').is_symlink())

    def test_package_owned_cursor_gets_no_notice(self):
        self.feed(owned=True)
        result = self.run_cursor_notice_step('--migrate-to-omarchy-installers')
        self.assertIn(['pacman', '-Qo', str(self.bin / 'cursor')], self.calls())
        self.assertNotIn('Cursor is installed as', result.stdout)
        self.assert_cursor_untouched()

    def test_unowned_cursor_gets_a_manual_notice_only(self):
        self.feed(owned=False)
        for args in ((), ('--migrate-to-omarchy-installers',)):
            with self.subTest(args=args):
                (self.root / 'calls.jsonl').unlink(missing_ok=True)
                result = self.run_install(*args)
                notices = [line for line in result.stdout.splitlines() if line.startswith('Cursor is installed as')]
                self.assertEqual(len(notices), 1, result.stdout)
                self.assertIn(f'{self.bin / "cursor"}, which no pacman package owns', notices[0])
                self.assertIn('the cursor-bin package (omarchy pkg add cursor-bin)', notices[0])
                self.assertIn('manual', notices[0])
                self.assertIn('docs/apps.md', notices[0])
                self.assert_cursor_untouched()

    def test_older_omarchy_installer_or_no_feed_package_gets_no_notice(self):
        self.feed(owned=False)
        for case in ('installer', 'feed'):
            with self.subTest(case=case):
                (self.root / 'calls.jsonl').unlink(missing_ok=True)
                if case == 'installer':
                    (self.bin / 'omarchy-install-cursor').symlink_to(self.bin / 'stub')
                else:
                    (self.bin / 'omarchy-install-cursor').unlink()
                    self.env['FIXTURE_FEED'] = ''
                result = self.run_cursor_notice_step()
                self.assertNotIn('Cursor is installed as', result.stdout)
                self.assert_cursor_untouched()


class UpdateAllBitwardenSummaryTests(unittest.TestCase):
    # The update-all fixture: real local Git, mocked machine-owner commands.
    setUp = update_base.UpdateTests.setUp
    command = update_base.UpdateTests.command
    git = update_base.UpdateTests.git
    commit = update_base.UpdateTests.commit
    run_command = update_base.UpdateTests.run_command

    def update_all(self, owner, command='bitwarden-desktop'):
        """update-all without a Bitwarden Flatpak. owner: who pacman says owns the command, or None.

        The feed has no bitwarden package: pacman -Si fails with "was not found"
        and without "does not exist". A generic pacman failure is not absence.
        """
        updater = update_base.updater
        previous = self.run_command

        def without_bitwarden_flatpak(args, **kwargs):
            if args[:3] == ['flatpak', '--user', 'list']:
                self.machine_calls.append(args)
                return 'io.freetubeapp.FreeTube'
            if args == ['pacman', '-Qoq', '/fixture/' + command]:
                self.machine_calls.append(args)
                if owner is None:
                    raise updater.UpdateError('pacman failed (exit 1).')
                return owner
            if args[:2] == ['pacman', '-Si'] and 'bitwarden' in args:
                self.machine_calls.append(args)
                raise updater.UpdateError("pacman failed (exit 1).\nerror: package 'bitwarden' was not found")
            return previous(args, **kwargs)

        which = lambda name: None if name in ('bitwarden-desktop', 'bitwarden') and name != command else '/fixture/' + name
        with patch.object(updater, 'run', side_effect=without_bitwarden_flatpak), \
                patch.object(updater.shutil, 'which', side_effect=which), redirect_stdout(io.StringIO()):
            updater.update('all')
        receipt = json.loads((self.state / 'update-all-last-success.json').read_text())
        self.assertNotIn(['flatpak', '--user', 'update', '--noninteractive', 'com.bitwarden.desktop'], self.machine_calls)
        return receipt['completed']

    def test_native_bitwarden_is_not_reported_as_a_skipped_flatpak(self):
        self.assertNotIn('Bitwarden user Flatpak not installed; skipped', self.update_all(owner='bitwarden'))
        self.assertIn(['pacman', '-Qoq', '/fixture/bitwarden-desktop'], self.machine_calls)

    def test_a_command_the_package_does_not_own_is_still_reported(self):
        for owner in (None, 'bitwarden-launcher'):
            with self.subTest(owner=owner):
                self.assertIn('Bitwarden user Flatpak not installed; skipped', self.update_all(owner=owner))

    def test_a_feed_that_has_bitwarden_does_not_update_the_installed_flatpak(self):
        """Protects: update-all leaves the user Flatpak alone once the feed has bitwarden."""
        updater = update_base.updater
        previous = self.run_command

        def with_feed(args, **kwargs):
            if args[:2] == ['pacman', '-Si'] and 'bitwarden' in args:
                self.machine_calls.append(args)
                return 'Repository      : omarchy\nName            : bitwarden\nVersion         : 2026.10.4-1\n'
            return previous(args, **kwargs)

        with patch.object(updater, 'run', side_effect=with_feed), redirect_stdout(io.StringIO()):
            updater.update('all')
        receipt = json.loads((self.state / 'update-all-last-success.json').read_text())
        self.assertNotIn(['flatpak', '--user', 'update', '--noninteractive', 'com.bitwarden.desktop'], self.machine_calls)
        self.assertNotIn('Bitwarden user Flatpak update command completed', receipt['completed'])
        self.assertIn(['flatpak', '--user', 'update', '--noninteractive', 'io.freetubeapp.FreeTube'], self.machine_calls)
        self.assertIn('FreeTube user Flatpak update command completed', receipt['completed'])

    def test_a_translated_sync_label_still_counts_as_a_feed_package(self):
        """Protects: a Version label that is not English is not a missing package."""
        updater = update_base.updater
        previous = self.run_command
        seen = []

        def translated(args, **kwargs):
            if args[:2] == ['pacman', '-Si'] and 'bitwarden' in args:
                self.machine_calls.append(args)
                seen.append(kwargs.get('extra_env'))
                return 'Repositorio      : omarchy\nNombre            : bitwarden\nVersión         : 2026.10.4-1\n'
            return previous(args, **kwargs)

        with patch.object(updater, 'run', side_effect=translated), redirect_stdout(io.StringIO()):
            updater.update('all')
        receipt = json.loads((self.state / 'update-all-last-success.json').read_text())
        self.assertEqual(seen, [{'LC_ALL': 'C'}])
        self.assertNotIn(['flatpak', '--user', 'update', '--noninteractive', 'com.bitwarden.desktop'],
                         self.machine_calls)
        self.assertNotIn('Bitwarden user Flatpak update command completed', receipt['completed'])
        self.assertIn('FreeTube user Flatpak update command completed', receipt['completed'])

    def test_a_rejected_version_is_read_in_the_c_locale(self):
        """Protects: a translated sync database still matches bitwarden-rejected.json."""
        updater = update_base.updater
        page = '4096'
        path = self.state / 'bitwarden-rejected.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({page: ['2026.10.4-1']}) + '\n')

        def sync(args, **kwargs):
            if args == ['pacman', '-Q', 'bitwarden']:
                raise updater.UpdateError('pacman failed (exit 1).')
            if args[:2] == ['pacman', '-Si'] and 'bitwarden' in args:
                if (kwargs.get('extra_env') or {}).get('LC_ALL') == 'C':
                    return 'Version         : 2026.10.4-1'
                return 'Versión         : 2026.10.4-1'
            raise AssertionError(args)

        with patch.object(updater, 'run', side_effect=sync):
            self.assertEqual(updater.main(['bitwarden-rejected']), 0)

    def test_native_package_does_not_update_a_leftover_flatpak(self):
        """Protects: a migrated host does not record a Bitwarden Flatpak update."""
        updater = update_base.updater
        previous = self.run_command

        def owned(args, **kwargs):
            if args == ['pacman', '-Qoq', '/fixture/bitwarden-desktop']:
                self.machine_calls.append(args)
                return 'bitwarden'
            return previous(args, **kwargs)

        which = lambda name: None if name == 'bitwarden' else '/fixture/' + name
        with patch.object(updater, 'run', side_effect=owned), \
                patch.object(updater.shutil, 'which', side_effect=which), redirect_stdout(io.StringIO()):
            updater.update('all')
        receipt = json.loads((self.state / 'update-all-last-success.json').read_text())
        self.assertNotIn(['flatpak', '--user', 'update', '--noninteractive', 'com.bitwarden.desktop'], self.machine_calls)
        self.assertNotIn(['pacman', '-Si', 'bitwarden'], self.machine_calls)
        self.assertNotIn('Bitwarden user Flatpak update command completed', receipt['completed'])
        self.assertNotIn('Bitwarden user Flatpak not installed; skipped', receipt['completed'])
        self.assertIn('FreeTube user Flatpak update command completed', receipt['completed'])

    def test_proven_absence_updates_the_installed_flatpak(self):
        """Protects: update-all still updates the user Flatpak when pacman says bitwarden is absent."""
        updater = update_base.updater
        previous = self.run_command

        def absent(args, **kwargs):
            if args[:2] == ['pacman', '-Si'] and 'bitwarden' in args:
                self.machine_calls.append(args)
                raise updater.UpdateError("pacman failed (exit 1).\nerror: package 'bitwarden' was not found")
            return previous(args, **kwargs)

        with patch.object(updater, 'run', side_effect=absent), redirect_stdout(io.StringIO()):
            updater.update('all')
        receipt = json.loads((self.state / 'update-all-last-success.json').read_text())
        self.assertIn(['flatpak', '--user', 'update', '--noninteractive', 'com.bitwarden.desktop'], self.machine_calls)
        self.assertIn('Bitwarden user Flatpak update command completed', receipt['completed'])
        self.assertIn('FreeTube user Flatpak update command completed', receipt['completed'])

    def test_an_unknown_repo_does_not_update_the_installed_flatpak(self):
        """Protects: "was not found" plus "does not exist" is unknown, not absence."""
        updater = update_base.updater
        previous = self.run_command

        def missing_repo(args, **kwargs):
            if args[:2] == ['pacman', '-Si'] and 'bitwarden' in args:
                self.machine_calls.append(args)
                raise updater.UpdateError(
                    "pacman failed (exit 1).\nerror: repository 'omarchy' does not exist\n"
                    "error: package 'bitwarden' was not found")
            return previous(args, **kwargs)

        with patch.object(updater, 'run', side_effect=missing_repo), redirect_stdout(io.StringIO()):
            updater.update('all')
        receipt = json.loads((self.state / 'update-all-last-success.json').read_text())
        self.assertNotIn(['flatpak', '--user', 'update', '--noninteractive', 'com.bitwarden.desktop'], self.machine_calls)
        self.assertNotIn('Bitwarden user Flatpak update command completed', receipt['completed'])
        self.assertNotIn('Bitwarden user Flatpak not installed; skipped', receipt['completed'])
        self.assertIn(['flatpak', '--user', 'update', '--noninteractive', 'io.freetubeapp.FreeTube'], self.machine_calls)


class DeclinedMigrationSettingsTests(unittest.TestCase):
    def run_updater(self, *args):
        return subprocess.run([sys.executable, str(REPO / 'scripts/groundwork-update.py'), *args],
                              env=self.env, capture_output=True, text=True, timeout=10)

    def setUp(self):
        import tempfile
        temporary = tempfile.TemporaryDirectory(prefix='groundwork-declined-')
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.env = dict(os.environ, HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / '.config'),
                        XDG_STATE_HOME=str(self.home / '.local/state'))
        self.config = self.home / '.config/groundwork/omarchy.json'
        self.config.parent.mkdir(parents=True)

    def write(self, **extra):
        value = dict(schema=1, source='/tmp/groundwork-source', keyd=False, screen_sharing=True,
                     obsidian_vault='Notes')
        value.update(extra)
        self.config.write_text(json.dumps(value) + '\n')

    def test_preferences_add_a_sixth_line_only_after_a_decline(self):
        self.write()
        self.assertEqual(self.run_updater('preferences', 'setup').stdout.splitlines(), ['0', '1', 'Notes', '0', '0'])
        self.write(declined_migrations=['bitwarden-flatpak', 'later-app'])
        self.assertEqual(self.run_updater('preferences', 'setup').stdout.splitlines()[5], 'bitwarden-flatpak,later-app')

    def test_invalid_declines_are_refused(self):
        for bad in ('bitwarden-flatpak', ['Bitwarden'], ['a,b'], [''], [1]):
            with self.subTest(bad=bad):
                self.write(declined_migrations=bad)
                result = self.run_updater('preferences', 'setup')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Invalid updater settings', result.stderr)


if __name__ == '__main__':
    unittest.main()
