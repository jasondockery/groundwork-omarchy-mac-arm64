"""Tests for scripts/groundwork-git-credential.py and its apply/doctor wiring (issue #187).

Every test uses an isolated temp HOME, a fake gh, and real git, and never
touches the real home directory or the network.
"""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
HELPER = REPO / 'scripts/groundwork-git-credential.py'
DOCTOR = REPO / 'scripts/groundwork-doctor.py'
APPLY = REPO / 'scripts/apply-layer.sh'

FAKE_TOKEN_PREFIX = 'gho_test_token_'


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gc = load_module('groundwork_git_credential', HELPER)
doctor = load_module('groundwork_doctor_git_cred', DOCTOR)


def write_fake_gh(path, logged_in_accounts, active_account=None, git_protocol='ssh'):
    """Create an executable fake gh script supporting auth token/status/git-credential and config."""
    state_dir = path.parent / '.gh-state'
    state_dir.mkdir(exist_ok=True)
    proto_file = state_dir / 'git_protocol'
    proto_file.write_text(git_protocol + '\n', encoding='utf-8')
    accounts_file = state_dir / 'accounts'
    accounts_file.write_text('\n'.join(logged_in_accounts) + ('\n' if logged_in_accounts else ''), encoding='utf-8')
    active_file = state_dir / 'active'
    active_file.write_text((active_account or (logged_in_accounts[0] if logged_in_accounts else '')) + '\n', encoding='utf-8')

    script = f"""#!/usr/bin/env bash
set -eu
state_dir={str(state_dir)!r}
case "${{1:-}}" in
  config)
    case "${{2:-}}" in
      get)
        if [ "${{3:-}}" = "git_protocol" ]; then
          cat "$state_dir/git_protocol"
          exit 0
        fi
        exit 1
        ;;
      set)
        if [ "${{3:-}}" = "git_protocol" ]; then
          printf '%s\\n' "${{4:-}}" > "$state_dir/git_protocol"
          exit 0
        fi
        exit 1
        ;;
    esac
    ;;
  auth)
    case "${{2:-}}" in
      token)
        acct=""
        shift 2
        while [ $# -gt 0 ]; do
          case "$1" in
            -u|--user) acct="$2"; shift 2 ;;
            -h|--hostname) shift 2 ;;
            *) shift ;;
          esac
        done
        if [ -z "$acct" ]; then
          acct=$(cat "$state_dir/active")
        fi
        if [ -n "$acct" ] && grep -Fxq "$acct" "$state_dir/accounts"; then
          printf '{FAKE_TOKEN_PREFIX}%s\\n' "$acct"
          exit 0
        fi
        echo "no token for $acct" >&2
        exit 1
        ;;
      status)
        if [ ! -s "$state_dir/accounts" ]; then
          echo "You are not logged into any GitHub hosts." >&2
          exit 1
        fi
        while IFS= read -r acct; do
          [ -n "$acct" ] || continue
          echo "github.com"
          echo "  Logged in to github.com account $acct (keyring)"
        done < "$state_dir/accounts"
        exit 0
        ;;
      git-credential)
        if [ "${{3:-}}" = "get" ]; then
          cat >/dev/null
          acct=$(cat "$state_dir/active")
          if [ -n "$acct" ] && grep -Fxq "$acct" "$state_dir/accounts"; then
            printf 'protocol=https\\nhost=github.com\\nusername=%s\\npassword={FAKE_TOKEN_PREFIX}%s\\n' "$acct" "$acct"
          fi
        else
          cat >/dev/null
        fi
        exit 0
        ;;
    esac
    ;;
esac
echo "unexpected fake gh args: $*" >&2
exit 1
"""
    path.write_text(script, encoding='utf-8')
    path.chmod(0o755)
    return state_dir


def make_isolated_bin(bin_dir, include_gh=False):
    """Symlink standard POSIX/git utilities into bin_dir, optionally excluding gh."""
    needed = (
        'bash', 'sh', 'git', 'tr', 'sed', 'cut', 'sort', 'cmp', 'mktemp', 'od',
        'find', 'dirname', 'basename', 'mkdir', 'chmod', 'mv', 'rm', 'ln', 'cat',
        'env', 'grep', 'true', 'head',
    )
    for tool in needed:
        found = shutil.which(tool)
        if found:
            target = bin_dir / tool
            if not target.exists():
                target.symlink_to(found)
    if include_gh:
        found_gh = shutil.which('gh')
        if found_gh:
            (bin_dir / 'gh').symlink_to(found_gh)


class GitCredentialTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='groundwork-git-cred-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        make_isolated_bin(self.bin, include_gh=False)

        self.env = {
            'HOME': str(self.home),
            'XDG_CONFIG_HOME': str(self.home / '.config'),
            'XDG_DATA_HOME': str(self.home / '.local/share'),
            'XDG_STATE_HOME': str(self.home / '.local/state'),
            'XDG_CACHE_HOME': str(self.home / '.cache'),
            'PATH': str(self.bin),
            'GIT_CONFIG_NOSYSTEM': '1',
            'GIT_TERMINAL_PROMPT': '0',
            'GIT_ASKPASS': 'true',
            'GCM_INTERACTIVE': 'never',
            # Ensure no network access is ever possible even by accident.
            'http_proxy': 'http://127.0.0.1:1',
            'https_proxy': 'http://127.0.0.1:1',
            'ALL_PROXY': 'http://127.0.0.1:1',
        }

    def run_helper(self, *args, env=None):
        return subprocess.run(
            [sys.executable, str(HELPER), *args],
            env=self.env if env is None else env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def git_credential_fill(self, path, env=None):
        return subprocess.run(
            ['git', 'credential', 'fill'],
            input=f'protocol=https\nhost=github.com\npath={path}\n\n',
            env=self.env if env is None else env,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def git_global_config(self, *args, env=None):
        return subprocess.run(
            ['git', 'config', '--global', '--includes', *args],
            env=self.env if env is None else env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_apply_logged_in_configures_routing_without_insteadof_and_passes_doctor(self):
        gh_path = self.bin / 'gh'
        write_fake_gh(gh_path, ['jasondockery'])

        first = self.run_helper('apply')
        self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
        # Token must never be printed.
        self.assertNotIn(FAKE_TOKEN_PREFIX, first.stdout + first.stderr)

        owned = self.home / '.config/groundwork/github-https.gitconfig'
        self.assertTrue(owned.is_file())
        self.assertEqual(
            self.git_global_config('--get', 'ghaccount.jasondockery').stdout.strip(),
            'jasondockery',
        )
        self.assertEqual(
            self.git_global_config('--get', 'credential.https://github.com.useHttpPath').stdout.strip(),
            'true',
        )

        # CRITICAL: no SSH-to-HTTPS insteadOf / pushInsteadOf rewrites.
        all_cfg = self.git_global_config('--list').stdout.lower()
        self.assertNotIn('insteadof', all_cfg)
        self.assertNotIn('pushinsteadof', all_cfg)

        # Credential fill resolves jasondockery with the fake token.
        fill = self.git_credential_fill('jasondockery/groundwork-omarchy-mac-arm64.git')
        self.assertEqual(fill.returncode, 0, fill.stderr)
        self.assertIn('username=jasondockery', fill.stdout)
        self.assertIn(f'password={FAKE_TOKEN_PREFIX}jasondockery', fill.stdout)

        # Second run is idempotent.
        second = self.run_helper('apply')
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn('nothing changed', second.stdout)

        # Create repos under ~/code and ~/worktrees and verify doctor passes.
        for rel in ('code/sample-repo', 'worktrees/sample-wt'):
            repo = self.home / rel
            repo.mkdir(parents=True)
            subprocess.run(['git', 'init', '-q', str(repo)], env=self.env, check=True)
            subprocess.run(
                ['git', '-C', str(repo), 'remote', 'add', 'origin',
                 'https://github.com/jasondockery/sample-repo.git'],
                env=self.env,
                check=True,
            )

        doc = self.run_helper('doctor')
        self.assertEqual(doc.returncode, 0, doc.stdout + doc.stderr)
        self.assertIn('GitHub HTTPS: ok', doc.stdout)

        problems, summary = gc.report(self.env)
        self.assertEqual(problems, [])
        self.assertIn('owner-routed GitHub HTTPS', summary)

    def test_apply_skips_cleanly_when_account_not_logged_in_and_does_not_break_pushes(self):
        gh_path = self.bin / 'gh'
        write_fake_gh(gh_path, [])

        # Simulate a user's existing credential helper that handles pushes today.
        fallback = self.bin / 'existing-helper'
        fallback.write_text(
            '#!/usr/bin/env bash\n'
            'if [ "${1:-}" = get ]; then\n'
            '  cat >/dev/null\n'
            '  printf "username=existing-user\\npassword=existing-pass\\n"\n'
            'fi\n',
            encoding='utf-8',
        )
        fallback.chmod(0o755)
        subprocess.run(
            ['git', 'config', '--global', 'credential.helper', str(fallback)],
            env=self.env,
            check=True,
        )

        result = self.run_helper('apply')
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn('skipped jasondockery -> jasondockery', result.stderr)
        self.assertIn('gh auth login', result.stderr)

        # Owned file must NOT be created and owner helper must NOT be active.
        owned = self.home / '.config/groundwork/github-https.gitconfig'
        self.assertFalse(owned.exists())

        # Existing git credential fill for jasondockery must still succeed (no quit=1).
        fill = self.git_credential_fill('jasondockery/groundwork-omarchy-mac-arm64.git')
        self.assertEqual(fill.returncode, 0, fill.stderr)
        self.assertIn('username=existing-user', fill.stdout)
        self.assertNotIn('quit', fill.stderr.lower())

    def test_apply_deactivates_previously_configured_owner_when_logged_out(self):
        gh_path = self.bin / 'gh'
        state_dir = write_fake_gh(gh_path, ['jasondockery', 'other-acct'], active_account='other-acct')

        first = self.run_helper('apply')
        self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
        self.assertEqual(
            self.git_global_config('--get', 'ghaccount.jasondockery').stdout.strip(),
            'jasondockery',
        )

        # Now jasondockery logs out of gh, leaving only other-acct.
        (state_dir / 'accounts').write_text('other-acct\n', encoding='utf-8')

        second = self.run_helper('apply')
        self.assertEqual(second.returncode, 0, second.stderr + second.stdout)
        self.assertIn('skipped jasondockery -> jasondockery', second.stderr)

        # ghaccount.jasondockery must no longer be active in the owned file.
        self.assertNotEqual(self.git_global_config('--get', 'ghaccount.jasondockery').returncode, 0)

        # git credential fill falls through to gh's active account instead of quit=1.
        fill = self.git_credential_fill('jasondockery/groundwork-omarchy-mac-arm64.git')
        self.assertEqual(fill.returncode, 0, fill.stderr)
        self.assertIn('username=other-acct', fill.stdout)
        self.assertNotIn('quit', fill.stderr.lower())

    def test_apply_partial_login_configures_only_logged_in_owner(self):
        gh_path = self.bin / 'gh'
        write_fake_gh(gh_path, ['jasondockery'], active_account='jasondockery')

        result = self.run_helper(
            'apply',
            '--map', 'jasondockery=jasondockery',
            '--map', 'other-org=other-acct',
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn('skipped other-org -> other-acct', result.stderr)

        # jasondockery is mapped; other-org is not.
        self.assertEqual(
            self.git_global_config('--get', 'ghaccount.jasondockery').stdout.strip(),
            'jasondockery',
        )
        self.assertNotEqual(self.git_global_config('--get', 'ghaccount.other-org').returncode, 0)

        # other-org falls through cleanly instead of quit=1.
        fill = self.git_credential_fill('other-org/repo.git')
        self.assertEqual(fill.returncode, 0, fill.stderr)
        self.assertNotIn('quit', fill.stderr.lower())

    def test_apply_skips_cleanly_when_gh_is_missing(self):
        result = self.run_helper('apply')
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn('gh is not installed', result.stderr)
        self.assertFalse((self.home / '.config/groundwork/github-https.gitconfig').exists())
        # Doctor returns None when neither gh nor github-https.gitconfig is present.
        self.assertIsNone(gc.report(self.env))

    def test_doctor_reports_logged_out_account_through_groundwork_doctor(self):
        gh_path = self.bin / 'gh'
        state_dir = write_fake_gh(gh_path, ['jasondockery'])
        self.assertEqual(self.run_helper('apply').returncode, 0)

        # Log out jasondockery without re-running apply.
        (state_dir / 'accounts').write_text('', encoding='utf-8')

        with patch.object(doctor, 'host_tool_problems', return_value=[]), \
             patch.object(doctor, 'temp_storage', return_value=([], 'ok')), \
             patch.object(doctor, 'antigravity_report', return_value=None), \
             patch.object(doctor, 'rex_report', return_value=None), \
             patch.object(doctor, 'remmina_report', return_value=([], 'ok')), \
             patch.object(doctor, 't3_indexeddb_report', return_value=None), \
             patch.object(doctor, 'syncthing_report', return_value=None), \
             patch.object(doctor, 'storage_report', return_value=('', False)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status = doctor.main([], self.env)
            self.assertEqual(status, 1, out.getvalue())
            self.assertIn('GitHub HTTPS: 1 problem', out.getvalue())
            self.assertIn('jasondockery maps to jasondockery, which is not logged in to gh', out.getvalue())
            self.assertIn('fix:', out.getvalue())

            brief_out = io.StringIO()
            with contextlib.redirect_stdout(brief_out):
                brief_status = doctor.main(['--brief'], self.env)
            self.assertEqual(brief_status, 0)
            self.assertIn('GitHub HTTPS: jasondockery maps to jasondockery', brief_out.getvalue())

    def test_apply_layer_and_doctor_wire_git_credential(self):
        apply_text = APPLY.read_text(encoding='utf-8')
        self.assertIn('"$root/scripts/groundwork-git-credential.py" apply', apply_text)
        completeness = apply_text.split('Fail before installing')[1].split('}')[0]
        self.assertIn('"$root/scripts/groundwork-git-credential.py"', completeness)

        doctor_text = DOCTOR.read_text(encoding='utf-8')
        self.assertIn('def git_credential_report(', doctor_text)
        self.assertIn('groundwork-git-credential.py', doctor_text)


if __name__ == '__main__':
    unittest.main()
