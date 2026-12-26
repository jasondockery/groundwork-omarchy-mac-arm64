#!/usr/bin/env python3
# Groundwork Omarchy owner-routed GitHub HTTPS credentials (issue #187, groundwork-core#57)
"""Wire groundwork-core's git-credential scripts into setup/apply and doctor.

Calls core/git-credential/setup-github-https.sh on apply and
core/git-credential/check-github-https.sh in groundwork-doctor without copying
core's credential-routing logic.

Safety invariants:
- Never writes or activates SSH-to-HTTPS `insteadOf` / `pushInsteadOf` rewrites.
- Validates all `--map` arguments up front (matching core's syntax and
  case-insensitive duplicate checks) before probing `gh` or mutating any file.
- Checks `gh` presence and `gh auth token -h github.com -u <account>` BEFORE
  invoking core's setup script. Core's setup writes its owned gitconfig before
  verifying, and a mapped owner with no token makes owner-credential-helper.sh
  answer `quit=1`, which stops git and breaks existing pushes. Unlogged-in
  accounts are reported and excluded; when `gh` is missing or no mapped account
  has a token, any stale owned file and its `include.path` are deactivated so
  neither `quit=1` nor an empty `helper =` reset blocks existing helpers.
- Snapshots pre-run state before invoking `setup-github-https.sh` and rolls
  back `github-https.gitconfig` and `include.path` if setup fails verification.
- Preserves custom `ghaccount.*` mappings from `github-https.gitconfig` across
  routine no-arg `apply` reruns (still filtering through the `gh` token check).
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
import re
import shutil
import subprocess
import sys
import tempfile

# Personal Apple Silicon Omarchy machines map the personal GitHub owner to the
# matching gh account, consistent with scripts/groundwork-commit-guard.py.
DEFAULT_OWNER_MAP = (('jasondockery', 'jasondockery'),)
GH_PROBE_SECONDS = 10
SETUP_TIMEOUT_SECONDS = 30
DOCTOR_TIMEOUT_SECONDS = 10
CODE_DIR_NAMES = ('code', 'worktrees')

# Match core/git-credential/setup-github-https.sh validation rules.
OWNER_RE = re.compile(r'^[A-Za-z][A-Za-z0-9-]*$')
ACCOUNT_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9-]*$')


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


def global_gitconfig_path(environ):
    """Matches core/git-credential/setup-github-https.sh global config selection."""
    explicit = environ.get('GIT_CONFIG_GLOBAL') or ''
    if explicit:
        return Path(explicit)
    home = home_dir(environ)
    dot = home / '.gitconfig'
    xdg_home = environ.get('XDG_CONFIG_HOME') or str(home / '.config')
    xdg = Path(xdg_home) / 'git' / 'config'
    if dot.exists() or dot.is_symlink() or not (xdg.exists() or xdg.is_symlink()):
        return dot
    return xdg


def clean_git_env(environ):
    """Git environment with injected GIT_CONFIG_* overrides stripped and system config disabled."""
    env = dict(environ)
    for key in list(env):
        if key in ('GIT_CONFIG_PARAMETERS', 'GIT_CONFIG_COUNT') or key.startswith(('GIT_CONFIG_KEY_', 'GIT_CONFIG_VALUE_')):
            env.pop(key)
    env['GIT_CONFIG_NOSYSTEM'] = '1'
    return env


def is_managed_gitconfig(path, environ):
    """True when path is a symlink or managed by chezmoi (matches setup-github-https.sh)."""
    if path.is_symlink():
        return True
    chezmoi = shutil.which('chezmoi', path=environ.get('PATH', ''))
    if not chezmoi:
        return False
    try:
        result = subprocess.run(
            [chezmoi, 'source-path', str(path)],
            env=environ,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=GH_PROBE_SECONDS,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def expand_user_path(raw_value, environ):
    """Expand leading ~ against environ['HOME'] rather than process os.environ."""
    if raw_value == '~':
        return home_dir(environ)
    if raw_value.startswith('~/'):
        return home_dir(environ) / raw_value[2:]
    return Path(raw_value)


def same_path(raw_value, target, environ):
    if raw_value == str(target):
        return True
    try:
        return expand_user_path(raw_value, environ).resolve() == target.resolve()
    except OSError:
        return False


def global_include_values(environ):
    """All include.path values from the writable global gitconfig, or [] if absent."""
    gpath = global_gitconfig_path(environ)
    if not gpath.is_file():
        return []
    result = subprocess.run(
        ['git', 'config', '--file', str(gpath), '--get-all', 'include.path'],
        env=clean_git_env(environ),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors='replace',
        timeout=GH_PROBE_SECONDS,
    )
    if result.returncode == 0:
        return result.stdout.splitlines()
    if result.returncode == 1 and not result.stderr.strip():
        return []
    raise OSError(result.stderr.strip() or f'cannot read include.path from {gpath}')


def has_global_include(owned, environ):
    return any(same_path(value, owned, environ) for value in global_include_values(environ))


def unset_global_include(owned, environ):
    """Remove include.path entries pointing to owned from the writable global gitconfig."""
    gpath = global_gitconfig_path(environ)
    if not (gpath.exists() or gpath.is_symlink()):
        return True
    try:
        values = global_include_values(environ)
    except OSError as error:
        print(f'GitHub HTTPS credentials: {error}', file=sys.stderr)
        return False
    matching = []
    for value in values:
        if same_path(value, owned, environ) and value not in matching:
            matching.append(value)
    if not matching:
        return True
    if is_managed_gitconfig(gpath, environ):
        print(
            f'GitHub HTTPS credentials: {gpath} is managed (symlink or chezmoi); '
            f'remove the [include] entry for {owned} from its source.',
            file=sys.stderr,
        )
        return True
    git_env = clean_git_env(environ)
    for value in matching:
        result = subprocess.run(
            ['git', 'config', '--file', str(gpath), '--fixed-value', '--unset-all', 'include.path', value],
            env=git_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors='replace',
            timeout=GH_PROBE_SECONDS,
        )
        if result.returncode not in (0, 5):
            detail = result.stderr.strip() or f'exit {result.returncode}'
            print(
                f'GitHub HTTPS credentials: cannot remove include.path {value} from {gpath} ({detail}).',
                file=sys.stderr,
            )
            return False
    return True


def write_bytes_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.github-https.rollback.')
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(data)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def deactivate_owned(owned, environ):
    """Remove a stale owned file and its global include.path so no helper reset or quit=1 remains."""
    ok = True
    if owned.is_symlink() or (owned.exists() and not owned.is_file()):
        print(
            f'GitHub HTTPS credentials: {owned} is not a regular file; refusing to remove it.',
            file=sys.stderr,
        )
        ok = False
    if not unset_global_include(owned, environ):
        ok = False
    if owned.is_file() and not owned.is_symlink():
        try:
            owned.unlink()
        except OSError as error:
            print(f'GitHub HTTPS credentials: cannot remove {owned} ({error}).', file=sys.stderr)
            ok = False
    return ok


def read_existing_mappings(owned, environ, quiet=False):
    """Read existing valid ghaccount.<owner> = <account> entries from owned.

    Returns (mappings, ok). Returns ok=False on symlink/non-file or git parse error.
    """
    if not (owned.exists() or owned.is_symlink()):
        return [], True
    if owned.is_symlink() or not owned.is_file():
        if not quiet:
            print(
                f'GitHub HTTPS credentials: {owned} is not a regular file; cannot read existing mappings.',
                file=sys.stderr,
            )
        return [], False
    result = subprocess.run(
        ['git', 'config', '--file', str(owned), '--get-regexp', r'^ghaccount\.'],
        env=clean_git_env(environ),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors='replace',
        timeout=GH_PROBE_SECONDS,
    )
    if result.returncode == 1 and not result.stderr.strip():
        return [], True
    if result.returncode != 0:
        if not quiet:
            detail = result.stderr.strip() or f'exit {result.returncode}'
            print(
                f'GitHub HTTPS credentials: cannot read {owned} ({detail}).',
                file=sys.stderr,
            )
        return [], False
    mappings = []
    seen = {}
    for line in result.stdout.splitlines():
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        key, account = parts
        owner = key[len('ghaccount.'):].lower()
        if not OWNER_RE.fullmatch(owner) or not ACCOUNT_RE.fullmatch(account):
            continue
        if owner in seen:
            mappings[seen[owner]] = (owner, account)
        else:
            seen[owner] = len(mappings)
            mappings.append((owner, account))
    return mappings, True


def merge_default_with_existing(existing):
    """Combine DEFAULT_OWNER_MAP with existing custom mappings, preserving custom owners."""
    merged = []
    seen = set()
    # Preserve existing mappings first (including any custom mapping for a default owner),
    # then append any default owners not already present.
    for owner, account in existing:
        low = owner.lower()
        if low not in seen:
            seen.add(low)
            merged.append((low, account))
    for owner, account in DEFAULT_OWNER_MAP:
        low = owner.lower()
        if low not in seen:
            seen.add(low)
            merged.append((low, account))
    return tuple(merged)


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


def parse_map_arg(value):
    if '=' not in value:
        raise ValueError(f'--map needs OWNER=ACCOUNT: {value}')
    owner, account = value.split('=', 1)
    if not OWNER_RE.fullmatch(owner):
        raise ValueError(
            f'invalid owner in --map {value!r}: must start with a letter and contain only letters, digits, and hyphens'
        )
    if not ACCOUNT_RE.fullmatch(account):
        raise ValueError(
            f'invalid account in --map {value!r}: must start with a letter or digit and contain only letters, digits, and hyphens'
        )
    return owner.lower(), account


def validate_owner_map(items):
    """Validate all (owner, account) pairs (syntax + case-insensitive duplicate owners)."""
    validated = []
    seen = set()
    for raw_owner, account in items:
        owner = raw_owner.lower()
        if not OWNER_RE.fullmatch(owner):
            raise ValueError(
                f'invalid owner {raw_owner!r}: must start with a letter and contain only letters, digits, and hyphens'
            )
        if not ACCOUNT_RE.fullmatch(account):
            raise ValueError(
                f'invalid account {account!r}: must start with a letter or digit and contain only letters, digits, and hyphens'
            )
        if owner in seen:
            raise ValueError(f'owner given twice: {owner}')
        seen.add(owner)
        validated.append((owner, account))
    return tuple(validated)


def apply(environ, owner_map=None, core_dir=None):
    """Run core/git-credential/setup-github-https.sh for logged-in accounts only.

    When owner_map is None (default routine apply), merges DEFAULT_OWNER_MAP
    with any existing custom ghaccount.* mappings in github-https.gitconfig.
    When owner_map is explicitly provided, validates all entries up front and
    uses only those mappings.
    """
    explicit_map = owner_map is not None
    if explicit_map:
        try:
            resolved_map = validate_owner_map(owner_map)
        except ValueError as error:
            print(f'GitHub HTTPS credentials: {error}', file=sys.stderr)
            return 2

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
    if not explicit_map:
        existing, read_ok = read_existing_mappings(owned, environ)
        if not read_ok:
            # A malformed or symlinked owned file would cause owner-credential-helper.sh
            # to fail closed with quit=1. Try to deactivate if regular, else report failure.
            if owned.is_file() and not owned.is_symlink():
                deactivate_owned(owned, environ)
            return 1
        resolved_map = merge_default_with_existing(existing)

    gh_path = find_gh(core_path, environ)
    if not gh_path:
        print(
            'GitHub HTTPS credentials: gh is not installed; skipping owner-routed credential setup.',
            file=sys.stderr,
        )
        if not deactivate_owned(owned, environ):
            return 1
        return 0

    active = []
    skipped = []
    for owner, account in resolved_map:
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
        # Deactivate any stale owned file and include.path so neither quit=1 nor
        # an empty `helper =` reset stays active when no mapped account has a token.
        if not deactivate_owned(owned, environ):
            return 1
        return 0

    # Snapshot pre-run state so we can roll back cleanly if setup-github-https.sh
    # writes github-https.gitconfig / include.path and then fails verification.
    pre_owned_bytes = None
    if owned.is_file() and not owned.is_symlink():
        try:
            pre_owned_bytes = owned.read_bytes()
        except OSError:
            pre_owned_bytes = None
    try:
        pre_included = has_global_include(owned, environ)
    except OSError:
        pre_included = True

    cmd = ['bash', str(setup_script)]
    for owner, account in active:
        cmd.extend(['--map', f'{owner}={account}'])

    def rollback():
        if pre_owned_bytes is None:
            if owned.is_file() and not owned.is_symlink():
                try:
                    owned.unlink()
                except OSError as err:
                    print(f'GitHub HTTPS credentials: rollback could not remove {owned} ({err}).', file=sys.stderr)
        else:
            try:
                write_bytes_atomic(owned, pre_owned_bytes)
            except OSError as err:
                print(f'GitHub HTTPS credentials: rollback could not restore {owned} ({err}).', file=sys.stderr)
        if not pre_included:
            unset_global_include(owned, environ)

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
        rollback()
        print(f'GitHub HTTPS credentials: setup-github-https.sh could not run ({error}).', file=sys.stderr)
        return 1

    if result.returncode != 0:
        rollback()
        if result.stdout:
            sys.stdout.write(result.stdout)
        if result.stderr:
            sys.stderr.write(result.stderr)
        return result.returncode

    if result.stdout:
        sys.stdout.write(result.stdout)
    if result.stderr:
        sys.stderr.write(result.stderr)
    return 0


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
    """(problems, summary) for groundwork-doctor, or None when not applicable."""
    core_path = Path(core_dir) if core_dir is not None else default_core_dir()
    owned = owned_file(environ)
    gh_path = find_gh(core_path, environ)

    if not (owned.exists() or owned.is_symlink()):
        if not gh_path:
            return None
        # When gh is installed but no default mapped account is logged in, apply
        # intentionally skips setup; do not emit false failures or a broken
        # zero-map setup-github-https.sh command.
        logged_in = [
            account for _, account in DEFAULT_OWNER_MAP
            if account_has_gh_token(gh_path, account, environ)
        ]
        if not logged_in:
            return None
        accounts = ', '.join(logged_in)
        return ([
            f'{owned} is not configured even though {accounts} is logged in to gh. '
            'Run groundwork-update (or ./install.sh) to configure owner-routed GitHub HTTPS credentials.'
        ], '')

    existing, read_ok = read_existing_mappings(owned, environ, quiet=True)
    if not read_ok:
        return ([
            f'{owned} is malformed or not a regular file. '
            'Fix or remove it, then run groundwork-update (or ./install.sh).'
        ], '')
    if not existing:
        return ([
            f'{owned} has no mapped ghaccount.* owners, so its credential helper chain is active without routing any owner. '
            'Run groundwork-update (or ./install.sh) to reconfigure or deactivate it.'
        ], '')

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
                              help='Owner-to-account mapping (default: preserve existing + jasondockery=jasondockery).')
    apply_parser.add_argument('--core-dir', help=argparse.SUPPRESS)

    doctor_parser = sub.add_parser('doctor', help='Run core/git-credential/check-github-https.sh.')
    doctor_parser.add_argument('--core-dir', help=argparse.SUPPRESS)

    args = parser.parse_args(argv)
    env = dict(os.environ if environ is None else environ)

    if args.command == 'apply':
        if args.maps:
            try:
                parsed = [parse_map_arg(item) for item in args.maps]
                owner_map = validate_owner_map(parsed)
            except ValueError as error:
                print(f'GitHub HTTPS credentials: {error}', file=sys.stderr)
                return 2
        else:
            owner_map = None
        return apply(env, owner_map=owner_map, core_dir=args.core_dir)

    outcome = report(env, core_dir=args.core_dir)
    if outcome is None:
        print('GitHub HTTPS: skipped (not configured and no mapped gh account logged in)')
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
