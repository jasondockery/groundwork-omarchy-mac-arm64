"""Disk cleanup on Omarchy (decision 0019).

The rules live in core/disk-cleanup and have their own suite there. This proves this
layer's side: its steps running through the real pinned core helper, its command, and
the update-all stage. Every tool that could change anything is a logging fake on a
closed PATH in a synthetic HOME. Nothing is ever cleared for real.
"""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
STEPS = REPO / 'scripts/disk-tidy-steps.sh'
COMMAND = REPO / 'scripts/groundwork-disk-tidy.sh'
HELPER = REPO / 'core/disk-cleanup/disk-cleanup.sh'
JOURNALD = REPO / 'journald/50-groundwork-size.conf'

spec = importlib.util.spec_from_file_location('groundwork_update_for_tidy', REPO / 'scripts/groundwork-update.py')
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)

SYSTEM_TOOLS = ('awk bash cat cksum cut date df dirname du find git grep head jq mkdir mktemp nice ps '
                'readlink rm sed sleep sort tail touch tr wc xargs').split()
SEARCH_PATH = '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'

FAKE_SUDO = r"""#!/bin/bash
printf 'sudo %s\n' "$*" >>"$FAKE_LOG"
[[ "${1:-}" == -n ]] || { echo "fake sudo: would have asked for a password" >>"$FAKE_LOG"; exit 98; }
[[ -f "$FAKE_STATE/sudo-active" ]] || exit 1
"""
FAKE_PACCACHE = r"""#!/bin/bash
printf 'paccache %s\n' "$*" >>"$FAKE_LOG"
cat "$FAKE_STATE/paccache-output" >&2
"""
FAKE_YAY = r"""#!/bin/bash
printf 'yay %s\n' "$*" >>"$FAKE_LOG"
if [[ "$*" == -Pg ]]; then
  [[ ! -f "$FAKE_STATE/yay-config" ]] || { cat "$FAKE_STATE/yay-config"; exit 0; }
  printf '{\n\t"buildDir": "%s/.cache/yay",\n\t"aururl": "https://aur.archlinux.org"\n}\n' "$HOME"
  exit 0
fi
[[ ! -f "$FAKE_STATE/yay-fails" ]] || { echo "aur is unreachable" >&2; exit 1; }
rm -rf "$HOME/.cache/yay/old-package"
"""
FAKE_NPM = r"""#!/bin/bash
printf 'npm %s\n' "$*" >>"$FAKE_LOG"
case "$1 ${2:-}" in
  "config get") printf '%s\n' "$HOME/.npm" ;;
  "cache clean") ;;
  *) exit 99 ;;
esac
"""
FAKE_MISE = r"""#!/bin/bash
printf 'mise %s\n' "$*" >>"$FAKE_LOG"
printf 'mise MISE_OFFLINE=%s COREPACK_ENABLE_NETWORK=%s\n' "${MISE_OFFLINE:-}" "${COREPACK_ENABLE_NETWORK:-}" >>"$FAKE_STATE/env.log"
case "$1 ${2:-}" in
  "which npm" | "which pnpm")
    if [[ -f "$FAKE_STATE/mise-which-$2" ]]; then
      cat "$FAKE_STATE/mise-which-$2"
      exit 0
    fi
    exit 1
    ;;
  "cache path") printf '%s\n' "$HOME/.cache/mise" ;;
  "cache clear") rm -rf "$HOME/.cache/mise/download.tar.gz" ;;
  *) exit 99 ;;
esac
"""
FAKE_PNPM = r"""#!/bin/bash
printf 'pnpm %s\n' "$*" >>"$FAKE_LOG"
printf 'pnpm MISE_OFFLINE=%s COREPACK_ENABLE_NETWORK=%s\n' "${MISE_OFFLINE:-}" "${COREPACK_ENABLE_NETWORK:-}" >>"$FAKE_STATE/env.log"
[[ ! -f "$FAKE_STATE/pnpm-offline" ]] || exit 1
case "$1 ${2:-}" in
  "store path") printf '%s\n' "$HOME/.local/share/pnpm/store/v3" ;;
  "store prune") rm -rf "$HOME/.local/share/pnpm/store/v3/files/unreferenced.bin" ;;
  *) exit 99 ;;
esac
"""
FAKE_DOCKER = r"""#!/bin/bash
printf 'docker %s\n' "$*" >>"$FAKE_LOG"
case "$1 ${2:-}" in
  "context inspect") echo unix:///run/docker.sock ;;
  "info --format") [[ ! -f "$FAKE_STATE/docker-down" ]] || exit 1; echo 29.0.0 ;;
  "buildx version") echo v0.38 ;;
  "buildx inspect") printf 'Name: default\nDriver: docker\n' ;;
  "system df") printf 'Images|12|2|9GB|5GB (55%%)\nBuild Cache|40|0|7GB|7GB\n' ;;
  "image ls") echo sha256:aaa ;;
  "ps --all") echo c1 ;;
  "builder prune") printf 'Total:\t1.2GB\n' ;;
  *) exit 99 ;;
esac
"""
CANDIDATES = '==> finished dry run: 4 candidates (disk space saved: 120.50 MiB)\n'


class Fixture(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / 'home'
        self.bin = self.root / 'bin'
        self.state = self.root / 'state'
        self.tmp = self.root / 'tmp'
        for folder in (self.home, self.bin, self.state, self.tmp):
            folder.mkdir()
        self.log = self.root / 'log'
        self.log.touch()
        for tool in SYSTEM_TOOLS:
            found = shutil.which(tool, path=SEARCH_PATH)
            self.assertIsNotNone(found, tool)
            (self.bin / tool).symlink_to(found)
        self.env = {
            'HOME': str(self.home),
            'PATH': str(self.bin),
            'TMPDIR': str(self.tmp),
            'FAKE_LOG': str(self.log),
            'FAKE_STATE': str(self.state),
            'GROUNDWORK_DISK_NPM_CLEAN_MIB': '1',
            'GROUNDWORK_DISK_REPORT_DEADLINE_SECONDS': '20',
        }
        for name, body in (('sudo', FAKE_SUDO), ('paccache', FAKE_PACCACHE), ('yay', FAKE_YAY),
                           ('mise', FAKE_MISE), ('npm', FAKE_NPM), ('pnpm', FAKE_PNPM),
                           ('docker', FAKE_DOCKER),
                           ('flock', '#!/bin/bash\nexit 0\n'),
                           ('uname', '#!/bin/bash\necho Linux\n'), ('pacman', '#!/bin/bash\nexit 0\n')):
            self.tool(name, body)
        real_ps = shutil.which('ps', path=SEARCH_PATH)
        self.tool('ps', (
            '#!/bin/bash\nfor arg in "$@"; do\n  if [[ "$arg" == *command=* ]]; then\n'
            '    [[ ! -f "$FAKE_STATE/lanes" ]] || cat "$FAKE_STATE/lanes"\n    echo "  1 /sbin/init"\n    exit 0\n'
            f'  fi\ndone\nexec {real_ps} "$@"\n'
        ))
        (self.state / 'paccache-output').write_text(CANDIDATES)
        self.fill(self.home / '.npm/_cacache/blob', 2048)
        self.fill(self.home / '.cache/yay/old-package/pkg.tar.zst', 64)
        self.fill(self.home / '.cache/mise/download.tar.gz', 64)
        self.fill(self.home / '.local/share/pnpm/store/v3/files/unreferenced.bin', 64)
        self.fill(self.home / '.local/share/pnpm/store/v3/files/kept.bin', 16)
        stale_dir = self.home / '.t3/scratch/old-session'
        stale_file = stale_dir / 'tmp.txt'
        self.fill(stale_file, 32)
        old_ts = time.time() - (10 * 86400)
        os.utime(stale_file, (old_ts, old_ts))
        os.utime(stale_dir, (old_ts, old_ts))
        self.fill(self.home / '.t3/scratch/recent-session/notes.txt', 8)
        self.fill(self.home / '.local/share/Trash/files/old.txt', 8)

    def tool(self, name, body):
        path = self.bin / name
        if path.exists() or path.is_symlink():
            path.unlink()
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def fill(self, path, kib):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'x' * (kib * 1024))

    def commands(self):
        return self.log.read_text().splitlines()

    def run_core(self, *args, env=None):
        return subprocess.run([str(HELPER), 'run', '--steps', str(STEPS), *args], env={**self.env, **(env or {})},
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)

    def run_command(self, *args):
        return subprocess.run([str(COMMAND), *args], env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=120)


class StepsTest(Fixture):
    def test_dry_run_shows_each_step_and_changes_nothing(self):
        (self.state / 'sudo-active').touch()
        result = self.run_core('--dry-run')
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        self.assertIn('omarchy update keeps two versions of each package with paccache -rk2.', out)
        self.assertIn('4 candidates, 120.50 MiB; the newest copy of each stays.', out)
        self.assertIn('Would run: sudo -n paccache -ruk1', out)
        self.assertIn('Would run: yay -Sc --aur --noconfirm', out)
        self.assertIn('Would run: mise cache clear', out)
        self.assertIn(f'Would run: npm cache clean --force --cache {self.home}/.npm', out)
        self.assertIn('Would run: pnpm store prune', out)
        self.assertIn('Would run: docker builder prune --all --force --filter until=168h', out)
        self.assertIn('Would run: prune 1 stale entry(s) under ~/.t3/scratch older than 7d', out)
        self.assertIn('Would ask, then run: docker image prune --all --force', out)
        self.assertRegex(out, r'Trash: 1 item\(s\), \d+ KiB in all\.')
        self.assertIn('Disk report', out)
        for line in self.commands():
            self.assertNotRegex(line, r' -ruk| -Sc| prune| cache clean| cache clear', line)
        self.assertIn('paccache -duk1 --nocolor', self.commands())
        self.assertTrue((self.home / '.cache/yay/old-package/pkg.tar.zst').exists())
        self.assertTrue((self.home / '.cache/mise/download.tar.gz').exists())
        self.assertTrue((self.home / '.local/share/pnpm/store/v3/files/unreferenced.bin').exists())
        self.assertTrue((self.home / '.t3/scratch/old-session/tmp.txt').exists())

    def test_automatic_steps_with_permission_active(self):
        (self.state / 'sudo-active').touch()
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.commands()
        self.assertIn('sudo -n paccache -ruk1 --nocolor', commands)
        self.assertIn('yay -Sc --aur --noconfirm', commands)
        self.assertIn('mise cache clear', commands)
        self.assertIn(f'npm cache clean --force --cache {self.home}/.npm', commands)
        self.assertIn('pnpm store prune', commands)
        self.assertIn('docker builder prune --all --force --filter until=168h', commands)
        self.assertNotIn('docker image prune --all --force', commands)
        self.assertFalse((self.home / '.cache/yay/old-package').exists())
        self.assertFalse((self.home / '.cache/mise/download.tar.gz').exists())
        self.assertFalse((self.home / '.local/share/pnpm/store/v3/files/unreferenced.bin').exists())
        self.assertTrue((self.home / '.local/share/pnpm/store/v3/files/kept.bin').exists())
        self.assertFalse((self.home / '.t3/scratch/old-session').exists())
        self.assertTrue((self.home / '.t3/scratch/recent-session/notes.txt').exists())
        self.assertTrue((self.home / '.local/share/Trash/files/old.txt').exists())
        self.assertRegex(result.stdout, r'AUR helper cache \(yay\): cleared\. Freed \d+')
        self.assertRegex(result.stdout, r'mise download cache: cleared\. Freed \d+')
        self.assertRegex(result.stdout, r'pnpm store: cleared\. Freed \d+')
        self.assertRegex(result.stdout, r'T3 scratch: cleared\. Removed 1 entry\(s\)')

    def test_never_asks_for_a_password(self):
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('cleanup never asks for it. To clear them: sudo paccache -ruk1', result.stdout)
        self.assertEqual([c for c in self.commands() if c.startswith('sudo')], ['sudo -n true'])
        self.assertNotIn('would have asked', self.log.read_text())
        # The steps that need no permission still run.
        self.assertIn('yay -Sc --aur --noconfirm', self.commands())

    def test_omarchys_own_trim_is_not_repeated(self):
        (self.state / 'sudo-active').touch()
        self.run_core()
        self.assertFalse([c for c in self.commands() if 'rk2' in c])

    def test_no_extra_copies(self):
        (self.state / 'paccache-output').write_text('==> no candidate packages found for pruning\n')
        result = self.run_core()
        self.assertIn('no extra copies of removed packages', result.stdout)
        self.assertEqual([c for c in self.commands() if c.startswith('sudo')], [])

    def test_unreadable_paccache_output_runs_nothing(self):
        (self.state / 'paccache-output').write_text('something new\n')
        result = self.run_core()
        self.assertIn("paccache's dry run could not be read", result.stdout)
        self.assertEqual([c for c in self.commands() if c.startswith('sudo')], [])

    def test_missing_tools_are_reported_not_errors(self):
        for name in ('paccache', 'yay', 'mise', 'docker', 'npm', 'pnpm'):
            (self.bin / name).unlink()
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        for text in ('paccache is not installed', 'yay is not installed', 'mise is not installed',
                     'Docker is not installed', 'npm is not installed', 'pnpm is not installed'):
            self.assertIn(text, result.stdout)

    def test_a_failed_yay_is_named_and_the_rest_still_runs(self):
        (self.state / 'yay-fails').touch()
        result = self.run_core()
        self.assertEqual(result.returncode, 1)
        self.assertIn('AUR helper cache (yay): failed (exit 1)', result.stdout)
        self.assertIn('aur is unreachable', result.stdout)
        self.assertIn(f'npm cache clean --force --cache {self.home}/.npm', self.commands())
        self.assertIn('Disk report', result.stdout)

    def test_yay_builds_where_it_says_not_where_this_layer_guesses(self):
        moved = self.home / 'aur-builds'
        self.fill(moved / 'pkg/file', 128)
        (self.state / 'yay-config').write_text(f'{{"buildDir": "{moved}"}}\n')
        self.assertRegex(self.run_core('--dry-run').stdout, r'AUR helper cache \(yay\): 1[0-9]{2} KiB')

    def test_a_yay_build_dir_at_a_protected_path_runs_nothing(self):
        (self.state / 'yay-config').write_text(f'{{"buildDir": "{self.home}/code/aur"}}\n')
        (self.home / 'code/aur').mkdir(parents=True)
        result = self.run_core()
        self.assertIn('its cache is at a protected path', result.stdout)
        self.assertNotIn('yay -Sc --aur --noconfirm', self.commands())

    def test_an_unreadable_yay_config_runs_nothing(self):
        for config in ('not json', '{}', '{"buildDir": "relative/path"}', '{"buildDir": 3}'):
            (self.state / 'yay-config').write_text(config)
            self.log.write_text('')
            result = self.run_core()
            self.assertIn('yay did not say where it builds', result.stdout, config)
            self.assertNotIn('yay -Sc --aur --noconfirm', self.commands(), config)

    def test_yay_metadata_only_cache_reports_nothing_and_skips_clean(self):
        shutil.rmtree(self.home / '.cache/yay/old-package')
        (self.home / '.cache/yay/vcs.json').write_text('{}\n')
        (self.home / '.cache/yay/completion.cache').write_text('cached\n')
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('only yay metadata remains; nothing to clear', result.stdout)
        self.assertNotIn('yay -Sc --aur --noconfirm', self.commands())

    def test_yay_clean_installed_git_repo_skips_but_uninstalled_or_artifact_runs(self):
        shutil.rmtree(self.home / '.cache/yay/old-package')
        (self.home / '.cache/yay/vcs.json').write_text('{}\n')
        pkg_dir = self.home / '.cache/yay/installed-aur-pkg'
        pkg_dir.mkdir(parents=True)
        git_env = {**self.env, 'GIT_CONFIG_NOSYSTEM': '1',
                   'GIT_AUTHOR_NAME': 'T', 'GIT_AUTHOR_EMAIL': 't@example.com',
                   'GIT_COMMITTER_NAME': 'T', 'GIT_COMMITTER_EMAIL': 't@example.com'}
        subprocess.run(['git', 'init', '-q', str(pkg_dir)], env=git_env, check=True)
        (pkg_dir / 'PKGBUILD').write_text('pkgname=installed-aur-pkg\n')
        (pkg_dir / '.gitignore').write_text('*.pkg.tar*\n')
        subprocess.run(['git', '-C', str(pkg_dir), 'add', 'PKGBUILD', '.gitignore'], env=git_env, check=True)
        subprocess.run(['git', '-C', str(pkg_dir), 'commit', '-q', '-m', 'init'], env=git_env, check=True)
        # Installed package with clean git dir (no build artifacts) skips yay -Sc.
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('only yay metadata remains; nothing to clear', result.stdout)
        self.assertNotIn('yay -Sc --aur --noconfirm', self.commands())
        # Adding an ignored built package archive makes it ready again via real git status.
        self.fill(pkg_dir / 'installed-aur-pkg-1.0-1-aarch64.pkg.tar.zst', 32)
        self.log.write_text('')
        result = self.run_core('--dry-run')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Would run: yay -Sc --aur --noconfirm', result.stdout)
        # Removing the archive and marking package uninstalled makes it ready too.
        (pkg_dir / 'installed-aur-pkg-1.0-1-aarch64.pkg.tar.zst').unlink()
        self.tool('pacman', '#!/bin/bash\n[ "$1" = -Qq ] && exit 1\nexit 0\n')
        self.log.write_text('')
        result = self.run_core('--dry-run')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Would run: yay -Sc --aur --noconfirm', result.stdout)

    def test_yay_corrupt_git_dir_and_no_git_fallback(self):
        shutil.rmtree(self.home / '.cache/yay/old-package')
        (self.home / '.cache/yay/vcs.json').write_text('{}\n')
        pkg_dir = self.home / '.cache/yay/corrupt-aur-pkg'
        (pkg_dir / '.git').mkdir(parents=True)
        (pkg_dir / 'PKGBUILD').write_text('pkgname=corrupt-aur-pkg\n')
        # Corrupt .git dir without build artifacts skips yay -Sc (no 0 KiB loop).
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('only yay metadata remains; nothing to clear', result.stdout)
        self.assertNotIn('yay -Sc --aur --noconfirm', self.commands())
        # Corrupt .git dir WITH a build artifact falls back to find and marks cleanable.
        self.fill(pkg_dir / 'corrupt-aur-pkg-1.0-1-aarch64.pkg.tar.zst', 32)
        self.log.write_text('')
        result = self.run_core('--dry-run')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Would run: yay -Sc --aur --noconfirm', result.stdout)
        # Without git on PATH, the find fallback still detects artifacts and skips clean dirs.
        (self.bin / 'git').unlink()
        self.log.write_text('')
        result = self.run_core('--dry-run')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Would run: yay -Sc --aur --noconfirm', result.stdout)
        (pkg_dir / 'corrupt-aur-pkg-1.0-1-aarch64.pkg.tar.zst').unlink()
        self.log.write_text('')
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('only yay metadata remains; nothing to clear', result.stdout)
        self.assertNotIn('yay -Sc --aur --noconfirm', self.commands())

    def test_a_test_run_stands_tool_steps_down_and_the_report_still_runs(self):
        (self.state / 'sudo-active').touch()
        (self.state / 'lanes').write_text('  20 node /w/node_modules/vitest/vitest.mjs run\n')
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('AUR helper cache (yay): skipped because test processes are running: vitest (pid 20)', result.stdout)
        self.assertIn('mise download cache: skipped because test processes are running: vitest (pid 20)', result.stdout)
        self.assertIn('pnpm store: skipped because test processes are running: vitest (pid 20)', result.stdout)
        self.assertEqual([c for c in self.commands() if re.search(r'-ruk|-Sc|prune|cache clean|cache clear', c)], [])
        self.assertIn('Disk report', result.stdout)

    def test_prefers_mise_managed_npm_and_pnpm(self):
        mise_npm_dir = self.root / 'mise-npm'
        mise_npm_dir.mkdir()
        mise_npm = mise_npm_dir / 'npm'
        mise_npm.write_text(
            '#!/bin/bash\n'
            'printf "mise-npm %s\\n" "$*" >>"$FAKE_LOG"\n'
            'case "$1 ${2:-}" in\n'
            '  "config get") printf "%s\\n" "$HOME/.npm" ;;\n'
            '  "cache clean") ;;\n'
            '  *) exit 99 ;;\n'
            'esac\n'
        )
        mise_npm.chmod(mise_npm.stat().st_mode | stat.S_IEXEC)
        mise_pnpm_dir = self.root / 'mise-pnpm'
        mise_pnpm_dir.mkdir()
        mise_pnpm = mise_pnpm_dir / 'pnpm'
        mise_pnpm.write_text(
            '#!/bin/bash\n'
            'printf "mise-pnpm %s\\n" "$*" >>"$FAKE_LOG"\n'
            'case "$1 ${2:-}" in\n'
            '  "store path") printf "%s\\n" "$HOME/.local/share/pnpm/store/v3" ;;\n'
            '  "store prune") rm -rf "$HOME/.local/share/pnpm/store/v3/files/unreferenced.bin" ;;\n'
            '  *) exit 99 ;;\n'
            'esac\n'
        )
        mise_pnpm.chmod(mise_pnpm.stat().st_mode | stat.S_IEXEC)
        (self.state / 'mise-which-npm').write_text(f'{mise_npm}\n')
        (self.state / 'mise-which-pnpm').write_text(f'{mise_pnpm}\n')
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.commands()
        self.assertLess(commands.index('mise which npm'), commands.index('mise which pnpm'))
        self.assertIn(f'mise-npm cache clean --force --cache {self.home}/.npm', commands)
        self.assertNotIn(f'npm cache clean --force --cache {self.home}/.npm', commands)
        self.assertIn('mise-pnpm store prune', commands)
        self.assertNotIn('pnpm store prune', commands)

    def test_offline_env_and_missing_or_offline_pnpm_degrade_cleanly(self):
        result = self.run_core('--dry-run')
        self.assertEqual(result.returncode, 0, result.stderr)
        env_lines = (self.state / 'env.log').read_text().splitlines()
        self.assertIn('mise MISE_OFFLINE=1 COREPACK_ENABLE_NETWORK=0', env_lines)
        self.assertIn('pnpm MISE_OFFLINE=1 COREPACK_ENABLE_NETWORK=0', env_lines)
        # Missing pnpm store directory degrades cleanly to nothing.
        shutil.rmtree(self.home / '.local/share/pnpm')
        self.log.write_text('')
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('pnpm store: nothing to clear (there is no pnpm store yet).', result.stdout)
        self.assertNotIn('pnpm store prune', self.commands())
        # Offline/failing pnpm store path degrades cleanly without pruning.
        (self.state / 'pnpm-offline').touch()
        self.log.write_text('')
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pnpm store: not available (pnpm's store location could not be read).", result.stdout)
        self.assertNotIn('pnpm store prune', self.commands())

    def test_docker_stays_stopped(self):
        (self.state / 'docker-down').touch()
        result = self.run_core()
        self.assertIn('Docker is not running, and cleanup does not start it', result.stdout)
        self.assertEqual([c for c in self.commands() if c.startswith('docker ') and 'prune' in c], [])


class LockTest(Fixture):
    def flock(self, status):
        self.tool('flock', f'#!/bin/bash\nprintf "flock %s\\n" "$*" >>"$FAKE_LOG"\nexit {status}\n')

    def test_a_direct_run_takes_the_update_lock(self):
        self.flock(0)
        self.run_core()
        self.assertIn('flock -n 9', self.commands())
        self.assertTrue((self.home / '.local/state/groundwork/update.lock').exists())

    def test_a_held_lock_changes_nothing_and_still_reports(self):
        self.flock(1)
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('skipped because another Groundwork maintenance run holds the lock', result.stdout)
        self.assertEqual([c for c in self.commands() if re.search(r'-Sc|prune|cache clean|cache clear', c)], [])
        self.assertTrue((self.home / '.t3/scratch/old-session').exists())
        self.assertIn('Disk report', result.stdout)

    def test_update_all_already_holds_it(self):
        self.flock(1)
        self.run_core(env={'GROUNDWORK_DISK_TIDY_LOCK_HELD': '1'})
        self.assertFalse([c for c in self.commands() if c.startswith('flock')])
        self.assertIn('yay -Sc --aur --noconfirm', self.commands())

    def test_no_flock_changes_nothing(self):
        (self.bin / 'flock').unlink()
        result = self.run_core()
        self.assertIn('holds the lock', result.stdout)
        self.assertEqual([c for c in self.commands() if re.search(r'-Sc|prune|cache clean|cache clear', c)], [])
        self.assertTrue((self.home / '.t3/scratch/old-session').exists())


class CommandTest(Fixture):
    def test_help_and_bad_usage_run_nothing(self):
        result = self.run_command('--help')
        self.assertEqual(result.returncode, 0)
        for text in ('--dry-run', '--report-only', 'Never touched', '15%', 'paccache -rk2',
                     'mise cache clear', 'pnpm store prune', '~/.t3/scratch',
                     'except stale ~/.t3/scratch entries via t3-scratch',
                     '~/.cache when >= 5 GiB', '~/.t3/worktrees', '~/.t3/logs',
                     '~/.claude/projects', 'stray Git checkouts'):
            self.assertIn(text, result.stdout)
        for args in (('--yes',), ('extra',), ('--dry-run', '--report-only')):
            self.assertEqual(self.run_command(*args).returncode, 64, args)
        self.assertEqual(self.commands(), [])

    def test_reaches_the_helper(self):
        (self.state / 'sudo-active').touch()
        out = self.run_command('--dry-run').stdout
        self.assertIn('dry run: nothing is changed', out)
        self.assertIn('Would run: yay -Sc --aur --noconfirm', out)
        self.assertNotIn('yay -Sc --aur --noconfirm', self.commands())
        out = self.run_command('--report-only').stdout
        self.assertIn('Disk report', out)
        self.assertNotIn('Automatic', out)

    def test_refuses_anything_but_omarchy(self):
        self.tool('uname', '#!/bin/bash\necho Darwin\n')
        self.assertEqual(self.run_command().returncode, 1)
        self.tool('uname', '#!/bin/bash\necho Linux\n')
        (self.bin / 'pacman').unlink()
        result = self.run_command()
        self.assertEqual(result.returncode, 1)
        self.assertIn('Nothing was changed', result.stderr)
        self.assertEqual(self.commands(), [])


class JournaldTest(unittest.TestCase):
    def test_lists_only_settings_that_differ_each_with_a_reason(self):
        lines = JOURNALD.read_text().splitlines()
        settings = [(index, line) for index, line in enumerate(lines)
                    if line and not line.startswith('#') and not line.startswith('[')]
        self.assertEqual([line for _, line in settings], ['SystemMaxUse=1G'])
        for index, _ in settings:
            self.assertTrue(lines[index - 1].startswith('#'), 'each setting needs a reason above it')
        self.assertIn('[Journal]', lines)


class UpdateStageTest(unittest.TestCase):
    def stage(self, side_effect=None, env=None):
        calls = []

        def fake_run(args, **options):
            calls.append((args, options))
            if side_effect:
                raise side_effect
            return ''

        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(updater, 'run', fake_run), patch.dict(os.environ, env or {}), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            os.environ.pop(updater.SKIP_DISK_TIDY_ENV, None) if not env else None
            updater.run_disk_tidy(Path('/checkout'))
        return calls, stderr.getvalue()

    def test_runs_the_checkout_command_on_the_terminal_with_the_lock_noted(self):
        calls, _ = self.stage()
        args, options = calls[0]
        self.assertEqual(args, ['bash', '/checkout/scripts/groundwork-disk-tidy.sh'])
        self.assertFalse(options['capture'], 'its questions need the terminal')
        self.assertEqual(options['extra_env'], {'GROUNDWORK_DISK_TIDY_LOCK_HELD': '1'})
        self.assertEqual(options['deadline'], updater.DISK_TIDY_SECONDS)

    def test_a_problem_never_reaches_the_update(self):
        for error in (updater.UpdateError('failed'), OSError('gone'), KeyboardInterrupt(2)):
            _, stderr = self.stage(side_effect=error)
            self.assertIn('The update itself had already finished', stderr)

    def test_the_skip_setting(self):
        calls, _ = self.stage(env={updater.SKIP_DISK_TIDY_ENV: '1'})
        self.assertEqual(calls, [])

    def test_runs_after_the_receipt_and_before_the_reports_on_update_all_only(self):
        source = (REPO / 'scripts/groundwork-update.py').read_text()
        finish = source[source.index('def finish_update('):source.index('def valid_handoff(')]
        receipt = finish.index('atomic_write(STATE /')
        tidy = finish.index('run_disk_tidy(source)')
        reports = finish.index('run_reports(source')
        self.assertLess(receipt, tidy)
        self.assertLess(tidy, reports)
        self.assertIn("if scope == 'all':", finish[receipt:tidy])

    def test_update_all_help_mentions_disk_tidy(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.assertEqual(updater.main(['all', '--help']), 0)
        out = stdout.getvalue()
        self.assertIn('groundwork-disk-tidy', out)
        self.assertIn('GROUNDWORK_SKIP_DISK_TIDY=1', out)

    def test_the_command_is_installed_and_a_foreign_one_is_kept(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp).resolve()
            with patch.object(Path, 'home', return_value=home):
                (home / '.local/bin').mkdir(parents=True)
                updater.register_disk_tidy(Path('/checkout'))
                launcher = home / '.local/bin/groundwork-disk-tidy'
                text = launcher.read_text()
                self.assertIn('exec bash /checkout/scripts/groundwork-disk-tidy.sh "$@"', text)
                self.assertIn(updater.MARKER, text)
                launcher.write_text('#!/bin/bash\necho mine\n')
                with contextlib.redirect_stderr(io.StringIO()) as errors:
                    updater.register_disk_tidy(Path('/checkout'))
                self.assertEqual(launcher.read_text(), '#!/bin/bash\necho mine\n')
                self.assertIn('belongs to another setup', errors.getvalue())


class DocsTest(unittest.TestCase):
    def test_the_core_pin_carries_the_helper(self):
        self.assertTrue(HELPER.is_file(), 'the pinned core must carry disk-cleanup/')

    def test_decision_and_readme_agree(self):
        decision = (REPO / 'docs/decisions/0019-disk-cleanup.md').read_text()
        readme = (REPO / 'README.md').read_text()
        for text in ('groundwork-disk-tidy', 'paccache -ruk1', 'GROUNDWORK_SKIP_DISK_TIDY',
                     'mise cache clear', 'pnpm store prune', '~/.t3/scratch',
                     '~/.cache` when >= 5 GiB', '~/.t3/worktrees', '~/.t3/logs',
                     '~/.claude/projects', 'stray Git checkouts'):
            self.assertIn(text, decision)
            self.assertIn(text, readme)
        self.assertIn('except stale `~/.t3/scratch` entries via `t3-scratch`', readme)
        self.assertIn('except stale ~/.t3/scratch entries via t3-scratch', COMMAND.read_text())
        self.assertIn('Jason approved', decision)
        self.assertNotIn('0019-disk-cleanup-report-only', readme)

    def test_progress_banner_present_for_interactive_and_update_all(self):
        script = (REPO / 'scripts/groundwork-disk-tidy.sh').read_text(encoding='utf-8')
        self.assertIn('if [[ -t 1 || "${GROUNDWORK_DISK_TIDY_LOCK_HELD:-}" == 1 ]]; then', script)
        self.assertIn('echo "Scanning cache and folder sizes..."', script)


if __name__ == '__main__':
    unittest.main()
