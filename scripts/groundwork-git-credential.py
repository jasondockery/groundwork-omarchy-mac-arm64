#!/usr/bin/env python3
# Groundwork Omarchy owner-routed GitHub HTTPS credentials (issue #187, groundwork-core#57)
"""Wire groundwork-core's git-credential scripts into setup/apply and doctor.

Calls core/git-credential/setup-github-https.sh on apply and
core/git-credential/check-github-https.sh in groundwork-doctor without copying
core's credential-routing logic.

Safety invariants:
- Never writes or activates SSH-to-HTTPS `insteadOf` / `pushInsteadOf` rewrites.
- Checks `gh` presence and `gh auth token -h github.com -u <account>` BEFORE
  invoking core's setup script. Core's setup writes its owned gitconfig before
  verifying, and a mapped owner with no token makes owner-credential-helper.sh
  answer `quit=1`, which stops git and breaks existing pushes. Unlogged-in
  accounts are reported and skipped so the owner helper is never left active
  for them.
- Never prints, logs, or stores any GitHub token.
- Never aborts setup/apply/update when gh is missing or an account is logged out.

Subcommands:
  apply [--map OWNER=ACCOUNT]... [--core-dir PATH]
  doctor [--core-dir PATH]

Exit status: 0 ok/skipped cleanly, 1 failed, 2 usage.
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

# Personal Apple Silicon Omarchy machines map the personal GitHub owner to the
# matching gh account, consistent with scripts/groundwork-commit-guard.py.
DEFAULT_OWNER_MAP = (('jasondockery', 'jasondockery'),)
GH_PROBE_SECONDS = 10
SETUP_TIMEOUT_SECONDS = 30
DOCTOR_TIMEOUT_SECONDS = 10
CODE_DIR_NAMES = ('code', 'worktrees')


def default_core_dir():
    return Path(__file__).resolve().parents[1] / 'core' / 'git-credential'


def home_dir(environ):
    return Path(environ.get('HOME') or str(Path.home()))


def owned_file(environ):
    """Matches core/git-credential/github-https-lib.sh:owned_file()."""
    xdg = environ.get('XDG_CONFIG_HOME') or ''
    if xdg:
        return Path(xdg) / 'groundwork' / 'github-https.gitconfig'
    return home_dir(environ) / '.config' / 'groundwork' / 'github-https.gitconfig'


def find_gh(core_dir, environ):
    """Resolve gh using core's own lookup order (owner-credential-helper.sh gh-path)."""
    helper = Path(core_dir) / 'owner-credential-helper.sh'
    if helper.is_file():
        try:
            result = subprocess.run(
                ['bash', str(helper), 'gh-path'],
                env=environ,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors='replace',
                timeout=GH_PROBE_SECONDS,
            )
            if result.returncode == 0:
                candidate = result.stdout.strip()
                if candidate and os.access(candidate, os.X_OK):
                    return candidate
            return None
        except (OSError, subprocess.TimeoutExpired):
            return None
    # Fallback only when core's helper is absent (used by doctor to decide whether
    # to report a missing core checkout).
    env_gh = environ.get('GROUNDWORK_GH') or ''
    if env_gh and os.access(env_gh, os.X_OK):
        return env_gh
    shim = home_dir(environ) / '.local' / 'share' / 'mise' / 'shims' / 'gh'
    if shim.is_file() and os.access(shim, os.X_OK):
        return str(shim)
    return shutil.which('gh', path=environ.get('PATH', ''))


def account_has_gh_token(gh_path, account, environ):
    """True when gh has a non-empty, whitespace-free token for account on github.com.

    Matches core/git-credential/owner-credential-helper.sh's token check.
    The token is never stored, returned, or printed.
    """
    probe_env = dict(environ)
    probe_env['GH_PROMPT_DISABLED'] = '1'
    try:
        result = subprocess.run(
            [gh_path, 'auth', 'token', '-h', 'github.com', '-u', account],
            env=probe_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors='replace',
            timeout=GH_PROBE_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if result.returncode != 0:
        return False
    token = result.stdout.rstrip('\r\n')
    return bool(token) and not any(ch.isspace() for ch in token)


def unset_owned_accounts(owned, owners, environ):
    """Remove ghaccount.<owner> entries from an existing owned file without touching global gitconfig."""
    if not owned.is_file() or owned.is_symlink():
        return
    git_env = dict(environ)
    git_env['GIT_CONFIG_NOSYSTEM'] = '1'
    for owner in owners:
        try:
            subprocess.run(
                ['git', 'config', '--file', str(owned), '--unset-all', f'ghaccount.{owner.lower()}'],
                env=git_env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=GH_PROBE_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue


def parse_map_arg(value):
    if '=' not in value:
        raise ValueError(f'--map needs OWNER=ACCOUNT: {value}')
    owner, account = value.split('=', 1)
    if not owner or not account:
        raise ValueError(f'--map needs OWNER=ACCOUNT: {value}')
    return owner, account


def apply(environ, owner_map=DEFAULT_OWNER_MAP, core_dir=None):
    """Run core/git-credential/setup-github-https.sh for logged-in accounts only."""
    core_path = Path(core_dir) if core_dir is not None else default_core_dir()
    setup_script = core_path / 'setup-github-https.sh'
    helper_script = core_path / 'owner-credential-helper.sh'
    if not setup_script.is_file() or not helper_script.is_file():
        print(
            f'GitHub HTTPS credentials: {core_path} is missing '
            '(is the core submodule checked out?); skipped.',
            file=sys.stderr,
        )
        return 1

    owned = owned_file(environ)
    gh_path = find_gh(core_path, environ)
    if not gh_path:
        print(
            'GitHub HTTPS credentials: gh is not installed; skipping owner-routed credential setup.',
            file=sys.stderr,
        )
        # If an earlier run wrote ghaccount.<owner> entries, remove them so the
        # owner helper cannot fail closed with quit=1 while gh is absent.
        unset_owned_accounts(owned, [owner for owner, _ in owner_map], environ)
        return 0

    active = []
    skipped = []
    for owner, account in owner_map:
        if account_has_gh_token(gh_path, account, environ):
            active.append((owner, account))
        else:
            skipped.append((owner, account))

    for owner, account in skipped:
        print(
            f'GitHub HTTPS credentials: skipped {owner} -> {account} '
            f'({account} is not logged in to gh; run: '
            f'gh auth login --hostname github.com --git-protocol https).',
            file=sys.stderr,
        )

    if not active:
        # Never leave the owner helper active for an unlogged-in owner.
        if owned.is_file() and not owned.is_symlink():
            unset_owned_accounts(owned, [owner for owner, _ in skipped], environ)
        return 0

    cmd = ['bash', str(setup_script)]
    for owner, account in active:
        cmd.extend(['--map', f'{owner}={account}'])

    try:
        result = subprocess.run(
            cmd,
            env=environ,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors='replace',
            timeout=SETUP_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f'GitHub HTTPS credentials: setup-github-https.sh could not run ({error}).', file=sys.stderr)
        return 1

    if result.stdout:
        sys.stdout.write(result.stdout)
    if result.stderr:
        sys.stderr.write(result.stderr)
    return 0 if result.returncode == 0 else result.returncode


def code_roots(environ):
    """Existing code directories under HOME passed as --root to check-github-https.sh."""
    home = home_dir(environ)
    return [home / name for name in CODE_DIR_NAMES if (home / name).is_dir()]


def parse_check_output(stdout):
    """Parse ok:/FAIL:/fix: output from core/git-credential/check-github-https.sh."""
    problems = []
    ok_count = 0
    for raw in stdout.splitlines():
        line = raw.strip()
        if line.startswith('ok:'):
            ok_count += 1
        elif line.startswith('FAIL:'):
            problems.append(line[len('FAIL:'):].strip())
        elif line.startswith('fix:') and problems:
            fix = line[len('fix:'):].strip()
            problems[-1] = f'{problems[-1]} (fix: {fix})'
    return problems, ok_count


def report(environ, core_dir=None):
    """(problems, summary) for groundwork-doctor, or None when gh and config are absent."""
    core_path = Path(core_dir) if core_dir is not None else default_core_dir()
    owned = owned_file(environ)
    gh_path = find_gh(core_path, environ)
    if not owned.exists() and not gh_path:
        return None

    check_script = core_path / 'check-github-https.sh'
    if not check_script.is_file():
        return (['core/git-credential/check-github-https.sh is missing from this checkout.'], '')

    cmd = ['bash', str(check_script)]
    for root in code_roots(environ):
        cmd.extend(['--root', str(root)])

    try:
        result = subprocess.run(
            cmd,
            env=environ,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors='replace',
            timeout=DOCTOR_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return ([f'check-github-https.sh could not run: {error}'], '')

    problems, ok_count = parse_check_output(result.stdout)
    if problems:
        return (problems, '')
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f'check-github-https.sh exited {result.returncode}'
        return ([detail], '')
    return ([], f'owner-routed GitHub HTTPS ({ok_count} checks passed)')


def main(argv=None, environ=None):
    parser = argparse.ArgumentParser(
        prog='groundwork-git-credential',
        description='Wire groundwork-core git-credential setup and doctor checks.',
    )
    sub = parser.add_subparsers(dest='command', required=True)

    apply_parser = sub.add_parser('apply', help='Configure owner-routed GitHub HTTPS credentials for logged-in gh accounts.')
    apply_parser.add_argument('--map', dest='maps', action='append', metavar='OWNER=ACCOUNT',
                              help='Owner-to-account mapping (default: jasondockery=jasondockery).')
    apply_parser.add_argument('--core-dir', help=argparse.SUPPRESS)

    doctor_parser = sub.add_parser('doctor', help='Run core/git-credential/check-github-https.sh.')
    doctor_parser.add_argument('--core-dir', help=argparse.SUPPRESS)

    args = parser.parse_args(argv)
    env = dict(os.environ if environ is None else environ)

    if args.command == 'apply':
        if args.maps:
            try:
                owner_map = tuple(parse_map_arg(item) for item in args.maps)
            except ValueError as error:
                print(str(error), file=sys.stderr)
                return 2
        else:
            owner_map = DEFAULT_OWNER_MAP
        return apply(env, owner_map=owner_map, core_dir=args.core_dir)

    outcome = report(env, core_dir=args.core_dir)
    if outcome is None:
        print('GitHub HTTPS: skipped (gh and github-https.gitconfig are absent)')
        return 0
    problems, summary = outcome
    if problems:
        print(f'GitHub HTTPS: {len(problems)} problem{"s" if len(problems) != 1 else ""}')
        for line in problems:
            print(f'  {line}')
        return 1
    print(f'GitHub HTTPS: ok ({summary})')
    return 0


if __name__ == '__main__':
    sys.exit(main())
