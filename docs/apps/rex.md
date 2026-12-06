# Rex: agent rules

User guidance: [apps guide](../apps.md#rex). Issue: [#164](https://github.com/jasondockery/groundwork-omarchy-mac-arm64/issues/164).

Rex is on by default. Setup installs the `rex` server and CLI through Superlogical's Omarchy-aware installer, registers the persistent systemd user service with `rex server install` when a user systemd session is active, installs Omarchy's native Qt6/Wayland desktop client (`little-arms`), and seeds a default `~/.config/rex/init.lua` only when absent.

## Omarchy first

Checked 2026-12-06 against Omarchy `quattro` and the aarch64 edge feed:

- `omarchy/little-arms` (`0.1.2-1`, `aarch64`) ships in Omarchy's official `omarchy` pacman repository. Setup installs it with `omarchy pkg add little-arms` when `little-arms` is not already on `PATH`.
- `rex` is not in `omarchy`, `core`, `extra`, `alarm`, or `asahi-alarm`, and no `omarchy-install-*` command covers it. Superlogical's official installer (`https://pkgs.superlogical.com/rex/install.sh`) explicitly detects Omarchy, adds the Superlogical pacman repository, and installs `rex` without performing a partial or full system upgrade so `omarchy update` keeps `rex` up to date cleanly.
- Setup downloads `https://pkgs.superlogical.com/rex/install.sh` to a temporary file with strict HTTPS and timeout flags and runs it only when `rex` is missing from `PATH`. An existing `rex` command is kept.
- `omarchy-feed-watch.json` watches `rex` (recheck 2027-01-06) and lists `little-arms` under `not_watched` because `little-arms` already uses Omarchy's repo.

## Persistent user server

- When `systemctl --user show-environment` succeeds and neither `rex.socket` nor `rex.service` is already enabled, setup runs `rex server install` (with stdin closed).
- In headless, container, or CI environments where no systemd user manager is running, setup skips `rex server install` with a message and does not fail.
- Removing the user service later is manual: `rex server uninstall`.

## Configuration (`~/.config/rex/init.lua`)

- `scripts/groundwork-rex.py seed-config` copies `config/rex-init.lua` to `${XDG_CONFIG_HOME:-~/.config}/rex/init.lua` only when that file does not exist.
- Any existing `init.lua` is left untouched byte for byte.
- Symlinks in the config root, `~/.config/rex`, or `init.lua` are refused and never followed or overwritten.
- The write uses a temporary file and `os.link` so a concurrent write is never clobbered.
- After editing `~/.config/rex/init.lua`, apply changes with `rex config reload`.

## Doctor

- `groundwork-doctor` calls `scripts/groundwork-rex.py` (`report()`) unless `--without-rex` is saved in `omarchy.json`.
- It checks `rex` (`rex --version`), `little-arms`, `~/.config/rex/init.lua`, and—when `systemctl --user` is active—that `rex.socket` or `rex.service` is enabled.

## What setup must not do

- Do not launch `little-arms` during setup.
- Do not overwrite or edit an existing `~/.config/rex/init.lua`.
- Do not fail headless/CI runs when systemd `--user` is unavailable.
- `--without-rex` saves `"rex": false` and leaves an existing `rex`, `little-arms`, user service, and `~/.config/rex/init.lua` alone. `--with-rex` removes that key.
