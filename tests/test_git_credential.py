"""Tests for scripts/groundwork-git-credential.py and its apply/doctor wiring (issues #187, #191).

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
  pr|repo|api)
    printf 'GH_TOKEN=%s\\nGITHUB_TOKEN=%s\\nARGS=%s\\n' "${{GH_TOKEN:-}}" "${{GITHUB_TOKEN:-}}" "$*"
    exit 0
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
        'env', 'grep', 'true', 'head', 'dd',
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
        self.wrapper_dir = self.home / '.local/state/omarchy/agent-accounts/bin'
        make_isolated_bin(self.bin, include_gh=False)

        self.env = {
            'HOME': str(self.home),
            'XDG_CONFIG_HOME': str(self.home / '.config'),
            'XDG_DATA_HOME': str(self.home / '.local/share'),
            'XDG_STATE_HOME': str(self.home / '.local/state'),
            'XDG_CACHE_HOME': str(self.home / '.cache'),
            'PATH': f'{self.wrapper_dir}:{self.bin}',
            'GROUNDWORK_GH_TRUSTED_PATHS': '',
            'GIT_CONFIG_NOSYSTEM': '1',
            'GIT_TERMINAL_PROMPT': '0',
            'GIT_ASKPASS': 'true',
            'GCM_INTERACTIVE': 'never',
            # Ensure no network access is ever possible even by accident.
            'http_proxy': 'http://127.0.0.1:1',
            'https_proxy': 'http://127.0.0.1:1',
            'ALL_PROXY': 'http://127.0.0.1:1',
        }

    def install_fallback_helper(self, username='existing-user'):
        fallback = self.bin / 'existing-helper'
        fallback.write_text(
            '#!/usr/bin/env bash\n'
            'if [ "${1:-}" = get ]; then\n'
            '  cat >/dev/null\n'
            f'  printf "username={username}\\npassword=existing-pass\\n"\n'
            'fi\n',
            encoding='utf-8',
        )
        fallback.chmod(0o755)
        subprocess.run(
            ['git', 'config', '--global', 'credential.helper', str(fallback)],
            env=self.env,
            check=True,
        )
        return fallback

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
        wrapper = self.wrapper_dir / 'gh'
        self.assertTrue(wrapper.is_file())
        self.assertTrue(os.access(wrapper, os.X_OK))
        self.assertTrue(gc.is_gh_wrapper(wrapper))
        # github-https.gitconfig must record the real gh binary, never the wrapper.
        owned_text = owned.read_text(encoding='utf-8')
        self.assertIn(f'!{gh_path} auth git-credential', owned_text)
        self.assertNotIn(str(wrapper), owned_text)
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

        # Create repos under ~/code and ~/worktrees (mapped owner, unmapped owner,
        # and no GitHub remote) and verify core v0.16.0 per-repo doctor passes.
        for rel, remote in (
            ('code/sample-repo', 'https://github.com/jasondockery/sample-repo.git'),
            ('worktrees/sample-wt', 'https://github.com/jasondockery/sample-repo.git'),
            ('code/unmapped-repo', 'https://github.com/other-org/other-repo.git'),
            ('code/local-only', None),
        ):
            repo = self.home / rel
            repo.mkdir(parents=True)
            subprocess.run(['git', 'init', '-q', str(repo)], env=self.env, check=True)
            if remote:
                subprocess.run(
                    ['git', '-C', str(repo), 'remote', 'add', 'origin', remote],
                    env=self.env,
                    check=True,
                )

        doc = self.run_helper('doctor')
        self.assertEqual(doc.returncode, 0, doc.stdout + doc.stderr)
        self.assertIn('GitHub HTTPS: ok', doc.stdout)
        self.assertIn('gh wrapper active', doc.stdout)

        problems, summary = gc.report(self.env)
        self.assertEqual(problems, [])
        self.assertIn('owner-routed GitHub HTTPS', summary)
        self.assertIn('gh wrapper active', summary)

    def test_apply_skips_cleanly_when_account_not_logged_in_and_does_not_break_pushes(self):
        gh_path = self.bin / 'gh'
        write_fake_gh(gh_path, [])
        self.install_fallback_helper('existing-user')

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

        # Doctor must not falsely fail when gh is installed but unlogged-in and apply skipped.
        self.assertIsNone(gc.report(self.env))

    def test_default_apply_preserves_custom_owner_mappings(self):
        gh_path = self.bin / 'gh'
        state_dir = write_fake_gh(gh_path, ['jasondockery', 'work-acct'])

        initial = self.run_helper(
            'apply',
            '--map', 'jasondockery=jasondockery',
            '--map', 'work-org=work-acct',
        )
        self.assertEqual(initial.returncode, 0, initial.stderr + initial.stdout)
        self.assertEqual(self.git_global_config('--get', 'ghaccount.work-org').stdout.strip(), 'work-acct')

        # Routine no-arg apply (as apply-layer.sh runs) must preserve work-org.
        rerun = self.run_helper('apply')
        self.assertEqual(rerun.returncode, 0, rerun.stderr + rerun.stdout)
        self.assertEqual(self.git_global_config('--get', 'ghaccount.jasondockery').stdout.strip(), 'jasondockery')
        self.assertEqual(self.git_global_config('--get', 'ghaccount.work-org').stdout.strip(), 'work-acct')

        # If work-acct logs out, a routine rerun drops work-org cleanly while keeping jasondockery.
        (state_dir / 'accounts').write_text('jasondockery\n', encoding='utf-8')
        after_logout = self.run_helper('apply')
        self.assertEqual(after_logout.returncode, 0, after_logout.stderr + after_logout.stdout)
        self.assertIn('skipped work-org -> work-acct', after_logout.stderr)
        self.assertEqual(self.git_global_config('--get', 'ghaccount.jasondockery').stdout.strip(), 'jasondockery')
        self.assertNotEqual(self.git_global_config('--get', 'ghaccount.work-org').returncode, 0)

    def test_logout_and_missing_gh_deactivate_owned_file_and_preserve_fallback_helper(self):
        gh_path = self.bin / 'gh'
        state_dir = write_fake_gh(gh_path, ['jasondockery', 'work-acct'])
        self.install_fallback_helper('existing-user')

        first = self.run_helper(
            'apply',
            '--map', 'jasondockery=jasondockery',
            '--map', 'work-org=work-acct',
        )
        self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
        owned = self.home / '.config/groundwork/github-https.gitconfig'
        self.assertTrue(owned.is_file())

        # Case 1: all mapped accounts log out -> owned file & include.path are deactivated.
        (state_dir / 'accounts').write_text('', encoding='utf-8')
        after_logout = self.run_helper('apply')
        self.assertEqual(after_logout.returncode, 0, after_logout.stderr + after_logout.stdout)
        self.assertFalse(owned.exists())
        self.assertFalse((self.wrapper_dir / 'gh').exists())
        self.assertFalse(gc.has_global_include(owned, self.env))

        # Pre-existing fallback helper answers for both default and custom owners (no quit=1, no helper= reset).
        for repo_path in ('jasondockery/repo.git', 'work-org/repo.git'):
            fill = self.git_credential_fill(repo_path)
            self.assertEqual(fill.returncode, 0, fill.stderr)
            self.assertIn('username=existing-user', fill.stdout)
            self.assertNotIn('quit', fill.stderr.lower())

        # Doctor must not report a stale 0-owner config as ok.
        self.assertIsNone(gc.report(self.env))

        # Case 2: re-enable, then remove gh completely -> owned file & include.path are deactivated.
        (state_dir / 'accounts').write_text('jasondockery\nwork-acct\n', encoding='utf-8')
        reapplied = self.run_helper(
            'apply',
            '--map', 'jasondockery=jasondockery',
            '--map', 'work-org=work-acct',
        )
        self.assertEqual(reapplied.returncode, 0, reapplied.stderr + reapplied.stdout)
        self.assertTrue(owned.is_file())

        gh_path.unlink()
        after_remove = self.run_helper('apply')
        self.assertEqual(after_remove.returncode, 0, after_remove.stderr + after_remove.stdout)
        self.assertIn('gh is not installed', after_remove.stderr)
        self.assertFalse(owned.exists())
        self.assertFalse(gc.has_global_include(owned, self.env))

        for repo_path in ('jasondockery/repo.git', 'work-org/repo.git'):
            fill = self.git_credential_fill(repo_path)
            self.assertEqual(fill.returncode, 0, fill.stderr)
            self.assertIn('username=existing-user', fill.stdout)
            self.assertNotIn('quit', fill.stderr.lower())
            self.assertNotIn('No such file or directory', fill.stderr)

        self.assertIsNone(gc.report(self.env))

    def test_apply_rolls_back_when_setup_verification_fails(self):
        gh_path = self.bin / 'gh'
        write_fake_gh(gh_path, ['jasondockery'])
        self.install_fallback_helper('existing-user')

        owned = self.home / '.config/groundwork/github-https.gitconfig'
        # Pre-seed ~/.gitconfig with an include of owned BEFORE a shadowing github.com block
        # so setup-github-https.sh writes owned and then fails shadowed_after_include.
        gitconfig = self.home / '.gitconfig'
        gitconfig.write_text(
            f'[include]\n\tpath = {owned}\n'
            '[credential]\n'
            f'\thelper = {self.bin / "existing-helper"}\n'
            '[credential "https://github.com"]\n'
            '\tuseHttpPath = false\n',
            encoding='utf-8',
        )

        failed = self.run_helper('apply')
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn('shadows', failed.stderr)
        # Newly written owned file and wrapper must be rolled back so unverified config is not left active.
        self.assertFalse(owned.exists())
        self.assertFalse((self.wrapper_dir / 'gh').exists())
        self.assertNotEqual(self.git_global_config('--get', 'ghaccount.jasondockery').returncode, 0)

        # Fallback helper still works cleanly.
        fill = self.git_credential_fill('jasondockery/repo.git')
        self.assertEqual(fill.returncode, 0, fill.stderr)
        self.assertIn('username=existing-user', fill.stdout)

    def test_invalid_and_duplicate_map_args_exit_2_without_mutating_config(self):
        gh_path = self.bin / 'gh'
        write_fake_gh(gh_path, ['jasondockery'])

        self.assertEqual(self.run_helper('apply').returncode, 0)
        owned = self.home / '.config/groundwork/github-https.gitconfig'
        before = owned.read_bytes()

        bad_cases = (
            ('--map', 'jasondockery=-invalid;acct'),
            ('--map', 'jasondockery=jasondockery', '--map', '123bad=bad;acct'),
            ('--map', 'jasondockery=jasondockery', '--map', 'JASONDOCKERY=unlogged'),
            ('--map', 'noequals'),
        )
        for bad_args in bad_cases:
            with self.subTest(args=bad_args):
                res = self.run_helper('apply', *bad_args)
                self.assertEqual(res.returncode, 2, res.stderr)
                self.assertEqual(owned.read_bytes(), before)
                self.assertEqual(
                    self.git_global_config('--get', 'ghaccount.jasondockery').stdout.strip(),
                    'jasondockery',
                )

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
        self.assertIsNone(gc.report(self.env))

    def test_doctor_when_gh_logged_in_but_not_configured(self):
        gh_path = self.bin / 'gh'
        write_fake_gh(gh_path, ['jasondockery'])
        outcome = gc.report(self.env)
        self.assertIsNotNone(outcome)
        problems, _ = outcome
        self.assertEqual(len(problems), 1)
        self.assertIn('groundwork-update', problems[0])
        self.assertNotIn('setup-github-https.sh', problems[0])

    def test_doctor_flags_zero_owner_leftover_owned_file(self):
        gh_path = self.bin / 'gh'
        write_fake_gh(gh_path, ['jasondockery'])
        # Simulate a leftover 0-owner github-https.gitconfig from bare setup-github-https.sh.
        setup_script = REPO / 'core/git-credential/setup-github-https.sh'
        bare = subprocess.run(
            ['bash', str(setup_script)],
            env=dict(self.env, GROUNDWORK_GH_TRUSTED_PATHS=str(gh_path)),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(bare.returncode, 0, bare.stderr + bare.stdout)
        gh_path.unlink()

        doc = self.run_helper('doctor')
        self.assertEqual(doc.returncode, 1, doc.stdout + doc.stderr)
        self.assertIn('no mapped ghaccount.* owners', doc.stdout)
        self.assertIn('groundwork-update', doc.stdout)

        problems, _ = gc.report(self.env)
        self.assertEqual(len(problems), 1)
        self.assertIn('no mapped ghaccount.* owners', problems[0])

    def test_tilde_include_path_uses_environ_home_and_managed_gitconfig_without_include_stays_quiet(self):
        owned = self.home / '.config/groundwork/github-https.gitconfig'
        owned.parent.mkdir(parents=True, exist_ok=True)
        owned.write_text('# test\n', encoding='utf-8')
        gitconfig = self.home / '.gitconfig'
        gitconfig.write_text('[include]\n\tpath = ~/.config/groundwork/github-https.gitconfig\n', encoding='utf-8')
        # In-process check must expand ~ against self.env['HOME'], not os.environ['HOME'].
        self.assertTrue(gc.has_global_include(owned, self.env))

        # A symlinked ~/.gitconfig that does NOT include owned must not print a removal warning.
        owned.unlink()
        gitconfig.unlink()
        managed_target = self.root / 'managed.gitconfig'
        managed_target.write_text('[user]\n\tname = Test\n', encoding='utf-8')
        gitconfig.symlink_to(managed_target)

        res = self.run_helper('apply')
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertNotIn('remove the [include] entry', res.stderr)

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
             patch.object(doctor, 'host_health_report', return_value=None), \
             patch.object(doctor, 'agent_slice_report', return_value=None), \
             patch.object(doctor, 'elf_16k_report', return_value=None), \
             patch.object(doctor, 'docker_btrfs_report', return_value=None), \
             patch.object(doctor, 'ddc_i2c_report', return_value=None), \
             patch.object(doctor, 'storage_report', return_value=('', False)), \
             patch.object(doctor, 'agent_host_report', return_value=('', False)):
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

    def test_gh_wrapper_routes_by_owner_and_preserves_explicit_tokens_and_auth(self):
        gh_path = self.bin / 'gh'
        write_fake_gh(gh_path, ['jasondockery', 'work-acct'], active_account='work-acct')

        res = self.run_helper(
            'apply',
            '--map', 'jasondockery=jasondockery',
            '--map', 'work-org=work-acct',
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)

        # Wrapper is first on PATH and injects GH_TOKEN for the mapped owner.
        routed = subprocess.run(
            ['gh', 'pr', 'view', '-R', 'jasondockery/groundwork-omarchy-mac-arm64'],
            env=self.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(routed.returncode, 0, routed.stderr)
        self.assertIn(f'GH_TOKEN={FAKE_TOKEN_PREFIX}jasondockery', routed.stdout)

        # Explicit GH_TOKEN and GITHUB_TOKEN pass through untouched.
        explicit_gh = dict(self.env, GH_TOKEN='explicit_token_value')
        pass_gh = subprocess.run(
            ['gh', 'pr', 'view', '-R', 'jasondockery/groundwork-omarchy-mac-arm64'],
            env=explicit_gh,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(pass_gh.returncode, 0, pass_gh.stderr)
        self.assertIn('GH_TOKEN=explicit_token_value', pass_gh.stdout)

        explicit_github = dict(self.env, GITHUB_TOKEN='explicit_github_token')
        pass_github = subprocess.run(
            ['gh', 'pr', 'view', '-R', 'jasondockery/groundwork-omarchy-mac-arm64'],
            env=explicit_github,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(pass_github.returncode, 0, pass_github.stderr)
        self.assertIn('GH_TOKEN=\n', pass_github.stdout)
        self.assertIn('GITHUB_TOKEN=explicit_github_token', pass_github.stdout)

        # gh auth ... always passes through to the real gh without token injection.
        auth_status = subprocess.run(
            ['gh', 'auth', 'status'],
            env=self.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(auth_status.returncode, 0, auth_status.stderr)
        self.assertIn('Logged in to github.com account jasondockery', auth_status.stdout)

    def test_apply_refuses_to_overwrite_non_groundwork_gh_and_doctor_reports_it(self):
        gh_path = self.bin / 'gh'
        write_fake_gh(gh_path, ['jasondockery'])

        self.wrapper_dir.mkdir(parents=True, exist_ok=True)
        foreign = self.wrapper_dir / 'gh'
        foreign_body = '#!/usr/bin/env bash\necho custom-gh\n'
        foreign.write_text(foreign_body, encoding='utf-8')
        foreign.chmod(0o755)

        res = self.run_helper('apply')
        self.assertNotEqual(res.returncode, 0)
        self.assertIn('refusing to overwrite existing non-Groundwork file', res.stderr)
        # Foreign file must stay untouched and owned config must not be left behind.
        self.assertEqual(foreign.read_text(encoding='utf-8'), foreign_body)
        self.assertFalse((self.home / '.config/groundwork/github-https.gitconfig').exists())

        # If github-https.gitconfig already exists while a non-Groundwork gh sits at wrapper_dir/gh,
        # doctor reports the non-Groundwork file with a fix.
        foreign.unlink()
        self.assertEqual(self.run_helper('apply').returncode, 0)
        foreign.write_text(foreign_body, encoding='utf-8')
        foreign.chmod(0o755)

        problems, _ = gc.report(self.env)
        self.assertTrue(any('not the Groundwork owner-routed gh wrapper' in p and 'fix:' in p for p in problems), problems)

    def test_doctor_reports_missing_and_shadowed_gh_wrapper(self):
        gh_path = self.bin / 'gh'
        write_fake_gh(gh_path, ['jasondockery'])
        self.assertEqual(self.run_helper('apply').returncode, 0)

        wrapper = self.wrapper_dir / 'gh'
        self.assertTrue(wrapper.is_file())

        # Case 1: wrapper is installed, but real gh (self.bin, e.g. a trusted system location)
        # precedes wrapper_dir on PATH.
        shadowed_env = dict(self.env, PATH=f'{self.bin}:{self.wrapper_dir}',
                            GROUNDWORK_GH_TRUSTED_PATHS=str(gh_path))
        problems, _ = gc.report(shadowed_env)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(f'first gh on PATH is {gh_path}', problems[0])
        self.assertIn('fix:', problems[0])

        # Case 2: wrapper file is missing while real gh is still at a trusted location.
        wrapper.unlink()
        problems, _ = gc.report(dict(self.env, GROUNDWORK_GH_TRUSTED_PATHS=str(gh_path)))
        self.assertEqual(len(problems), 1, problems)
        self.assertIn('owner-routed gh wrapper is not installed', problems[0])
        self.assertIn('fix:', problems[0])

    def test_apply_does_not_roll_back_on_active_lock_file(self):
        gh_path = self.bin / 'gh'
        write_fake_gh(gh_path, ['jasondockery', 'work-acct'])

        # First apply succeeds and populates owned file, wrapper, and include.path.
        self.assertEqual(self.run_helper('apply').returncode, 0)
        owned = self.home / '.config/groundwork/github-https.gitconfig'
        wrapper = self.wrapper_dir / 'gh'
        owned_before = owned.read_bytes()
        wrapper_before = wrapper.read_bytes()
        self.assertTrue(gc.has_global_include(owned, self.env))

        # Place an active .lock file to simulate another concurrent setup holding the lock.
        lock_file = Path(f'{owned}.lock')
        lock_file.write_text('', encoding='utf-8')

        res = self.run_helper(
            'apply',
            '--map', 'jasondockery=jasondockery',
            '--map', 'work-org=work-acct',
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn('.lock exists:', res.stderr)
        # Existing owned file, wrapper, include.path, and the lock file must remain untouched.
        self.assertEqual(owned.read_bytes(), owned_before)
        self.assertEqual(wrapper.read_bytes(), wrapper_before)
        self.assertTrue(gc.has_global_include(owned, self.env))
        self.assertTrue(lock_file.exists())

        # Also prove an overlapping apply that started before the lock-holder wrote
        # owned/wrapper/include.path does not unlink the lock-holder's files on lock loss.
        lock_file.unlink()
        owned.unlink()
        wrapper.unlink()
        gc.unset_global_include(owned, self.env)

        fake_core = self.root / 'fake-core'
        fake_core.mkdir()
        shutil.copy2(REPO / 'core/git-credential/owner-credential-helper.sh', fake_core / 'owner-credential-helper.sh')
        fake_setup = fake_core / 'setup-github-https.sh'
        fake_setup.write_text(
            '#!/usr/bin/env bash\n'
            'set -eu\n'
            f'mkdir -p {str(owned.parent)!r} {str(self.wrapper_dir)!r}\n'
            f'printf "# lock-holder owned\\n" > {str(owned)!r}\n'
            f'printf "#!/usr/bin/env bash\\n# groundwork-gh-owner-wrapper\\n" > {str(wrapper)!r}\n'
            f'chmod 0755 {str(wrapper)!r}\n'
            f'git config --global --add include.path {str(owned)!r}\n'
            f': > {str(lock_file)!r}\n'
            f'printf "setup-github-https: %s.lock exists: another setup is running\\n" {str(owned)!r} >&2\n'
            'exit 1\n',
            encoding='utf-8',
        )
        fake_setup.chmod(0o755)

        contended = self.run_helper('apply', '--core-dir', str(fake_core))
        self.assertNotEqual(contended.returncode, 0)
        self.assertIn('.lock exists:', contended.stderr)
        self.assertTrue(owned.is_file())
        self.assertEqual(owned.read_text(encoding='utf-8'), '# lock-holder owned\n')
        self.assertTrue(wrapper.is_file())
        self.assertTrue(gc.has_global_include(owned, self.env))

    def test_symlink_at_wrapper_path_refused_by_apply_and_reported_by_doctor(self):
        gh_path = self.bin / 'gh'
        write_fake_gh(gh_path, ['jasondockery'])
        self.assertEqual(self.run_helper('apply').returncode, 0)

        owned = self.home / '.config/groundwork/github-https.gitconfig'
        owned_before = owned.read_bytes()
        wrapper = self.wrapper_dir / 'gh'
        wrapper.unlink()
        # Even a symlink pointing directly to core's gh-owner-wrapper.sh must be rejected.
        wrapper.symlink_to(REPO / 'core/git-credential/gh-owner-wrapper.sh')

        res = self.run_helper('apply')
        self.assertNotEqual(res.returncode, 0)
        self.assertIn('refusing to overwrite existing non-Groundwork file', res.stderr)
        self.assertTrue(wrapper.is_symlink())
        # Pre-lock refusal must not disturb existing owned file or include.path.
        self.assertEqual(owned.read_bytes(), owned_before)
        self.assertTrue(gc.has_global_include(owned, self.env))

        problems, _ = gc.report(self.env)
        self.assertTrue(any('symlink' in p and 'fix:' in p for p in problems), problems)

    def test_apply_layer_and_doctor_wire_git_credential(self):
        apply_text = APPLY.read_text(encoding='utf-8')
        self.assertIn('"$root/scripts/groundwork-git-credential.py" apply', apply_text)
        completeness = apply_text.split('Fail before installing')[1].split('}')[0]
        self.assertIn('"$root/scripts/groundwork-git-credential.py"', completeness)

        doctor_text = DOCTOR.read_text(encoding='utf-8')
        self.assertIn('def git_credential_report(', doctor_text)
        self.assertIn('groundwork-git-credential.py', doctor_text)

        apply_layer_text = (REPO / 'scripts/apply-layer.sh').read_text(encoding='utf-8')
        banner = 'echo "Checking GitHub HTTPS credential helper..."'
        invoke = 'python3 "$root/scripts/groundwork-git-credential.py" apply'
        self.assertIn(banner, apply_layer_text)
        self.assertLess(apply_layer_text.index(banner), apply_layer_text.index(invoke))

    def test_sigterm_during_setup_reaps_isolated_grandchild_and_rolls_back(self):
        import signal
        import time

        gh_path = self.bin / 'gh'
        write_fake_gh(gh_path, ['jasondockery'])
        # Fake core directory whose setup-github-https.sh writes a partial owned file,
        # spawns a SIGTERM-ignoring grandchild, and sleeps.
        fake_core = self.root / 'fake-core'
        fake_core.mkdir()
        shutil.copy2(REPO / 'core/git-credential/owner-credential-helper.sh', fake_core / 'owner-credential-helper.sh')
        pid_file = self.root / 'gc-grandchild.pid'
        ready = self.root / 'gc-ready'
        owned = self.home / '.config/groundwork/github-https.gitconfig'
        fake_setup = fake_core / 'setup-github-https.sh'
        lock = Path(f'{owned}.lock')
        fake_setup.write_text(
            '#!/usr/bin/env bash\n'
            f'mkdir -p "{owned.parent}"\n'
            f': > "{lock}"\n'
            f'trap \'rm -f "{lock}"\' EXIT\n'
            'trap "exit 143" TERM\n'
            f'printf "# partial\\n" > "{owned}"\n'
            f'printf "setup-github-https: wrote %s\\n" "{owned}"\n'
            f'"{sys.executable}" -c "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)" &\n'
            f'printf "%s" "$!" > "{pid_file}"\n'
            f'printf "ok" > "{ready}"\n'
            'sleep 30 &\n'
            'wait $!\n',
            encoding='utf-8',
        )
        fake_setup.chmod(0o755)

        with subprocess.Popen(
            [sys.executable, str(REPO / 'scripts/groundwork-git-credential.py'), 'apply',
             '--core-dir', str(fake_core), '--wrapper-dir', str(self.wrapper_dir)],
            env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ) as proc:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not ready.exists():
                time.sleep(0.05)
            self.assertTrue(ready.exists(), 'fake setup did not start')
            grand_pid = int(pid_file.read_text().strip())

            def cleanup_grand():
                try:
                    os.kill(grand_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

            self.addCleanup(cleanup_grand)
            proc.terminate()
            proc.wait(timeout=5)
            self.assertEqual(proc.returncode, -signal.SIGTERM)
        # Grandchild was killed via -pgid teardown, lock was released, and partial owned file was rolled back.
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                os.kill(grand_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        with self.assertRaises(ProcessLookupError):
            os.kill(grand_pid, 0)
        self.assertFalse(lock.exists(), 'github-https.gitconfig.lock was left behind on SIGTERM')
        self.assertFalse(owned.exists(), 'partial github-https.gitconfig was not rolled back on SIGTERM')


if __name__ == '__main__':
    unittest.main()
