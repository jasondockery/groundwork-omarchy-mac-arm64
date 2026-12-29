"""Commit identity guard install (decision 0017), against fixture HOMEs only."""
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
HELPER = REPO / 'scripts/groundwork-commit-guard.py'
GUARD = REPO / 'core/commit-guard/commit-identity-guard.sh'
APPLY_LAYER = REPO / 'scripts/apply-layer.sh'


OWNED = {
    'ssh': 'git@github.com:jasondockery/fixture.git',
    'https': 'https://github.com/jasondockery/fixture.git',
    'ssh-url': 'ssh://git@github.com/jasondockery/fixture.git',
    'mixed-case': 'https://github.com/JasonDockery/fixture.git',
    'upper-case': 'git@github.com:JASONDOCKERY/fixture.git',
    'alias': 'git@github-personal:jasondockery/x.git',
    'alias-mixed-case': 'git@github-personal:JasonDockery/x.git',
    'ssh-port': 'ssh://git@github.com:22/jasondockery/x',
    'ssh-port-443': 'ssh://git@ssh.github.com:443/JasonDockery/x',
    'ssh-alias': 'ssh://github-personal/jasondockery/x',
}
NOT_OWNED = {
    'alias-employer': 'git@github-personal:EmployerCorp/x.git',
    'alias-longer-owner': 'git@github-personal:jasondockery2/x',
    'https-longer-owner': 'https://github.com/jasondockery2/x.git',
    'ssh-longer-owner': 'ssh://github-personal/jasondockery2/x',
    'ssh-port-longer-owner': 'ssh://git@github.com:22/jasondockery2/x',
    'ssh-other-owner-path': 'ssh://github-personal/other/jasondockery/x',
}
EMPLOYER = 'git@github.com:example-employer/fixture.git'
BAD_MESSAGE = 'm\n\nCo-authored-by: A <a@example.com>'


class CommitGuardTests(unittest.TestCase):
    def setUp(self):
        if not GUARD.exists():
            if os.environ.get('CI'):
                self.fail('core submodule is not checked out')
            self.skipTest('core submodule is not checked out')
        self.temp = tempfile.TemporaryDirectory(prefix='groundwork-commit-guard-')
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / 'home'
        self.home.mkdir()
        self.gw = self.home / '.config/groundwork'
        self.hooks = self.gw / 'git-hooks'
        self.settings = self.home / '.claude/settings.json'
        self.env = {'PATH': os.environ['PATH'], 'HOME': str(self.home), 'GIT_CONFIG_NOSYSTEM': '1'}

    def helper(self, *args, **extra):
        env = dict(self.env)
        env.update(extra)
        return subprocess.run(['python3', '-B', str(HELPER), *args], env=env, text=True,
                              capture_output=True, timeout=30)

    def apply(self, **extra):
        return self.helper('apply', '--guard', str(GUARD), **extra)

    def git(self, *args, cwd=None, **extra):
        env = dict(self.env, GIT_AUTHOR_NAME='T', GIT_AUTHOR_EMAIL='t@example.com',
                   GIT_COMMITTER_NAME='T', GIT_COMMITTER_EMAIL='t@example.com')
        env.update(extra)
        return subprocess.run(['git', *args], cwd=cwd or self.home, env=env, text=True,
                              capture_output=True, timeout=30)

    def snapshot(self):
        state = {}
        for path in sorted(self.home.rglob('*')):
            if path.is_symlink():
                state[str(path)] = ('link', os.readlink(path))
            elif path.is_file():
                state[str(path)] = ('file', path.read_bytes(), path.stat().st_mtime_ns)
        return state

    def make_repo(self, remote=OWNED['ssh'], name='repo'):
        repo = self.home / name
        repo.mkdir()
        self.git('init', '-q', '-b', 'main', cwd=repo)
        if remote:
            self.git('remote', 'add', 'origin', remote, cwd=repo)
        (repo / 'f').write_text('x')
        self.git('add', 'f', cwd=repo)
        return repo

    def test_install(self):
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.readlink(self.hooks / 'commit-identity-guard.sh'), str(GUARD))
        for name in ('commit-msg', 'pre-push', 'pre-commit'):
            self.assertEqual(os.readlink(self.hooks / name), 'dispatch')
        self.assertTrue(os.access(self.hooks / 'dispatch', os.X_OK))
        self.assertEqual(self.git('config', '--global', 'core.hooksPath').stdout.strip(), '')
        self.assertIn(str(self.hooks), (self.gw / 'commit-guard.gitconfig').read_text())
        includes = self.git('config', '--file', str(self.home / '.config/git/config'),
                            '--get-regexp', r'^includeif\..*\.path$').stdout.splitlines()
        self.assertEqual(len(includes), 5)
        self.assertFalse((self.home / '.gitconfig').exists())
        self.assertEqual((self.gw / 'commit-denylist').read_text(), '')
        self.assertEqual(json.loads(self.settings.read_text()), {'attribution': {'commit': '', 'pr': ''}})
        self.assertTrue(os.access(self.home / '.local/bin/groundwork-commit-guard', os.X_OK))

    def test_hooks_block_coauthor_and_keep_repo_hook(self):
        self.apply()
        repo = self.make_repo()
        marker = self.home / 'repo-hook-ran'
        hook = repo / '.git/hooks/pre-commit'
        hook.write_text(f'#!/bin/sh\ntouch {marker}\n')
        hook.chmod(hook.stat().st_mode | stat.S_IXUSR)
        bad = self.git('commit', '-q', '-m', 'm\n\nCo-authored-by: A <a@example.com>', cwd=repo)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn('groundwork-commit-guard off', bad.stderr)
        self.assertTrue(marker.exists())
        self.assertEqual(self.git('commit', '-q', '-m', 'clean', cwd=repo).returncode, 0)

    def test_pre_push_blocks_and_forwards_stdin(self):
        self.apply()
        remote = self.home / 'remote.git'
        self.git('init', '-q', '--bare', str(remote))
        repo = self.make_repo(remote=str(remote))
        self.git('remote', 'add', 'owned', OWNED['ssh'], cwd=repo)
        self.git('commit', '-q', '-m', 'ok', cwd=repo)
        seen = self.home / 'stdin-seen'
        hook = repo / '.git/hooks/pre-push'
        hook.write_text(f'#!/bin/sh\ncat > {seen}\n')
        hook.chmod(hook.stat().st_mode | stat.S_IXUSR)
        self.assertEqual(self.git('push', '-q', 'origin', 'main', cwd=repo).returncode, 0)
        self.assertIn('refs/heads/main', seen.read_text())
        (repo / 'g').write_text('y')
        self.git('add', 'g', cwd=repo)
        self.git('commit', '-q', '--no-verify', '-m', 'x\n\nco-authored-by: A <a@example.com>', cwd=repo)
        self.assertNotEqual(self.git('push', '-q', 'origin', 'main', cwd=repo).returncode, 0)

    def test_every_owned_url_form_is_blocked(self):
        self.apply()
        for form, url in OWNED.items():
            repo = self.make_repo(remote=url, name='repo-' + form)
            result = self.git('commit', '-q', '-m', BAD_MESSAGE, cwd=repo)
            self.assertNotEqual(result.returncode, 0, form)
            self.assertIn('Co-authored-by', result.stderr, form)

    def test_employer_remote_and_other_repos_are_untouched(self):
        self.apply()
        cases = [('employer', EMPLOYER), ('no-remote', None)] + list(NOT_OWNED.items())
        for name, remote in cases:
            repo = self.make_repo(remote=remote, name=name)
            result = self.git('commit', '-q', '-m', BAD_MESSAGE, cwd=repo)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.git('config', '--get', 'core.hooksPath', cwd=repo).stdout.strip(), '')

    def test_core_pattern_list_drives_five_keys(self):
        self.apply()
        target = self.home / '.config/git/config'
        keys = subprocess.run(['git', 'config', '--file', str(target), '--get-regexp', r'^includeif\.'],
                              env=self.env, text=True, capture_output=True).stdout.splitlines()
        self.assertEqual(len(keys), 5, keys)
        self.assertTrue(any('ssh://*/[jJ]' in key for key in keys), keys)

    def test_ssh_forms_with_temp_global_config(self):
        # Real git, a from-scratch env, and a temp GIT_CONFIG_GLOBAL as the config file.
        self.apply()
        config = self.home / 'global.gitconfig'
        config.write_text((self.home / '.config/git/config').read_text())
        env = {'PATH': os.environ['PATH'], 'HOME': str(self.home), 'XDG_CONFIG_HOME': str(self.home / 'xdg'),
               'GIT_CONFIG_GLOBAL': str(config), 'GIT_CONFIG_NOSYSTEM': '1'}
        hooks = str(self.hooks)
        for name, url in {**OWNED, **NOT_OWNED}.items():
            repo = self.home / ('probe-' + name)
            subprocess.run(['git', 'init', '-q', str(repo)], env=env, check=True, capture_output=True)
            subprocess.run(['git', '-C', str(repo), 'remote', 'add', 'origin', url], env=env, check=True)
            got = subprocess.run(['git', '-C', str(repo), 'config', '--get', 'core.hooksPath'],
                                 env=env, text=True, capture_output=True).stdout.strip()
            self.assertEqual(got, hooks if name in OWNED else '', name)

    def test_apply_adds_only_the_missing_key_and_doctor_reports_it_until_then(self):
        self.apply()
        target = self.home / '.config/git/config'
        keys = subprocess.run(['git', 'config', '--file', str(target), '--name-only', '--get-regexp', r'^includeif\.'],
                              env=self.env, text=True, capture_output=True).stdout.split()
        fifth = [k for k in keys if k.startswith('includeif.hasconfig:remote.*.url:ssh://*/')]
        self.assertEqual(len(fifth), 1, keys)
        subprocess.run(['git', 'config', '--file', str(target), '--unset', fifth[0]], env=self.env, check=True)
        subprocess.run(['git', 'config', '--file', str(target), 'user.keep', 'me'], env=self.env, check=True)
        before = self.snapshot()
        self.assertIn('the owned-repository hook scope is not set up', self.helper('doctor').stdout)
        again = self.apply()
        self.assertEqual(again.returncode, 0, again.stderr)
        after = subprocess.run(['git', 'config', '--file', str(target), '--name-only', '--list'],
                               env=self.env, text=True, capture_output=True).stdout.split()
        self.assertEqual(sorted(after), sorted(keys + ['user.keep']))
        self.assertIn('hooks apply to repositories', self.helper('doctor').stdout)
        self.assertNotEqual(self.snapshot(), before)

    def test_inline_comments_in_pattern_list_are_stripped(self):
        pin = self.home / 'pin/commit-guard'
        pin.mkdir(parents=True)
        (pin / 'commit-identity-guard.sh').write_text(GUARD.read_text())
        (pin / 'commit-identity-guard.sh').chmod(0o755)
        (pin / 'owner-remote-patterns').write_text('# c\nhttps://github.com/<owner>/**  # inline\n')
        result = self.helper('apply', '--guard', str(pin / 'commit-identity-guard.sh'))
        self.assertEqual(result.returncode, 0, result.stderr)
        keys = subprocess.run(['git', 'config', '--file', str(self.home / '.config/git/config'), '--name-only', '--list'],
                              env=self.env, text=True, capture_output=True).stdout.split()
        self.assertEqual([k for k in keys if k.startswith('includeif.')],
                         ['includeif.hasconfig:remote.*.url:https://github.com/[jJ][aA][sS][oO][nN][dD][oO][cC][kK][eE][rR][yY]/**.path'])

    def test_missing_pattern_list_fails_closed(self):
        fake = self.home / 'pin/commit-guard'
        fake.mkdir(parents=True)
        (fake / 'commit-identity-guard.sh').symlink_to(GUARD)
        # The list is looked up beside the resolved guard, so copy the script instead of linking it.
        (fake / 'commit-identity-guard.sh').unlink()
        (fake / 'commit-identity-guard.sh').write_text(GUARD.read_text())
        (fake / 'commit-identity-guard.sh').chmod(0o755)
        result = self.helper('apply', '--guard', str(fake / 'commit-identity-guard.sh'))
        self.assertEqual(result.returncode, 1)
        self.assertIn('owner-remote-patterns', result.stderr)
        self.assertFalse((self.home / '.config/git/config').exists())
        self.assertFalse(self.hooks.exists())
        self.assertFalse((self.gw / 'commit-guard.gitconfig').exists())

    def test_userinfo_urls_are_not_matched(self):
        self.apply()
        repo = self.make_repo(remote='https://user@github.com/jasondockery/x.git')
        self.assertEqual(self.git('commit', '-q', '-m', BAD_MESSAGE, cwd=repo).returncode, 0)

    def test_no_remote_commit_allowed_but_pre_push_catches_it_once_owned(self):
        self.apply()
        remote = self.home / 'remote.git'
        self.git('init', '-q', '--bare', str(remote))
        repo = self.make_repo(remote=str(remote))
        self.assertEqual(self.git('commit', '-q', '-m', BAD_MESSAGE, cwd=repo).returncode, 0)
        self.git('remote', 'add', 'owned', OWNED['https'], cwd=repo)
        blocked = self.git('push', '-q', 'origin', 'main', cwd=repo)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn('Co-authored-by', blocked.stderr)

    def test_old_git_warns_and_activates_nothing(self):
        real = subprocess.run(['which', 'git'], env=self.env, text=True, capture_output=True).stdout.strip()
        fakebin = Path(self.temp.name) / 'fakebin'
        fakebin.mkdir()
        shim = fakebin / 'git'
        shim.write_text(f'#!/bin/sh\nif [ "$1" = "--version" ]; then echo "git version 2.30.2"; exit 0; fi\nexec {real} "$@"\n')
        shim.chmod(0o755)
        result = self.apply(PATH=f"{fakebin}:{self.env['PATH']}")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('git 2.36 or newer', result.stdout)
        self.assertFalse((self.gw / 'commit-guard.gitconfig').exists())
        self.assertFalse((self.home / '.config/git/config').exists())

    def test_missing_guard_target_warns(self):
        self.apply()
        link = self.hooks / 'commit-identity-guard.sh'
        link.unlink()
        link.symlink_to(self.home / 'nowhere')
        repo = self.make_repo()
        result = self.git('commit', '-q', '-m', BAD_MESSAGE, cwd=repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('pinned commit identity guard is missing', result.stderr)

    def test_previous_global_hookspath_from_this_installer_is_removed(self):
        xdg = self.home / '.config/git/config'
        xdg.parent.mkdir(parents=True)
        self.git('config', '--file', str(xdg), 'core.hooksPath', str(self.hooks))
        self.apply()
        self.assertEqual(self.git('config', '--global', 'core.hooksPath').stdout.strip(), '')

    def test_doctor_lists_owned_repos_that_bypass_the_guard(self):
        self.apply()
        code = self.home / 'code'
        code.mkdir()
        for name, hooks_path in (('husky-repo', '.husky'), ('plain-repo', None)):
            repo = code / name
            repo.mkdir()
            self.git('init', '-q', cwd=repo)
            self.git('remote', 'add', 'origin', OWNED['ssh'], cwd=repo)
            if hooks_path:
                self.git('config', 'core.hooksPath', hooks_path, cwd=repo)
        result = self.helper('doctor')
        self.assertIn('guard bypassed by its own core.hooksPath: ' + str(code / 'husky-repo'), result.stdout)
        self.assertNotIn(str(code / 'plain-repo'), result.stdout)

    def test_denylist_blocks_identity(self):
        self.apply()
        (self.gw / 'commit-denylist').write_text('blocked-fixture-name\n')
        repo = self.make_repo()
        result = self.git('commit', '-q', '-m', 'm', cwd=repo, GIT_AUTHOR_NAME='Blocked-Fixture-Name')
        self.assertNotEqual(result.returncode, 0)

    def test_existing_hookspath_is_preserved(self):
        (self.home / '.gitconfig').write_text('[core]\n\thooksPath = /somewhere/else\n')
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('already set to /somewhere/else', result.stdout)
        self.assertEqual(self.git('config', '--global', 'core.hooksPath').stdout.strip(), '/somewhere/else')
        self.assertFalse((self.home / '.config/git/config').exists())
        self.assertEqual((self.home / '.gitconfig').read_text(), '[core]\n\thooksPath = /somewhere/else\n')

    def test_gitconfig_hookspath_overrides_ours(self):
        self.apply()
        (self.home / '.gitconfig').write_text('[core]\n\thooksPath = /mine\n')
        self.assertEqual(self.git('config', '--global', 'core.hooksPath').stdout.strip(), '/mine')

    def test_existing_attribution_is_preserved(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(json.dumps(
            {'model': 'x', 'attribution': {'commit': 'Mine', 'other': 1}, 'hooks': {'a': [1]}}))
        self.apply()
        merged = json.loads(self.settings.read_text())
        self.assertEqual(merged['attribution'], {'commit': 'Mine', 'other': 1, 'pr': ''})
        self.assertEqual((merged['model'], merged['hooks']), ('x', {'a': [1]}))

    def test_fully_set_attribution_is_not_rewritten(self):
        self.settings.parent.mkdir(parents=True)
        text = json.dumps({'attribution': {'commit': 'A', 'pr': 'B'}})
        self.settings.write_text(text)
        self.apply()
        self.assertEqual(self.settings.read_text(), text)
        self.assertEqual(list(self.settings.parent.glob('settings.json.bak.*')), [])

    def test_json_merge_keeps_keys_mode_and_numbered_backups(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text('{"env": {"A": "1"}, "permissions": {"allow": ["x"]}}')
        self.settings.chmod(0o600)
        self.apply()
        merged = json.loads(self.settings.read_text())
        self.assertEqual((merged['env'], merged['permissions']), ({'A': '1'}, {'allow': ['x']}))
        self.assertEqual(stat.S_IMODE(self.settings.stat().st_mode), 0o600)
        self.assertEqual(json.loads((self.settings.parent / 'settings.json.bak.1').read_text())['env'], {'A': '1'})
        self.settings.write_text('{"attribution": {}, "k": 1}')
        self.apply()
        self.assertTrue((self.settings.parent / 'settings.json.bak.2').exists())
        self.assertTrue((self.settings.parent / 'settings.json.bak.1').exists())

    def test_invalid_settings_json_is_left_untouched(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text('{not json')
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.settings.read_text(), '{not json')
        self.assertIn('not a JSON object', result.stdout)

    def test_symlinked_settings_keep_the_link(self):
        real = self.home / 'dotfiles/settings.json'
        real.parent.mkdir(parents=True)
        real.write_text('{"k": 1}')
        self.settings.parent.mkdir(parents=True)
        self.settings.symlink_to(real)
        self.apply()
        self.assertTrue(self.settings.is_symlink())
        self.assertEqual(json.loads(real.read_text())['k'], 1)
        self.assertEqual(json.loads(real.read_text())['attribution'], {'commit': '', 'pr': ''})

    def test_existing_denylist_is_not_touched(self):
        self.gw.mkdir(parents=True)
        (self.gw / 'commit-denylist').write_text('keep-me\n')
        self.apply()
        self.assertEqual((self.gw / 'commit-denylist').read_text(), 'keep-me\n')

    def test_rerun_changes_nothing(self):
        self.apply()
        before = self.snapshot()
        again = self.apply()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(again.stdout, '')
        self.assertEqual(self.snapshot(), before)

    def test_xdg_config_home_is_honored(self):
        xdg = Path(self.temp.name) / 'xdg'
        result = self.apply(XDG_CONFIG_HOME=str(xdg))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((xdg / 'groundwork/commit-denylist').exists())
        self.assertTrue((xdg / 'groundwork/git-hooks/pre-push').is_symlink())
        self.assertFalse(self.gw.exists())

    def test_opt_out_installs_nothing_and_on_restores(self):
        self.assertEqual(self.helper('off').returncode, 0)
        self.assertTrue((self.gw / 'commit-guard-off').exists())
        result = self.apply()
        self.assertIn('opted out', result.stdout)
        self.assertFalse(self.hooks.exists())
        self.assertFalse(self.settings.exists())
        self.assertFalse((self.gw / 'commit-denylist').exists())
        self.assertEqual(self.helper('on').returncode, 0)
        self.assertFalse((self.gw / 'commit-guard-off').exists())
        self.apply()
        self.assertTrue(self.hooks.exists())

    def test_opt_out_flag_and_env_disable_installed_hooks(self):
        self.apply()
        repo = self.make_repo()
        message = 'm\n\nCo-authored-by: A <a@example.com>'
        by_env = self.git('commit', '-q', '-m', message, cwd=repo, GROUNDWORK_COMMIT_GUARD='off')
        self.assertEqual(by_env.returncode, 0, by_env.stderr)
        (repo / 'g').write_text('y')
        self.git('add', 'g', cwd=repo)
        self.helper('off')
        by_flag = self.git('commit', '-q', '-m', message, cwd=repo)
        self.assertEqual(by_flag.returncode, 0, by_flag.stderr)

    def test_foreign_command_is_not_replaced(self):
        target = self.home / '.local/bin/groundwork-commit-guard'
        target.parent.mkdir(parents=True)
        target.write_text('#!/bin/sh\necho mine\n')
        self.apply()
        self.assertEqual(target.read_text(), '#!/bin/sh\necho mine\n')

    def test_doctor_reports_guard_output(self):
        self.apply()
        result = self.helper('doctor')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('hooks apply to repositories with a github.com remote owned by this user', result.stdout)
        self.assertIn('Claude Code attribution commit and pr are empty', result.stdout)

    def test_doctor_reports_opt_out_and_missing_install(self):
        self.helper('off')
        result = self.helper('doctor')
        self.assertIn('opted out', result.stdout)
        self.assertIn('not installed', result.stdout)

    def test_installer_writes_no_names_or_denylist_values(self):
        self.apply()
        self.assertEqual((self.gw / 'commit-denylist').stat().st_size, 0)
        written = sorted(str(p.relative_to(self.home)) for p in self.home.rglob('*')
                         if p.is_file() and not p.is_symlink())
        self.assertEqual(written, [
            '.claude/settings.json', '.config/git/config', '.config/groundwork/commit-denylist',
            '.config/groundwork/commit-guard.gitconfig', '.config/groundwork/git-hooks/dispatch',
            '.local/bin/groundwork-commit-guard'])
        for rel in ('.claude/settings.json', '.config/groundwork/commit-guard.gitconfig'):
            self.assertNotIn('@', (self.home / rel).read_text(), rel)

    def test_apply_layer_requires_and_runs_the_helper(self):
        text = APPLY_LAYER.read_text()
        self.assertIn('groundwork-commit-guard.py" apply --guard "$root/core/commit-guard/commit-identity-guard.sh"', text)
        self.assertIn('"$root/scripts/groundwork-commit-guard.py"', text.split('Fail before installing')[1].split('}')[0])

    def test_user_email_scoping_overrides_work_global_email_in_owned_repos_only(self):
        (self.home / '.gitconfig').write_text('[user]\n\tname = Work User\n\temail = work@corp.example\n')
        result = self.helper('apply', '--guard', str(GUARD),
                             '--user-email', 'personal@example.com',
                             '--user-name', 'Personal User')
        self.assertEqual(result.returncode, 0, result.stderr)
        owned = self.make_repo(remote=OWNED['ssh'], name='owned-repo')
        work = self.make_repo(remote=EMPLOYER, name='work-repo')
        self.assertEqual(
            subprocess.run(['git', '-C', str(owned), 'config', '--get', 'user.email'],
                           env=self.env, text=True, capture_output=True).stdout.strip(),
            'personal@example.com',
        )
        self.assertEqual(
            subprocess.run(['git', '-C', str(owned), 'config', '--get', 'user.name'],
                           env=self.env, text=True, capture_output=True).stdout.strip(),
            'Personal User',
        )
        self.assertEqual(
            subprocess.run(['git', '-C', str(work), 'config', '--get', 'user.email'],
                           env=self.env, text=True, capture_output=True).stdout.strip(),
            'work@corp.example',
        )
        # Routine no-arg apply preserves the scoped personal identity and is idempotent.
        before = self.snapshot()
        rerun = self.apply()
        self.assertEqual(rerun.returncode, 0, rerun.stderr)
        self.assertEqual(rerun.stdout, '')
        self.assertEqual(self.snapshot(), before)
        doc = self.helper('doctor')
        self.assertIn('scoped personal user.email is set', doc.stdout)

    def test_env_commit_email_is_noop_when_global_email_already_matches(self):
        (self.home / '.gitconfig').write_text('[user]\n\temail = personal@example.com\n')
        result = self.apply(GROUNDWORK_COMMIT_EMAIL='personal@example.com')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('@', (self.gw / 'commit-guard.gitconfig').read_text())

    def test_mapped_owner_from_github_https_accounts_conf_is_scoped(self):
        self.gw.mkdir(parents=True)
        (self.gw / 'github-https-accounts.conf').write_text(
            '# comment\n'
            'extra-org=jasondockery\n'
            'other-org=other-account\n'
        )
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.stderr)
        extra_repo = self.make_repo(remote='https://github.com/extra-org/demo.git', name='extra-repo')
        other_repo = self.make_repo(remote='https://github.com/other-org/demo.git', name='other-repo')
        self.assertNotEqual(self.git('commit', '-q', '-m', BAD_MESSAGE, cwd=extra_repo).returncode, 0)
        self.assertEqual(self.git('commit', '-q', '-m', BAD_MESSAGE, cwd=other_repo).returncode, 0)

    def test_invalid_user_email_flag_exits_2(self):
        bad_nl = self.helper('apply', '--guard', str(GUARD), '--user-email', 'a@b.com\n[core]')
        self.assertEqual(bad_nl.returncode, 2)
        bad_empty = self.helper('apply', '--guard', str(GUARD), '--user-email', '   ')
        self.assertEqual(bad_empty.returncode, 2)

    def test_apply_reorders_includeif_after_trailing_user_and_doctor_catches_misordering(self):
        gitconfig = self.home / '.gitconfig'
        gitconfig.write_text('[user]\n\tname = Work User\n\temail = work@corp.example\n')
        res = self.helper('apply', '--guard', str(GUARD),
                          '--user-email', 'personal@example.com',
                          '--user-name', 'Personal User')
        self.assertEqual(res.returncode, 0, res.stderr)
        # Append a trailing [user] section after Groundwork's includeIf entries.
        gitconfig.write_text(gitconfig.read_text() + '\n[user]\n\temail = work-override@corp.example\n')
        doc_bad = self.helper('doctor')
        self.assertEqual(doc_bad.returncode, 1)
        self.assertIn('appears after Groundwork includeIf', doc_bad.stdout)
        # Re-applying reorders includeIf entries after [user].
        reapply = self.apply()
        self.assertEqual(reapply.returncode, 0, reapply.stderr)
        doc_ok = self.helper('doctor')
        self.assertEqual(doc_ok.returncode, 0, doc_ok.stdout)
        owned = self.make_repo(remote=OWNED['ssh'], name='owned-reordered')
        work = self.make_repo(remote=EMPLOYER, name='work-reordered')
        self.assertEqual(
            subprocess.run(['git', '-C', str(owned), 'config', '--get', 'user.email'],
                           env=self.env, text=True, capture_output=True).stdout.strip(),
            'personal@example.com',
        )
        self.assertEqual(
            subprocess.run(['git', '-C', str(work), 'config', '--get', 'user.email'],
                           env=self.env, text=True, capture_output=True).stdout.strip(),
            'work-override@corp.example',
        )

    def test_doctor_catches_xdg_includeif_overridden_by_home_gitconfig_and_apply_migrates(self):
        # Initial install without ~/.gitconfig writes includeIf to XDG config.
        self.assertEqual(self.apply().returncode, 0)
        xdg_cfg = self.home / '.config/git/config'
        self.assertTrue(xdg_cfg.is_file())
        # Later, ~/.gitconfig appears with a [user] block.
        (self.home / '.gitconfig').write_text('[user]\n\temail = work@corp.example\n')
        doc_bad = self.helper('doctor')
        self.assertEqual(doc_bad.returncode, 1)
        self.assertIn('stale Groundwork includeIf entry', doc_bad.stdout)
        self.assertIn('appears after Groundwork includeIf', doc_bad.stdout)
        # Re-applying migrates includeIf to ~/.gitconfig and prunes XDG config.
        reapply = self.apply()
        self.assertEqual(reapply.returncode, 0, reapply.stderr)
        xdg_inc = subprocess.run(['git', 'config', '--file', str(xdg_cfg), '--get-regexp', r'^includeif\.'],
                                 env=self.env, text=True, capture_output=True).stdout.strip()
        self.assertEqual(xdg_inc, '')
        doc_ok = self.helper('doctor')
        self.assertEqual(doc_ok.returncode, 0, doc_ok.stdout)

    def test_removed_mapped_owner_is_pruned_and_reported_by_doctor(self):
        self.gw.mkdir(parents=True)
        conf = self.gw / 'github-https-accounts.conf'
        conf.write_text('extra-org=jasondockery\n')
        self.assertEqual(self.apply().returncode, 0)
        # Remove the mapped owner from accounts conf.
        conf.write_text('')
        doc_bad = self.helper('doctor')
        self.assertEqual(doc_bad.returncode, 1)
        self.assertIn('stale Groundwork includeIf entry', doc_bad.stdout)
        # Re-applying prunes the stale owner entries.
        self.assertEqual(self.apply().returncode, 0)
        doc_ok = self.helper('doctor')
        self.assertEqual(doc_ok.returncode, 0, doc_ok.stdout)

    def test_clearing_scoped_user_identity_with_unset_flags_and_empty_string(self):
        (self.home / '.gitconfig').write_text('[user]\n\tname = Work User\n\temail = work@corp.example\n')
        res = self.helper('apply', '--guard', str(GUARD),
                          '--user-email', 'personal@example.com',
                          '--user-name', 'Personal User')
        self.assertEqual(res.returncode, 0, res.stderr)
        include = self.gw / 'commit-guard.gitconfig'
        self.assertIn('personal@example.com', include.read_text())
        self.assertIn('Personal User', include.read_text())
        # Clear email via --unset-user-email while keeping name and hooksPath.
        res2 = self.helper('apply', '--guard', str(GUARD), '--unset-user-email',
                           GROUNDWORK_COMMIT_EMAIL='personal@example.com')
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertNotIn('personal@example.com', include.read_text())
        self.assertIn('Personal User', include.read_text())
        self.assertIn(str(self.hooks), include.read_text())
        # Clear name via --user-name "".
        res3 = self.helper('apply', '--guard', str(GUARD), '--user-name', '')
        self.assertEqual(res3.returncode, 0, res3.stderr)
        self.assertEqual(include.read_text(), f'[core]\n\thooksPath = {self.hooks}\n')
        self.assertEqual(self.helper('doctor').returncode, 0)
        # Set email again and clear via --user-email "".
        self.assertEqual(self.helper('apply', '--guard', str(GUARD), '--user-email', 'p@example.com').returncode, 0)
        self.assertIn('p@example.com', include.read_text())
        self.assertEqual(self.helper('apply', '--guard', str(GUARD), '--user-email', '').returncode, 0)
        self.assertNotIn('p@example.com', include.read_text())
        self.assertEqual(self.helper('doctor').returncode, 0)

    def test_invalid_utf8_in_accounts_conf_does_not_crash(self):
        self.gw.mkdir(parents=True)
        (self.gw / 'github-https-accounts.conf').write_bytes(b'# \xff\xfe invalid\nextra-org=jasondockery\n')
        res = self.apply()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.helper('doctor').returncode, 0)
        extra_repo = self.make_repo(remote='https://github.com/extra-org/demo.git', name='utf8-extra')
        self.assertNotEqual(self.git('commit', '-q', '-m', BAD_MESSAGE, cwd=extra_repo).returncode, 0)


if __name__ == '__main__':
    unittest.main()
