#!/usr/bin/env python3
# Groundwork Omarchy commit identity guard (decision 0017)
"""Install groundwork-core's commit identity guard (core/docs/commit-identity.md) for this user.

Scope is the user's own repositories. Hooks live in ~/.config/groundwork/git-hooks.
The file commit-identity-guard.sh there is a symlink to the pinned
core/commit-guard/commit-identity-guard.sh; nothing is copied. core.hooksPath is
NOT set globally. It lives in ~/.config/groundwork/commit-guard.gitconfig, which
the XDG git config (~/.config/git/config) includes through
includeIf "hasconfig:remote.*.url:..." for the owner's GitHub URL forms (the list is core/commit-guard/owner-remote-patterns),
any scp-style host alias such as git@github-personal:owner/repo, and any ssh:// host or
alias with or without a port (ssh://git@github.com:22/owner/repo, ssh://github-personal/owner/repo) (git 2.36 or newer; older git warns and skips). Work repositories and hook tools
such as pre-commit are untouched. If the user already sets core.hooksPath
anywhere, nothing is written. Every documented hook name forwards to the
repository's own .git/hooks/<name>.

Gaps: a push straight to an owned URL from a repository with no owned remote is
not guarded, and owned repositories with their own core.hooksPath (husky,
lefthook) bypass the guard; `doctor` lists those under the code directory. https
URLs with userinfo (https://user@github.com/...) are not matched. A different
owner's path (owner2/x, other/owner/x) is not matched either; ssh:// URLs with any
user, host or port are, so an ssh:// host that is not GitHub but has an
/owner/ path is guarded too.

Opt out with ~/.config/groundwork/commit-guard-off (`off` creates it, `on`
removes it), or GROUNDWORK_COMMIT_GUARD=off for one command. The hooks check
both at run time, and `apply` changes nothing while the file exists.

It also fills in Claude Code `attribution.commit` and `attribution.pr` as ""
in ~/.claude/settings.json (CLAUDE_CONFIG_DIR honored) for keys the user has not
set, with a numbered backup, and creates an empty denylist when none exists.
No value is ever written into the denylist.

Subcommands: `apply [--guard PATH] [--user-email EMAIL] [--user-name NAME] [--unset-user-email] [--unset-user-name]`, `doctor`, `off`, `on`.
Exit status: 0 done or nothing to do, 1 a step failed, 2 usage.
"""
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

MARKER = '# Groundwork Omarchy commit-guard'
HOOK_NAMES = (
    'applypatch-msg', 'pre-applypatch', 'post-applypatch', 'pre-commit', 'pre-merge-commit',
    'prepare-commit-msg', 'commit-msg', 'post-commit', 'pre-rebase', 'post-checkout',
    'post-merge', 'post-rewrite', 'pre-push', 'pre-auto-gc', 'reference-transaction',
    'push-to-checkout', 'sendemail-validate', 'fsmonitor-watchman', 'post-index-change',
    'p4-changelist', 'p4-prepare-changelist', 'p4-post-changelist', 'p4-pre-submit',
    'pre-receive', 'update', 'proc-receive', 'post-receive', 'post-update',
)
OWNER = 'jasondockery'
MIN_GIT = (2, 36)
DISPATCHER = f'''#!/usr/bin/env bash
{MARKER}
# Runs the pinned commit identity guard for commit-msg and pre-push, then the
# repository's own hook of the same name.
name="$(basename "$0")"
here="$(cd "$(dirname "$0")" && pwd)"
off_flag="${{XDG_CONFIG_HOME:-$HOME/.config}}/groundwork/commit-guard-off"
stdin_copy=""
trap '[ -n "$stdin_copy" ] && rm -f "$stdin_copy"' EXIT

guard_active=1
if [ -e "$off_flag" ] || [ "${{GROUNDWORK_COMMIT_GUARD:-}}" = off ]; then
  guard_active=0
elif [ ! -x "$here/commit-identity-guard.sh" ]; then
  guard_active=0
  echo "Groundwork: the pinned commit identity guard is missing ($here/commit-identity-guard.sh); skipping it. Run groundwork-update." >&2
fi

if [ "$guard_active" = 1 ]; then
  case "$name" in
    commit-msg)
      "$here/commit-identity-guard.sh" commit-msg "$@" || rc=$?
      ;;
    pre-push)
      stdin_copy="$(mktemp)"
      cat >"$stdin_copy"
      "$here/commit-identity-guard.sh" pre-push "$@" <"$stdin_copy" || rc=$?
      ;;
  esac
  if [ "${{rc:-0}}" != 0 ]; then
    {{
      echo "Groundwork blocked this $name. Fix the message or identity, or opt out:"
      echo "  one command:  GROUNDWORK_COMMIT_GUARD=off git ..."
      echo "  everywhere:   groundwork-commit-guard off"
    }} >&2
    exit "$rc"
  fi
fi

common="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" || exit 0
local_hook="$common/hooks/$name"
[ -x "$local_hook" ] && [ -f "$local_hook" ] || exit 0
if [ "$(cd "$(dirname "$local_hook")" && pwd -P)/$name" = "$(cd "$here" && pwd -P)/$name" ]; then exit 0; fi
if [ -n "$stdin_copy" ]; then
  "$local_hook" "$@" <"$stdin_copy"
else
  exec "$local_hook" "$@"
fi
'''


def home():
    return Path(os.environ.get('HOME') or Path.home())


def config_home():
    xdg = os.environ.get('XDG_CONFIG_HOME')
    return Path(xdg) if xdg and os.path.isabs(xdg) else home() / '.config'


def groundwork_dir():
    return config_home() / 'groundwork'


def hooks_dir():
    return groundwork_dir() / 'git-hooks'


def off_flag():
    return groundwork_dir() / 'commit-guard-off'


def denylist_path():
    configured = os.environ.get('GROUNDWORK_COMMIT_DENYLIST')
    return Path(configured) if configured else groundwork_dir() / 'commit-denylist'


def claude_settings():
    configured = os.environ.get('CLAUDE_CONFIG_DIR')
    return (Path(configured) if configured else home() / '.claude') / 'settings.json'


def say(message):
    print(f'Groundwork commit identity guard: {message}')


def write_atomic(path, text, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.groundwork-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as output:
            output.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def next_backup(path):
    number = 1
    while Path(f'{path}.bak.{number}').exists():
        number += 1
    return Path(f'{path}.bak.{number}')


def effective_config_value(key):
    """What git resolves for `key` outside any repository, or ''."""
    with tempfile.TemporaryDirectory(prefix='groundwork-hooks-') as neutral:
        result = subprocess.run(['git', 'config', '--get', key], cwd=neutral,
                                capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else ''


def effective_hooks_path():
    """What git resolves for core.hooksPath outside any repository, or ''."""
    return effective_config_value('core.hooksPath')


def install_hook_files(guard):
    changed = False
    hooks = hooks_dir()
    hooks.mkdir(parents=True, exist_ok=True)
    dispatch = hooks / 'dispatch'
    if dispatch.is_symlink() or not dispatch.is_file() or dispatch.read_text() != DISPATCHER:
        if dispatch.is_symlink():
            dispatch.unlink()
        write_atomic(dispatch, DISPATCHER, 0o755)
        changed = True
    elif not os.access(dispatch, os.X_OK):
        dispatch.chmod(0o755)
    links = [('commit-identity-guard.sh', str(guard))] + [(name, 'dispatch') for name in HOOK_NAMES]
    for name, target in links:
        link = hooks / name
        if link.is_symlink() and os.readlink(link) == target:
            continue
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(target)
        changed = True
    return changed


def owner_glob(owner=OWNER):
    return ''.join(f'[{c}{c.upper()}]' if c.upper() != c else c for c in owner)


def mapped_owners():
    """Return OWNER plus any extra GitHub owners mapped to OWNER in github-https-accounts.conf."""
    owners = [OWNER]
    seen = {OWNER.lower()}
    conf = groundwork_dir() / 'github-https-accounts.conf'
    if conf.is_file():
        try:
            lines = conf.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            lines = []
        for raw in lines:
            line = raw.split('#', 1)[0].strip()
            if '=' not in line:
                continue
            owner, account = (part.strip() for part in line.split('=', 1))
            if (account.lower() == OWNER.lower()
                    and re.match(r'^[A-Za-z][A-Za-z0-9-]*$', owner)
                    and owner.lower() not in seen):
                seen.add(owner.lower())
                owners.append(owner)
    return owners


def include_keys(guard):
    """One includeIf key per line of core's owner-remote-patterns, next to the pinned guard.

    Fails closed (OSError) when the list is missing or has no <owner> pattern, so a
    pin without it never installs a partial scope.
    """
    path = Path(guard).resolve().parent / 'owner-remote-patterns'
    patterns = []
    for line in path.read_text().splitlines():
        line = re.sub(r'\s+#.*$', '', line.strip())
        if line and not line.startswith('#') and '<owner>' in line:
            patterns.append(line)
    if not patterns:
        raise OSError(f'no <owner> patterns in {path}; the core pin is too old (needs v0.10.0 or newer)')
    keys = []
    for owner in mapped_owners():
        glob = owner_glob(owner)
        for pattern in patterns:
            keys.append(f"includeIf.hasconfig:remote.*.url:{pattern.replace('<owner>', glob)}.path")
    return keys


def git_version():
    result = subprocess.run(['git', '--version'], capture_output=True, text=True)
    parts = result.stdout.split()
    try:
        major, minor = parts[2].split('.')[:2]
        return int(major), int(minor)
    except (IndexError, ValueError):
        return None


def config_value(file, key):
    result = subprocess.run(['git', 'config', '--file', str(file), '--get', key],
                            capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else ''


def config_values(file, key):
    if not file.is_file():
        return []
    result = subprocess.run(['git', 'config', '--file', str(file), '--get-all', key],
                            capture_output=True, text=True)
    return result.stdout.splitlines() if result.returncode == 0 else []


def same_path(a, b):
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def global_config_files():
    """Return global git config files in Git's effective evaluation order."""
    explicit = os.environ.get('GIT_CONFIG_GLOBAL')
    if explicit:
        return [Path(explicit)]
    xdg_cfg = config_home() / 'git' / 'config'
    home_cfg = home() / '.gitconfig'
    if same_path(xdg_cfg, home_cfg):
        return [home_cfg]
    return [xdg_cfg, home_cfg]


def git_config_target(has_user_identity=False):
    """Config file where includeIf entries are written.

    Uses GIT_CONFIG_GLOBAL when set; otherwise prefers ~/.gitconfig when it
    already exists so Groundwork includeIf entries are evaluated after any
    [user] settings in ~/.gitconfig; otherwise uses XDG git config.
    """
    explicit = os.environ.get('GIT_CONFIG_GLOBAL')
    if explicit:
        return Path(explicit)
    home_cfg = home() / '.gitconfig'
    if home_cfg.is_file():
        return home_cfg
    return config_home() / 'git' / 'config'


def inactive_global_configs(target):
    """Return global git config files other than the active target."""
    return [cfg for cfg in global_config_files()
            if cfg != target and not same_path(cfg, target)]


def canonical_key(key):
    """Lowercase section and variable name while preserving subsection case."""
    parts = key.split('.')
    if len(parts) >= 2:
        parts[0] = parts[0].lower()
        parts[-1] = parts[-1].lower()
    return '.'.join(parts)


def config_entries(file):
    """Return [(key, value), ...] in config order for `file`."""
    if not file.is_file():
        return []
    result = subprocess.run(['git', 'config', '--file', str(file), '--null', '--list'],
                            capture_output=True, text=True)
    if result.returncode != 0:
        return []
    entries = []
    for item in result.stdout.split('\0'):
        if not item:
            continue
        if '\n' in item:
            key, value = item.split('\n', 1)
        else:
            key, value = item, ''
        entries.append((key, value))
    return entries


def groundwork_include_keys(file, include_path):
    """Return unique includeIf.*.path keys in `file` pointing to `include_path`."""
    include_str = str(include_path)
    seen = []
    seen_set = set()
    for key, value in config_entries(file):
        if key.startswith('includeif.') and key.endswith('.path') and value == include_str:
            if key not in seen_set:
                seen_set.add(key)
                seen.append(key)
    return seen


def has_misordered_includeif(files, include_path):
    """Return True if user.name, user.email, or core.hooksPath appears after a Groundwork includeIf."""
    include_str = str(include_path)
    seen_gw = False
    for cfg in files:
        for key, value in config_entries(cfg):
            if key.startswith('includeif.') and key.endswith('.path') and value == include_str:
                seen_gw = True
            elif seen_gw and key in ('user.name', 'user.email', 'core.hookspath'):
                return True
    return False


def unset_include_key(file, key, include_path):
    """Unset `key` entries pointing to `include_path` in `file`."""
    subprocess.run(
        ['git', 'config', '--file', str(file), '--fixed-value', '--unset-all', key, str(include_path)],
        check=True,
    )


def render_include_config(hooks, user_email='', user_name=''):
    """Render commit-guard.gitconfig content with core.hooksPath and optional [user] identity."""
    if not user_email and not user_name:
        return f'[core]\n\thooksPath = {hooks}\n'
    with tempfile.TemporaryDirectory(prefix='groundwork-gitconfig-') as tmpdir:
        tmp = Path(tmpdir) / 'commit-guard.gitconfig'
        subprocess.run(['git', 'config', '--file', str(tmp), 'core.hooksPath', hooks], check=True)
        if user_name:
            subprocess.run(['git', 'config', '--file', str(tmp), 'user.name', user_name], check=True)
        if user_email:
            subprocess.run(['git', 'config', '--file', str(tmp), 'user.email', user_email], check=True)
        return tmp.read_text(encoding='utf-8')


def resolve_scoped_identity(include, user_email=None, user_name=None):
    """Resolve personal [user] email/name for commit-guard.gitconfig.

    Explicit CLI args (including '' to clear) or GROUNDWORK_COMMIT_EMAIL/NAME take
    precedence; otherwise preserve any user.email / user.name already configured in
    commit-guard.gitconfig. When global user.email already matches the requested
    env email and no prior scoped email exists, nothing extra is written.
    """
    existing_email = config_value(include, 'user.email') if include.is_file() else ''
    existing_name = config_value(include, 'user.name') if include.is_file() else ''
    env_email = os.environ.get('GROUNDWORK_COMMIT_EMAIL', '').strip()
    env_name = os.environ.get('GROUNDWORK_COMMIT_NAME', '').strip()
    email = user_email if user_email is not None else (env_email or existing_email)
    name = user_name if user_name is not None else (env_name or existing_name)
    if email and not existing_email and user_email is None:
        global_email = effective_config_value('user.email')
        if global_email and global_email.lower() == email.lower():
            email = ''
    return email, name


def set_hooks_path(keys, user_email=None, user_name=None):
    """Scope core.hooksPath (and optional personal [user] identity) to owned repositories."""
    hooks = str(hooks_dir())
    xdg_target = config_home() / 'git' / 'config'
    include = groundwork_dir() / 'commit-guard.gitconfig'
    changed = False
    # Undo a global hooksPath an earlier version of this installer wrote.
    if xdg_target.is_file() and config_value(xdg_target, 'core.hooksPath') == hooks:
        subprocess.run(['git', 'config', '--file', str(xdg_target), '--unset', 'core.hooksPath'], check=True)
        changed = True
    version = git_version()
    current = effective_hooks_path()
    if version is None or version < MIN_GIT:
        say('git 2.36 or newer is needed to scope the hooks to your repositories (includeIf hasconfig); '
            'skipped hook activation.')
        return changed
    if current:
        say(f'core.hooksPath is already set to {current}; left alone, so the guard hooks are not active. '
            f'Chain {hooks}/commit-msg and {hooks}/pre-push from it to use them.')
        return changed
    scoped_email, scoped_name = resolve_scoped_identity(include, user_email=user_email, user_name=user_name)
    text = render_include_config(hooks, user_email=scoped_email, user_name=scoped_name)
    if not include.is_file() or include.read_text() != text:
        write_atomic(include, text, 0o644)
        changed = True
    target = git_config_target(has_user_identity=bool(scoped_email or scoped_name))
    # Prune stale Groundwork includeIf entries from any inactive global config file.
    for inactive in inactive_global_configs(target):
        for ekey in groundwork_include_keys(inactive, include):
            unset_include_key(inactive, ekey, include)
            changed = True
    target.parent.mkdir(parents=True, exist_ok=True)
    include_str = str(include)
    desired_set = {canonical_key(k) for k in keys}
    existing_gw = groundwork_include_keys(target, include)
    stale_in_target = [k for k in existing_gw if k not in desired_set]
    missing_or_mismatched = any(config_values(target, key) != [include_str] for key in keys)
    misordered = has_misordered_includeif([target], include)
    if stale_in_target or missing_or_mismatched or misordered:
        for ekey in existing_gw:
            unset_include_key(target, ekey, include)
        for key in keys:
            subprocess.run(['git', 'config', '--file', str(target), '--replace-all', key, include_str], check=True)
        changed = True
    return changed


def ensure_denylist():
    path = denylist_path()
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    say(f'created an empty denylist at {path} (one case-insensitive substring per line).')
    return True


def merge_attribution():
    """Set attribution.commit and attribution.pr to "" only where the user has not set them."""
    path = claude_settings()
    real = Path(os.path.realpath(path))
    document = {}
    existed = real.exists()
    if existed:
        try:
            document = json.loads(real.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            document = None
        if not isinstance(document, dict):
            say(f'{path} is not a JSON object; left untouched. Set "attribution": {{"commit": "", "pr": ""}} yourself.')
            return False
    attribution = document.get('attribution', {})
    if not isinstance(attribution, dict):
        return False
    missing = [key for key in ('commit', 'pr') if key not in attribution]
    if not missing:
        return False
    for key in missing:
        attribution[key] = ''
    document['attribution'] = attribution
    mode = real.stat().st_mode & 0o777 if existed else 0o644
    if existed:
        shutil.copy2(real, next_backup(real))
    write_atomic(real, json.dumps(document, indent=2, ensure_ascii=False) + '\n', mode)
    say(f'set Claude Code attribution ({", ".join(missing)}) to empty in {path}'
        + ('; a numbered .bak.N copy was kept.' if existed else '.'))
    return True


def apply(guard, user_email=None, user_name=None):
    if off_flag().exists():
        say(f'opted out ({off_flag()} exists); nothing installed or changed.')
        return 0
    if not guard.is_file():
        say(f'{guard} is not in this checkout (is the core submodule checked out?); skipped.')
        return 0
    try:
        keys = include_keys(guard)  # before any write, so a bad pin leaves nothing behind
        changed = install_hook_files(guard)
        changed = set_hooks_path(keys, user_email=user_email, user_name=user_name) or changed
        changed = ensure_denylist() or changed
        changed = merge_attribution() or changed
    except (OSError, subprocess.CalledProcessError) as error:
        print(f'Groundwork commit identity guard: not fully applied ({error}).', file=sys.stderr)
        return 1
    if changed:
        say(f"installed; active in repositories with a remote under github.com/{OWNER}. Run 'groundwork-commit-guard doctor' to check.")
    return 0


def bypassing_repos(limit=200):
    """Owned repositories under the code directory whose own core.hooksPath bypasses the guard."""
    root = Path(os.environ.get('GROUNDWORK_CODE_DIR') or home() / 'code')
    found = []
    if not root.is_dir():
        return found
    patterns = (f':{OWNER}/', f'/{OWNER}/')
    seen = 0
    for base, dirs, files in os.walk(root):
        depth = len(Path(base).relative_to(root).parts)
        if '.git' in dirs or '.git' in files:
            dirs[:] = []
            seen += 1
            local = subprocess.run(['git', '-C', base, 'config', '--local', '--get', 'core.hooksPath'],
                                   capture_output=True, text=True)
            urls = subprocess.run(['git', '-C', base, 'config', '--local', '--get-regexp', r'^remote\..*\.url$'],
                                  capture_output=True, text=True)
            if local.returncode == 0 and any(p in urls.stdout.lower() for p in patterns):
                found.append(base)
        elif depth >= 2:
            dirs[:] = []
        if seen >= limit:
            break
    return sorted(found)


def doctor():
    print('Commit identity guard')
    rc = 0
    guard = hooks_dir() / 'commit-identity-guard.sh'
    if off_flag().exists():
        print(f'  note  opted out: {off_flag()} exists, so the hooks skip the guard. Run: groundwork-commit-guard on')
    if not os.access(guard, os.X_OK):
        print(f'  warn  not installed at {guard}; run groundwork-update.')
        return 0
    current = effective_hooks_path()
    include = groundwork_dir() / 'commit-guard.gitconfig'
    scoped_email = config_value(include, 'user.email') if include.is_file() else ''
    scoped_name = config_value(include, 'user.name') if include.is_file() else ''
    active_target = git_config_target(has_user_identity=bool(scoped_email or scoped_name))
    stale_active = []
    stale_inactive = []
    misordered = False
    try:
        keys = include_keys(guard)
        desired_set = {canonical_key(k) for k in keys}
        include_str = str(include)
        scoped = (
            include.is_file()
            and active_target.is_file()
            and all(config_values(active_target, key) == [include_str] for key in keys)
        )
        stale_active = [k for k in groundwork_include_keys(active_target, include) if k not in desired_set]
        for cfg in inactive_global_configs(active_target):
            for k in groundwork_include_keys(cfg, include):
                stale_inactive.append((cfg, k))
        misordered = has_misordered_includeif(global_config_files(), include)
    except OSError as error:
        print(f'  warn  cannot read the owned-remote patterns ({error}); run groundwork-update.')
        scoped = None
        rc = 1
    if current:
        print(f'  warn  core.hooksPath is {current} for every repository, so the guard hooks are not scoped or active; '
              f'chain {hooks_dir()}/commit-msg and {hooks_dir()}/pre-push from it.')
    elif scoped and not misordered:
        print('  ok    hooks apply to repositories with a github.com remote owned by this user; '
              'other repositories are untouched')
        if scoped_email:
            print(f'  ok    scoped personal user.email is set in {include}')
        if scoped_name:
            print(f'  ok    scoped personal user.name is set in {include}')
    elif scoped and misordered:
        print('  fail  [user] or core.hooksPath appears after Groundwork includeIf in effective global git config; '
              'run groundwork-update.')
        rc = 1
    elif scoped is not None:
        print('  warn  the owned-repository hook scope is not set up (needs git 2.36 or newer); '
              'run groundwork-update.')
        rc = 1
        if misordered:
            print('  fail  [user] or core.hooksPath appears after Groundwork includeIf in effective global git config; '
                  'run groundwork-update.')
    for k in stale_active:
        print(f'  fail  stale Groundwork includeIf entry in {active_target}: {k}')
        rc = 1
    for cfg, k in stale_inactive:
        print(f'  fail  stale Groundwork includeIf entry in {cfg}: {k}')
        rc = 1
    print('  note  not guarded: a push straight to an owned URL from a repository with no owned remote, '
          'and owned repositories with their own core.hooksPath (husky, lefthook), and remote URLs with userinfo (https://user@github.com/...).')
    for repo in bypassing_repos():
        print(f'  warn  guard bypassed by its own core.hooksPath: {repo}')
    result = subprocess.run([str(guard), 'doctor'], capture_output=True, text=True)
    for line in (result.stdout + result.stderr).splitlines():
        print('  ' + line)
    return rc


def set_opt_out(enabled):
    flag = off_flag()
    if enabled:
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.touch()
        say(f'off. The hooks skip the guard while {flag} exists. Turn it back on with: groundwork-commit-guard on')
    else:
        flag.unlink(missing_ok=True)
        say('on. Run groundwork-update to install anything that was skipped while it was off.')
    return 0


def install_command():
    """Copy this helper to ~/.local/bin/groundwork-commit-guard; never replace a foreign file."""
    target = home() / '.local/bin/groundwork-commit-guard'
    content = Path(__file__).read_text()
    if target.is_symlink() or (target.exists() and MARKER not in target.read_text(errors='replace')):
        say(f'{target} belongs to another setup; left alone.')
        return
    if target.exists() and target.read_text() == content and os.access(target, os.X_OK):
        return
    write_atomic(target, content, 0o755)


def parse_apply_args(args):
    """Parse `apply [--guard PATH] [--user-email EMAIL] [--user-name NAME] [--unset-user-email] [--unset-user-name]` or return None."""
    guard = Path(__file__).resolve().parents[1] / 'core/commit-guard/commit-identity-guard.sh'
    user_email = None
    user_name = None
    idx = 1
    while idx < len(args):
        flag = args[idx]
        if flag == '--unset-user-email':
            user_email = ''
            idx += 1
            continue
        if flag == '--unset-user-name':
            user_name = ''
            idx += 1
            continue
        if flag not in ('--guard', '--user-email', '--user-name') or idx + 1 >= len(args):
            return None
        value = args[idx + 1]
        if '\n' in value or '\r' in value:
            return None
        if flag == '--guard':
            guard = Path(value)
        elif flag == '--user-email':
            if value != '' and not value.strip():
                return None
            user_email = value.strip()
        elif flag == '--user-name':
            if value != '' and not value.strip():
                return None
            user_name = value.strip()
        idx += 2
    return guard, user_email, user_name


def main(argv):
    usage = (f'usage: {Path(argv[0]).name} apply [--guard PATH] [--user-email EMAIL] [--user-name NAME] '
             '[--unset-user-email] [--unset-user-name] | doctor | off | on')
    args = argv[1:]
    if args[:1] == ['apply']:
        parsed = parse_apply_args(args)
        if parsed is None:
            print(usage, file=sys.stderr)
            return 2
        guard, user_email, user_name = parsed
        status = apply(guard, user_email=user_email, user_name=user_name)
        if status == 0:
            try:
                install_command()
            except OSError as error:
                print(f'Groundwork commit identity guard: command not installed ({error}).', file=sys.stderr)
                return 1
        return status
    if args == ['doctor']:
        return doctor()
    if args == ['off']:
        return set_opt_out(True)
    if args == ['on']:
        return set_opt_out(False)
    print(usage, file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv))
