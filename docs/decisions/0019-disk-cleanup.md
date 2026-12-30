# 0019. Disk cleanup: follow Omarchy, clean what rebuilds, ask for the rest

Checked 2026-10-31 and again 2026-11-08 on Omarchy `quattro` sources. Issues #103 and #149.

**Owner decision, 2026-11-08.** Jason approved regular disk cleanup at the end of `update-all`. This replaces the earlier decision that this layer only reports and deletes nothing. The shared rules, never-touch list, thresholds, report, and dry run are in [`core/docs/disk-cleanup.md`](https://github.com/jasondockery/groundwork-core/blob/main/docs/disk-cleanup.md), and that contract wins on those points.

## What Omarchy already does

- **Pacman cache.** `omarchy-update` runs `omarchy-update-pkg-prune`, which is `sudo paccache -rk2`. Two versions stay on purpose as the offline downgrade path. Groundwork adds no second trim of installed packages.
- **Free space.** `omarchy-update-requires-free-space` refuses an update under 10 GiB free. `groundwork-disk-report.py --brief` quotes that number and does not invent its own.
- **AUR packages.** `omarchy-update-aur-pkgs` updates them with `yay --cleanafter`. It does not clear yay's cache.
- **Disk usage tool.** Migration `1780739888.sh` ("Use dua for Disk Usage TUI") ran `omarchy-pkg-drop dust` and added `dua-cli`. Migration `1791345484.sh` (2026-10-30) then replaced `dua-cli` with `disktree-bin`, a graphical treemap. So Omarchy ships the graphical tool; Groundwork proposes no GUI app and no TUI.
- Omarchy has no journal limit, Flatpak unused-runtime cleanup, or yay cache cleanup (searched the `omacom/omarchy` sources on 2026-11-08: no `journald.conf` drop-in and no `SystemMaxUse`).

## What Groundwork does

`update-all` runs `scripts/groundwork-disk-tidy.sh` after the receipt and before the reports. It calls `core/disk-cleanup/disk-cleanup.sh` with the steps in `scripts/disk-tidy-steps.sh`. It cannot change the update's result, and `GROUNDWORK_SKIP_DISK_TIDY=1` skips it. `groundwork-disk-tidy --dry-run` shows what it would clear.

| Level | Step | Command |
|---|---|---|
| Automatic | Removed packages | `sudo -n paccache -ruk1`, only while administrator permission is already active. The newest copy stays, so a reinstall works offline. |
| Automatic | yay cache | `yay -Sc --aur --noconfirm`. `--aur` leaves pacman's cache alone, so it needs no administrator permission. Read in yay's `clean.go` and `pkg/settings/args.go`, 2026-11-08. |
| Automatic | mise download cache | `mise cache clear` (download archives only; installed runtimes and shims stay) |
| Automatic | npm cache | `npm cache clean --force`, over 3 GiB |
| Automatic | pnpm store | `pnpm store prune` (unreferenced packages only) |
| Automatic | Docker build cache | `docker builder prune`, for cache unused for over a week |
| Automatic | T3 scratch | Prunes `~/.t3/scratch` entries older than 7 days with no dirty/unpushed Git work or open files |
| Ask first | Unused Docker images | `docker image prune --all` |
| Ask first | Trash | Empties `~/.local/share/Trash`, keeping any item that holds a Git checkout |
| Report | Disk report | Free space with a warning under 15%, the 10 biggest folders under `~` and `~/code` (plus `~/.cache` when >= 5 GiB), read-only AI-agent footprints (`~/.t3/worktrees`, `~/.t3/scratch` with stale-entry counts, `~/.t3/logs`, `~/.claude/projects`), and read-only warnings for stray Git checkouts under `~/.cache` or `$XDG_CACHE_HOME` |

**The journal limit is an override config.** `journald/50-groundwork-size.conf` sets `SystemMaxUse=1G`, the one setting that differs from upstream's default (10% of the filesystem, capped at 4 GiB), with its reason beside it. Setup installs it to `/etc/systemd/journald.conf.d/` and runs `systemctl try-restart systemd-journald`. `update-all` does the same only when administrator permission is already active, like `shellcheck` (decision 0021), so it is never the reason for a password prompt or a failed update run without a terminal. A skip prints the command.

The update lock stays held through this stage, because `update-all` keeps it for its whole run. A question that nobody answers ends after 300 seconds, so the wait is bounded. A direct `groundwork-disk-tidy` takes the lock itself, only around its changes.

`scripts/groundwork-disk-report.py` stays as the longer report for what cleanup leaves to you, including Flatpak installations and the commands to run. `update-all` still runs its `--brief` form, the line about Omarchy's 10 GiB floor.

## Not done

- A second trim of installed packages. Omarchy owns the two-version downgrade path.
- Flatpak unused-runtime cleanup. `flatpak uninstall --unused` shows its own list and asks, so it stays in the report.
- A disk report on the failure path of `update-all`. The update's own error and Omarchy's free-space check cover that case.
- Repo-specific cleanup (worktrees, repo temp folders, Playwright browsers, test caches). Each work repo cleans up after itself.

Recheck on 2026-12-08, or when Omarchy adds its own journal or yay cleanup.
