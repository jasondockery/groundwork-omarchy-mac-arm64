"""Exercise installer effects with fake package/service commands and a private /etc."""
import json
import re
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
# Linux CI provides these as GNU tools under /usr/bin. A macOS proof uses
# Homebrew coreutils ahead of BSD /usr/bin because the installer passes GNU
# flags such as cp --backup, install -T, and stat -c.
GNU_BIN = '/opt/homebrew/opt/coreutils/libexec/gnubin'


def host_tool(name):
    for directory in (GNU_BIN, '/usr/bin', '/bin'):
        candidate = os.path.join(directory, name)
        if os.path.exists(candidate):
            return candidate
    found = shutil.which(name)
    if not found:
        raise AssertionError('missing tool: ' + name)
    return found


STUB = '''#!/usr/bin/env python3
import hashlib, io, json, os, pathlib, shutil, subprocess, sys, zipfile
name = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
root = pathlib.Path(os.environ['INSTALL_FIXTURE'])
with (root / 'calls.jsonl').open('a') as log:
    log.write(json.dumps([name, *args]) + '\\n')

def remember_root(paths):
    owner_file = root / 'ownership.json'
    owners = json.loads(owner_file.read_text()) if owner_file.is_file() else {}
    for path in paths:
        owners[path] = 'root:root'
    owner_file.write_text(json.dumps(owners))

def aarch64_elf(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    # EI_DATA little-endian, e_machine EM_AARCH64 (183). Twenty bytes is enough
    # for groundwork-update.py's elf_machine.
    path.write_bytes(bytes([0x7f, 0x45, 0x4c, 0x46, 0x02, 0x01]) + bytes(12) + bytes([0xb7, 0x00]))
    path.chmod(0o755)

def own_path(path, package):
    owned = root / 'pacman-owned'
    lines = owned.read_text().splitlines() if owned.exists() else []
    row = str(path) + ' ' + package
    if row not in lines:
        lines.append(row)
    owned.write_text('\\n'.join(lines) + '\\n')

def record_package(package, files, version):
    dest = root / 'pacman-installed'
    dest.mkdir(exist_ok=True)
    (dest / package).write_text('\\n'.join(files) + '\\n')
    (dest / (package + '.version')).write_text(version + '\\n')

def drop_package(package):
    listing = root / 'pacman-installed' / package
    if not listing.exists():
        return
    files = listing.read_text().splitlines()
    for line in files:
        path = pathlib.Path(line)
        if path.is_symlink() or path.is_file():
            path.unlink()
    listing.unlink()
    (root / 'pacman-installed' / (package + '.version')).unlink(missing_ok=True)
    owned = root / 'pacman-owned'
    if owned.exists():
        kept = [line for line in owned.read_text().splitlines() if line.split(' ', 1)[0] not in files]
        owned.write_text((''.join(line + '\\n' for line in kept)))

def antigravity_load(target):
    base = pathlib.Path(target).name
    if base == 'agy':
        if os.environ.get('FIXTURE_AGY_UNMAPPABLE') == '1':
            return ('0x100', '0x100', '0x100')
        return ('0x10000', '0x000000', '0x0000000000400000')
    if base == 'antigravity':
        if os.environ.get('FIXTURE_ANTIGRAVITY_DESKTOP_UNMAPPABLE') == '1':
            return ('0x100', '0x100', '0x100')
        return ('0x10000', '0x000000', '0x0000000000400000')
    return None

def install_antigravity_cli():
    version = os.environ.get('FIXTURE_AGY_VERSION', '1.5.18-1')
    elf = root / 'usr' / 'bin' / 'agy'
    aarch64_elf(elf)
    command = root / 'bin' / 'agy'
    if not command.exists():
        command.symlink_to(elf)
    note = root / 'usr' / 'share' / 'doc' / 'antigravity-cli' / 'README'
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text('docs\\n')
    own_path(command, 'antigravity-cli')
    own_path(elf, 'antigravity-cli')
    record_package('antigravity-cli', [str(elf), str(command), str(note)], version)

def install_antigravity_desktop():
    version = os.environ.get('FIXTURE_ANTIGRAVITY_VERSION', '2.35.2-1')
    elf = root / 'opt' / 'Antigravity' / 'antigravity'
    aarch64_elf(elf)
    command = root / 'bin' / 'antigravity'
    if not command.exists():
        command.symlink_to(elf)
    files = [str(elf), str(command)]
    own_path(command, 'antigravity')
    own_path(elf, 'antigravity')
    if os.environ.get('FIXTURE_ANTIGRAVITY_NO_DESKTOP') != '1':
        desktop = root / 'usr' / 'share' / 'applications' / 'antigravity.desktop'
        desktop.parent.mkdir(parents=True, exist_ok=True)
        wmclass = os.environ.get('FIXTURE_ANTIGRAVITY_WMCLASS', 'antigravity')
        desktop.write_text('[Desktop Entry]\\nName=Antigravity\\nExec=antigravity\\nStartupWMClass=%s\\nType=Application\\n' % wmclass)
        files.append(str(desktop))
    record_package('antigravity', files, version)

if name == 'uname':
    print('Linux' if args == ['-s'] else os.environ.get('FIXTURE_ARCH', 'aarch64'))
elif name == 'sudo':
    if args[:2] == ['-n', 'true']:
        sys.exit(0 if os.environ.get('FIXTURE_SUDO_CACHED', '1') == '1' else 1)
    if args == ['-v']:
        if os.environ.get('FIXTURE_REQUIRE_TTY') == '1':
            terminal = os.open('/dev/tty', os.O_RDWR)
            os.write(terminal, b'Fixture password:')
            answer = os.read(terminal, 128).strip()
            os.close(terminal)
            if answer != b'fixture-password':
                sys.exit(1)
        sys.exit(int(os.environ.get('FIXTURE_SUDO_V_STATUS', '0')))
    if args in (['/usr/bin/true'], ['-n', '/usr/bin/true']):
        if os.environ.get('FIXTURE_SUDO_CACHED', '1') == '1':
            sys.exit(0)
        if args[0] == '-n':
            sys.exit(1)
        if os.environ.get('FIXTURE_REQUIRE_TTY') == '1':
            terminal = os.open('/dev/tty', os.O_RDWR)
            os.write(terminal, b'Fixture password:')
            answer = os.read(terminal, 128).strip()
            os.close(terminal)
            sys.exit(0 if answer == b'fixture-password' else 1)
        sys.exit(int(os.environ.get('FIXTURE_SUDO_V_STATUS', '0')))
    if args[0] == 'keyd':
        sys.exit(int(os.environ.get('FIXTURE_RELOAD_STATUS', '0')))
    if args == ['systemctl', 'try-restart', 'systemd-journald']:
        sys.exit(int(os.environ.get('FIXTURE_JOURNALD_RESTART_STATUS', '0')))
    if args == ['systemctl', 'mask', 'tmp.mount']:
        if os.environ.get('FIXTURE_MASK_STATUS', '0') != '0':
            print('Failed to mask unit: File /etc/systemd/system/tmp.mount already exists.', file=sys.stderr)
            sys.exit(int(os.environ['FIXTURE_MASK_STATUS']))
        # What systemctl mask writes, inside the fixture's /etc.
        unit = root / 'etc/systemd/system/tmp.mount'
        unit.parent.mkdir(parents=True, exist_ok=True)
        if not unit.is_symlink():
            unit.symlink_to('/dev/null')
        sys.exit(0)
    if args[0] in ('systemctl', 'ufw'):
        sys.exit(0)
    if args[:2] == ['tailscale', 'set'] and len(args) == 3 and args[2].startswith('--operator=') and ' ' not in args[2]:
        sys.exit(0)
    if args[:2] == ['loginctl', 'enable-linger']:
        if os.environ.get('FIXTURE_LINGER_STATUS', '0') == '0':
            linger = root / 'var/lib/systemd/linger' / args[2]
            linger.parent.mkdir(parents=True, exist_ok=True)
            linger.touch()
        sys.exit(int(os.environ.get('FIXTURE_LINGER_STATUS', '0')))
    if args[0] == 'chown':
        if len(args) < 3 or args[1] != 'root:root':
            raise SystemExit('Unexpected privileged operation: ' + repr(args))
        remember_root(args[2:])
        sys.exit(0)
    if args[0] not in ('mkdir', 'install', 'cmp', 'cp', 'chmod'):
        raise SystemExit('Unexpected privileged operation: ' + repr(args))
    if args[0] == 'cp' and '/usr/share/chromium/extensions/' in args[-1]:
        if os.environ.get('FIXTURE_EXTENSION_WRITE_FAIL') == '1':
            sys.exit(1)
    if args and args[0] == 'install':
        owner = group = None
        owned_paths = []
        index = 1
        while index < len(args):
            token = args[index]
            if token in ('-o', '-g', '-m') and index + 1 < len(args):
                if token == '-o':
                    owner = args[index + 1]
                elif token == '-g':
                    group = args[index + 1]
                index += 2
                continue
            if token.startswith('-'):
                index += 1
                continue
            owned_paths.append(token)
            index += 1
        if owner == 'root' and group == 'root':
            remember_root(owned_paths)
        cleaned = []
        index = 1
        while index < len(args):
            if args[index] in ('-o', '-g') and index + 1 < len(args):
                index += 2
                continue
            cleaned.append(args[index])
            index += 1
        args = [args[0], *cleaned]
    for prefix in ('/etc/keyd', '/usr/share/chromium', '/etc/brave'):
        args = [str(root / prefix.lstrip('/')) + arg[len(prefix):] if arg == prefix or arg.startswith(prefix + '/') else arg for arg in args]
    host_binary = None
    for directory in ('/opt/homebrew/opt/coreutils/libexec/gnubin', '/usr/bin', '/bin'):
        candidate = directory + '/' + args[0]
        if os.path.exists(candidate):
            host_binary = candidate
            break
    if host_binary is None:
        raise SystemExit('missing host tool: ' + args[0])
    sys.exit(subprocess.call([host_binary, *args[1:]]))
elif name == 'stat':
    if args[:2] == ['-c', '%U:%G'] and len(args) == 3:
        owner_file = root / 'ownership.json'
        owners = json.loads(owner_file.read_text()) if owner_file.is_file() else {}
        recorded = owners.get(args[2])
        if recorded:
            print(recorded)
            sys.exit(0)
    host_binary = None
    for directory in ('/opt/homebrew/opt/coreutils/libexec/gnubin', '/usr/bin', '/bin'):
        candidate = directory + '/stat'
        if os.path.exists(candidate):
            host_binary = candidate
            break
    if host_binary is None:
        raise SystemExit('missing host tool: stat')
    sys.exit(subprocess.call([host_binary, *args]))
elif name == 'omarchy-mise-default-tools':
    # Current Omarchy edge declares no mise tools (/etc/mise/conf.d/omarchy-tools.toml).
    # Only declare agy when a test explicitly opts into the legacy mise path.
    if args == ['declares', 'agy'] and os.environ.get('FIXTURE_MISE_DECLARES_AGY') == '1':
        sys.exit(0)
    sys.exit(1)
elif name == 'mise':
    if os.environ.get('FIXTURE_MISE_FAILURE') == '1':
        sys.exit(1)
    if args == ['latest', 'bun']:
        print(os.environ.get('FIXTURE_BUN_LATEST', '1.2.23'))
        sys.exit(0)
    if args == ['current', 'bun']:
        print(os.environ.get('FIXTURE_BUN_CURRENT', os.environ.get('FIXTURE_BUN_LATEST', '1.2.23')))
        sys.exit(0)
    provider = args[-1]
    if args[0] == 'which':
        if provider == 'bun' and os.environ.get('FIXTURE_BUN_WHICH'):
            target = pathlib.Path(os.environ['FIXTURE_BUN_WHICH'])
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                target.write_text('#!/bin/sh\\nexit 0\\n')
                target.chmod(0o755)
            print(target)
            sys.exit(0)
        target = root / 'mise-installed' / provider
        if target.is_file():
            print(target)
            sys.exit(0)
        sys.exit(1)
    if os.environ.get('FIXTURE_MISE_UNRESOLVED') == '1':
        sys.exit(0)
    installed = root / 'mise-installed' / provider
    installed.parent.mkdir(exist_ok=True)
    installed.write_text('#!/bin/sh\\nexit 0\\n')
    installed.chmod(0o755)
    target = root / 'bin' / provider
    if not target.exists():
        target.symlink_to(root / 'bin' / 'stub')
elif name == 'omarchy-install-cursor':
    status = int(os.environ.get('FIXTURE_CURSOR_INSTALL_STATUS', '0'))
    if status:
        sys.exit(status)
    if os.environ.get('FIXTURE_CURSOR_INSTALL_SKIP_BIN') == '1':
        sys.exit(0)
    cursor_bin = root / 'bin' / 'cursor'
    if not cursor_bin.exists():
        cursor_bin.symlink_to(root / 'bin' / 'stub')
elif name == 'stow':
    source = pathlib.Path(args[args.index('--dir') + 1]) / 'hypr'
    target = pathlib.Path(args[args.index('--target') + 1])
    for path in source.rglob('*'):
        if path.is_file():
            link = target / path.relative_to(source)
            link.parent.mkdir(parents=True, exist_ok=True)
            if not link.is_symlink():
                link.symlink_to(path)
elif name == 'hyprctl':
    if args == ['reload']:
        sys.exit(int(os.environ.get('FIXTURE_HYPR_RELOAD_STATUS', '0')))
    if args == ['configerrors']:
        print(os.environ.get('FIXTURE_HYPR_ERRORS', ''), end='')
    else:
        raise SystemExit('Unexpected Hyprland command')
elif name == 'curl':
    status = int(os.environ.get('FIXTURE_CURL_STATUS', '0'))
    if status:
        sys.exit(status)
    output = pathlib.Path(args[args.index('-o') + 1])
    url = next((arg for arg in args if arg.startswith('https://') or arg.startswith('http://')), '')
    if 'github.com/oven-sh/bun/releases/download/' in url:
        if not url.startswith('https://'):
            sys.exit(1)
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, 'w') as archive:
            # Zip timestamps move every two seconds. The archive and its
            # checksum are separate downloads, so the entry date stays fixed.
            archive.writestr(zipfile.ZipInfo('bun-linux-aarch64/bun', date_time=(1980, 1, 1, 0, 0, 0)), b'\\x7fELFfixture-bun')
        data = payload.getvalue()
        if url.endswith('/bun-linux-aarch64.zip'):
            output.write_bytes(data)
            sys.exit(0)
        if url.endswith('/SHASUMS256.txt'):
            digest = hashlib.sha256(data).hexdigest()
            if os.environ.get('FIXTURE_BUN_BAD_CHECKSUM') == '1':
                digest = '0' * 64
            output.write_text(digest + '  bun-linux-aarch64.zip\\n')
            sys.exit(0)
        sys.exit(1)
    if url == 'https://pkgs.superlogical.com/rex/install.sh':
        rex_status = int(os.environ.get('FIXTURE_REX_INSTALL_STATUS', '0'))
        if rex_status:
            output.write_text(f'#!/bin/sh\\nexit {rex_status}\\n')
        else:
            output.write_text(
                '#!/bin/sh\\n'
                'ln -sf "$INSTALL_FIXTURE/bin/stub" "$INSTALL_FIXTURE/bin/rex"\\n'
                'exit 0\\n'
            )
        sys.exit(0)
    raise SystemExit('Unexpected download: ' + url)
elif name == 'omarchy-install-ai-t3-code':
    # The layout of Omarchy's omarchy-install-ai-t3-code and
    # omarchy-install-t3code-app (decision 0020): the AppImage, t3code.desktop,
    # and ~/.local/bin/t3 -> ~/.t3/bin/t3 unless a t3 of the user's own is there.
    import struct
    status = int(os.environ.get('FIXTURE_T3_INSTALL_STATUS', '0'))
    if status:
        sys.exit(status)
    if args != ['nightly', '--no-launch']:
        raise SystemExit('Unexpected T3 installer arguments: ' + repr(args))
    home = pathlib.Path(os.environ['HOME'])
    t3_home = pathlib.Path(os.environ.get('T3CODE_HOME') or home / '.t3')
    if os.environ.get('FIXTURE_T3_INSTALL_SKIP_APP') != '1':
        app = home / '.local/share/t3code/T3-Code.AppImage'
        app.parent.mkdir(parents=True, exist_ok=True)
        # An aarch64 ELF header with one LOAD, as the AppImage runtime has.
        header = struct.pack('<4sBBBBB7sHHIQQQIHHHHHH', b'\\x7fELF', 2, 1, 1, 0, 0, b'\\0' * 7,
                             2, 183, 1, 0x400000, 64, 0, 0, 64, 56, 1, 64, 0, 0)
        app.write_bytes(header + struct.pack('<IIQQQQQQ', 1, 5, 0, 0x400000, 0x400000, 0, 0, 0x10000))
        app.chmod(0o755)
        desktop = home / '.local/share/applications/t3code.desktop'
        desktop.parent.mkdir(parents=True, exist_ok=True)
        desktop.write_text('[Desktop Entry]\\nName=T3 Code (Nightly)\\nExec="%s" %%U\\nTryExec=%s\\n'
                           'MimeType=x-scheme-handler/t3code;x-scheme-handler/t3code-dev;\\n' % (app, app))
    link = home / '.local/bin/t3'
    target = os.readlink(link) if link.is_symlink() else ''
    if (not link.exists() and not link.is_symlink()) or target in ('/usr/bin/t3', '/usr/bin/t3-nightly'):
        link.parent.mkdir(parents=True, exist_ok=True)
        if link.is_symlink():
            link.unlink()
        link.symlink_to(t3_home / 'bin/t3')
    # The real installer moves the AppImage in first, then runs it for its
    # theme step, which can fail after the app is in place.
    sys.exit(int(os.environ.get('FIXTURE_T3_FAIL_AFTER_APP', '0')))
elif name == 'flatpak':
    app = next((arg for arg in reversed(args) if '.' in arg and not arg.startswith('-')), '')
    marker = {
        'com.bitwarden.desktop': root / 'bitwarden-flatpak',
        'io.freetubeapp.FreeTube': root / 'freetube-flatpak',
        'com.brave.Browser': root / 'brave-flatpak',
    }.get(app)
    if args[:1] == ['ps']:
        print(os.environ.get('FIXTURE_FLATPAK_RUNNING', ''))
        sys.exit(int(os.environ.get('FIXTURE_FLATPAK_PS_STATUS', '0')))
    if 'info' in args:
        sys.exit(0 if marker is not None and marker.exists() else 1)
    if 'uninstall' in args:
        status = int(os.environ.get('FIXTURE_FLATPAK_UNINSTALL_STATUS', '0'))
        if not status and marker is not None and marker.exists():
            marker.unlink()
        sys.exit(status)
    if 'install' in args:
        status_var = 'FIXTURE_FREETUBE_FLATPAK_STATUS' if app == 'io.freetubeapp.FreeTube' else 'FIXTURE_FLATPAK_STATUS'
        status = int(os.environ.get(status_var, '0'))
        if not status and marker is not None:
            marker.touch()
        sys.exit(status)
elif name == 'syncthing':
    if args == ['--version']:
        print(os.environ.get('FIXTURE_SYNCTHING_VERSION', 'syncthing v2.1.7 "Hafnium Hornet" (go1.25.1 linux-arm64) builder 2026-10-20'))
elif name == 'pacman':
    # Read-only queries. FIXTURE_FEED lists packages the sync database has.
    # pacman-installed/<pkg> lists a fixture package's files and <pkg>.version
    # its version. Each pacman-owned line is a path and the package owning it.
    owned_file = root / 'pacman-owned'
    owners = dict(line.split(' ', 1) for line in owned_file.read_text().splitlines() if ' ' in line) if owned_file.exists() else {}
    if args[:1] == ['-Si'] and len(args) == 2:
        # Proven absence is pacman's "was not found" without "does not exist".
        # FIXTURE_PACMAN_SI=unknown is any other failure. missing-repo prints both.
        query = os.environ.get('FIXTURE_PACMAN_SI', '')
        if query == 'unknown':
            print('error: failed to synchronize databases', file=sys.stderr)
            sys.exit(1)
        if query == 'missing-repo':
            print("error: repository 'omarchy' does not exist", file=sys.stderr)
            print("error: package '%s' was not found" % args[1], file=sys.stderr)
            sys.exit(1)
        if args[1] not in os.environ.get('FIXTURE_FEED', '').split():
            print("error: package '%s' was not found" % args[1], file=sys.stderr)
            sys.exit(1)
        print('Repository      : omarchy')
        print('Name            : ' + args[1])
        version = os.environ.get('FIXTURE_FEED_VERSION', '2026.10.1-1')
        if args[1] == 'brave-bin':
            version = os.environ.get('FIXTURE_BRAVE_VERSION', '1.73.91-1')
        print('Version         : ' + version)
        sys.exit(0)
    if args[:1] == ['-Q'] and len(args) == 2:
        version = root / 'pacman-installed' / (args[1] + '.version')
        if not version.exists():
            sys.exit(1)
        print(args[1] + ' ' + version.read_text().strip())
        sys.exit(0)
    if args[:1] in (['-Qo'], ['-Qoq']) and len(args) == 2:
        if args[1] not in owners:
            sys.exit(1)
        print(owners[args[1]] if args[0] == '-Qoq' else args[1] + ' is owned by ' + owners[args[1]])
        sys.exit(0)
    if args[:1] == ['-Qlq'] and len(args) == 2:
        listing = root / 'pacman-installed' / args[1]
        if not listing.exists():
            sys.exit(1)
        print(listing.read_text(), end='')
        sys.exit(0)
    raise SystemExit('Unexpected pacman command: ' + repr(args))
elif name == 'systemctl':
    if args == ['--user', 'daemon-reload'] and (root / 'fail-next-user-daemon-reload').exists():
        (root / 'fail-next-user-daemon-reload').unlink()
        sys.exit(1)
    if args[:1] == ['--user'] and args[-1:] == ['syncthing.service'] and 'is-active' in args:
        # Not serving yet unless a test says otherwise.
        sys.exit(0 if os.environ.get('FIXTURE_SYNCTHING_ACTIVE') == '1' else 3)
    if args[:1] == ['--user'] and 'groundwork-easyeffects.service' in args:
        if 'is-enabled' in args and os.environ.get('FIXTURE_EASYEFFECTS_ENABLED') == '0':
            sys.exit(1)
        sys.exit(int(os.environ.get('FIXTURE_EASYEFFECTS_SYSTEMCTL_STATUS', '0')))
    if args == ['--user', 'show-environment']:
        sys.exit(int(os.environ.get('FIXTURE_SYSTEMD_USER_STATUS', '0')))
    if args[:2] == ['--user', 'is-enabled'] and args[-1] in ('rex.socket', 'rex.service'):
        enabled = os.environ.get('FIXTURE_REX_SERVICE_ENABLED') == '1' or (root / 'rex-service-enabled').exists()
        sys.exit(0 if enabled else 1)
    if 'omarchy-tailscale-receive.service' in args:
        enabled = os.environ.get('FIXTURE_TAILSCALE_RECEIVE') == '1'
        if 'is-enabled' in args or 'is-active' in args:
            sys.exit(0 if enabled else 1)
        sys.exit(int(os.environ.get('FIXTURE_TAILSCALE_RECEIVE_ENABLE_STATUS', '0')))
    if args == ['is-enabled', 'tmp.mount']:
        unit = root / 'etc/systemd/system/tmp.mount'
        if unit.is_symlink() and os.readlink(unit) == '/dev/null':
            print('masked')
            sys.exit(1)
        print('static')
        sys.exit(0)
    if args[:1] in (['is-enabled'], ['is-active']):
        sys.exit(3 if args[-1] in os.environ.get('FIXTURE_SERVICES_DOWN', '').split() else 0)
    sys.exit(int(os.environ.get('FIXTURE_USER_SYSTEMCTL_STATUS', '0')))
elif name == 'getconf':
    print(os.environ.get('FIXTURE_PAGESIZE', '4096') if args == ['PAGESIZE'] else '')
elif name == 'readelf':
    align = os.environ.get('FIXTURE_LOAD_ALIGN', '')
    offset = '0x000000'
    vaddr = '0x0000000000400000'
    if args[:1] == ['-lW'] and len(args) > 1:
        forced = antigravity_load(args[-1])
        if forced:
            align, offset, vaddr = forced
    if args[:1] == ['-lW'] and align:
        print('  LOAD ' + offset + ' ' + vaddr + ' ' + vaddr + ' 0x000100 0x000100 R E ' + align)
elif name == 'bun':
    if args == ['--version']:
        sys.exit(int(os.environ.get('FIXTURE_BUN_STATUS', '0')))
    if args == ['-v']:
        sys.exit(0)
elif name == 'omarchy-install-dev-env':
    if args != ['bun']:
        sys.exit(1)
    installed = root / 'mise-installed' / 'bun'
    installed.parent.mkdir(exist_ok=True)
    if not installed.exists():
        installed.write_text('#!/bin/sh\\nexit 0\\n')
        installed.chmod(0o755)
    target = root / 'bin' / 'bun'
    if not target.exists():
        target.symlink_to(root / 'bin' / 'stub')
    # mise verify() runs `bun -v` after the files are in place.
    sys.exit(subprocess.call([str(target), '-v']))
elif name == 'omarchy-remove-dev-env':
    if args != ['bun']:
        sys.exit(1)
    for path in (root / 'bin' / 'bun', root / 'mise-installed' / 'bun'):
        if path.is_symlink() or path.is_file():
            path.unlink()
elif name == 'omarchy-install-browser':
    if not args:
        if os.environ.get('FIXTURE_BRAVE_INSTALLER_SUPPORTS', '1') == '1':
            print('Usage: omarchy-install-browser <chromium|chrome|brave|brave-origin|edge|firefox|zen>')
        else:
            print('Usage: omarchy-install-browser <chromium|chrome|edge|firefox|zen>')
        sys.exit(1)
    if os.environ.get('FIXTURE_BRAVE_INSTALLER_SUPPORTS', '1') != '1' or args != ['brave']:
        print('Usage: omarchy-install-browser <chromium|chrome|brave|brave-origin|edge|firefox|zen>')
        sys.exit(1)
    status = int(os.environ.get('FIXTURE_BRAVE_INSTALL_STATUS', '0'))
    if status:
        sys.exit(status)
    app = root / 'opt/brave-bin'
    app.mkdir(parents=True, exist_ok=True)
    elf = b'#!/bin/sh\\n' if os.environ.get('FIXTURE_BRAVE_NO_ELF') == '1' else b'\\x7fELF' + bytes(16)
    (app / 'brave').write_bytes(elf)
    files = [str(app) + '/', str(app / 'brave')]
    command = root / 'bin' / 'brave'
    if os.environ.get('FIXTURE_BRAVE_NO_COMMAND') != '1':
        if not command.exists():
            command.symlink_to(root / 'bin' / 'stub')
        files.append(str(command))
        owned_path = root / 'pacman-owned'
        owned_line = str(command) + ' brave-bin'
        existing = owned_path.read_text().splitlines() if owned_path.exists() else []
        if owned_line not in existing:
            with owned_path.open('a') as owned:
                owned.write(owned_line + '\\n')
    installed = root / 'pacman-installed'
    installed.mkdir(exist_ok=True)
    (installed / 'brave-bin').write_text('\\n'.join(files) + '\\n')
    (installed / 'brave-bin.version').write_text(os.environ.get('FIXTURE_BRAVE_VERSION', '1.73.91-1') + '\\n')
    # The real installer's closing lines.
    print('Installing Brave...')
    print('')
    print('Brave browser installed. Make it the default via Setup > Defaults > Browser.')
elif name == 'omarchy-remove-browser':
    if args != ['brave']:
        sys.exit(1)
    status = int(os.environ.get('FIXTURE_BRAVE_REMOVE_STATUS', '0'))
    if status:
        sys.exit(status)
    listing = root / 'pacman-installed' / 'brave-bin'
    removed = []
    if listing.exists():
        removed = listing.read_text().splitlines()
        for line in removed:
            path = pathlib.Path(line)
            if path.is_symlink() or path.is_file():
                path.unlink()
        listing.unlink()
        (root / 'pacman-installed' / 'brave-bin.version').unlink(missing_ok=True)
    owned = root / 'pacman-owned'
    if owned.exists():
        owned.write_text(''.join(line + '\\n' for line in owned.read_text().splitlines() if not line.endswith(' brave-bin')))
    brave_etc = root / 'etc/brave'
    if brave_etc.is_dir() and not brave_etc.is_symlink():
        shutil.rmtree(brave_etc)
elif name == 'omarchy-default-browser':
    state = root / 'default-browser'
    if not args:
        current = state.read_text().strip() if state.exists() else os.environ.get('FIXTURE_DEFAULT_BROWSER', 'chromium')
        print(current)
        sys.exit(0)
    if args == ['brave']:
        status = int(os.environ.get('FIXTURE_DEFAULT_BROWSER_STATUS', '0'))
        if status:
            sys.exit(status)
        state.write_text('brave\\n')
        sys.exit(0)
    sys.exit(1)
elif name == 'brave':
    status = os.environ.get('FIXTURE_BRAVE_LAUNCH_STATUS', '0')
    if status == 'sleep':
        ready = os.environ.get('FIXTURE_BRAVE_READY_FILE')
        if ready:
            # Wait for the launch check's DevTools request so the checker is
            # inside brave_launch_result() with its SIGINT handler armed.
            buffer = b''
            while b'\\0' not in buffer:
                chunk = os.read(3, 65536)
                if not chunk:
                    break
                buffer += chunk
            if b'\\0' in buffer:
                ready_path = pathlib.Path(ready)
                tmp = ready_path.with_name(ready_path.name + '.tmp')
                tmp.write_text(f'{os.getppid()}\\n')
                tmp.replace(ready_path)
        import time
        time.sleep(60)
        sys.exit(0)
    if status != '0':
        sys.exit(int(status))
    # Answer the launch check's DevTools pipe (fd 3 in, fd 4 out), then exit 0
    # on Browser.close, as a window that opened and closed cleanly does.
    buffer = b''
    while True:
        chunk = os.read(3, 65536)
        if not chunk:
            sys.exit(0)
        buffer += chunk
        while b'\\0' in buffer:
            raw, buffer = buffer.split(b'\\0', 1)
            message = json.loads(raw)
            os.write(4, json.dumps({'id': message['id'], 'result': {}}).encode() + b'\\0')
            if message['method'] == 'Browser.close':
                sys.exit(0)
elif name == 'omarchy' and args[1:3] == ['add', 'bitwarden'] and args[:1] == ['pkg']:
    # A package whose bundled Electron ELF and bitwarden-desktop command pacman owns.
    status = int(os.environ.get('FIXTURE_BITWARDEN_ADD_STATUS', '0'))
    if status or 'bitwarden' not in os.environ.get('FIXTURE_FEED', '').split():
        sys.exit(status)
    app = root / 'opt/Bitwarden'
    app.mkdir(parents=True, exist_ok=True)
    elf = b'#!/bin/sh\\n' if os.environ.get('FIXTURE_BITWARDEN_NO_ELF') == '1' else b'\\x7fELF' + bytes(16)
    (app / 'bitwarden').write_bytes(elf)
    (app / 'resources.pak').write_bytes(b'fixture data')
    files = [str(app) + '/', str(app / 'bitwarden'), str(app / 'resources.pak')]
    command = root / 'bin' / os.environ.get('FIXTURE_BITWARDEN_COMMAND', 'bitwarden-desktop')
    if os.environ.get('FIXTURE_BITWARDEN_NO_COMMAND') != '1':
        if not command.exists():
            command.symlink_to(root / 'bin' / 'stub')
        files.append(str(command))
        with (root / 'pacman-owned').open('a') as owned:
            owned.write(str(command) + ' bitwarden\\n')
    (root / 'pacman-installed').mkdir(exist_ok=True)
    (root / 'pacman-installed' / 'bitwarden').write_text('\\n'.join(files) + '\\n')
    (root / 'pacman-installed' / 'bitwarden.version').write_text(os.environ.get('FIXTURE_FEED_VERSION', '2026.10.1-1') + '\\n')
elif name == 'omarchy' and args[:3] == ['pkg', 'drop', 'bitwarden']:
    listing = root / 'pacman-installed' / 'bitwarden'
    if listing.exists():
        files = listing.read_text().splitlines()
        for line in files:
            path = pathlib.Path(line)
            if path.is_symlink() or path.is_file():
                path.unlink()
        listing.unlink()
        (root / 'pacman-installed' / 'bitwarden.version').unlink(missing_ok=True)
        owned = root / 'pacman-owned'
        if owned.exists():
            owned.write_text(''.join(line + '\\n' for line in owned.read_text().splitlines() if line.split(' ', 1)[0] not in files))
elif name == 'omarchy' and args[:2] == ['default', 'browser']:
    # `omarchy default browser` runs omarchy-default-browser.
    target = root / 'bin' / 'omarchy-default-browser'
    if not target.exists():
        sys.exit(1)
    sys.exit(subprocess.call([str(target), *args[2:]]))
elif name == 'omarchy-install-ai-cli':
    if args == ['agy']:
        status = int(os.environ.get('FIXTURE_AGY_INSTALL_STATUS', '0'))
        if status:
            sys.exit(status)
        if (root / 'bin' / 'agy').exists():
            print('agy is already on PATH; leaving that copy in place.')
            sys.exit(0)
        install_antigravity_cli()
        sys.exit(0)
    if len(args) == 1 and args[0] in ('claude', 'codex', 'opencode', 'grok'):
        agent = args[0]
        status = int(os.environ.get('FIXTURE_AI_CLI_INSTALL_STATUS', '0'))
        if status:
            sys.exit(status)
        target = root / 'bin' / agent
        if not target.exists():
            target.symlink_to(root / 'bin' / 'stub')
        sys.exit(0)
    sys.exit(1)
elif name == 'omarchy-pkg-add-curated':
    if args == ['antigravity']:
        status = int(os.environ.get('FIXTURE_ANTIGRAVITY_ADD_STATUS', '0'))
        if status:
            sys.exit(status)
        install_antigravity_desktop()
        sys.exit(0)
    if args == ['antigravity-cli']:
        install_antigravity_cli()
        sys.exit(0)
    sys.exit(1)
elif name == 'rex':
    if args == ['version']:
        print(os.environ.get('FIXTURE_REX_VERSION', 'rex 0.1.0'))
        sys.exit(0)
    if args == ['server', 'install']:
        status = int(os.environ.get('FIXTURE_REX_SERVER_INSTALL_STATUS', '0'))
        if status:
            sys.exit(status)
        (root / 'rex-service-enabled').write_text('enabled\\n')
        sys.exit(0)
    sys.exit(0)
elif name == 'omarchy':
    if args[:2] == ['pkg', 'drop'] and len(args) == 3 and args[2] in ('antigravity', 'antigravity-cli'):
        drop_package(args[2])
        sys.exit(0)
    if args[:3] == ['pkg', 'add', 'antigravity-cli']:
        install_antigravity_cli()
    elif args[:3] == ['pkg', 'add', 'antigravity']:
        status = int(os.environ.get('FIXTURE_ANTIGRAVITY_ADD_STATUS', '0'))
        if status:
            sys.exit(status)
        install_antigravity_desktop()
    elif args[:2] == ['pkg', 'add'] and len(args) == 3 and args[2] in ('claude-code', 'openai-codex', 'opencode', 'grok-cli'):
        status = int(os.environ.get('FIXTURE_AI_CLI_PKG_STATUS', '0'))
        if status:
            sys.exit(status)
        cmd = {'claude-code': 'claude', 'openai-codex': 'codex', 'opencode': 'opencode', 'grok-cli': 'grok'}[args[2]]
        target = root / 'bin' / cmd
        if not target.exists():
            target.symlink_to(root / 'bin' / 'stub')
    if args[:2] == ['pkg', 'add'] and len(args) > 2 and args[2] in ('ollama', 'ollama-vulkan', 'vulkan-tools'):
        if args[2] == 'ollama':
            target = root / 'bin' / 'ollama'
            if not target.exists():
                target.write_bytes(b'\\x7fELF' + bytes(16))
                target.chmod(0o755)
        elif args[2] == 'ollama-vulkan':
            dest = root / 'usr/lib/ollama/vulkan'
            dest.mkdir(parents=True, exist_ok=True)
            lib = dest / 'libggml-vulkan.so'
            if not lib.exists():
                lib.write_bytes(b'\\x7fELF' + bytes(16))
        else:
            target = root / 'bin' / 'vulkaninfo'
            if not target.exists():
                target.symlink_to(root / 'bin' / 'stub')
    if args[:4] == ['pkg', 'aur', 'add', 'shellcheck-bin']:
        status = int(os.environ.get('FIXTURE_AUR_STATUS', '0'))
        if status:
            sys.exit(status)
        target = root / 'bin' / 'shellcheck'
        if not target.exists():
            target.symlink_to(root / 'bin' / 'stub')
    if args[:3] == ['pkg', 'add', 'syncthing']:
        target = root / 'bin' / 'syncthing'
        if not target.exists():
            target.symlink_to(root / 'bin' / 'stub')
    if args[:3] == ['pkg', 'add', 'easyeffects']:
        target = root / 'bin' / 'easyeffects'
        if not target.exists():
            target.symlink_to(root / 'bin' / 'stub')
    if args[:3] == ['pkg', 'add', 'little-arms']:
        status = int(os.environ.get('FIXTURE_LITTLE_ARMS_ADD_STATUS', '0'))
        if status:
            sys.exit(status)
        target = root / 'bin' / 'little-arms'
        if not target.exists():
            target.symlink_to(root / 'bin' / 'stub')
    if args[:3] == ['pkg', 'add', 'lsp-plugins-lv2']:
        dest = root / 'usr/lib/lv2/lsp-plugins.lv2'
        dest.mkdir(parents=True, exist_ok=True)
        (dest / 'manifest.ttl').write_text('# fixture\\n')
    if args[:3] == ['pkg', 'add', 'remmina']:
        if os.environ.get('FIXTURE_REMMINA_SKIP_BIN') != '1':
            target = root / 'bin' / 'remmina'
            if not target.exists():
                target.symlink_to(root / 'bin' / 'stub')
            plugin = root / 'usr/lib/remmina/plugins/remmina-plugin-vnc.so'
            plugin.parent.mkdir(parents=True, exist_ok=True)
            if not plugin.exists():
                plugin.write_bytes(b'\\x7fELF' + bytes(16))
    if args[:3] == ['pkg', 'add', 'libvncserver']:
        if os.environ.get('FIXTURE_LIBVNCSERVER_SKIP_LIB') != '1':
            lib = root / 'usr/lib/libvncclient.so.1'
            lib.parent.mkdir(parents=True, exist_ok=True)
            if not lib.exists():
                lib.write_bytes(b'\\x7fELF' + bytes(16))
    if args[:2] == ['pkg', 'add'] and os.environ.get('FIXTURE_MATERIALIZE_ADDED') == '1' and len(args) > 2:
        mapping = {'openssh': 'ssh', 'cursor-bin': 'cursor', 'libnotify': 'notify-send', 'wl-clipboard': 'wl-copy', 'xdg-utils': 'xdg-open'}
        executable = mapping.get(args[2], args[2])
        target = root / 'bin' / executable
        if not target.exists():
            target.symlink_to(root / 'bin' / 'stub')
    if args[:2] == ['plugin', 'list'] and '--json' in args:
        status = int(os.environ.get('FIXTURE_PLUGIN_LIST_STATUS', '0'))
        if status:
            sys.exit(status)
        print(os.environ.get('FIXTURE_PLUGIN_LIST', '[]'))
elif name in ('omarchy-runs-tailscale', 'omarchy-installed-service-tailscale'):
    forced = os.environ.get('FIXTURE_TAILSCALE_INSTALLED', '')
    if forced == '1':
        sys.exit(0)
    if forced == '0':
        sys.exit(1)
    if forced == 'timeout':
        sys.exit(124)
    down = os.environ.get('FIXTURE_SERVICES_DOWN', '').split()
    if 'tailscaled' in down or 'tailscaled.service' in down:
        sys.exit(1)
    sys.exit(0)
elif name == 'omarchy-pkg-add':
    if args != ['tailscale']:
        sys.exit(1)
    if os.environ.get('FIXTURE_TAILSCALE_PKG_STATUS') == 'skip':
        sys.exit(0)
    target = root / 'bin' / 'tailscale'
    if not target.exists():
        target.symlink_to(root / 'bin' / 'stub')
elif name == 'omarchy-plugin-list':
    if args == ['--json']:
        status = int(os.environ.get('FIXTURE_PLUGIN_LIST_STATUS', '0'))
        if status:
            sys.exit(status)
        print(os.environ.get('FIXTURE_PLUGIN_LIST', '[]'))
        sys.exit(0)
    sys.exit(1)
elif name == 'omarchy-plugin-enable':
    sys.exit(0 if args == ['omarchy.tailscale'] else 1)
elif name == 'omarchy-webapp-install':
    sys.exit(0)
elif name == 'tailscale':
    if args == ['status', '--json']:
        state = os.environ.get('FIXTURE_TAILSCALE_STATE', '')
        if not state or state == 'fail':
            sys.exit(1)
        print(json.dumps({'BackendState': state}))
        sys.exit(0)
    if args == ['debug', 'prefs']:
        print(json.dumps({'OperatorUser': os.environ.get('FIXTURE_TAILSCALE_OPERATOR', '')}))
        sys.exit(0)
'''


class InstallKeydTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='groundwork-install-')
        self.addCleanup(self.temp.cleanup)
        # Resolve macOS /var -> /private/var so the vault walk does not treat
        # that directory symlink as part of the fixture path. Linux /tmp is
        # already a real directory, so this stays the same path there.
        self.root = Path(self.temp.name).resolve()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        # A private PATH keeps installed host tools (notably Herdr) from making
        # a missing-package fixture pass accidentally.
        for name in ('bash', 'sh', 'python3', 'env'):
            (self.bin / name).symlink_to(shutil.which(name))
        for name in ('timeout', 'mktemp', 'dirname', 'rm', 'mkdir', 'cp', 'chmod',
                     'mv', 'find', 'readlink', 'sleep', 'cmp', 'id', 'head', 'ln'):
            (self.bin / name).symlink_to(host_tool(name))
        stub = self.bin / 'stub'
        stub.write_text(STUB)
        stub.chmod(0o755)
        for name in ('uname', 'omarchy', 'omarchy-mise-default-tools', 'omarchy-install-dev-env', 'omarchy-remove-dev-env', 'stow', 'herdr', 'tailscale', 'keyd', 'sudo', 'hyprctl', 'curl', 'obsidian', 'bw', 'flatpak', 'chromium', 'claude', 'codex', 'opencode', 'grok', 'cursor', 'mise', 'wayvnc', 'systemctl', 'ufw', 'getconf', 'readelf', 'syncthing', 'loginctl', 'stat', 'lsof', 'shellcheck',
                     'omarchy-install-ai-t3-code', 'omarchy-install-ai-cli', 'omarchy-pkg-add-curated',
                     'omarchy-runs-tailscale', 'omarchy-pkg-add',
                     'omarchy-plugin-enable', 'omarchy-plugin-list', 'omarchy-webapp-install'):
            (self.bin / name).symlink_to(stub)
        (self.bin / 'git').symlink_to(host_tool('git'))
        (self.root / 'home').mkdir()
        (self.root / 'runtime').mkdir()
        # The T3 process check reads this fixture tree, not the host's /proc.
        (self.root / 'proc/1').mkdir(parents=True)
        (self.root / 'proc/1/exe').symlink_to('/usr/bin/bash')
        (self.root / 'proc/1/cmdline').write_bytes(b'bash\0')
        plugin_list = self.root / 'plugins.json'
        plugin_list.write_text('{"schemaVersion": 1, "plugins": [], "retired": []}\n')
        self.config = self.root / 'etc/keyd/default.conf'
        self.journal_limit_file = self.root / 'etc/systemd/journald.conf.d/50-groundwork-size.conf'
        # Already capped unless a test removes it, so this step never adds a sudo
        # call to a test about something else.
        self.journal_limit_file.parent.mkdir(parents=True)
        shutil.copy(REPO / 'journald/50-groundwork-size.conf', self.journal_limit_file)
        # Pre-seed agent-host tuning files (decision 0027) for the same reason.
        for src_name, dst_rel in (
            ('99-zzz-groundwork-agent-host.conf', 'etc/sysctl.d/99-zzz-groundwork-agent-host.conf'),
            ('99-groundwork-usb-bdi.rules', 'etc/udev/rules.d/99-groundwork-usb-bdi.rules'),
            ('70-groundwork-nvme-scheduler.rules', 'etc/udev/rules.d/70-groundwork-nvme-scheduler.rules'),
        ):
            dest = self.root / dst_rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / 'config' / src_name, dest)
            dest.chmod(0o644)
        self.env = dict(os.environ, INSTALL_FIXTURE=str(self.root), GROUNDWORK_TEST_ROOT=str(self.root),
                        GROUNDWORK_TESTING='1',
                        HYPRLAND_INSTANCE_SIGNATURE='',
                        HOME=str(self.root / 'home'),
                        XDG_CONFIG_HOME=str(self.root / 'home/.config'),
                        XDG_STATE_HOME=str(self.root / 'home/.local/state'),
                        # The served-config stamp is read here. The directory
                        # must exist so a host runtime directory is not used.
                        XDG_RUNTIME_DIR=str(self.root / 'runtime'),
                        GROUNDWORK_PLUGIN_LIST=str(plugin_list),
                        GROUNDWORK_TEST_PROC=str(self.root / 'proc'),
                        PATH=f'{self.root}/home/.local/bin:{self.bin}')
        self.env.pop('T3CODE_INSTALL_BIN_DIR', None)
        self.env.pop('T3CODE_HOME', None)
        self.env.pop('GROUNDWORK_OBSIDIAN_VAULT', None)
        self.env.pop('WAYLAND_DISPLAY', None)
        # A host XDG or mise directory would point the shim checks at the real home.
        for key in ('XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME', 'MISE_DATA_DIR'):
            self.env.pop(key, None)

    def seed_checked_t3_app(self):
        """T3 Code from the fake Omarchy installer, already recorded as passing its check."""
        import base64, hashlib
        subprocess.run([str(self.bin / 'omarchy-install-ai-t3-code'), 'nightly', '--no-launch'],
                       env=self.env, check=True, timeout=10)
        (self.root / 'calls.jsonl').unlink(missing_ok=True)
        data = (self.root / 'home/.local/share/t3code/T3-Code.AppImage').read_bytes()
        kept = self.root / 'home/.local/state/groundwork/t3'
        kept.mkdir(parents=True, exist_ok=True)
        (kept / 'T3-Code.AppImage').write_bytes(data)
        (kept / 'last-good.json').write_text(json.dumps(
            {'version': '0.1.6-nightly.20261031.3956',
             'sha512': base64.b64encode(hashlib.sha512(data).digest()).decode()}))

    def run_install(self, *args, success=True):
        result = subprocess.run(['bash', str(REPO / 'install.sh'), *args],
                                env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result

    def run_apply_step(self, body, *args, success=True, skip_prefs=False, prepare_brave=False):
        """Source apply-layer.sh without running the full installer and execute `body`."""
        env = dict(self.env, GROUNDWORK_APPLY_SOURCE_ONLY='1')
        if skip_prefs:
            env['GROUNDWORK_APPLY_SKIP_PREFS'] = '1'
        preamble = f'source "{REPO}/scripts/apply-layer.sh" "$@"\n'
        if prepare_brave:
            preamble += 'trap cleanup EXIT\nprepare_brave_render_sources\n'
        lock_path = self.root / 'home/.local/state/groundwork/update.lock'
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            env['GROUNDWORK_OMARCHY_LOCK_FD'] = str(lock.fileno())
            result = subprocess.run(
                ['bash', '-c', preamble + body + '\n', 'apply-step', *args],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                pass_fds=(lock.fileno(),),
            )
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result

    def calls(self):
        log = self.root / 'calls.jsonl'
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def enable_pacman(self):
        """The fixture omits pacman unless a test needs package ownership or the feed."""
        path = self.bin / 'pacman'
        if not path.exists():
            path.symlink_to(self.bin / 'stub')

    def test_install_writes_plugin_cache_without_calling_plugin_add(self):
        self.run_install()
        cache = self.root / 'home/.local/state/groundwork/omarchy-plugins.json'
        self.assertEqual(json.loads(cache.read_text())['plugins'], [])
        self.assertFalse(any(call[:2] == ['omarchy', 'plugin'] for call in self.calls()))

    def test_saved_exclusions_and_vault_survive_a_bare_rerun(self):
        vault = self.root / 'home/Notes'
        self.env['GROUNDWORK_OBSIDIAN_VAULT'] = str(vault)
        self.run_install('--without-keyd', '--without-screen-sharing')
        self.env.pop('GROUNDWORK_OBSIDIAN_VAULT')
        (self.root / 'calls.jsonl').unlink()
        self.run_install()
        calls = self.calls()
        self.assertNotIn(['sudo', 'keyd', 'reload'], calls)
        self.assertNotIn(['systemctl', '--user', 'enable', 'groundwork-screen-share.service'], calls)
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertFalse(saved['keyd'])
        self.assertFalse(saved['screen_sharing'])
        self.assertEqual(saved['obsidian_vault'], str(vault))

    def test_routine_apply_preserves_exclusions_and_skips_t3_reinstallation(self):
        self.run_install('--without-keyd', '--without-screen-sharing')
        (self.root / 'calls.jsonl').unlink()
        result = subprocess.run(['python3', str(REPO / 'scripts/groundwork-update.py'), 'setup', str(REPO), '--update'],
                                env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('finish vault', result.stdout)
        self.assertFalse(any(call[0] == 'curl' for call in self.calls()))
        self.assertNotIn(['sudo', 'keyd', 'reload'], self.calls())

    def run_with_controlling_terminal(self, *args, through_updater=False, command=None):
        # pty.fork gives the install a controlling terminal, which is what
        # /dev/tty requires. A captured subprocess has no terminal to answer.
        helper = r"""
import os, pty, select, sys, time
command = sys.argv[1:]
pid, master = pty.fork()
if pid == 0:
    os.execvpe(command[0], command, os.environ)
deadline = time.monotonic() + 9
chunks = []
status = None
while True:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        try:
            os.kill(pid, 15)
        except ProcessLookupError:
            pass
        raise SystemExit(124)
    ready, _, _ = select.select([master], [], [], min(0.2, remaining))
    if ready:
        try:
            data = os.read(master, 65536)
        except OSError:
            data = b""
        if data:
            chunks.append(data)
            if b'Fixture password:' in data:
                os.write(master, b'fixture-password\n')
    waited, candidate = os.waitpid(pid, os.WNOHANG)
    if waited == pid:
        status = candidate
        break
sys.stdout.buffer.write(b"".join(chunks))
if status is None or not os.WIFEXITED(status):
    raise SystemExit(124)
raise SystemExit(os.WEXITSTATUS(status))
"""
        command = command or ['bash', str(REPO / 'install.sh'), *args]
        if through_updater:
            bridge = "import os,runpy,sys;u=runpy.run_path(sys.argv[1]);u['run'](sys.argv[2:],capture=False,deadline=8);assert os.tcgetpgrp(0)==os.getpgrp();print('TTY restored')"
            command = [sys.executable, '-c', bridge, str(REPO / 'scripts/groundwork-update.py'), *command]
        return subprocess.run(
            [sys.executable, "-c", helper, *command],
            env=self.env, capture_output=True, timeout=30)

    def test_updater_hands_uncached_authorization_a_real_foreground_terminal(self):
        self.env.update(FIXTURE_SUDO_CACHED='0', FIXTURE_REQUIRE_TTY='1')
        result = self.run_with_controlling_terminal(through_updater=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(b'TTY restored', result.stdout)
        self.assertIn(['sudo', '-v'], self.calls())

    def run_update(self):
        return subprocess.run(['python3', str(REPO / 'scripts/groundwork-update.py'), 'setup', str(REPO), '--update'],
                              env=self.env, capture_output=True, text=True, timeout=30)

    def prepare_routine_update(self, *setup_args):
        self.run_install(*(setup_args or ('--without-keyd',)))
        (self.root / 'calls.jsonl').unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '0'

    def test_update_with_nothing_to_change_never_calls_sudo(self):
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('sudo was not used', result.stdout)
        self.assertFalse(any(call[0] == 'sudo' for call in self.calls()))

    def test_update_primes_sudo_only_when_a_privileged_change_is_needed(self):
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        self.env.update(FIXTURE_SUDO_CACHED='1', FIXTURE_SERVICES_DOWN='tailscaled')
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        privileged = [call for call in self.calls() if call[0] == 'sudo']
        self.assertEqual(privileged[0], ['sudo', '-n', '/usr/bin/true'])
        self.assertIn(['sudo', 'systemctl', 'enable', '--now', 'tailscaled.service'], privileged)
        self.assertNotIn(['sudo', '-v'], privileged)

    def test_update_without_terminal_or_cached_sudo_stops_before_changes(self):
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        self.env['FIXTURE_SERVICES_DOWN'] = 'tailscaled'
        result = subprocess.run(['python3', str(REPO / 'scripts/groundwork-update.py'), 'setup', str(REPO), '--update'],
                                env=self.env, capture_output=True, text=True, timeout=30, start_new_session=True)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('no terminal is available', result.stderr)
        self.assertNotIn(['sudo', 'systemctl', 'enable', '--now', 'tailscaled.service'], self.calls())

    def test_update_primes_sudo_at_the_foreground_terminal(self):
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        self.env.update(FIXTURE_REQUIRE_TTY='1', FIXTURE_SERVICES_DOWN='tailscaled')
        result = self.run_with_controlling_terminal(command=[
            'python3', str(REPO / 'scripts/groundwork-update.py'), 'setup', str(REPO), '--update'])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(b'Fixture password:', result.stdout)
        privileged = [call for call in self.calls() if call[0] == 'sudo']
        self.assertEqual(privileged[0], ['sudo', '/usr/bin/true'])
        self.assertIn(['sudo', 'systemctl', 'enable', '--now', 'tailscaled.service'], privileged)

    def test_screen_sharing_firewall_rule_is_added_once(self):
        self.prepare_routine_update('--without-keyd')
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(any(call[0] == 'sudo' for call in self.calls()))
        (self.root / 'home/.local/state/groundwork/ufw-screen-share-rule').unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '1'
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(['sudo', 'ufw', 'allow', 'in', 'on', 'tailscale0', 'to', 'any', 'port', '5900', 'proto', 'tcp',
                       'comment', 'Groundwork screen sharing'], self.calls())

    def privileged_calls(self):
        return [call for call in self.calls() if call[0] == 'sudo']

    def test_update_with_current_keyd_and_extension_never_calls_sudo(self):
        self.prepare_routine_update('--with-keyd', '--without-screen-sharing')
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.privileged_calls(), [])

    def test_update_reapplies_drifted_keyd_config_after_priming_sudo(self):
        self.prepare_routine_update('--with-keyd', '--without-screen-sharing')
        self.config.write_text('local drift\n')
        self.env['FIXTURE_SUDO_CACHED'] = '1'
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        privileged = self.privileged_calls()
        self.assertEqual(privileged[0], ['sudo', '-n', '/usr/bin/true'])
        self.assertIn(['sudo', 'keyd', 'reload'], privileged)
        self.assertEqual(self.config.read_text(), (REPO / 'keyd/default.conf').read_text())

    def test_update_restarts_a_stopped_keyd_service_after_priming_sudo(self):
        self.prepare_routine_update('--with-keyd', '--without-screen-sharing')
        self.env.update(FIXTURE_SUDO_CACHED='1', FIXTURE_SERVICES_DOWN='keyd')
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        privileged = self.privileged_calls()
        self.assertEqual(privileged[0], ['sudo', '-n', '/usr/bin/true'])
        self.assertIn(['sudo', 'systemctl', 'enable', '--now', 'keyd'], privileged)

    def test_update_repairs_chromium_extension_drift_after_priming_sudo(self):
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        manifest = self.root / 'usr/share/chromium/extensions/nngceckbapebfimnlniiiahkandclblb.json'
        for drift in (lambda: manifest.chmod(0o600), lambda: manifest.write_text('{}')):
            with self.subTest(drift=drift):
                drift()
                (self.root / 'calls.jsonl').unlink(missing_ok=True)
                self.env['FIXTURE_SUDO_CACHED'] = '1'
                result = self.run_update()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                privileged = self.privileged_calls()
                self.assertEqual(privileged[0], ['sudo', '-n', '/usr/bin/true'])
                self.assertEqual(oct(manifest.stat().st_mode & 0o777), '0o644')
                expected = subprocess.run(
                    [sys.executable, str(REPO / 'scripts/groundwork-update.py'), 'render-brave-extension'],
                    check=True, capture_output=True).stdout
                self.assertEqual(manifest.read_bytes(), expected)

    def test_update_primes_sudo_when_readelf_is_missing(self):
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        (self.bin / 'readelf').unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '1'
        result = self.run_update()
        self.assertNotIn('sudo was not used', result.stdout)
        self.assertEqual(self.privileged_calls()[0], ['sudo', '-n', '/usr/bin/true'])

    def test_test_root_without_the_harness_guard_is_refused(self):
        del self.env['GROUNDWORK_TESTING']
        result = self.run_install(success=False)
        self.assertIn('GROUNDWORK_TEST_ROOT is a test-only variable', result.stderr)
        self.assertFalse(any(call[0] in ('sudo', 'omarchy', 'stow', 'curl') for call in self.calls()))

    def test_disabling_screen_sharing_forgets_the_firewall_rule(self):
        self.run_install('--without-keyd')
        marker = self.root / 'home/.local/state/groundwork/ufw-screen-share-rule'
        self.assertTrue(marker.is_file())
        self.run_install('--without-keyd', '--without-screen-sharing')
        self.assertFalse(marker.exists())

    def test_symlinked_firewall_rule_marker_is_refused(self):
        self.run_install('--without-keyd')
        marker = self.root / 'home/.local/state/groundwork/ufw-screen-share-rule'
        target = self.root / 'elsewhere'
        target.write_text('keep')
        marker.unlink()
        marker.symlink_to(target)
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('symbolic link', result.stderr)
        self.assertEqual(target.read_text(), 'keep')

    def test_other_checkout_ownership_is_checked_before_any_machine_mutation(self):
        self.run_install()
        settings = self.root / 'home/.config/groundwork/omarchy.json'
        saved = json.loads(settings.read_text())
        saved['source'] = str(self.root / 'another-checkout')
        settings.write_text(json.dumps(saved))
        original = settings.read_bytes()
        input_path = self.root / 'home/.config/hypr/input.lua'
        link = input_path.readlink()
        mapping = self.config.read_bytes()
        (self.root / 'calls.jsonl').unlink()
        result = self.run_install(success=False)
        self.assertIn('Another checkout owns', result.stderr)
        self.assertEqual(settings.read_bytes(), original)
        self.assertEqual(input_path.readlink(), link)
        self.assertEqual(self.config.read_bytes(), mapping)
        self.assertFalse(any(call[0] in ('sudo', 'omarchy', 'stow') for call in self.calls()))

    def test_foreign_update_command_is_preserved_before_any_machine_mutation(self):
        command = self.root / 'home/.local/bin/update-all'
        command.parent.mkdir(parents=True)
        command.write_text('user-owned updater')
        self.seed_config()
        mapping = self.config.read_bytes()
        self.run_install(success=False)
        self.assertEqual(command.read_text(), 'user-owned updater')
        self.assertEqual(self.config.read_bytes(), mapping)
        self.assertFalse(any(call[0] in ('sudo', 'omarchy', 'stow') for call in self.calls()))

    def test_setup_cannot_change_saved_choices_while_an_update_holds_the_lock(self):
        self.run_install()
        settings = self.root / 'home/.config/groundwork/omarchy.json'
        before = settings.read_bytes()
        lock_path = self.root / 'home/.local/state/groundwork/update.lock'
        (self.root / 'calls.jsonl').unlink()
        with lock_path.open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.run_install('--without-keyd', success=False)
        self.assertIn('Another Groundwork', result.stderr)
        self.assertEqual(settings.read_bytes(), before)
        self.assertFalse(any(call[0] in ('sudo', 'omarchy', 'stow') for call in self.calls()))

    def seed_config(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text('[ids]\n*\n[main]\ncapslock = esc\n')
        return self.config.read_bytes()

    def test_default_installs_enables_and_reloads(self):
        # The feed has no bitwarden package: pacman says it was not found.
        (self.bin / 'pacman').symlink_to(self.bin / 'stub')
        result = self.run_install()
        self.assertEqual(self.config.read_bytes(), (REPO / 'keyd/default.conf').read_bytes())
        calls = self.calls()
        self.assertIn(['omarchy', 'pkg', 'add', 'herdr'], calls)
        self.assertNotIn(['omarchy', 'pkg', 'add', 'tailscale'], calls)
        self.assertNotIn(['omarchy-pkg-add', 'tailscale'], calls)
        self.assertIn('sudo tailscale up --accept-routes --timeout=5m', result.stdout)
        self.assertIn(['omarchy', 'pkg', 'add', 'obsidian'], calls)
        self.assertIn(['omarchy', 'pkg', 'add', 'bitwarden-cli'], calls)
        self.assertTrue((self.root / 'bitwarden-flatpak').exists())
        self.assertTrue((self.root / 'freetube-flatpak').exists())
        self.assertIn(['flatpak', '--user', 'install', '--noninteractive', 'flathub', 'io.freetubeapp.FreeTube'], calls)
        settings = self.root / 'home/Documents/Obsidian/my_obsidian_vault/.obsidian/app.json'
        self.assertEqual(json.loads(settings.read_text()), {'vimMode': True})
        self.assertNotIn(['sudo', 'systemctl', 'enable', '--now', 'tailscaled'], calls)
        self.assertNotIn(['sudo', 'systemctl', 'enable', '--now', 'tailscaled.service'], calls)
        package = calls.index(['omarchy', 'pkg', 'add', 'keyd'])
        enable = calls.index(['sudo', 'systemctl', 'enable', '--now', 'keyd'])
        reload = calls.index(['sudo', 'keyd', 'reload'])
        self.assertLess(package, enable)
        self.assertLess(enable, reload)
        self.assertIn(['omarchy', 'pkg', 'add', 'wayvnc'], calls)
        self.assertIn(['omarchy', 'pkg', 'add', 'easyeffects'], calls)
        self.assertIn(['omarchy', 'pkg', 'add', 'lsp-plugins-lv2'], calls)
        self.assertLess(calls.index(['omarchy', 'pkg', 'add', 'easyeffects']),
                        calls.index(['omarchy', 'pkg', 'add', 'lsp-plugins-lv2']))
        self.assertIn(['systemctl', '--user', 'enable', 'groundwork-easyeffects.service'], calls)
        self.assert_easyeffects_not_started(calls)
        unit = self.root / 'home/.config/systemd/user/groundwork-easyeffects.service'
        self.assertEqual(unit.read_text(), (REPO / 'config/groundwork-easyeffects.service').read_text())
        self.assertFalse((self.root / 'home/.config/systemd/user/easyeffects.service').exists())
        self.assertTrue((self.root / 'usr/lib/lv2/lsp-plugins.lv2/manifest.ttl').exists())
        self.assertFalse((self.root / 'home/.local/state/groundwork/easyeffects-enable-needed').exists())
        self.assertFalse((self.root / 'home/.config/easyeffects').exists())
        self.assertNotIn('easyeffects', json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text()))
        self.assertIn(['systemctl', '--user', 'enable', 'groundwork-screen-share.service'], calls)
        self.assertIn(['sudo', 'ufw', 'allow', 'in', 'on', 'tailscale0', 'to', 'any', 'port', '5900', 'proto', 'tcp', 'comment', 'Groundwork screen sharing'], calls)

    def test_screen_sharing_opt_out_preserves_existing_local_state(self):
        directory = self.root / 'home/.config/groundwork/remote-desktop'
        directory.mkdir(parents=True)
        config = directory / 'wayvnc.conf'
        config.write_text('user owned settings\n')
        self.run_install('--without-screen-sharing')
        self.assertEqual(config.read_text(), 'user owned settings\n')
        # Syncthing's user service is separate; only screen sharing must stay untouched.
        self.assertFalse(any(call[0] == 'systemctl' and 'groundwork-screen-share.service' in call for call in self.calls()))
        self.assertNotIn(['omarchy', 'pkg', 'add', 'wayvnc'], self.calls())

    def test_failed_screen_sharing_service_setup_stops_before_input_changes(self):
        self.env['FIXTURE_USER_SYSTEMCTL_STATUS'] = '1'
        self.run_install(success=False)
        self.assertFalse(any(call[0] in ('stow', 'hyprctl') for call in self.calls()))

    def test_existing_config_backup_and_idempotent_rerun(self):
        original = self.seed_config()
        self.run_install()
        self.assertEqual(self.config.with_name('default.conf.~1~').read_bytes(), original)
        self.run_install()
        self.assertFalse(self.config.with_name('default.conf.~2~').exists())
        self.assertEqual(self.calls().count(['sudo', 'keyd', 'reload']), 2)

    def test_existing_native_bitwarden_avoids_its_flatpak_and_still_installs_freetube(self):
        (self.bin / 'bitwarden').symlink_to(self.bin / 'stub')
        self.run_install()
        calls = self.calls()
        self.assertNotIn(['flatpak', '--user', 'install', '--noninteractive', 'flathub', 'com.bitwarden.desktop'], calls)
        self.assertFalse((self.root / 'bitwarden-flatpak').exists())
        self.assertIn(['flatpak', '--user', 'install', '--noninteractive', 'flathub', 'io.freetubeapp.FreeTube'], calls)
        self.assertTrue((self.root / 'freetube-flatpak').exists())
        self.assertEqual(calls.count(['omarchy', 'pkg', 'add', 'flatpak']), 1)

    def test_chromium_directories_are_readable_with_private_umask_and_on_rerun(self):
        directory = self.root / 'usr/share/chromium/extensions'
        for attempt in range(2):
            if attempt:
                directory.chmod(0o700)
                directory.parent.chmod(0o700)
            result = subprocess.run(
                ['bash', '-c', 'umask 077; exec bash "$1"', 'fixture', str(REPO / 'install.sh')],
                env=self.env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(directory.parent.stat().st_mode & 0o777, 0o755)
            self.assertEqual(directory.stat().st_mode & 0o777, 0o755)
            manifest = directory / 'nngceckbapebfimnlniiiahkandclblb.json'
            self.assertEqual(manifest.stat().st_mode & 0o777, 0o644)

    def test_official_chromium_extension_and_other_manifests_are_preserved(self):
        directory = self.root / 'usr/share/chromium/extensions'
        directory.mkdir(parents=True)
        other = directory / 'other.json'
        other.write_text('{"keep": true}\n')
        target = directory / 'nngceckbapebfimnlniiiahkandclblb.json'
        original = '{"external_update_url": "https://old.example.invalid"}\n'
        target.write_text(original)
        self.run_install()
        self.assertEqual(json.loads(target.read_text()), {
            'external_update_url': 'https://clients2.google.com/service/update2/crx'})
        self.assertEqual(target.stat().st_mode & 0o777, 0o644)
        self.assertEqual(target.with_name(target.name + '.~1~').read_text(), original)
        self.assertEqual(other.read_text(), '{"keep": true}\n')
        self.run_install()
        self.assertFalse(target.with_name(target.name + '.~2~').exists())

    def test_missing_chromium_skips_only_extension(self):
        (self.bin / 'chromium').unlink()
        result = self.run_install()
        self.assertIn('Bitwarden extension was not registered', result.stdout)
        self.assertFalse((self.root / 'usr/share/chromium').exists())
        self.assertTrue(self.config.exists())

    def test_extension_write_failure_stops_before_input_changes(self):
        self.env['FIXTURE_EXTENSION_WRITE_FAIL'] = '1'
        result = self.run_install(success=False)
        self.assertNotIn('extension is registered', result.stdout)
        self.assertFalse(self.config.exists())
        self.assertFalse(any(call[0] in ('stow', 'hyprctl') for call in self.calls()))

    def test_existing_flatpak_is_reused_without_install(self):
        (self.root / 'bitwarden-flatpak').touch()
        (self.root / 'freetube-flatpak').touch()
        self.run_install()
        self.assertFalse(any(call[0] == 'flatpak' and 'install' in call for call in self.calls()))
        self.assertNotIn(['omarchy', 'pkg', 'add', 'flatpak'], self.calls())

    def test_failed_bitwarden_install_stops_before_configuration(self):
        (self.bin / 'pacman').symlink_to(self.bin / 'stub')
        self.env['FIXTURE_FLATPAK_STATUS'] = '1'
        result = self.run_install(success=False)
        self.assertNotIn('are installed.', result.stdout)
        self.assertFalse(any(call[0] in ('stow', 'hyprctl') for call in self.calls()))
        self.assertFalse(self.config.exists())

    def test_failed_freetube_install_continues_through_stow(self):
        (self.root / 'bitwarden-flatpak').touch()
        self.env['FIXTURE_FREETUBE_FLATPAK_STATUS'] = '1'
        result = self.run_install()
        calls = self.calls()
        self.assertIn(['flatpak', '--user', 'install', '--noninteractive', 'flathub', 'io.freetubeapp.FreeTube'], calls)
        self.assertIn('FreeTube could not be installed', result.stderr)
        self.assertIn('FreeTube was not installed.', result.stdout)
        self.assertIn(['omarchy-install-ai-t3-code', 'nightly', '--no-launch'], calls)
        self.assertTrue(any(call[0] == 'stow' for call in calls))
        self.assertIn(['sudo', 'keyd', 'reload'], calls)
        self.assertIn(['systemctl', '--user', 'enable', 'groundwork-screen-share.service'], calls)
        self.assertTrue(self.config.exists())

    def test_missing_flatpak_package_still_stops_freetube_setup(self):
        (self.bin / 'bitwarden').symlink_to(self.bin / 'stub')
        (self.bin / 'flatpak').unlink()
        result = self.run_install(success=False)
        self.assertIn('flatpak is still unavailable', result.stderr)
        self.assertFalse(any(call[0] == 'stow' for call in self.calls()))
        self.assertFalse(self.config.exists())

    def test_update_installs_missing_freetube_once(self):
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        (self.root / 'freetube-flatpak').unlink()
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        install = ['flatpak', '--user', 'install', '--noninteractive', 'flathub', 'io.freetubeapp.FreeTube']
        self.assertEqual(self.calls().count(install), 1)
        self.assertNotIn(['flatpak', '--user', 'install', '--noninteractive', 'flathub', 'com.bitwarden.desktop'], self.calls())
        self.assertFalse(any(call[0] == 'sudo' for call in self.calls()))
        (self.root / 'calls.jsonl').unlink()
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn(install, self.calls())

    def test_existing_obsidian_settings_and_custom_path_are_preserved(self):
        vault = self.root / 'home/Notes'
        settings = vault / '.obsidian/app.json'
        settings.parent.mkdir(parents=True)
        original = '{"vimMode": false, "attachmentFolderPath": "assets"}\n'
        settings.write_text(original)
        (vault / 'my-note.md').write_text('keep this note\n')
        self.env['GROUNDWORK_OBSIDIAN_VAULT'] = str(vault)
        self.run_install()
        self.assertEqual(settings.read_text(), original)
        self.assertEqual((vault / 'my-note.md').read_text(), 'keep this note\n')
        self.assertFalse((self.root / 'home/Documents').exists())

    def test_obsidian_symlink_destination_is_rejected(self):
        vault = self.root / 'home/Notes'
        outside = self.root / 'outside'
        outside.mkdir()
        vault.symlink_to(outside, target_is_directory=True)
        self.env['GROUNDWORK_OBSIDIAN_VAULT'] = str(vault)
        result = self.run_install(success=False)
        self.assertIn('Refusing a symlink', result.stderr)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse(self.config.exists())

    def test_opt_out_preserves_existing_configuration_and_service(self):
        original = self.seed_config()
        self.run_install('--without-keyd')
        self.assertEqual(self.config.read_bytes(), original)
        self.assertFalse(any('keyd' in arg for call in self.calls() for arg in call))

    def test_opt_out_on_fresh_install_does_not_create_config(self):
        self.run_install('--without-keyd')
        self.assertFalse(self.config.exists())

    def test_legacy_opt_in_still_works(self):
        self.run_install('--with-keyd')
        self.assertIn(['sudo', 'keyd', 'reload'], self.calls())

    def test_invalid_arguments_and_help_do_not_mutate(self):
        for args, success in [(('--typo',), False),
                              (('--with-keyd', '--without-keyd'), False),
                              (('--without-keyd', '--with-keyd'), False),
                              (('--with-blip', '--without-blip'), False),
                              (('--with-local-inference', '--without-local-inference'), False),
                              (('--with-git-filter-repo', '--without-git-filter-repo'), False),
                              (('--with-tmp-on-disk', '--without-tmp-on-disk'), False),
                              (('--with-easyeffects', '--without-easyeffects'), False),
                              (('--with-tailscale', '--without-tailscale'), False),
                              (('--with-antigravity', '--without-antigravity'), False),
                              (('--help',), True)]:
            with self.subTest(args=args):
                self.run_install(*args, success=success)
                self.assertEqual(self.calls(), [])

    def test_unsupported_architecture_does_not_mutate(self):
        self.env['FIXTURE_ARCH'] = 'x86_64'
        self.run_install(success=False)
        self.assertTrue(all(call[0] == 'uname' for call in self.calls()))

    def test_reload_failure_is_not_reported_as_success(self):
        self.env['FIXTURE_RELOAD_STATUS'] = '1'
        result = self.run_install(success=False)
        self.assertNotIn('keyd is running.', result.stdout)

    def test_existing_input_is_backed_up_and_link_is_reused(self):
        target = self.root / 'home/.config/hypr/input.lua'
        target.parent.mkdir(parents=True)
        target.write_text('-- personal input\n')
        backup = target.with_name('input.lua.bak-omarchy-groundwork')
        backup.write_text('-- previous backup\n')
        self.run_install()
        self.assertEqual(target.resolve(), REPO / 'packages/hypr/.config/hypr/input.lua')
        self.assertEqual(backup.read_text(), '-- personal input\n')
        self.assertEqual(backup.with_name(backup.name + '.~1~').read_text(), '-- previous backup\n')
        self.run_install()
        self.assertFalse(backup.with_name(backup.name + '.~2~').exists())

    def test_matching_input_is_linked_without_a_backup(self):
        target = self.root / 'home/.config/hypr/input.lua'
        target.parent.mkdir(parents=True)
        template = REPO / 'packages/hypr/.config/hypr/input.lua'
        target.write_bytes(template.read_bytes())
        preexisting = target.with_name('input.lua.bak-omarchy-groundwork')
        preexisting.write_text('-- keep this backup\n')
        result = self.run_install()
        self.assertNotIn('Backed up', result.stdout)
        self.assertTrue(target.is_symlink())
        self.assertEqual(target.resolve(), template.resolve())
        self.assertEqual(preexisting.read_text(), '-- keep this backup\n')
        self.assertFalse(list(target.parent.glob('input.lua.bak-omarchy-groundwork.~*~')))
        self.run_install()
        self.assertEqual(preexisting.read_text(), '-- keep this backup\n')
        self.assertFalse(list(target.parent.glob('input.lua.bak-omarchy-groundwork.~*~')))

    def test_desktop_reload_is_checked_before_keyd(self):
        self.env['HYPRLAND_INSTANCE_SIGNATURE'] = 'fixture-only'
        self.run_install()
        calls = self.calls()
        self.assertLess(calls.index(['hyprctl', 'reload']), calls.index(['hyprctl', 'configerrors']))
        self.assertLess(calls.index(['hyprctl', 'configerrors']), calls.index(['sudo', 'keyd', 'reload']))

    def test_desktop_config_errors_fail_without_success_claim(self):
        self.env.update(HYPRLAND_INSTANCE_SIGNATURE='fixture-only', FIXTURE_HYPR_ERRORS='bad input option')
        result = self.run_install(success=False)
        self.assertIn('bad input option', result.stderr)
        self.assertNotIn(['sudo', 'keyd', 'reload'], self.calls())
        self.assertNotIn('are installed.', result.stdout)

    def test_failed_desktop_reload_stops_before_config_or_keyd(self):
        self.env.update(HYPRLAND_INSTANCE_SIGNATURE='fixture-only', FIXTURE_HYPR_RELOAD_STATUS='1')
        self.run_install(success=False)
        self.assertNotIn(['hyprctl', 'configerrors'], self.calls())
        self.assertNotIn(['sudo', 'keyd', 'reload'], self.calls())

    def cursor_argv(self):
        return self.root / 'home/.config/Cursor/argv.json'

    def test_existing_cursor_keeps_its_command_and_gains_a_password_store(self):
        (self.bin / 'omarchy-install-cursor').symlink_to(self.bin / 'stub')
        argv = self.cursor_argv()
        argv.parent.mkdir(parents=True)
        argv.write_text('{\n  "disable-hardware-acceleration": true\n}\n')
        self.run_install()
        calls = self.calls()
        self.assertNotIn(['omarchy', 'pkg', 'add', 'cursor-bin'], calls)
        self.assertNotIn(['omarchy-install-cursor'], calls)
        self.assertFalse(any(call[0] == 'mise' and call != ['mise', 'install', 'node@26'] for call in calls))
        saved = json.loads(argv.read_text())
        self.assertEqual(saved['password-store'], 'gnome-libsecret')
        self.assertTrue(saved['disable-hardware-acceleration'])

    def test_missing_cursor_uses_omarchy_installer(self):
        (self.bin / 'cursor').unlink()
        (self.bin / 'omarchy-install-cursor').symlink_to(self.bin / 'stub')
        self.run_apply_step('install_cursor')
        self.assertIn(['omarchy-install-cursor'], self.calls())
        self.assertNotIn(['omarchy', 'pkg', 'add', 'cursor-bin'], self.calls())
        self.assertEqual(json.loads(self.cursor_argv().read_text())['password-store'], 'gnome-libsecret')

    def test_missing_cursor_without_omarchy_installer_adds_the_package(self):
        (self.bin / 'cursor').unlink()
        self.env['FIXTURE_MATERIALIZE_ADDED'] = '1'
        self.run_apply_step('install_cursor')
        self.assertIn(['omarchy', 'pkg', 'add', 'cursor-bin'], self.calls())
        self.assertNotIn(['omarchy-install-cursor'], self.calls())
        self.assertEqual(json.loads(self.cursor_argv().read_text())['password-store'], 'gnome-libsecret')

    def test_cursor_package_without_a_command_stops(self):
        (self.bin / 'cursor').unlink()
        result = self.run_apply_step('install_cursor', success=False)
        self.assertIn(['omarchy', 'pkg', 'add', 'cursor-bin'], self.calls())
        self.assertIn('cursor-bin is still unavailable', result.stderr)
        self.assertFalse(self.cursor_argv().exists())
        self.assertFalse(any(call[0] in ('stow', 'hyprctl') for call in self.calls()))

    def test_cursor_installer_without_a_command_stops(self):
        (self.bin / 'cursor').unlink()
        (self.bin / 'omarchy-install-cursor').symlink_to(self.bin / 'stub')
        self.env['FIXTURE_CURSOR_INSTALL_SKIP_BIN'] = '1'
        result = self.run_apply_step('install_cursor', success=False)
        self.assertIn('did not provide a cursor command', result.stderr)
        self.assertFalse(any(call[0] in ('stow', 'hyprctl') for call in self.calls()))

    def test_existing_cursor_password_store_is_preserved(self):
        argv = self.cursor_argv()
        argv.parent.mkdir(parents=True)
        original = '{"password-store": "basic", "enable-crash-reporter": false}\n'
        argv.write_text(original)
        self.run_apply_step('install_cursor')
        self.assertEqual(argv.read_text(), original)

    def test_commented_cursor_argv_gains_a_password_store(self):
        argv = self.cursor_argv()
        argv.parent.mkdir(parents=True)
        argv.write_text('// Cursor keeps comments in this file.\n{\n  "disable-hardware-acceleration": true\n}\n')
        self.run_apply_step('install_cursor')
        saved = json.loads(self.cursor_argv().read_text())
        self.assertEqual(saved['password-store'], 'gnome-libsecret')
        self.assertTrue(saved['disable-hardware-acceleration'])

    def test_commented_cursor_argv_with_a_password_store_is_preserved(self):
        argv = self.cursor_argv()
        argv.parent.mkdir(parents=True)
        original = '// leave this comment\n{"password-store": "gnome-libsecret"}\n'
        argv.write_text(original)
        self.run_apply_step('install_cursor')
        self.assertEqual(argv.read_text(), original)

    def test_invalid_cursor_argv_stops_without_rewriting_it(self):
        argv = self.cursor_argv()
        argv.parent.mkdir(parents=True)
        argv.write_text('{ not json\n')
        result = self.run_apply_step('install_cursor', success=False)
        self.assertIn('left unchanged', result.stderr)
        self.assertEqual(argv.read_text(), '{ not json\n')
        self.assertFalse(any(call[0] in ('stow', 'hyprctl') for call in self.calls()))

    def test_symlinked_cursor_argv_is_refused(self):
        argv = self.cursor_argv()
        argv.parent.mkdir(parents=True)
        target = self.root / 'elsewhere.json'
        target.write_text('{}\n')
        argv.symlink_to(target)
        result = self.run_apply_step('install_cursor', success=False)
        self.assertIn('not a regular file', result.stderr)
        self.assertEqual(target.read_text(), '{}\n')

    def test_update_does_not_reinstall_an_existing_cursor(self):
        (self.bin / 'omarchy-install-cursor').symlink_to(self.bin / 'stub')
        self.run_install('--without-keyd', '--without-screen-sharing')
        (self.root / 'calls.jsonl').unlink()
        result = subprocess.run(['python3', str(REPO / 'scripts/groundwork-update.py'), 'setup', str(REPO), '--update'],
                                env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn(['omarchy-install-cursor'], self.calls())
        self.assertNotIn(['omarchy', 'pkg', 'add', 'cursor-bin'], self.calls())

    def test_missing_agent_uses_omarchy_install_ai_cli_without_mise(self):
        (self.bin / 'grok').unlink()
        self.run_install()
        calls = self.calls()
        self.assertIn(['omarchy-install-ai-cli', 'grok'], calls)
        self.assertNotIn(['mise', 'install', 'grok'], calls)
        self.assertNotIn(['omarchy-mise-default-tools', 'declares', 'grok'], calls)
        # Only the Node pin (decision 0016) may be written; the provider is not.
        config = self.root / 'home/.config/mise/config.toml'
        self.assertNotIn('grok', config.read_text() if config.exists() else '')

    def test_missing_agent_falls_back_to_omarchy_pkg_add_when_ai_cli_installer_is_absent(self):
        (self.bin / 'omarchy-install-ai-cli').unlink()
        for name in ('claude', 'codex', 'opencode', 'grok'):
            (self.bin / name).unlink()
        self.run_apply_step('apply_provider_clis_step', '--without-antigravity')
        calls = self.calls()
        for pkg in ('claude-code', 'openai-codex', 'opencode', 'grok-cli'):
            self.assertIn(['omarchy', 'pkg', 'add', pkg], calls)
        self.assertFalse(any(call[:2] == ['mise', 'install'] and call[2] in ('claude', 'codex', 'opencode', 'grok')
                             for call in calls))

    def test_failed_optional_agent_install_warns_and_continues(self):
        (self.bin / 'grok').unlink()
        self.env['FIXTURE_AI_CLI_INSTALL_STATUS'] = '1'
        result = self.run_install()
        self.assertIn('omarchy-install-ai-cli grok', result.stderr)
        self.assertIn('Setup continues without it', result.stderr)
        calls = self.calls()
        self.assertTrue(any(call[0] == 'stow' for call in calls))
        self.assertNotIn(['mise', 'install', 'grok'], calls)

    def test_failed_optional_agent_pkg_fallback_warns_and_continues(self):
        (self.bin / 'omarchy-install-ai-cli').unlink()
        (self.bin / 'grok').unlink()
        self.env['FIXTURE_AI_CLI_PKG_STATUS'] = '1'
        result = self.run_install('--without-antigravity')
        calls = self.calls()
        self.assertIn(['omarchy', 'pkg', 'add', 'grok-cli'], calls)
        self.assertIn('grok-cli', result.stderr)
        self.assertIn('Setup continues without it', result.stderr)
        self.assertTrue(any(call[0] == 'stow' for call in calls))
        self.assertNotIn(['mise', 'install', 'grok'], calls)

    def test_update_skips_missing_optional_agent_without_privilege(self):
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        (self.bin / 'grok').unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '0'
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('sudo was not used', result.stdout)
        self.assertNotIn('no terminal is available', result.stderr)
        self.assertIn('Install it with: omarchy-install-ai-cli grok', result.stderr)
        calls = self.calls()
        self.assertNotIn(['omarchy-install-ai-cli', 'grok'], calls)
        self.assertNotIn(['omarchy', 'pkg', 'add', 'grok-cli'], calls)
        self.assertNotIn(['mise', 'install', 'grok'], calls)

    def test_agent_account_dispatcher_with_underlying_binary_is_kept_untouched(self):
        agent_bin = self.root / 'home/.local/state/omarchy/agent-accounts/bin'
        agent_bin.mkdir(parents=True)
        dispatcher = agent_bin / 'claude'
        dispatcher.write_text('#!/bin/bash\nexec omarchy-agent-account-exec claude "$@"\n')
        dispatcher.chmod(0o755)
        self.env['PATH'] = str(agent_bin) + ':' + self.env['PATH']
        self.run_apply_step('apply_provider_clis_step')
        calls = self.calls()
        self.assertNotIn(['omarchy-install-ai-cli', 'claude'], calls)
        self.assertNotIn(['mise', 'install', 'claude'], calls)
        self.assertTrue(dispatcher.is_file())

    def test_stale_agent_account_dispatcher_without_binary_uses_omarchy_installer(self):
        (self.bin / 'claude').unlink()
        agent_bin = self.root / 'home/.local/state/omarchy/agent-accounts/bin'
        agent_bin.mkdir(parents=True)
        dispatcher = agent_bin / 'claude'
        dispatcher.write_text('#!/bin/bash\nexec omarchy-agent-account-exec claude "$@"\n')
        dispatcher.chmod(0o755)
        self.env['PATH'] = str(agent_bin) + ':' + self.env['PATH']
        self.run_apply_step('apply_provider_clis_step')
        calls = self.calls()
        self.assertIn(['omarchy-install-ai-cli', 'claude'], calls)
        self.assertNotIn(['mise', 'install', 'claude'], calls)
        self.assertTrue((self.bin / 'claude').exists())

    def seed_missing_mise_provider(self, kind='shims'):
        (self.bin / 'opencode').unlink()
        data = self.root / 'mise'
        shim = data / kind / 'opencode'
        shim.parent.mkdir(parents=True)
        shim.symlink_to(self.bin / 'stub')
        self.env['MISE_DATA_DIR'] = str(data)
        self.env['PATH'] = str(shim.parent) + ':' + self.env['PATH']

    def test_broken_mise_shim_does_not_call_mise_install_and_continues(self):
        self.seed_missing_mise_provider()
        result = self.run_apply_step('apply_provider_clis_step; echo "__continued__"')
        calls = self.calls()
        self.assertIn(['omarchy-install-ai-cli', 'opencode'], calls)
        self.assertNotIn(['mise', 'install', 'opencode'], calls)
        self.assertNotIn(['omarchy-mise-default-tools', 'declares', 'opencode'], calls)
        self.assertIn('opencode could not be installed through Omarchy', result.stderr)
        self.assertIn('__continued__', result.stdout)

    def test_no_terminal_stops_before_any_install(self):
        self.env['FIXTURE_SUDO_CACHED'] = '0'
        result = subprocess.run(
            ['bash', str(REPO / 'install.sh')],
            env=self.env, capture_output=True, text=True, timeout=30,
            start_new_session=True)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('no terminal is available', result.stderr)
        self.assertFalse(any(call[:3] == ['omarchy', 'pkg', 'add'] for call in self.calls()))

    def test_terminal_asks_once_before_privileged_steps(self):
        self.env['FIXTURE_SUDO_CACHED'] = '0'
        result = self.run_with_controlling_terminal()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls()
        self.assertLess(
            calls.index(['sudo', '-v']),
            calls.index(['sudo', 'systemctl', 'enable', '--now', 'keyd']))
        self.assertIn(['omarchy', 'pkg', 'add', 'herdr'], calls)

    def test_readelf_comes_from_binutils(self):
        (self.bin / 'readelf').unlink()
        result = self.run_install(success=False)
        self.assertIn(['omarchy', 'pkg', 'add', 'binutils'], self.calls())
        self.assertIn('binutils is still unavailable', result.stderr)

    # Default host tools (decision 0021, issue #130).

    def test_lsof_is_installed_by_default(self):
        (self.bin / 'lsof').unlink()
        result = self.run_install(success=False)
        self.assertIn(['omarchy', 'pkg', 'add', 'lsof'], self.calls())
        self.assertIn('lsof is still unavailable', result.stderr)

    def test_missing_shellcheck_comes_from_the_aur_package(self):
        (self.bin / 'shellcheck').unlink()
        self.run_install()
        calls = self.calls()
        self.assertIn(['omarchy', 'pkg', 'aur', 'add', 'shellcheck-bin'], calls)
        self.assertNotIn(['omarchy', 'pkg', 'add', 'shellcheck'], calls)
        self.assertIn(['shellcheck', '--version'], calls)
        self.assertTrue((self.bin / 'shellcheck').exists())

    def test_present_shellcheck_is_kept(self):
        self.run_install()
        self.assertFalse(any(call[:3] == ['omarchy', 'pkg', 'aur'] for call in self.calls()))

    def test_shellcheck_failure_is_reported_and_setup_continues(self):
        (self.bin / 'shellcheck').unlink()
        self.env['FIXTURE_AUR_STATUS'] = '1'
        result = self.run_install()
        self.assertIn('Install it later with: omarchy pkg aur add shellcheck-bin', result.stderr)
        self.assertFalse((self.bin / 'shellcheck').exists())

    def test_update_installs_missing_host_tools(self):
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        (self.bin / 'lsof').unlink()
        (self.bin / 'shellcheck').unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '1'
        self.env['FIXTURE_MATERIALIZE_ADDED'] = '1'
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('sudo was not used', result.stdout)
        calls = self.calls()
        self.assertIn(['omarchy', 'pkg', 'add', 'lsof'], calls)
        self.assertIn(['omarchy', 'pkg', 'aur', 'add', 'shellcheck-bin'], calls)

    def test_missing_shellcheck_alone_never_prompts_or_fails_an_update_without_a_terminal(self):
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        (self.bin / 'shellcheck').unlink()
        # No terminal and no cached sudo: only the shellcheck gap is left.
        result = subprocess.run(['python3', str(REPO / 'scripts/groundwork-update.py'), 'setup', str(REPO), '--update'],
                                env=self.env, capture_output=True, text=True, timeout=30, start_new_session=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('sudo was not used', result.stdout)
        self.assertNotIn('no terminal is available', result.stderr)
        self.assertIn('Install it with: omarchy pkg aur add shellcheck-bin', result.stderr)
        calls = self.calls()
        self.assertEqual([call for call in calls if call[0] == 'sudo'], [['sudo', '-n', 'true']])
        self.assertFalse(any(call[:3] == ['omarchy', 'pkg', 'aur'] for call in calls))

    # /tmp on disk and scratch roots (decision 0022, issue #138).

    def journal_limit(self):
        return self.journal_limit_file

    def apply_journal_limit_step(self):
        """Only this step of apply-layer.sh, so its sudo calls are the only ones logged."""
        return self.run_apply_step('apply_journald_limit', skip_prefs=True)

    def test_setup_step_writes_the_journal_limit_once_and_restarts_journald_once(self):
        self.journal_limit().unlink()
        result = self.apply_journal_limit_step()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.journal_limit().read_text(), (REPO / 'journald/50-groundwork-size.conf').read_text())
        self.assertIn(['sudo', 'systemctl', 'try-restart', 'systemd-journald'], self.calls())
        self.assertIn('Capped the journal at 1 GiB', result.stdout)
        (self.root / 'calls.jsonl').unlink()
        result = self.apply_journal_limit_step()
        self.assertEqual(self.calls(), [])
        self.assertEqual(result.stdout, '')

    def test_the_journal_limit_never_asks_for_a_password_and_never_fails_setup(self):
        self.journal_limit().unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '0'
        result = self.apply_journal_limit_step()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('administrator permission was not already granted', result.stderr)
        self.assertIn('sudo systemctl try-restart systemd-journald', result.stderr)
        self.assertFalse(self.journal_limit().exists())
        self.assertEqual(self.calls(), [['sudo', '-n', 'true']])

    def test_a_failed_journald_restart_is_reported_and_setup_continues(self):
        self.journal_limit().unlink()
        self.env['FIXTURE_JOURNALD_RESTART_STATUS'] = '1'
        result = self.apply_journal_limit_step()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('It applies at the next boot', result.stderr)

    def test_setup_applies_the_journal_limit(self):
        self.journal_limit().unlink()
        self.run_install()
        self.assertTrue(self.journal_limit().is_file())

    def mask_calls(self):
        return [call for call in self.calls() if 'tmp.mount' in call]

    def test_setup_masks_tmp_mount_once_and_never_writes_fstab(self):
        result = self.run_install()
        self.assertEqual(self.mask_calls(), [['systemctl', 'is-enabled', 'tmp.mount'],
                                             ['sudo', 'systemctl', 'mask', 'tmp.mount']])
        self.assertIn('Masked tmp.mount. /tmp stays in RAM until the next reboot, which moves it to disk.', result.stdout)
        self.assertFalse((self.root / 'etc/fstab').exists())
        self.assertNotIn('tmp_on_disk', json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text()))
        (self.root / 'calls.jsonl').unlink()
        result = self.run_install()
        self.assertNotIn(['sudo', 'systemctl', 'mask', 'tmp.mount'], self.calls())
        self.assertNotIn('Masked tmp.mount', result.stdout)

    def test_fstab_tmp_line_is_reported_and_tmp_mount_left_unmasked(self):
        fstab = self.root / 'etc/fstab'
        fstab.parent.mkdir(parents=True, exist_ok=True)
        fstab.write_text('tmpfs /tmp tmpfs size=12G 0 0\n')
        result = self.run_apply_step('apply_tmp_on_disk')
        self.assertNotIn(['sudo', 'systemctl', 'mask', 'tmp.mount'], self.calls())
        self.assertIn('/etc/fstab mounts /tmp, which would defeat masking tmp.mount', result.stderr)
        self.assertIn('  tmpfs /tmp tmpfs size=12G 0 0\n', result.stderr)
        self.assertEqual(fstab.read_text(), 'tmpfs /tmp tmpfs size=12G 0 0\n')

    def test_custom_tmp_mount_unit_is_reported_and_never_asks_for_sudo(self):
        # What systemctl edit --full tmp.mount leaves; systemctl mask cannot replace it.
        unit = self.root / 'etc/systemd/system/tmp.mount'
        unit.parent.mkdir(parents=True)
        unit.write_text('[Mount]\nWhat=tmpfs\nWhere=/tmp\nType=tmpfs\n')
        result = self.run_install('--without-keyd', '--without-screen-sharing')
        self.assertNotIn(['sudo', 'systemctl', 'mask', 'tmp.mount'], self.calls())
        self.assertIn('sudo systemctl revert tmp.mount', result.stderr)
        self.assertEqual(unit.read_text(), '[Mount]\nWhat=tmpfs\nWhere=/tmp\nType=tmpfs\n')
        (self.root / 'calls.jsonl').unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '0'
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('sudo was not used', result.stdout)
        self.assertFalse(any(call[0] == 'sudo' for call in self.calls()))

    def test_unsearchable_tmp_mount_dir_skips_the_mask(self):
        # EACCES must not look like "no unit" (exit 1), which is the only status that still masks.
        unit = self.root / 'etc/systemd/system/tmp.mount'
        unit.parent.mkdir(parents=True)
        unit.write_text('[Mount]\nWhat=tmpfs\nWhere=/tmp\nType=tmpfs\n')
        unit.parent.chmod(0)
        self.addCleanup(unit.parent.chmod, 0o755)
        result = self.run_install('--without-keyd', '--without-screen-sharing')
        self.assertNotIn(['sudo', 'systemctl', 'mask', 'tmp.mount'], self.calls())
        self.assertIn('/etc/systemd/system/tmp.mount could not be checked, so tmp.mount was not masked.', result.stderr)
        self.assertIn('Permission denied', result.stderr)
        unit.parent.chmod(0o755)
        self.assertEqual(unit.read_text(), '[Mount]\nWhat=tmpfs\nWhere=/tmp\nType=tmpfs\n')
        (self.root / 'calls.jsonl').unlink()
        unit.parent.chmod(0)
        self.env['FIXTURE_SUDO_CACHED'] = '0'
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('sudo was not used', result.stdout)
        self.assertFalse(any(call[0] == 'sudo' for call in self.calls()))

    def test_tmp_mount_link_elsewhere_is_reported_and_never_asks_for_sudo(self):
        # A symlink other than the /dev/null mask is the same conflict as a unit file of its own.
        unit = self.root / 'etc/systemd/system/tmp.mount'
        unit.parent.mkdir(parents=True)
        unit.symlink_to('/etc/systemd/system/tmp.mount.custom')
        result = self.run_install('--without-keyd', '--without-screen-sharing')
        self.assertNotIn(['sudo', 'systemctl', 'mask', 'tmp.mount'], self.calls())
        self.assertIn('sudo systemctl revert tmp.mount', result.stderr)
        self.assertEqual(os.readlink(unit), '/etc/systemd/system/tmp.mount.custom')
        (self.root / 'calls.jsonl').unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '0'
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('sudo was not used', result.stdout)
        self.assertFalse(any(call[0] == 'sudo' for call in self.calls()))

    def test_failed_mask_finishes_setup_then_exits_1(self):
        self.env['FIXTURE_MASK_STATUS'] = '1'
        result = self.run_install(success=False)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(['sudo', 'systemctl', 'mask', 'tmp.mount'], self.calls())
        self.assertIn('tmp.mount could not be masked, so /tmp stays in RAM', result.stderr)
        self.assertNotIn('Masked tmp.mount', result.stdout)
        # Steps after the mask still ran: the choices were registered.
        self.assertTrue((self.root / 'home/.config/groundwork/omarchy.json').is_file())
        self.assertIn(['omarchy-install-ai-t3-code', 'nightly', '--no-launch'], self.calls())

    def test_update_masks_an_unmasked_tmp_mount_and_opt_out_is_saved(self):
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        (self.root / 'etc/systemd/system/tmp.mount').unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '1'
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('sudo was not used', result.stdout)
        self.assertIn(['sudo', 'systemctl', 'mask', 'tmp.mount'], self.calls())
        (self.root / 'etc/systemd/system/tmp.mount').unlink()
        self.run_install('--without-keyd', '--without-screen-sharing', '--without-tmp-on-disk')
        self.assertIs(json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())['tmp_on_disk'], False)
        (self.root / 'calls.jsonl').unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '0'
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('sudo was not used', result.stdout)
        self.assertNotIn(['sudo', 'systemctl', 'mask', 'tmp.mount'], self.calls())

    def test_scratch_root_from_saved_config_is_created_and_kept_by_setup(self):
        self.run_install()
        config = self.root / 'home/.config/groundwork/omarchy.json'
        saved = json.loads(config.read_text())
        config.write_text(json.dumps(dict(saved, scratch_dirs=['work-scratch'])))
        result = self.run_install()
        scratch = self.root / 'home/.cache/work-scratch'
        self.assertTrue(scratch.is_dir())
        self.assertEqual(scratch.stat().st_mode & 0o7777, 0o700)
        self.assertIn('Created scratch root', result.stdout)
        self.assertEqual(json.loads(config.read_text())['scratch_dirs'], ['work-scratch'])
        # A refused root (test_tmp_on_disk owns the reasons) makes setup exit 1.
        (self.root / 'home/.git').mkdir()
        config.write_text(json.dumps(dict(saved, scratch_dirs=['other-scratch'])))
        self.run_install(success=False)

    def test_update_with_host_tools_present_adds_nothing(self):
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls()
        self.assertNotIn(['omarchy', 'pkg', 'add', 'lsof'], calls)
        self.assertFalse(any(call[:3] == ['omarchy', 'pkg', 'aur'] for call in calls))

    def test_package_helper_successful_skip_fails_before_configuration(self):
        for package, executable in (('herdr', 'herdr'),
                                    ('obsidian', 'obsidian'), ('bitwarden-cli', 'bw'),
                                    ('flatpak', 'flatpak')):
            with self.subTest(package=package):
                (self.bin / executable).unlink()
                result = self.run_install(success=False)
                self.assertIn(f'{package} is still unavailable', result.stderr)
                self.assertNotIn('are installed.', result.stdout)
                self.assertFalse(any(call[0] in ('curl', 'stow', 'hyprctl') for call in self.calls()))
                (self.bin / executable).symlink_to(self.bin / 'stub')
        (self.bin / 'tailscale').unlink()
        self.env.update(FIXTURE_TAILSCALE_INSTALLED='0', FIXTURE_TAILSCALE_PKG_STATUS='skip')
        result = self.run_install(success=False)
        self.assertIn('tailscale is still unavailable', result.stderr)
        self.assertNotIn('are installed.', result.stdout)
        self.assertFalse(any(call[0] in ('curl', 'stow', 'hyprctl') for call in self.calls()))
        (self.bin / 'tailscale').symlink_to(self.bin / 'stub')

    def seed_blip_commands(self, *, socat=True, bun=False):
        for name in ('jq', 'ssh', 'notify-send', 'wl-copy', 'xdg-open'):
            target = self.bin / name
            if not target.exists():
                target.symlink_to(self.bin / 'stub')
        socat_path = self.bin / 'socat'
        if socat and not socat_path.exists():
            socat_path.symlink_to(self.bin / 'stub')
        elif not socat and socat_path.is_symlink():
            socat_path.unlink()
        bun_path = self.bin / 'bun'
        if bun and not bun_path.exists():
            bun_path.symlink_to(self.bin / 'stub')

    def prepare_blip(self, *, align='0x10000', plugins='[]', session=True, socat=True, bun=False):
        self.seed_blip_commands(socat=socat, bun=bun)
        self.env['FIXTURE_LOAD_ALIGN'] = align
        self.env['FIXTURE_PLUGIN_LIST'] = plugins
        self.env['HYPRLAND_INSTANCE_SIGNATURE'] = 'fixture-session' if session else ''

    def blip_mentions(self, calls):
        needles = ('bun', 'socat', 'nixfred', 'blip', 'omarchy-install-dev-env', 'jq', 'openssh',
                   'libnotify', 'wl-clipboard', 'xdg-utils', 'notify-send', 'wl-copy', 'xdg-open', 'ffmpeg', 'mpv')
        # Whole words only: a random mktemp name such as tmp.jq2MOwqXUk is not jq.
        def words(arg):
            return set(re.split(r'[^A-Za-z0-9-]+', arg)) | set(re.split(r'[^A-Za-z0-9]+', arg))
        return [call for call in calls if any(needle in words(arg) for arg in call for needle in needles)]

    def test_default_install_leaves_blip_off_and_an_existing_copy_alone(self):
        self.env['FIXTURE_PLUGIN_LIST'] = '[{"id": "nixfred.blip", "enabled": true}]'
        result = self.run_install()
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertFalse(saved['blip'])
        self.assertEqual(self.blip_mentions(self.calls()), [])
        self.assertFalse((self.root / 'home/.config/omarchy/shell.json').exists())
        self.assertNotIn('blip-setup', result.stdout)
        self.run_install('--without-blip')
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertFalse(saved['blip'])
        self.assertFalse(any(call[:3] == ['omarchy', 'plugin', 'remove'] for call in self.calls()))

    def test_blip_preference_is_stored_and_reused_without_readding(self):
        self.prepare_blip()
        result = self.run_install('--with-blip')
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertTrue(saved['blip'])
        calls = self.calls()
        self.assertIn(['omarchy', 'plugin', 'add', 'https://github.com/nixfred/blip.git', '--enable', '--yes'], calls)
        self.assertIn(['omarchy-install-dev-env', 'bun'], calls)
        self.assertIn('blip-setup GATEWAY_USER@GATEWAY_MAGICDNS_NAME', result.stdout)
        self.assertFalse((self.root / 'home/.config/omarchy/shell.json').exists())
        bun_curls = [call for call in calls if call[0] == 'curl' and any('oven-sh/bun' in arg for arg in call)]
        self.assertEqual(
            [next(arg for arg in call if arg.startswith('https://')) for call in bun_curls],
            ['https://github.com/oven-sh/bun/releases/download/bun-v1.2.23/SHASUMS256.txt',
             'https://github.com/oven-sh/bun/releases/download/bun-v1.2.23/bun-linux-aarch64.zip'])
        for call in bun_curls:
            self.assertIn('--proto', call)
            self.assertIn('=https', call)
            self.assertIn('--proto-redir', call)
        self.assertFalse(any('bun.sh' in arg for call in calls for arg in call))
        readelfs = [index for index, call in enumerate(calls) if call[:2] == ['readelf', '-lW']]
        probe_at = calls.index(['bun', '-v'])
        version_at = calls.index(['bun', '--version'])
        install_at = calls.index(['omarchy-install-dev-env', 'bun'])
        self.assertLess(readelfs[0], install_at)
        self.assertLess(install_at, probe_at)
        self.assertLess(probe_at, version_at)
        self.assertTrue(any(index > probe_at and index < version_at for index in readelfs))
        self.assertNotIn(str(self.bin / 'bun'), calls[readelfs[0]][2])
        self.assertIn(str(self.root / 'mise-installed' / 'bun'), [calls[index][2] for index in readelfs])
        self.env['FIXTURE_PLUGIN_LIST'] = '[{"id": "nixfred.blip", "enabled": true}]'
        (self.root / 'calls.jsonl').unlink()
        self.run_install()
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertTrue(saved['blip'])
        calls = self.calls()
        self.assertIn(['omarchy', 'plugin', 'list', '--json'], calls)
        self.assertFalse(any(call[:3] == ['omarchy', 'plugin', 'add'] for call in calls))
        self.assertNotIn(['omarchy-install-dev-env', 'bun'], calls)
        self.assertFalse(any(call[0] == 'curl' and any('oven-sh/bun' in arg for arg in call) for call in calls))

    def test_blip_add_is_skipped_when_the_plugin_is_already_listed(self):
        self.prepare_blip(plugins='[{"id": "nixfred.blip", "enabled": false}]', bun=True)
        result = self.run_apply_step('trap cleanup EXIT; install_blip; register_choices', '--with-blip')
        self.assertIn('already installed', result.stdout)
        self.assertFalse(any(call[:3] == ['omarchy', 'plugin', 'add'] for call in self.calls()))
        self.assertFalse(any(call[:3] == ['omarchy', 'plugin', 'enable'] for call in self.calls()))
        self.assertNotIn(['omarchy-install-dev-env', 'bun'], self.calls())

    def test_blip_installs_only_missing_packages(self):
        self.prepare_blip(socat=False, bun=True)
        self.env['FIXTURE_MATERIALIZE_ADDED'] = '1'
        self.run_apply_step('trap cleanup EXIT; install_blip; register_choices', '--with-blip')
        calls = self.calls()
        self.assertIn(['omarchy', 'pkg', 'add', 'socat'], calls)
        for package in ('jq', 'openssh', 'libnotify', 'wl-clipboard', 'xdg-utils', 'ffmpeg', 'mpv'):
            self.assertNotIn(['omarchy', 'pkg', 'add', package], calls)

    def test_blip_is_not_enabled_when_bun_fails_the_alignment_check(self):
        self.prepare_blip(align='0x100')
        result = self.run_apply_step('trap cleanup EXIT; install_blip; register_choices', '--with-blip', success=False)
        calls = self.calls()
        self.assertIn('oven-sh/bun#17627', result.stderr)
        self.assertIn('https://github.com/oven-sh/bun/issues/17627', result.stderr)
        self.assertIn('16 KiB', result.stderr + result.stdout) if os.sysconf('SC_PAGESIZE') == 16384 else self.assertIn('KiB pages', result.stderr)
        self.assertFalse(any(call[:3] == ['omarchy', 'plugin', 'add'] for call in calls))
        self.assertNotIn(['bun', '--version'], calls)
        self.assertNotIn(['omarchy-install-dev-env', 'bun'], calls)
        check_at = next(index for index, call in enumerate(calls) if call[:2] == ['readelf', '-lW'])
        probe_at = next((index for index, call in enumerate(calls) if call == ['bun', '-v']), None)
        # The release ELF is refused before mise's install probe can run `bun -v`.
        self.assertIsNone(probe_at)
        self.assertLess(check_at, probe_at if probe_at is not None else len(calls))
        self.assertNotIn(str(self.bin / 'bun'), calls[check_at][2])
        self.assertNotIn('are installed.', result.stdout)
        self.assertFalse((self.root / 'home/.config/groundwork/omarchy.json').exists())

    def test_blip_does_not_install_bun_when_the_release_checksum_fails(self):
        self.prepare_blip()
        self.env['FIXTURE_BUN_BAD_CHECKSUM'] = '1'
        result = self.run_apply_step('trap cleanup EXIT; install_blip; register_choices', '--with-blip', success=False)
        self.assertIn('Checksum mismatch', result.stderr)
        self.assertNotIn(['omarchy-install-dev-env', 'bun'], self.calls())
        self.assertNotIn(['bun', '-v'], self.calls())
        self.assertNotIn(['bun', '--version'], self.calls())

    def test_blip_refuses_an_unexpected_mise_bun_version_before_download(self):
        self.prepare_blip()
        self.env['FIXTURE_BUN_LATEST'] = '../evil'
        result = self.run_apply_step('trap cleanup EXIT; install_blip; register_choices', '--with-blip', success=False)
        calls = self.calls()
        self.assertIn('unexpected version', result.stderr)
        self.assertNotIn(['omarchy-install-dev-env', 'bun'], calls)
        self.assertFalse(any(call[0] == 'curl' and any('bun' in arg for arg in call) for call in calls))

    def test_blip_removes_bun_when_the_installed_version_was_not_checked(self):
        self.prepare_blip()
        self.env['FIXTURE_BUN_CURRENT'] = '9.9.9'
        result = self.run_apply_step('trap cleanup EXIT; install_blip; register_choices', '--with-blip', success=False)
        calls = self.calls()
        self.assertIn('9.9.9', result.stderr)
        self.assertIn('1.2.23', result.stderr)
        self.assertIn(['omarchy-remove-dev-env', 'bun'], calls)
        self.assertNotIn(['bun', '--version'], calls)
        probe_at = calls.index(['bun', '-v'])
        remove_at = calls.index(['omarchy-remove-dev-env', 'bun'])
        readelfs = [index for index, call in enumerate(calls) if call[:2] == ['readelf', '-lW']]
        self.assertLess(readelfs[0], probe_at)
        self.assertTrue(any(index > probe_at and index < remove_at for index in readelfs))
        self.assertFalse((self.root / 'home/.config/groundwork/omarchy.json').exists())

    def test_blip_reads_the_installed_version_from_the_mise_path(self):
        self.prepare_blip()
        installed = self.root / 'mise/installs/bun/9.9.9/bin/bun'
        self.env['FIXTURE_BUN_WHICH'] = str(installed)
        result = self.run_apply_step('trap cleanup EXIT; install_blip; register_choices', '--with-blip', success=False)
        calls = self.calls()
        self.assertIn('9.9.9', result.stderr)
        self.assertIn(['omarchy-remove-dev-env', 'bun'], calls)
        self.assertNotIn(['mise', 'current', 'bun'], calls)
        self.assertNotIn(['bun', '--version'], calls)
        self.assertIn(str(installed), [call[2] for call in calls if call[:2] == ['readelf', '-lW']])

    def test_blip_is_not_enabled_when_bun_version_fails(self):
        self.prepare_blip()
        self.env['FIXTURE_BUN_STATUS'] = '1'
        result = self.run_apply_step('trap cleanup EXIT; install_blip; register_choices', '--with-blip', success=False)
        self.assertIn(['bun', '--version'], self.calls())
        self.assertIn('oven-sh/bun#17627', result.stderr)
        self.assertFalse(any(call[:3] == ['omarchy', 'plugin', 'add'] for call in self.calls()))

    def test_blip_outside_a_desktop_session_prints_the_command_and_does_not_add(self):
        self.prepare_blip(session=False)
        result = self.run_apply_step('trap cleanup EXIT; install_blip; register_choices', '--with-blip')
        self.assertIn('omarchy plugin add https://github.com/nixfred/blip.git --enable --yes', result.stdout)
        self.assertIn('blip-setup GATEWAY_USER@GATEWAY_MAGICDNS_NAME', result.stdout)
        self.assertFalse(any(call[:2] == ['omarchy', 'plugin'] for call in self.calls()))
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertTrue(saved['blip'])

    def test_blip_refuses_unusable_plugin_list_json(self):
        self.prepare_blip(plugins='not-json')
        result = self.run_apply_step('trap cleanup EXIT; install_blip; register_choices', '--with-blip', success=False)
        self.assertIn('could not be read', result.stderr)
        self.assertFalse(any(call[:3] == ['omarchy', 'plugin', 'add'] for call in self.calls()))

    def test_blip_stops_when_plugin_list_fails(self):
        self.prepare_blip()
        self.env['FIXTURE_PLUGIN_LIST_STATUS'] = '1'
        self.run_apply_step('trap cleanup EXIT; install_blip; register_choices', '--with-blip', success=False)
        self.assertFalse(any(call[:3] == ['omarchy', 'plugin', 'add'] for call in self.calls()))

    def test_blip_checks_the_resolved_bun_binary_not_the_mise_shim(self):
        shim_dir = self.root / 'home/.local/share/mise/shims'
        shim_dir.mkdir(parents=True)
        (shim_dir / 'bun').symlink_to(self.bin / 'stub')
        resolved = self.root / 'mise-installed/bun'
        resolved.parent.mkdir()
        resolved.write_text('#!/bin/sh\nexit 0\n')
        resolved.chmod(0o755)
        self.env['PATH'] = f'{shim_dir}:{self.env["PATH"]}'
        self.prepare_blip(bun=True)
        self.run_apply_step('trap cleanup EXIT; install_blip; register_choices', '--with-blip')
        readelf_calls = [call for call in self.calls() if call[:2] == ['readelf', '-lW']]
        self.assertIn(str(resolved), [call[2] for call in readelf_calls])
        self.assertFalse(any('shims' in call[2] for call in readelf_calls))
        self.assertFalse(any('oven-sh/bun' in arg for call in self.calls() for arg in call))

    def test_blip_stops_when_the_mise_shim_cannot_be_resolved(self):
        shim_dir = self.root / 'home/.local/share/mise/shims'
        shim_dir.mkdir(parents=True)
        (shim_dir / 'bun').symlink_to(self.bin / 'stub')
        self.env['PATH'] = f'{shim_dir}:{self.env["PATH"]}'
        self.prepare_blip()
        result = self.run_apply_step('trap cleanup EXIT; install_blip; register_choices', '--with-blip', success=False)
        self.assertIn('could not resolve', result.stderr)
        self.assertFalse(any(call[:3] == ['omarchy', 'plugin', 'add'] for call in self.calls()))

    def test_blip_update_asks_for_administrator_permission_when_a_package_is_missing(self):
        self.prepare_blip(bun=True)
        self.run_install('--with-blip')
        (self.bin / 'socat').unlink()
        (self.root / 'calls.jsonl').unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '0'
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('no terminal is available', result.stderr)
        self.assertNotIn(['omarchy', 'pkg', 'add', 'socat'], self.calls())

    def assert_easyeffects_not_started(self, calls):
        unit = 'groundwork-easyeffects.service'
        for call in calls:
            if unit in call:
                self.assertNotIn('--now', call)
                self.assertFalse({'start', 'restart', 'try-restart'} & set(call))

    def assert_no_easyeffects_systemctl(self, calls):
        self.assertFalse(any(
            call[:1] == ['systemctl'] and any(str(arg).endswith('easyeffects.service') for arg in call)
            for call in calls))

    def test_help_mentions_blip(self):
        result = self.run_install('--help')
        self.assertIn('--with-blip', result.stdout)
        self.assertIn('--without-blip', result.stdout)
        self.assertIn('--with-local-inference', result.stdout)
        self.assertIn('--without-local-inference', result.stdout)
        self.assertIn('--with-easyeffects', result.stdout)
        self.assertIn('--without-easyeffects', result.stdout)
        self.assertIn('--without-tailscale', result.stdout)
        self.assertIn('--without-antigravity', result.stdout)
        self.assertIn('--with-antigravity', result.stdout)
        self.assertIn('groundwork-easyeffects.service', result.stdout)
        self.assertIn('next desktop login', result.stdout)

    def test_without_easyeffects_records_off_and_leaves_an_existing_unit_alone(self):
        unit_dir = self.root / 'home/.config/systemd/user'
        unit_dir.mkdir(parents=True)
        unit = unit_dir / 'easyeffects.service'
        unit.write_text('[Unit]\nDescription=user owned\n')
        result = self.run_apply_step('if [[ $with_easyeffects -eq 1 ]]; then install_easyeffects; else echo "Skipped EasyEffects setup; any existing EasyEffects install and service were left alone."; fi; register_choices', '--without-easyeffects')
        self.assertIn('Skipped EasyEffects setup', result.stdout)
        self.assertEqual(unit.read_text(), '[Unit]\nDescription=user owned\n')
        self.assertFalse((unit_dir / 'groundwork-easyeffects.service').exists())
        self.assertFalse(any(call[:3] == ['omarchy', 'pkg', 'add'] and call[3] in ('easyeffects', 'lsp-plugins-lv2')
                             for call in self.calls()))
        self.assert_no_easyeffects_systemctl(self.calls())
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertIs(saved['easyeffects'], False)

    def test_saved_easyeffects_opt_out_survives_a_bare_rerun_and_update(self):
        # Protects: a later ./install.sh or update-all with no flag still
        # honours easyeffects: false and does not drop the key.
        self.run_install('--without-easyeffects')
        (self.root / 'calls.jsonl').unlink()
        self.run_install()
        self.assertFalse(any(call[:3] == ['omarchy', 'pkg', 'add'] and call[3] in ('easyeffects', 'lsp-plugins-lv2')
                             for call in self.calls()))
        self.assert_no_easyeffects_systemctl(self.calls())
        self.assertFalse((self.root / 'home/.config/systemd/user/groundwork-easyeffects.service').exists())
        self.assertIs(json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())['easyeffects'], False)
        (self.root / 'calls.jsonl').unlink()
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(any(call[:3] == ['omarchy', 'pkg', 'add'] and call[3] in ('easyeffects', 'lsp-plugins-lv2')
                             for call in self.calls()))
        self.assert_no_easyeffects_systemctl(self.calls())
        self.assertIs(json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())['easyeffects'], False)

    def test_easyeffects_opt_in_after_opt_out_installs_and_drops_the_saved_key(self):
        self.run_install('--without-easyeffects')
        (self.root / 'calls.jsonl').unlink()
        result = self.run_install('--with-easyeffects')
        self.assertIn(['omarchy', 'pkg', 'add', 'easyeffects'], self.calls())
        self.assertIn(['omarchy', 'pkg', 'add', 'lsp-plugins-lv2'], self.calls())
        self.assertIn(['systemctl', '--user', 'enable', 'groundwork-easyeffects.service'], self.calls())
        self.assert_easyeffects_not_started(self.calls())
        self.assertIn('sound stays uncolored', result.stdout.lower())
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertNotIn('easyeffects', saved)

    def test_easyeffects_leaves_a_foreign_unit_alone(self):
        # Protects: a unit Groundwork did not write is not replaced, including
        # the upstream name and a foreign file at the Groundwork unit path.
        unit_dir = self.root / 'home/.config/systemd/user'
        unit_dir.mkdir(parents=True)
        foreign = unit_dir / 'easyeffects.service'
        foreign.write_text('[Unit]\nDescription=user owned\n')
        owned_name = unit_dir / 'groundwork-easyeffects.service'
        owned_name.write_text('[Unit]\nDescription=not groundwork\n')
        result = self.run_apply_step('install_easyeffects', success=False)
        self.assertEqual(foreign.read_text(), '[Unit]\nDescription=user owned\n')
        self.assertEqual(owned_name.read_text(), '[Unit]\nDescription=not groundwork\n')
        self.assertIn('did not write it', result.stderr)
        self.assert_no_easyeffects_systemctl(self.calls())

    def test_easyeffects_backs_up_a_different_groundwork_unit(self):
        unit_dir = self.root / 'home/.config/systemd/user'
        unit_dir.mkdir(parents=True)
        foreign = unit_dir / 'easyeffects.service'
        foreign.write_text('[Unit]\nDescription=user owned\n')
        unit = unit_dir / 'groundwork-easyeffects.service'
        previous = '# Groundwork EasyEffects (decision 0024)\n[Unit]\nDescription=older\n'
        unit.write_text(previous)
        self.run_apply_step('install_easyeffects')
        self.assertEqual(foreign.read_text(), '[Unit]\nDescription=user owned\n')
        self.assertEqual(unit.read_text(), (REPO / 'config/groundwork-easyeffects.service').read_text())
        self.assertEqual((unit_dir / 'groundwork-easyeffects.service.bak-omarchy-groundwork').read_text(), previous)
        self.assertIn(['systemctl', '--user', 'enable', 'groundwork-easyeffects.service'], self.calls())
        self.assert_easyeffects_not_started(self.calls())
        self.assertFalse((self.root / 'home/.local/state/groundwork/easyeffects-enable-needed').exists())

    def test_easyeffects_update_skips_packages_when_present(self):
        # Protects: a matching unit is still enabled on update, and is not
        # started or restarted when the file already matches.
        self.run_install()
        (self.root / 'calls.jsonl').unlink()
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(any(call[:3] == ['omarchy', 'pkg', 'add'] and call[3] in ('easyeffects', 'lsp-plugins-lv2')
                             for call in self.calls()))
        self.assertIn(['systemctl', '--user', 'enable', 'groundwork-easyeffects.service'], self.calls())
        self.assert_easyeffects_not_started(self.calls())
        self.assertFalse((self.root / 'home/.local/state/groundwork/easyeffects-enable-needed').exists())

    def test_easyeffects_refuses_a_symlink_unit(self):
        unit_dir = self.root / 'home/.config/systemd/user'
        unit_dir.mkdir(parents=True)
        (unit_dir / 'groundwork-easyeffects.service').symlink_to('/tmp/private-easyeffects.service')
        foreign = unit_dir / 'easyeffects.service'
        foreign.write_text('[Unit]\nDescription=user owned\n')
        result = self.run_apply_step('install_easyeffects', success=False)
        self.assertIn('Refusing to replace a symlink', result.stderr)
        self.assertTrue((unit_dir / 'groundwork-easyeffects.service').is_symlink())
        self.assertEqual(foreign.read_text(), '[Unit]\nDescription=user owned\n')
        self.assert_no_easyeffects_systemctl(self.calls())

    def test_easyeffects_refuses_whitespace_in_the_executable_path(self):
        # Protects: enable does not proceed when the easyeffects path has a space.
        spaced = self.root / 'My Apps'
        spaced.mkdir()
        (spaced / 'easyeffects').symlink_to(self.bin / 'stub')
        self.env['PATH'] = f'{spaced}:{self.env["PATH"]}'
        result = self.run_apply_step('install_easyeffects', success=False)
        self.assertIn('whitespace', result.stderr)
        self.assertFalse((self.root / 'home/.config/systemd/user/groundwork-easyeffects.service').exists())
        self.assert_no_easyeffects_systemctl(self.calls())

    def test_easyeffects_continues_when_the_user_bus_is_missing(self):
        # Protects: an apply with no user bus still copies the unit and packages,
        # records the enable for the next run, and does not fail setup.
        self.env['FIXTURE_EASYEFFECTS_SYSTEMCTL_STATUS'] = '1'
        result = self.run_install()
        self.assertIn(['omarchy', 'pkg', 'add', 'easyeffects'], self.calls())
        self.assertIn(['omarchy', 'pkg', 'add', 'lsp-plugins-lv2'], self.calls())
        unit = self.root / 'home/.config/systemd/user/groundwork-easyeffects.service'
        self.assertEqual(unit.read_text(), (REPO / 'config/groundwork-easyeffects.service').read_text())
        self.assertIn('not enabled yet', result.stderr)
        self.assertIn('systemctl --user enable groundwork-easyeffects.service', result.stderr)
        self.assertNotIn('--now', result.stderr)
        self.assert_easyeffects_not_started(self.calls())
        self.assertIn(['systemctl', '--user', 'enable', 'groundwork-screen-share.service'], self.calls())
        self.assertFalse((self.root / 'home/.config/easyeffects').exists())
        self.assertNotIn('easyeffects', json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text()))
        self.assertTrue((self.root / 'home/.local/state/groundwork/easyeffects-enable-needed').is_file())

    def test_easyeffects_retries_a_failed_enable_on_the_next_run(self):
        # Protects: a failed enable is retried after the unit file already matches.
        self.env['FIXTURE_EASYEFFECTS_SYSTEMCTL_STATUS'] = '1'
        result = self.run_apply_step('install_easyeffects; register_choices')
        marker = self.root / 'home/.local/state/groundwork/easyeffects-enable-needed'
        self.assertTrue(marker.is_file())
        self.assertIn('systemctl --user enable groundwork-easyeffects.service', result.stderr)
        self.assertNotIn('try-restart', result.stdout + result.stderr)
        (self.root / 'calls.jsonl').unlink()
        del self.env['FIXTURE_EASYEFFECTS_SYSTEMCTL_STATUS']
        result = self.run_apply_step('install_easyeffects', '--update')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(['systemctl', '--user', 'enable', 'groundwork-easyeffects.service'], self.calls())
        self.assert_easyeffects_not_started(self.calls())
        self.assertFalse(any(call[:3] == ['omarchy', 'pkg', 'add'] and call[3] in ('easyeffects', 'lsp-plugins-lv2')
                             for call in self.calls()))
        self.assertFalse(marker.exists())

    def test_easyeffects_retries_when_daemon_reload_fails(self):
        # Protects: a failed daemon-reload keeps the enable pending even if
        # enable itself returned success.
        (self.root / 'fail-next-user-daemon-reload').write_text('1\n')
        result = self.run_apply_step('install_easyeffects; register_choices')
        marker = self.root / 'home/.local/state/groundwork/easyeffects-enable-needed'
        self.assertTrue(marker.is_file())
        self.assertIn('daemon-reload', result.stderr)
        self.assertIn(['systemctl', '--user', 'enable', 'groundwork-easyeffects.service'], self.calls())
        self.assert_easyeffects_not_started(self.calls())
        (self.root / 'calls.jsonl').unlink()
        result = self.run_apply_step('install_easyeffects', '--update')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(['systemctl', '--user', 'daemon-reload'], self.calls())
        self.assertIn(['systemctl', '--user', 'enable', 'groundwork-easyeffects.service'], self.calls())
        self.assertFalse(marker.exists())

    def test_easyeffects_clears_a_legacy_restart_marker_when_enable_succeeds(self):
        # Protects: a marker written by the previous restart retry is cleared
        # once enable finishes, and no restart is issued.
        legacy = self.root / 'home/.local/state/groundwork/easyeffects-restart-needed'
        legacy.parent.mkdir(parents=True)
        legacy.write_text('pending\n')
        self.run_apply_step('install_easyeffects')
        self.assertFalse(legacy.exists())
        self.assertFalse((self.root / 'home/.local/state/groundwork/easyeffects-enable-needed').exists())
        self.assert_easyeffects_not_started(self.calls())

    def test_easyeffects_removes_stale_default_target_wants_symlink(self):
        # Protects: a stale default.target.wants symlink for the Groundwork unit
        # is cleaned up during apply/update while leaving easyeffects.service alone.
        unit_dir = self.root / 'home/.config/systemd/user'
        wants_dir = unit_dir / 'default.target.wants'
        wants_dir.mkdir(parents=True)
        unit = unit_dir / 'groundwork-easyeffects.service'
        unit.write_text((REPO / 'config/groundwork-easyeffects.service').read_text())
        stale = wants_dir / 'groundwork-easyeffects.service'
        stale.symlink_to('../groundwork-easyeffects.service')
        foreign_want = wants_dir / 'easyeffects.service'
        foreign_want.symlink_to('../easyeffects.service')
        result = self.run_apply_step('install_easyeffects', '--update', skip_prefs=True)
        self.assertFalse(stale.exists() or stale.is_symlink())
        self.assertTrue(foreign_want.is_symlink())
        self.assertIn('EasyEffects is installed.', result.stdout)
        self.assertIn(['systemctl', '--user', 'daemon-reload'], self.calls())
        self.assertIn(['systemctl', '--user', 'enable', 'groundwork-easyeffects.service'], self.calls())
        self.assert_easyeffects_not_started(self.calls())

    def seed_honeykrisp_icd(self):
        icd = self.root / 'usr/share/vulkan/icd.d'
        icd.mkdir(parents=True)
        (icd / 'asahi_icd.json').write_text('{"ICD": {"library_path": "libvulkan_asahi.so"}}\n')

    def test_default_install_does_not_add_ollama(self):
        self.run_install()
        self.assertFalse(any(call[:3] == ['omarchy', 'pkg', 'add'] and call[3] in ('ollama', 'ollama-vulkan', 'vulkan-tools')
                             for call in self.calls()))
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertFalse(saved['local_inference'])
        self.assertNotIn(['systemctl', 'enable', 'ollama.service'], self.calls())

    def test_local_inference_requires_a_regular_asahi_icd(self):
        icd = self.root / 'usr/share/vulkan/icd.d'
        icd.mkdir(parents=True)
        link = icd / 'asahi_icd.json'
        link.symlink_to('/tmp/private-icd.json')
        result = self.run_apply_step('install_local_inference; register_choices', '--with-local-inference', success=False)
        self.assertIn('No Asahi Vulkan ICD', result.stderr)
        self.assertFalse(any(call[:4] == ['omarchy', 'pkg', 'add', 'ollama'] for call in self.calls()))
        self.assertFalse((self.root / 'home/.config/groundwork/omarchy.json').exists())

    def test_local_inference_installs_both_packages_and_skips_the_service(self):
        self.seed_honeykrisp_icd()
        self.env['FIXTURE_LOAD_ALIGN'] = '0x10000'
        result = self.run_install('--with-local-inference')
        self.assertIn('no completed M1 GPU run', result.stdout)
        self.assertIn('verify-local-inference.py run', result.stdout)
        calls = self.calls()
        self.assertIn(['omarchy', 'pkg', 'add', 'ollama'], calls)
        self.assertIn(['omarchy', 'pkg', 'add', 'ollama-vulkan'], calls)
        self.assertIn(['omarchy', 'pkg', 'add', 'vulkan-tools'], calls)
        self.assertLess(calls.index(['omarchy', 'pkg', 'add', 'ollama']),
                        calls.index(['omarchy', 'pkg', 'add', 'ollama-vulkan']))
        self.assertFalse(any(call[:1] == ['systemctl'] and 'ollama' in call for call in calls))
        self.assertFalse(any('huggingface.co' in arg for call in calls for arg in call))
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertTrue(saved['local_inference'])
        (self.root / 'calls.jsonl').unlink()
        update = self.run_update()
        self.assertEqual(update.returncode, 0, update.stdout + update.stderr)
        self.assertNotIn(['omarchy', 'pkg', 'add', 'ollama'], self.calls())
        self.assertNotIn(['omarchy', 'pkg', 'add', 'ollama-vulkan'], self.calls())

    def test_misaligned_ollama_does_not_save_the_preference(self):
        self.seed_honeykrisp_icd()
        result = self.run_apply_step('install_local_inference; register_choices', '--with-local-inference', success=False)
        self.assertIn('not aligned', result.stderr)
        self.assertIn(['omarchy', 'pkg', 'add', 'ollama-vulkan'], self.calls())
        self.assertFalse((self.root / 'home/.config/groundwork/omarchy.json').exists())

    def test_without_local_inference_records_off_and_adds_nothing(self):
        self.seed_honeykrisp_icd()
        self.run_apply_step('if [[ $with_local_inference -eq 1 ]]; then install_local_inference; fi; register_choices', '--without-local-inference')
        self.assertFalse(any(call[:3] == ['omarchy', 'pkg', 'add'] and call[3] in ('ollama', 'ollama-vulkan', 'vulkan-tools')
                             for call in self.calls()))
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertFalse(saved['local_inference'])

    def git_filter_repo_calls(self):
        return [call for call in self.calls() if call[:3] == ['mise', 'use', '-g'] and 'pipx:git-filter-repo' in call]

    def test_default_install_does_not_install_git_filter_repo(self):
        (self.bin / 'uv').symlink_to(self.bin / 'stub')
        self.run_install()
        self.assertEqual(self.git_filter_repo_calls(), [])
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertFalse(saved['git_filter_repo'])

    def test_git_filter_repo_opt_in_is_per_user_saved_and_reused_by_updates(self):
        (self.bin / 'uv').symlink_to(self.bin / 'stub')
        self.run_install('--with-git-filter-repo')
        self.assertEqual(self.git_filter_repo_calls(), [['mise', 'use', '-g', 'pipx:git-filter-repo']])
        self.assertFalse(any(call[0] == 'sudo' and 'git-filter-repo' in ' '.join(call) for call in self.calls()))
        self.assertFalse(any(call[:3] == ['omarchy', 'pkg', 'add'] and 'git-filter-repo' in call[3] for call in self.calls()))
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertTrue(saved['git_filter_repo'])
        (self.root / 'calls.jsonl').unlink()
        update = self.run_update()
        self.assertEqual(update.returncode, 0, update.stdout + update.stderr)
        self.assertEqual(len(self.git_filter_repo_calls()), 1)
        (self.root / 'calls.jsonl').unlink()
        self.run_install('--without-git-filter-repo')
        self.assertEqual(self.git_filter_repo_calls(), [])
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertFalse(saved['git_filter_repo'])


    def test_default_install_adds_syncthing_and_waits_for_tailscale(self):
        result = self.run_install()
        calls = self.calls()
        self.assertIn(['omarchy', 'pkg', 'add', 'syncthing'], calls)
        self.assertIn(['sudo', 'loginctl', 'enable-linger', subprocess.check_output(['id', '-un'], text=True).strip()], calls)
        self.assertIn('waiting for Tailscale', result.stderr)
        # Nothing is enabled until Tailscale has an address to bind.
        self.assertFalse(any(call[:3] == ['systemctl', '--user', 'enable'] and 'syncthing.service' in call for call in calls))
        helper = self.root / 'home/.local/bin/groundwork-syncthing'
        self.assertTrue(helper.is_file() and os.access(helper, os.X_OK))
        self.assertIn('syncthing-pair', (self.root / 'home/.local/bin/groundwork').read_text())
        self.assertFalse((self.root / 'home/Sync').exists())

    def test_syncthing_linger_is_enabled_once_and_update_needs_no_sudo_after(self):
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.privileged_calls(), [])

    def test_update_primes_sudo_when_linger_is_missing(self):
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        for path in (self.root / 'var/lib/systemd/linger').iterdir():
            path.unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '1'
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(any(call[1:3] == ['loginctl', 'enable-linger'] for call in self.privileged_calls()))

    def test_failed_linger_is_reported_and_setup_continues(self):
        self.env['FIXTURE_LINGER_STATUS'] = '1'
        result = self.run_apply_step('install_syncthing')
        self.assertIn('Could not enable lingering', result.stderr)
        marker = self.root / 'home/.local/state/groundwork/syncthing-pending'
        self.assertIn('Lingering is not enabled', marker.read_text())

    def test_waiting_for_tailscale_leaves_a_marker(self):
        self.run_apply_step('install_syncthing')
        marker = self.root / 'home/.local/state/groundwork/syncthing-pending'
        self.assertIn('waiting for Tailscale', marker.read_text())

    def power_supply(self, name, kind, scope=None):
        supply = self.root / 'sys/class/power_supply' / name
        supply.mkdir(parents=True)
        (supply / 'type').write_text(kind + '\n')
        if scope:
            (supply / 'scope').write_text(scope + '\n')

    def assert_battery_machine_does_not_linger(self, name):
        self.power_supply(name, 'Battery', 'System')
        self.power_supply('ac', 'Mains')
        self.run_apply_step('install_syncthing; register_choices')
        self.assertFalse(any(call[1:3] == ['loginctl', 'enable-linger'] for call in self.calls()), name)
        self.assertFalse((self.root / 'var/lib/systemd/linger').exists())
        # And a routine update does not need sudo for lingering.
        (self.root / 'calls.jsonl').unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '0'
        result = self.run_apply_step('! syncthing_linger_needed && install_syncthing', '--update')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.privileged_calls(), [])

    def test_an_asahi_macbook_battery_does_not_linger(self):
        # The Asahi SMC registers macsmc-battery, not BAT0.
        self.assert_battery_machine_does_not_linger('macsmc-battery')

    def test_a_bat0_battery_does_not_linger(self):
        self.assert_battery_machine_does_not_linger('BAT0')

    def test_a_peripheral_battery_does_not_stop_a_desktop_from_lingering(self):
        # A Bluetooth keyboard registers a Battery with device scope.
        self.power_supply('hid-keyboard', 'Battery', 'Device')
        self.power_supply('ac', 'Mains')
        self.run_apply_step('install_syncthing')
        self.assertTrue(any(call[1:3] == ['loginctl', 'enable-linger'] for call in self.privileged_calls()))

    def test_misaligned_syncthing_is_not_enabled(self):
        binary = self.bin / 'syncthing'
        binary.unlink()
        binary.write_bytes(b'\x7fELF' + bytes(16))
        binary.chmod(0o755)
        self.env['FIXTURE_LOAD_ALIGN'] = '0x100'
        result = self.run_apply_step('install_syncthing; register_choices', success=False)
        self.assertIn('Refusing to treat Syncthing as installed', result.stderr)
        self.assertFalse(any(call[:1] == ['loginctl'] or call[1:2] == ['loginctl'] for call in self.calls()))
        self.assertFalse((self.root / 'home/.local/bin/groundwork-syncthing').exists())
        self.assertFalse((self.root / 'home/.config/groundwork/omarchy.json').exists())

    def test_old_syncthing_stops_setup_with_an_actionable_message(self):
        self.env['FIXTURE_SYNCTHING_VERSION'] = 'syncthing v2.1.1 "x"'
        result = self.run_apply_step('install_syncthing; register_choices; [[ -z $syncthing_problem ]] || { echo "$syncthing_problem" >&2; exit 1; }', success=False)
        self.assertIn('older than 2.1.2', result.stderr)
        self.assertFalse((self.root / 'home/Shared').exists())
        # The update commands exist so the retry is possible.
        self.assertTrue((self.root / 'home/.local/bin/groundwork-update').exists())
        self.assertIn('could not be applied', result.stderr)

    def assert_no_tailscale_up(self, calls):
        self.assertFalse(any(arg == 'up' for call in calls for arg in call), calls)
        self.assertFalse(any('--ssh' in arg for call in calls for arg in call), calls)

    def tailscale_followup_calls(self, calls):
        return [call for call in calls if call[:1] in (['omarchy-pkg-add'], ['omarchy-plugin-enable'], ['omarchy-webapp-install'])
                or call[:3] == ['sudo', 'tailscale', 'set']
                or (call[:4] == ['sudo', 'systemctl', 'enable', '--now'] and call[-1:] == ['tailscaled.service'])
                or (call[:3] == ['systemctl', '--user', 'enable'] and 'omarchy-tailscale-receive.service' in call)]

    def test_tailscale_installed_rerun_changes_nothing(self):
        # Protects: a second run leaves a finished Omarchy Tailscale setup alone.
        self.env['USER'] = 'fixture-user'
        self.env.update(FIXTURE_TAILSCALE_INSTALLED='1', FIXTURE_TAILSCALE_STATE='Running',
                        FIXTURE_TAILSCALE_OPERATOR='fixture-user', FIXTURE_TAILSCALE_RECEIVE='1',
                        FIXTURE_PLUGIN_LIST='[{"id": "omarchy.tailscale", "enabled": true}]')
        desktop = self.root / 'home/.local/share/applications/Tailscale.desktop'
        desktop.parent.mkdir(parents=True)
        desktop.write_text('[Desktop Entry]\nExec=https://login.tailscale.com/admin/machines\n')
        result = self.run_apply_step('install_tailscale; register_choices', '--without-keyd', '--without-screen-sharing')
        self.assertEqual(self.tailscale_followup_calls(self.calls()), [])
        self.assert_no_tailscale_up(self.calls())
        self.assertNotIn('sudo tailscale up --accept-routes --timeout=5m', result.stdout)
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertNotIn('tailscale', saved)
        (self.root / 'calls.jsonl').unlink()
        result = self.run_apply_step('install_tailscale; register_choices', '--without-keyd', '--without-screen-sharing')
        self.assertEqual(self.tailscale_followup_calls(self.calls()), [])
        self.assert_no_tailscale_up(self.calls())
        self.assertNotIn('tailscale', json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text()))
        self.assertEqual(desktop.read_text(), '[Desktop Entry]\nExec=https://login.tailscale.com/admin/machines\n')

    def test_tailscale_already_installed_and_signed_in_finishes_followups(self):
        # Protects: a daemon Omarchy already reports still gets the four follow-up steps.
        self.env['USER'] = 'fixture-user'
        self.env.update(FIXTURE_TAILSCALE_INSTALLED='1', FIXTURE_TAILSCALE_STATE='Running')
        result = self.run_apply_step('install_tailscale', '--without-keyd', '--without-screen-sharing')
        calls = self.calls()
        self.assertNotIn(['omarchy-pkg-add', 'tailscale'], calls)
        self.assertNotIn(['sudo', 'systemctl', 'enable', '--now', 'tailscaled.service'], calls)
        self.assertIn(['sudo', 'tailscale', 'set', '--operator=fixture-user'], calls)
        self.assertIn(['systemctl', '--user', 'enable', '--now', 'omarchy-tailscale-receive.service'], calls)
        self.assertIn(['omarchy-plugin-enable', 'omarchy.tailscale'], calls)
        self.assertIn(['omarchy-webapp-install', 'Tailscale', 'https://login.tailscale.com/admin/machines',
                       'https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/tailscale-light.png'], calls)
        self.assert_no_tailscale_up(calls)
        self.assertNotIn('sudo tailscale up --accept-routes --timeout=5m', result.stdout)

    def test_tailscale_missing_and_signed_in_uses_omarchy_helpers(self):
        # Protects: a signed-in machine gets Omarchy's follow-up steps without tailscale up.
        self.env['USER'] = 'fixture-user'
        self.env.update(FIXTURE_TAILSCALE_INSTALLED='0', FIXTURE_TAILSCALE_STATE='Running')
        result = self.run_install('--without-keyd', '--without-screen-sharing')
        calls = self.calls()
        self.assertLess(calls.index(['omarchy-pkg-add', 'tailscale']),
                        calls.index(['sudo', 'systemctl', 'enable', '--now', 'tailscaled.service']))
        self.assertIn(['sudo', 'tailscale', 'set', '--operator=fixture-user'], calls)
        self.assertIn(['systemctl', '--user', 'enable', '--now', 'omarchy-tailscale-receive.service'], calls)
        self.assertIn(['omarchy-plugin-enable', 'omarchy.tailscale'], calls)
        self.assertIn(['omarchy-webapp-install', 'Tailscale', 'https://login.tailscale.com/admin/machines',
                       'https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/tailscale-light.png'], calls)
        self.assert_no_tailscale_up(calls)
        self.assertNotIn('sudo tailscale up --accept-routes --timeout=5m', result.stdout)
        self.assertNotIn('tailscale', json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text()))

    def test_tailscale_opt_out_records_off_and_leaves_an_existing_install_alone(self):
        # Protects: the saved opt-out does not remove or reinstall Tailscale.
        self.env['FIXTURE_TAILSCALE_INSTALLED'] = '0'
        desktop = self.root / 'home/.local/share/applications/Tailscale.desktop'
        desktop.parent.mkdir(parents=True)
        desktop.write_text('user owned tailscale app\n')
        result = self.run_apply_step('if [[ $with_tailscale -eq 1 ]]; then install_tailscale; else echo "Skipped Tailscale setup; any existing Tailscale install was left alone."; fi; register_choices', '--without-tailscale', '--without-keyd', '--without-screen-sharing')
        self.assertIn('Skipped Tailscale setup', result.stdout)
        self.assertEqual(desktop.read_text(), 'user owned tailscale app\n')
        self.assertEqual(self.tailscale_followup_calls(self.calls()), [])
        self.assert_no_tailscale_up(self.calls())
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertIs(saved['tailscale'], False)
        (self.root / 'calls.jsonl').unlink(missing_ok=True)
        result = self.run_apply_step('if [[ $with_tailscale -eq 1 ]]; then install_tailscale; else echo "Skipped Tailscale setup; any existing Tailscale install was left alone."; fi; register_choices', '--without-keyd', '--without-screen-sharing')
        self.assertIn('Skipped Tailscale setup', result.stdout)
        self.assertEqual(desktop.read_text(), 'user owned tailscale app\n')
        self.assertEqual(self.tailscale_followup_calls(self.calls()), [])
        self.assertIs(json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())['tailscale'], False)

    def test_tailscale_unattended_login_does_not_run_tailscale_up(self):
        # Protects: a machine that still needs login exits 0 with the next command.
        self.env.update(FIXTURE_TAILSCALE_INSTALLED='0', FIXTURE_TAILSCALE_STATE='NeedsLogin')
        result = self.run_apply_step('install_tailscale', '--without-keyd', '--without-screen-sharing')
        calls = self.calls()
        self.assertIn(['omarchy-pkg-add', 'tailscale'], calls)
        self.assertIn(['sudo', 'systemctl', 'enable', '--now', 'tailscaled.service'], calls)
        self.assertNotIn(['sudo', 'tailscale', 'set', '--operator=fixture-user'], calls)
        self.assertNotIn(['omarchy-plugin-enable', 'omarchy.tailscale'], calls)
        self.assertNotIn(['omarchy-webapp-install', 'Tailscale', 'https://login.tailscale.com/admin/machines',
                          'https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/tailscale-light.png'], calls)
        self.assertFalse(any('omarchy-tailscale-receive.service' in call and 'enable' in call for call in calls))
        self.assert_no_tailscale_up(calls)
        self.assertIn('Complete tailnet sign-in with: sudo tailscale up --accept-routes --timeout=5m', result.stdout)
        self.env['FIXTURE_TAILSCALE_INSTALLED'] = '1'
        (self.root / 'calls.jsonl').unlink()
        result = self.run_apply_step('install_tailscale', '--without-keyd', '--without-screen-sharing')
        self.assertEqual(self.tailscale_followup_calls(self.calls()), [])
        self.assert_no_tailscale_up(self.calls())
        self.assertIn('Complete tailnet sign-in with: sudo tailscale up --accept-routes --timeout=5m', result.stdout)

    def test_tailscale_timeout_on_unattended_update_leaves_tailscale_unchanged(self):
        # Protects: a 15-second Tailscale check that does not finish is not a privileged change.
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        self.env['FIXTURE_TAILSCALE_INSTALLED'] = 'timeout'
        result = subprocess.run(['python3', str(REPO / 'scripts/groundwork-update.py'), 'setup', str(REPO), '--update'],
                                env=self.env, capture_output=True, text=True, timeout=30, start_new_session=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Omarchy's Tailscale check did not finish within 15 seconds, so setup left Tailscale unchanged.", result.stderr)
        self.assertIn('sudo tailscale up --accept-routes --timeout=5m', result.stdout)
        self.assertNotIn('no terminal is available', result.stderr)
        self.assertNotIn(['sudo', 'systemctl', 'enable', '--now', 'tailscaled.service'], self.calls())
        self.assert_no_tailscale_up(self.calls())

    def test_tailscale_timeout_on_direct_install_leaves_tailscale_unchanged(self):
        # Protects: a direct install also leaves Tailscale unchanged when the check does not finish.
        self.env['FIXTURE_TAILSCALE_INSTALLED'] = 'timeout'
        result = self.run_apply_step('install_tailscale', '--without-keyd', '--without-screen-sharing')
        self.assertIn("Omarchy's Tailscale check did not finish within 15 seconds, so setup left Tailscale unchanged.", result.stderr)
        self.assertIn('sudo tailscale up --accept-routes --timeout=5m', result.stdout)
        self.assertNotIn(['omarchy-pkg-add', 'tailscale'], self.calls())
        self.assertNotIn(['sudo', 'systemctl', 'enable', '--now', 'tailscaled.service'], self.calls())
        self.assert_no_tailscale_up(self.calls())

    def test_tailscale_timeout_on_terminal_update_does_not_prompt(self):
        # Protects: a terminal update does not ask for a password when only the Tailscale check timed out.
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        self.env.update(FIXTURE_REQUIRE_TTY='1', FIXTURE_TAILSCALE_INSTALLED='timeout')
        result = self.run_with_controlling_terminal(command=[
            'python3', str(REPO / 'scripts/groundwork-update.py'), 'setup', str(REPO), '--update'])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn(b'Fixture password:', result.stdout)
        self.assertNotIn(['sudo', 'systemctl', 'enable', '--now', 'tailscaled.service'], self.calls())

    def test_tailscale_prefers_omarchy_runs_tailscale_over_legacy_helper(self):
        # Protects: Omarchy 4.6's omarchy-runs-tailscale is preferred when both helpers exist.
        (self.bin / 'omarchy-installed-service-tailscale').symlink_to(self.bin / 'stub')
        self.env['USER'] = 'fixture-user'
        self.env.update(FIXTURE_TAILSCALE_INSTALLED='1', FIXTURE_TAILSCALE_STATE='Running',
                        FIXTURE_TAILSCALE_OPERATOR='fixture-user', FIXTURE_TAILSCALE_RECEIVE='1',
                        FIXTURE_PLUGIN_LIST='[{"id": "omarchy.tailscale", "enabled": true}]')
        desktop = self.root / 'home/.local/share/applications/Tailscale.desktop'
        desktop.parent.mkdir(parents=True)
        desktop.write_text('[Desktop Entry]\nExec=https://login.tailscale.com/admin/machines\n')
        self.run_apply_step('install_tailscale', '--without-keyd', '--without-screen-sharing')
        calls = self.calls()
        self.assertIn(['omarchy-runs-tailscale'], calls)
        self.assertNotIn(['omarchy-installed-service-tailscale'], calls)

    def test_tailscale_falls_back_to_legacy_helper_on_older_omarchy(self):
        # Protects: older Omarchy releases with only omarchy-installed-service-tailscale still work.
        (self.bin / 'omarchy-runs-tailscale').unlink()
        (self.bin / 'omarchy-installed-service-tailscale').symlink_to(self.bin / 'stub')
        self.env['USER'] = 'fixture-user'
        self.env.update(FIXTURE_TAILSCALE_INSTALLED='0', FIXTURE_TAILSCALE_STATE='Running')
        self.run_apply_step('install_tailscale', '--without-keyd', '--without-screen-sharing')
        calls = self.calls()
        self.assertIn(['omarchy-installed-service-tailscale'], calls)
        self.assertNotIn(['omarchy-runs-tailscale'], calls)
        self.assertIn(['omarchy-pkg-add', 'tailscale'], calls)
        self.assertIn(['sudo', 'systemctl', 'enable', '--now', 'tailscaled.service'], calls)
        self.assertIn(['sudo', 'tailscale', 'set', '--operator=fixture-user'], calls)

    def test_tailscale_missing_both_helpers_fails_clearly(self):
        # Protects: missing both Omarchy Tailscale helpers exits non-zero with a clear message.
        (self.bin / 'omarchy-runs-tailscale').unlink()
        result = self.run_apply_step('install_tailscale', '--without-keyd', '--without-screen-sharing', success=False)
        self.assertIn('Neither omarchy-runs-tailscale nor omarchy-installed-service-tailscale is on PATH.', result.stderr)
        self.assertIn('Tailscale was left unchanged.', result.stderr)
        self.assertEqual(self.tailscale_followup_calls(self.calls()), [])


    def test_antigravity_installs_agy_and_pins_t3_without_replacing_bindings(self):
        self.enable_pacman()
        bindings = self.root / 'home/.config/hypr/bindings.lua'
        bindings.parent.mkdir(parents=True)
        original = '-- user binds\no.bind("SUPER + SHIFT + O", "Obsidian")\n'
        bindings.write_text(original)
        result = self.run_install('--without-keyd', '--without-screen-sharing')
        self.assertIn(['omarchy-install-ai-cli', 'agy'], self.calls())
        self.assertIn(['omarchy-pkg-add-curated', 'antigravity'], self.calls())
        self.assertNotIn(['omarchy', 'pkg', 'add', 'antigravity-cli'], self.calls())
        settings_path = self.root / 'home/.t3/userdata/settings.json'
        settings = json.loads(settings_path.read_text())
        instance = settings['providerInstances']['antigravity']
        self.assertEqual(instance['driver'], 'antigravity')
        self.assertIs(instance['enabled'], True)
        self.assertTrue(instance['config']['binaryPath'].endswith('/usr/bin/agy'))
        self.assertTrue(Path(instance['config']['binaryPath']).is_file())
        self.assertNotIn('apiKey', instance['config'])
        text = bindings.read_text()
        self.assertTrue(text.startswith(original))
        self.assertEqual(text.count('dofile('), 1)
        self.assertFalse(bindings.is_symlink())
        lua = self.root / 'home/.config/hypr/groundwork-antigravity.lua'
        self.assertTrue(lua.is_file())
        self.assertFalse(lua.is_symlink())
        self.assertNotEqual(lua.resolve(), (REPO / 'config/groundwork-antigravity.lua').resolve())
        self.assertIn('SUPER + SHIFT + V', lua.read_text())
        self.assertIn(
            "T3 Code's Antigravity provider is enabled with binaryPath pinned to that agy",
            result.stdout)
        self.assertIn('Super+Shift+V focuses it after Hyprland loads the binding', result.stdout)
        self.assertIn(
            'Desktop bindings added here are Super+F12 for remote passthrough and Super+Shift+V for Antigravity.',
            result.stdout)
        self.assertNotIn('antigravity', json.loads(
            (self.root / 'home/.config/groundwork/omarchy.json').read_text()))

    def test_without_antigravity_changes_nothing_and_stays_off(self):
        settings = self.root / 'home/.t3/userdata/settings.json'
        settings.parent.mkdir(parents=True)
        original_settings = '{"providerInstances":{"claude":{"driver":"claude","config":{"apiKey":"sekret-value"}}}}\n'
        settings.write_text(original_settings)
        settings.chmod(0o640)
        bindings = self.root / 'home/.config/hypr/bindings.lua'
        bindings.parent.mkdir(parents=True)
        bindings.write_text('-- mine\n')
        agy = self.bin / 'agy'
        agy.write_text('#!/bin/sh\nexit 0\n')
        agy.chmod(0o755)
        result = self.run_install('--without-antigravity', '--without-keyd', '--without-screen-sharing')
        self.assertIn('Skipped Antigravity setup', result.stdout)
        self.assertEqual(settings.read_text(), original_settings)
        self.assertEqual(settings.stat().st_mode & 0o777, 0o640)
        self.assertEqual(bindings.read_text(), '-- mine\n')
        self.assertFalse((self.root / 'home/.config/hypr/groundwork-antigravity.lua').exists())
        self.assertFalse(any(call[:2] == ['omarchy-install-ai-cli', 'agy'] for call in self.calls()))
        self.assertFalse(any(call[:3] == ['omarchy', 'pkg', 'add'] and 'antigravity' in call[-1]
                             for call in self.calls()))
        self.assertNotIn('sekret-value', result.stdout + result.stderr)
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertIs(saved['antigravity'], False)
        (self.root / 'calls.jsonl').unlink()
        result = self.run_install('--without-keyd', '--without-screen-sharing')
        self.assertIn('Skipped Antigravity setup', result.stdout)
        self.assertEqual(settings.read_text(), original_settings)
        self.assertEqual(bindings.read_text(), '-- mine\n')
        self.assertIs(json.loads(
            (self.root / 'home/.config/groundwork/omarchy.json').read_text())['antigravity'], False)

    def test_desktop_page_failure_keeps_agy_and_skips_the_binding(self):
        self.enable_pacman()
        self.env['FIXTURE_ANTIGRAVITY_DESKTOP_UNMAPPABLE'] = '1'
        bindings = self.root / 'home/.config/hypr/bindings.lua'
        bindings.parent.mkdir(parents=True)
        bindings.write_text('-- user\n')
        self.run_apply_step('install_antigravity', '--without-keyd', '--without-screen-sharing')
        settings = json.loads((self.root / 'home/.t3/userdata/settings.json').read_text())
        self.assertEqual(settings['providerInstances']['antigravity']['driver'], 'antigravity')
        self.assertEqual(bindings.read_text(), '-- user\n')
        self.assertFalse((self.root / 'home/.config/hypr/groundwork-antigravity.lua').exists())
        self.assertIn(['omarchy', 'pkg', 'drop', 'antigravity'], self.calls())
        self.assertNotIn(['omarchy', 'pkg', 'drop', 'antigravity-cli'], self.calls())

    def test_existing_agy_is_kept_and_not_pinned(self):
        agy = self.bin / 'agy'
        agy.write_text('#!/bin/sh\nexit 0\n')
        agy.chmod(0o755)
        result = self.run_apply_step('install_antigravity', '--without-keyd', '--without-screen-sharing')
        self.assertNotIn(['omarchy-install-ai-cli', 'agy'], self.calls())
        self.assertIn('already installed', result.stdout)
        settings = self.root / 'home/.t3/userdata/settings.json'
        if settings.exists():
            self.assertNotIn('antigravity', json.loads(settings.read_text()).get('providerInstances', {}))
        self.assertTrue(agy.is_file())
        self.assertFalse(agy.is_symlink())

    def test_agy_installer_fallback_is_omarchy_pkg_add(self):
        self.enable_pacman()
        (self.bin / 'omarchy-install-ai-cli').unlink()
        self.run_apply_step('install_antigravity', '--without-keyd', '--without-screen-sharing')
        self.assertIn(['omarchy', 'pkg', 'add', 'antigravity-cli'], self.calls())
        settings = json.loads((self.root / 'home/.t3/userdata/settings.json').read_text())
        self.assertEqual(settings['providerInstances']['antigravity']['driver'], 'antigravity')

    def test_mise_declared_agy_skips_the_package_installer(self):
        self.env['FIXTURE_MISE_DECLARES_AGY'] = '1'
        result = self.run_apply_step('install_antigravity', '--without-keyd', '--without-screen-sharing')
        self.assertIn(['mise', 'install', 'agy'], self.calls())
        self.assertNotIn(['omarchy-install-ai-cli', 'agy'], self.calls())
        self.assertIn('binaryPath was not set', result.stdout)
        settings = self.root / 'home/.t3/userdata/settings.json'
        if settings.exists():
            self.assertNotIn('antigravity', json.loads(settings.read_text()).get('providerInstances', {}))

    def test_existing_antigravity_instance_and_invalid_json_are_not_rewritten(self):
        self.enable_pacman()
        settings = self.root / 'home/.t3/userdata/settings.json'
        settings.parent.mkdir(parents=True)
        original = (
            '{\n'
            '  "providerInstances": {\n'
            '    "antigravity": {"driver": "antigravity", "enabled": false, '
            '"config": {"binaryPath": "/tmp/custom-agy", "apiKey": "sekret-value"}}\n'
            '  }\n'
            '}\n'
        )
        settings.write_text(original)
        settings.chmod(0o640)
        pin = "T3 Code's Antigravity provider is enabled with binaryPath pinned to that agy"
        result = self.run_apply_step('install_antigravity', '--without-keyd', '--without-screen-sharing')
        self.assertEqual(settings.read_text(), original)
        self.assertEqual(settings.stat().st_mode & 0o777, 0o640)
        self.assertNotIn('sekret-value', result.stdout + result.stderr)
        self.assertNotIn(pin, result.stdout + result.stderr)
        self.assertIn('already has an Antigravity provider entry', result.stdout)
        broken = '{ "apiKey": "sekret-value" \n'
        settings.write_text(broken)
        (self.root / 'calls.jsonl').unlink()
        result = self.run_apply_step('install_antigravity', '--without-keyd', '--without-screen-sharing')
        self.assertEqual(settings.read_text(), broken)
        self.assertIn('not valid JSON', result.stderr)
        self.assertNotIn('sekret-value', result.stdout + result.stderr)
        self.assertNotIn(pin, result.stdout + result.stderr)
        self.assertNotIn('already has an Antigravity provider entry', result.stdout)

    def test_t3code_home_receives_the_provider(self):
        self.enable_pacman()
        custom = self.root / 'custom-t3'
        self.env['T3CODE_HOME'] = str(custom)
        self.run_apply_step('install_antigravity', '--without-keyd', '--without-screen-sharing')
        saved = json.loads((custom / 'userdata' / 'settings.json').read_text())
        self.assertEqual(saved['providerInstances']['antigravity']['driver'], 'antigravity')
        self.assertFalse((self.root / 'home/.t3/userdata/settings.json').exists())

    def test_relative_t3code_home_stops_setup_before_the_binding(self):
        # A refused merge exits 1 before the desktop binding and does not claim the pin.
        self.enable_pacman()
        self.env['T3CODE_HOME'] = 'relative'
        bindings = self.root / 'home/.config/hypr/bindings.lua'
        bindings.parent.mkdir(parents=True)
        bindings.write_text('-- user\n')
        pin = "T3 Code's Antigravity provider is enabled with binaryPath pinned to that agy"
        result = self.run_apply_step('install_antigravity', '--without-keyd', '--without-screen-sharing', success=False)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('absolute', result.stderr)
        self.assertIn('was not pinned', result.stderr)
        self.assertNotIn(pin, result.stdout + result.stderr)
        self.assertNotIn('Super+Shift+V', result.stdout)
        self.assertNotIn('binding added here is Super+Shift+V', result.stdout)
        self.assertEqual(bindings.read_text(), '-- user\n')
        self.assertFalse((self.root / 'home/.config/hypr/groundwork-antigravity.lua').exists())
        self.assertFalse((self.root / 'home/.t3/userdata/settings.json').exists())

    def test_an_unowned_antigravity_lua_is_not_announced(self):
        self.enable_pacman()
        hypr = self.root / 'home/.config/hypr'
        hypr.mkdir(parents=True)
        lua = hypr / 'groundwork-antigravity.lua'
        lua.write_text('-- mine, not Groundwork\n')
        bindings = hypr / 'bindings.lua'
        bindings.write_text('-- user\n')
        result = self.run_apply_step('install_antigravity; if [[ $antigravity_bound -eq 1 ]]; then echo "Desktop bindings added here are Super+F12 for remote passthrough and Super+Shift+V for Antigravity."; else echo "The desktop binding added here is Super+F12 for remote passthrough."; fi', '--without-keyd', '--without-screen-sharing')
        self.assertEqual(lua.read_text(), '-- mine, not Groundwork\n')
        self.assertEqual(bindings.read_text(), '-- user\n')
        self.assertNotIn('Super+Shift+V', result.stdout)
        self.assertIn('key binding was not applied', result.stderr)
        self.assertNotIn('binding added here is Super+Shift+V', result.stdout)

    def test_symlink_bindings_file_is_not_edited_by_setup(self):
        self.enable_pacman()
        target = self.root / 'real-bindings.lua'
        target.write_text('-- real\n')
        bindings = self.root / 'home/.config/hypr/bindings.lua'
        bindings.parent.mkdir(parents=True)
        bindings.symlink_to(target)
        result = self.run_apply_step('install_antigravity; if [[ $antigravity_bound -eq 1 ]]; then echo "Desktop bindings added here are Super+F12 for remote passthrough and Super+Shift+V for Antigravity."; else echo "The desktop binding added here is Super+F12 for remote passthrough."; fi', '--without-keyd', '--without-screen-sharing')
        self.assertEqual(target.read_text(), '-- real\n')
        self.assertTrue(bindings.is_symlink())
        self.assertIn('symlink', result.stderr)
        self.assertNotIn('Super+Shift+V', result.stdout)
        self.assertIn('key binding was not applied', result.stderr)
        self.assertIn('The desktop binding added here is Super+F12 for remote passthrough.', result.stdout)
        self.assertNotIn('binding added here is Super+Shift+V', result.stdout)

    def test_unmappable_agy_is_dropped_and_not_pinned(self):
        self.enable_pacman()
        self.env['FIXTURE_AGY_UNMAPPABLE'] = '1'
        result = self.run_apply_step('install_antigravity', '--without-keyd', '--without-screen-sharing')
        self.assertIn(['omarchy', 'pkg', 'drop', 'antigravity-cli'], self.calls())
        self.assertNotIn(['omarchy', 'pkg', 'drop', 'antigravity'], self.calls())
        self.assertIn('Removed the antigravity-cli package this run had added.', result.stderr)
        settings = self.root / 'home/.t3/userdata/settings.json'
        if settings.exists():
            self.assertNotIn('antigravity', json.loads(settings.read_text()).get('providerInstances', {}))
        self.assertTrue((self.root / 'home/.config/hypr/groundwork-antigravity.lua').is_file())

    def test_a_remembered_agy_version_is_not_installed_again(self):
        self.enable_pacman()
        self.env['FIXTURE_AGY_UNMAPPABLE'] = '1'
        self.run_apply_step('install_antigravity', '--without-keyd', '--without-screen-sharing')
        remembered = self.root / 'home/.local/state/groundwork/antigravity-cli-rejected.json'
        self.assertIn('1.5.18-1', remembered.read_text())
        self.env.pop('FIXTURE_AGY_UNMAPPABLE')
        self.env['FIXTURE_FEED'] = 'antigravity-cli'
        self.env['FIXTURE_FEED_VERSION'] = '1.5.18-1'
        (self.root / 'calls.jsonl').unlink()
        result = self.run_apply_step('install_antigravity', '--without-keyd', '--without-screen-sharing')
        self.assertNotIn(['omarchy-install-ai-cli', 'agy'], self.calls())
        self.assertIn('will not try it again', result.stderr)

    def test_desktop_package_fallback_is_omarchy_pkg_add(self):
        self.enable_pacman()
        (self.bin / 'omarchy-pkg-add-curated').unlink()
        self.run_apply_step('install_antigravity', '--without-keyd', '--without-screen-sharing')
        self.assertIn(['omarchy', 'pkg', 'add', 'antigravity'], self.calls())
        settings = json.loads((self.root / 'home/.t3/userdata/settings.json').read_text())
        self.assertTrue(settings['providerInstances']['antigravity']['config']['binaryPath'].endswith('/usr/bin/agy'))

    def test_agy_install_failure_stops_setup(self):
        self.env['FIXTURE_AGY_INSTALL_STATUS'] = '1'
        result = self.run_apply_step('install_antigravity', '--without-keyd', '--without-screen-sharing', success=False)
        self.assertIn('omarchy-install-ai-cli agy failed.', result.stderr)
        self.assertFalse((self.root / 'home/.t3/userdata/settings.json').exists())

    def test_default_install_sets_up_rex_little_arms_service_and_config(self):
        result = self.run_install('--without-keyd', '--without-screen-sharing')
        calls = self.calls()
        self.assertTrue(any(
            call[0] == 'curl' and 'https://pkgs.superlogical.com/rex/install.sh' in call
            for call in calls
        ))
        self.assertIn(['rex', 'server', 'install'], calls)
        self.assertIn(['omarchy', 'pkg', 'add', 'little-arms'], calls)
        cfg = self.root / 'home/.config/rex/init.lua'
        self.assertTrue(cfg.is_file())
        self.assertEqual(cfg.read_bytes(), (REPO / 'config/rex-init.lua').read_bytes())
        self.assertIn('Rex is installed with little-arms', result.stdout)

        # Customize init.lua and rerun: idempotent, preserves user edits, no curl/reinstall.
        custom = b'-- user custom rex config\nrex.set("resume.trust.codex", false)\n'
        cfg.write_bytes(custom)
        (self.root / 'calls.jsonl').unlink()
        rerun = self.run_install('--without-keyd', '--without-screen-sharing')
        rerun_calls = self.calls()
        self.assertFalse(any(call[0] == 'curl' for call in rerun_calls))
        self.assertNotIn(['rex', 'server', 'install'], rerun_calls)
        self.assertNotIn(['omarchy', 'pkg', 'add', 'little-arms'], rerun_calls)
        self.assertEqual(cfg.read_bytes(), custom)
        self.assertIn('left unchanged', rerun.stdout)

    def test_rex_skips_server_install_without_systemd_user_session(self):
        self.env['FIXTURE_SYSTEMD_USER_STATUS'] = '1'
        result = self.run_apply_step('install_rex', '--without-keyd', '--without-screen-sharing')
        calls = self.calls()
        self.assertNotIn(['rex', 'server', 'install'], calls)
        self.assertIn(['omarchy', 'pkg', 'add', 'little-arms'], calls)
        self.assertIn('No active systemd user session', result.stdout)
        self.assertTrue((self.root / 'home/.config/rex/init.lua').is_file())

    def test_without_rex_saves_opt_out_and_skips_installation(self):
        result = self.run_apply_step('if [[ $with_rex -eq 1 ]]; then install_rex; else echo "Skipped Rex setup; any existing rex, little-arms, user service, and ~/.config/rex/init.lua were left alone."; fi; register_choices', '--without-keyd', '--without-screen-sharing', '--without-rex')
        calls = self.calls()
        self.assertFalse(any(
            call[0] == 'curl' and 'https://pkgs.superlogical.com/rex/install.sh' in call
            for call in calls
        ))
        self.assertNotIn(['rex', 'server', 'install'], calls)
        self.assertNotIn(['omarchy', 'pkg', 'add', 'little-arms'], calls)
        self.assertFalse((self.root / 'home/.config/rex/init.lua').exists())
        saved = json.loads((self.root / 'home/.config/groundwork/omarchy.json').read_text())
        self.assertIs(saved['rex'], False)
        self.assertIn('Skipped Rex setup', result.stdout)

    def test_default_install_adds_remmina_libvncserver_and_stows_passthrough(self):
        result = self.run_install('--without-keyd', '--without-screen-sharing')
        calls = self.calls()
        self.assertIn(['omarchy', 'pkg', 'add', 'remmina'], calls)
        self.assertIn(['omarchy', 'pkg', 'add', 'libvncserver'], calls)
        self.assertLess(
            calls.index(['omarchy', 'pkg', 'add', 'remmina']),
            calls.index(['omarchy', 'pkg', 'add', 'libvncserver']),
        )
        self.assertTrue((self.root / 'usr/lib/libvncclient.so.1').is_file())
        passthrough = self.root / 'home/.config/hypr/passthrough.lua'
        self.assertTrue(passthrough.is_symlink())
        self.assertEqual(passthrough.resolve(), REPO / 'packages/hypr/.config/hypr/passthrough.lua')
        self.assertIn('Super+F12 for remote passthrough', result.stdout)

    def test_remmina_update_skips_packages_when_present_and_installs_when_missing(self):
        self.prepare_routine_update('--without-keyd', '--without-screen-sharing')
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('command not found', result.stderr)
        self.assertIn('sudo was not used', result.stdout)
        calls = self.calls()
        self.assertFalse(any(call[0] == 'sudo' for call in calls))
        self.assertNotIn(['omarchy', 'pkg', 'add', 'remmina'], calls)
        self.assertNotIn(['omarchy', 'pkg', 'add', 'libvncserver'], calls)

        # Removing libvncclient.so.1 requires sudo on --update and reinstalls only libvncserver.
        (self.root / 'usr/lib/libvncclient.so.1').unlink()
        (self.root / 'calls.jsonl').unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '0'
        blocked = subprocess.run(
            ['python3', str(REPO / 'scripts/groundwork-update.py'), 'setup', str(REPO), '--update'],
            env=self.env, capture_output=True, text=True, timeout=30, start_new_session=True,
        )
        self.assertNotEqual(blocked.returncode, 0, blocked.stdout + blocked.stderr)
        self.assertNotIn('command not found', blocked.stderr)
        self.assertIn('no terminal is available', blocked.stderr)
        self.assertNotIn(['omarchy', 'pkg', 'add', 'libvncserver'], self.calls())

        (self.root / 'calls.jsonl').unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '1'
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('command not found', result.stderr)
        self.assertNotIn('sudo was not used', result.stdout)
        calls = self.calls()
        self.assertNotIn(['omarchy', 'pkg', 'add', 'remmina'], calls)
        self.assertIn(['omarchy', 'pkg', 'add', 'libvncserver'], calls)
        self.assertTrue((self.root / 'usr/lib/libvncclient.so.1').is_file())

        # Removing remmina (with libvncclient.so.1 present) requires sudo on --update
        # and reinstalls only remmina.
        (self.bin / 'remmina').unlink()
        (self.root / 'calls.jsonl').unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '0'
        blocked = subprocess.run(
            ['python3', str(REPO / 'scripts/groundwork-update.py'), 'setup', str(REPO), '--update'],
            env=self.env, capture_output=True, text=True, timeout=30, start_new_session=True,
        )
        self.assertNotEqual(blocked.returncode, 0, blocked.stdout + blocked.stderr)
        self.assertNotIn('command not found', blocked.stderr)
        self.assertIn('no terminal is available', blocked.stderr)
        self.assertNotIn(['omarchy', 'pkg', 'add', 'remmina'], self.calls())

        (self.root / 'calls.jsonl').unlink()
        self.env['FIXTURE_SUDO_CACHED'] = '1'
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('command not found', result.stderr)
        self.assertNotIn('sudo was not used', result.stdout)
        calls = self.calls()
        self.assertIn(['omarchy', 'pkg', 'add', 'remmina'], calls)
        self.assertNotIn(['omarchy', 'pkg', 'add', 'libvncserver'], calls)
        self.assertTrue((self.bin / 'remmina').exists())

    def test_update_quiets_unchanged_onboarding_and_keeps_changed_and_drift(self):
        # Seed already-applied state for EasyEffects, Antigravity, Rex, Obsidian,
        # Bitwarden extension, and keyd so an unchanged --update stays quiet.
        self.enable_pacman()
        self.prepare_routine_update('--with-keyd', '--without-screen-sharing')
        # EasyEffects unchanged during --update -> quiet; changed (disabled) -> prints; failed -> stderr.
        res = self.run_apply_step('install_easyeffects', '--update', skip_prefs=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn('EasyEffects is installed.', res.stdout)

        self.env['FIXTURE_EASYEFFECTS_ENABLED'] = '0'
        res = self.run_apply_step('install_easyeffects', '--update', skip_prefs=True)
        self.env.pop('FIXTURE_EASYEFFECTS_ENABLED', None)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('EasyEffects is installed.', res.stdout)

        self.env['FIXTURE_EASYEFFECTS_SYSTEMCTL_STATUS'] = '1'
        res = self.run_apply_step('install_easyeffects', '--update', skip_prefs=True)
        self.env.pop('FIXTURE_EASYEFFECTS_SYSTEMCTL_STATUS', None)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('user service is not enabled yet', res.stderr)

        # Rex unchanged during --update -> quiet; newly seeded init.lua -> prints.
        self.env['FIXTURE_REX_SERVICE_ENABLED'] = '1'
        res = self.run_apply_step('install_rex', '--update', skip_prefs=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn('Rex is installed with little-arms', res.stdout)

        (self.root / 'home/.config/rex/init.lua').unlink()
        res = self.run_apply_step('install_rex', '--update', skip_prefs=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('Rex is installed with little-arms and a default ~/.config/rex/init.lua', res.stdout)
        self.env.pop('FIXTURE_REX_SERVICE_ENABLED', None)

        # Antigravity unchanged during --update -> quiet; changed (settings/binding recreated) -> prints.
        res = self.run_apply_step('install_antigravity', '--update', skip_prefs=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn('agy is installed.', res.stdout)
        self.assertNotIn('Antigravity Desktop is installed.', res.stdout)

        (self.root / 'home/.t3/userdata/settings.json').unlink()
        (self.root / 'home/.config/hypr/bindings.lua').unlink()
        res = self.run_apply_step('install_antigravity', '--update', skip_prefs=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('agy is installed.', res.stdout)
        self.assertIn('Antigravity Desktop is installed.', res.stdout)

        # Actionable drift (symlink bindings.lua) still prints to stderr.
        bindings = self.root / 'home/.config/hypr/bindings.lua'
        bindings.unlink()
        bindings.symlink_to(self.root / 'home/other.lua')
        res = self.run_apply_step('install_antigravity', '--update', skip_prefs=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('key binding was not applied', res.stderr)

        # Bitwarden browser extension unchanged during --update -> quiet; drifted -> prints.
        res = self.run_apply_step('prepare_brave_render_sources; apply_brave_extension_step', '--update', skip_prefs=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("Bitwarden's official extension is registered", res.stdout)
        # Setup (non-update) still prints.
        res = self.run_apply_step('prepare_brave_render_sources; apply_brave_extension_step', skip_prefs=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Bitwarden's official extension is registered", res.stdout)

        # Obsidian seed-obsidian.py --quiet-unchanged: prints on create, quiet when unchanged.
        vault = self.root / 'home/Documents/Obsidian/fresh_obsidian_vault'
        first = subprocess.run(
            [sys.executable, str(REPO / 'scripts/seed-obsidian.py'), '--quiet-unchanged', str(vault)],
            env=self.env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn('Open this folder as a vault in Obsidian:', first.stdout)
        second = subprocess.run(
            [sys.executable, str(REPO / 'scripts/seed-obsidian.py'), '--quiet-unchanged', str(vault)],
            env=self.env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(second.stdout, '')
        # Without --quiet-unchanged (initial setup / standalone), both lines still print.
        setup_obs = subprocess.run(
            [sys.executable, str(REPO / 'scripts/seed-obsidian.py'), str(vault)],
            env=self.env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(setup_obs.returncode, 0, setup_obs.stderr)
        self.assertIn('Existing Obsidian settings preserved.', setup_obs.stdout)
        self.assertIn('Open this folder as a vault in Obsidian:', setup_obs.stdout)

        # keyd unchanged during --update -> quiet; drifted config -> prints.
        keyd_step = (
            'keyd_changed=0; command -v keyd >/dev/null || keyd_changed=1; install_package keyd; '
            'if [[ $updating -eq 0 ]] || ! keyd_current; then keyd_changed=1; fi; '
            'if [[ $updating -eq 0 || $keyd_changed -eq 1 ]]; then '
            'echo "keyd is running. A tap of Caps Lock is Escape. Holding it is Control."; fi'
        )
        res = self.run_apply_step(keyd_step, '--update', skip_prefs=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn('keyd is running.', res.stdout)
        self.config.write_text('drifted\n')
        res = self.run_apply_step(keyd_step, '--update', skip_prefs=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('keyd is running.', res.stdout)

    def test_exit_if_interrupted_propagates_signal_statuses_and_allows_normal_failures(self):
        for code in (129, 130, 143):
            res = self.run_apply_step(
                f'status=0; (exit {code}) || status=$?; exit_if_interrupted "$status"; echo "CONTINUED"',
                '--update', skip_prefs=True, success=False,
            )
            self.assertEqual(res.returncode, code, res.stderr)
            self.assertNotIn('CONTINUED', res.stdout)
        res = self.run_apply_step(
            'status=0; (exit 1) || status=$?; exit_if_interrupted "$status"; echo "CONTINUED:$status"',
            '--update', skip_prefs=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('CONTINUED:1', res.stdout)

    def test_missing_remmina_after_pkg_add_fails_setup(self):
        self.env['FIXTURE_REMMINA_SKIP_BIN'] = '1'
        result = self.run_apply_step('install_remmina', '--without-keyd', '--without-screen-sharing', success=False)
        self.assertIn('remmina is still unavailable after omarchy pkg add', result.stderr)
        calls = self.calls()
        self.assertNotIn(['omarchy', 'pkg', 'add', 'libvncserver'], calls)
        self.assertFalse(any(call[0] in ('stow', 'hyprctl') for call in calls))

    def test_missing_libvncserver_after_pkg_add_fails_setup(self):
        self.env['FIXTURE_LIBVNCSERVER_SKIP_LIB'] = '1'
        result = self.run_apply_step('install_remmina', '--without-keyd', '--without-screen-sharing', success=False)
        self.assertIn('libvncserver is still unavailable after omarchy pkg add', result.stderr)
        self.assertFalse(any(call[0] in ('stow', 'hyprctl') for call in self.calls()))


if __name__ == '__main__':
    unittest.main()
