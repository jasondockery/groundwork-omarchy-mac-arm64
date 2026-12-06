#!/usr/bin/env python3
"""Rex setup and doctor helper (issue 164).

Manages non-destructive seeding of `$XDG_CONFIG_HOME/rex/init.lua` (default
`~/.config/rex/init.lua`) and provides read-only verification for
`groundwork-doctor`.

  groundwork-rex.py seed-config   seed ~/.config/rex/init.lua only when absent
  groundwork-rex.py doctor        print Rex status (0 ok, 1 problems)

Never overwrites an existing init.lua, never follows a symlinked config
directory or file, and never prints user config contents.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

TEMPLATE = Path(__file__).resolve().parents[1] / 'config' / 'rex-init.lua'
REX_INSTALLER_URL = 'https://pkgs.superlogical.com/rex/install.sh'
PROBE_SECONDS = 5


def xdg_config_home(environ):
    """Config root from XDG_CONFIG_HOME or HOME/.config, or None when unset."""
    config_home = environ.get('XDG_CONFIG_HOME') or ''
    if config_home:
        return Path(config_home)
    home = environ.get('HOME') or ''
    if not home:
        return None
    return Path(home) / '.config'


def rex_opted_out(environ):
    """True only when omarchy.json saves rex as false. A missing or broken file stays on."""
    root = xdg_config_home(environ)
    if root is None:
        return False
    path = root / 'groundwork' / 'omarchy.json'
    try:
        if path.is_symlink() or not path.is_file():
            return False
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError):
        return False
    return isinstance(value, dict) and value.get('rex') is False


def rex_config_path(environ):
    """Path to Rex's init.lua, or None when HOME/XDG_CONFIG_HOME is unset."""
    root = xdg_config_home(environ)
    if root is None:
        return None
    return root / 'rex' / 'init.lua'


def seed_config(environ, template=TEMPLATE):
    """Create init.lua from `template` only when absent. Returns (exit_code, status_word)."""
    root = xdg_config_home(environ)
    if root is None:
        print('HOME is not set; cannot locate ~/.config/rex/init.lua.', file=sys.stderr)
        return 1, ''
    if not template.is_file() or template.is_symlink():
        print(f'Default Rex config template is missing: {template}', file=sys.stderr)
        return 1, ''
    config_dir = root / 'rex'
    target = config_dir / 'init.lua'
    if root.is_symlink():
        print(f'Refusing to write through symlinked config root: {root}', file=sys.stderr)
        return 1, ''
    if config_dir.is_symlink():
        print(f'Refusing to write through symlinked Rex config directory: {config_dir}', file=sys.stderr)
        return 1, ''
    if config_dir.exists() and not config_dir.is_dir():
        print(f'Rex config path is not a directory: {config_dir}', file=sys.stderr)
        return 1, ''
    if target.is_symlink():
        print(f'Refusing to touch symlinked Rex config file: {target}', file=sys.stderr)
        return 1, ''
    if target.exists():
        if not target.is_file():
            print(f'Rex config path is not a regular file: {target}', file=sys.stderr)
            return 1, ''
        return 0, 'already-present'

    content = template.read_bytes()
    try:
        config_dir.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        print(f'Could not create {config_dir}: {error}', file=sys.stderr)
        return 1, ''

    # Publish via a durable temporary file + hard link so an existing file
    # created concurrently is never clobbered.
    tmp_path = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix='.init.lua.', dir=str(config_dir))
        tmp_path = Path(tmp_name)
        try:
            os.fchmod(fd, 0o644)
            os.write(fd, content)
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.link(tmp_path, target)
        except FileExistsError:
            if target.is_symlink() or not target.is_file():
                print(f'Refusing to touch non-regular Rex config file: {target}', file=sys.stderr)
                return 1, ''
            return 0, 'already-present'
    except OSError as error:
        print(f'Could not seed {target}: {error}', file=sys.stderr)
        return 1, ''
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    return 0, 'seeded'


def read_rex_version(rex_bin, environ):
    """First non-empty line from `rex --version`, or None when unreadable."""
    try:
        result = subprocess.run([rex_bin, '--version'], env=environ, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, errors='replace',
                                timeout=PROBE_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    for line in (result.stdout + '\n' + result.stderr).splitlines():
        cleaned = line.strip()
        if cleaned:
            return cleaned
    return None


def systemd_user_available(environ):
    """True when `systemctl --user show-environment` succeeds."""
    systemctl = shutil.which('systemctl', path=environ.get('PATH', ''))
    if not systemctl:
        return False
    try:
        result = subprocess.run([systemctl, '--user', 'show-environment'], env=environ,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                errors='replace', timeout=PROBE_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def rex_service_enabled(environ):
    """True when either rex.socket or rex.service is enabled in systemd --user."""
    systemctl = shutil.which('systemctl', path=environ.get('PATH', ''))
    if not systemctl:
        return False
    for unit in ('rex.socket', 'rex.service'):
        try:
            result = subprocess.run([systemctl, '--user', 'is-enabled', '--quiet', unit], env=environ,
                                    stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                    errors='replace', timeout=PROBE_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            return True
    return False


def report(environ):
    """(problems, summary), or None when Rex is opted out."""
    if rex_opted_out(environ):
        return None
    path = environ.get('PATH', '')
    problems = []
    version = None

    rex_bin = shutil.which('rex', path=path)
    if not rex_bin:
        problems.append(f'rex is missing. Install it with: curl -fsSL {REX_INSTALLER_URL} | sh')
    else:
        version = read_rex_version(rex_bin, environ)
        if version is None:
            problems.append(f'{rex_bin} is installed but its version could not be read from rex --version.')
        if systemd_user_available(environ) and not rex_service_enabled(environ):
            problems.append('Rex user service is not enabled. Enable it with: rex server install')

    little_arms = shutil.which('little-arms', path=path)
    if not little_arms:
        problems.append('little-arms is missing (omarchy/little-arms). Install it with: omarchy pkg add little-arms')

    cfg = rex_config_path(environ)
    if cfg is not None:
        if cfg.is_symlink():
            problems.append(f'{cfg} is a symlink; Groundwork expects a regular file.')
        elif not cfg.exists():
            problems.append(f'{cfg} is missing. Run ./install.sh to seed the default config.')
        elif not cfg.is_file():
            problems.append(f'{cfg} is not a regular file.')

    if problems:
        return problems, ''
    return [], f'{version}, little-arms'


def main(argv=None, environ=None):
    parser = argparse.ArgumentParser(prog='groundwork-rex', description='Rex config seeding and doctor helper.')
    parser.add_argument('command', choices=['seed-config', 'doctor'])
    args = parser.parse_args(argv)
    env = dict(os.environ if environ is None else environ)
    if args.command == 'seed-config':
        status, word = seed_config(env)
        if word:
            print(word)
        return status
    result = report(env)
    if result is None:
        print('Rex: skipped (--without-rex)')
        return 0
    problems, summary = result
    if problems:
        print(f'Rex: {len(problems)} problem{"s" if len(problems) != 1 else ""}')
        for line in problems:
            print(f'  {line}')
        return 1
    print(f'Rex: ok ({summary})')
    return 0


if __name__ == '__main__':
    sys.exit(main())
