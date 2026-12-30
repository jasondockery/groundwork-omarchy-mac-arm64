# 0028. Per-agent app-agents.slice OOM isolation and 16 KiB ELF diagnostics

Issue #215. Applies on setup and `update-all` unless opted out with `--without-agent-tuning` (for `app-agents.slice` and `groundwork-agent-run`). The 16 KiB ELF scanner runs read-only inside `groundwork-doctor` on 16 KiB-page kernels (`PAGESIZE=16384`).

## Problem

Two remaining host-safety gaps affect AI-agent workstations on Apple Silicon Omarchy Linux:

1. **Unisolated agent and build workers share `app.slice` with the desktop and IDE.** Parallel test suites, bundlers, and coding-agent subprocesses can exhaust memory under `systemd-oomd` pressure. Without a dedicated cgroup slice with tighter limits, OOM reclamation can kill the parent IDE, T3 Code, or `omarchy-hyprland.service` instead of the runaway worker.
2. **Silent 4 KiB-aligned aarch64 binaries outside T3 Code.** Apple Silicon Linux uses 16 KiB pages (`PAGESIZE=16384`). While `update-all` already validates T3 Code, Brave, Bitwarden, and Antigravity packages before adopting them ([decision 0018](0018-t3-load-segment-rule.md)), user-installed native tools under `~/.local/bin`, `~/.cargo/bin`, `~/.bun/bin`, and `~/.local/share/mise/installs/*/*/bin` (built by `cargo`, `bun`, or upstream prebuilt archives) can carry `ELF64` `EM_AARCH64` `PT_LOAD` segments with `p_align < 0x4000`, causing immediate `SIGSEGV` or `execve` failures at runtime.

## Decision

### 1. Per-agent `app-agents.slice` cgroup OOM isolation

- **User slice (`config/app-agents.slice` -> `~/.config/systemd/user/app-agents.slice`).** Installed without `sudo` by `scripts/groundwork-agent-host.py apply-user` during setup and `update-all` unless `--without-agent-tuning` (`"agent_tuning": false` in `~/.config/groundwork/omarchy.json`) is set:
  - `MemoryAccounting=yes`, `CPUAccounting=yes`, `IOAccounting=yes`
  - `CPUWeight=50`, `IOWeight=50`
  - `MemoryHigh=75%`, `MemoryMax=85%`, `MemorySwapMax=50%`
  - `ManagedOOMMemoryPressure=kill`, `ManagedOOMMemoryPressureLimit=60%`
  - Component-wise `os.lstat` and `O_NOFOLLOW` atomic replacement (`os.replace`) prevent symlink traversal. Any existing `app-agents.slice` that lacks the `# Managed by groundwork-omarchy-mac-arm64` first-line header is treated as a user customization and left untouched. When the user systemd bus is active, `systemctl --user daemon-reload` runs best-effort.
- **Wrapper (`scripts/groundwork-agent-run` -> `~/.local/bin/groundwork-agent-run`).** Registered via `register_launcher` in `scripts/groundwork-update.py` (skipped when `agent_tuning` is off; foreign commands are preserved). Runs `systemd-run --user --scope --quiet --collect --expand-environment=no --slice=app-agents.slice -- "$@"` (using `--expand-environment=no` so systemd 254+ never expands `$VAR` or `$$` in command arguments) when `systemd-run` and the user systemd manager are reachable, and falls back cleanly to `exec "$@"` otherwise. Supports `--help`, `--check`, and `--`. Interactive desktop sessions and T3 Code itself are never placed inside `app-agents.slice`.
- **Doctor visibility.** `groundwork-doctor` reports `app-agents.slice` and `groundwork-agent-run` status when user systemd config or either artifact is present and `agent_tuning` is not opted out.

### 2. Non-destructive Btrfs `/var/lib/docker` subvolume isolation

- **Safe auto-creation (`scripts/groundwork-agent-host.py`).** When Docker (`/usr/bin/docker` or `/usr/bin/dockerd`) and `/usr/bin/btrfs` are installed and `/var/lib` is on `btrfs` (unless `--without-agent-tuning` is saved):
  - Inspects `/var`, `/var/lib`, and `/var/lib/docker` with component-wise `os.lstat` (failing closed on symlinks).
  - Treats `/var/lib/docker` as already isolated when it is a Btrfs subvolume (`st_ino == 256`) or a distinct mountpoint in `/proc/self/mountinfo`.
  - Auto-creates a nested Btrfs subvolume (`['/usr/bin/btrfs', 'subvolume', 'create', '/var/lib/docker']`, mode `0710` via `O_NOFOLLOW` fd) **only** when `/var/lib/docker` is absent or is an empty plain directory while both `docker.service` and `docker.socket` are inactive (using kernel-atomic `rmdir` so a non-empty directory can never be deleted). Nested Btrfs subvolumes are automatically excluded from Snapper root snapshots without editing `/etc/snapper/configs/root`.
  - **Never** moves, renames, or deletes a populated `/var/lib/docker` directory (and never fails `update-all` for one).
  - Re-invokes privileged helper subcommands (`_write`, `_create_docker_subvol`) via `/usr/bin/python3` when executable rather than `sys.executable`, avoiding running a user-writable `mise`/venv Python interpreter as `root` under `sudo`.
- **Doctor check (`docker_btrfs_report`).** Reports `ok` when `/var/lib/docker` is a Btrfs subvolume or separate mountpoint, and emits a non-blocking `info:` remediation hint when `/var/lib/docker` is a populated plain directory sharing the root Btrfs subvolume with Snapper.

### 3. General 16 KiB ELF64 `aarch64` `PT_LOAD` alignment and external display DDC/CI diagnostics

- **`elf_16k_report` in `scripts/groundwork-doctor.py`.** A bounded, read-only, pure-Python (`struct`) scanner sharing `groundwork-doctor`'s `Deadline` budget:
  - Runs only when `page_size == 16384` (defaulting to `os.sysconf('SC_PAGE_SIZE')`), so 4 KiB-page hosts skip cleanly.
  - Scans regular executable files (`os.lstat`, `O_NOFOLLOW`, never traversing symlinked directories) under `~/.local/bin`, `~/.cargo/bin`, `~/.bun/bin`, and `~/.local/share/mise/installs/*/*/bin`, bounded to 256 binaries and reading only the 64-byte ELF64 header plus at most 64 KiB of program headers.
  - Flags `ELF64` little-endian `EM_AARCH64` (`e_machine == 183`) `ET_EXEC`/`ET_DYN` binaries with any `PT_LOAD` (`p_type == 1`) segment having `0 < p_align < 0x4000` or `((p_vaddr - p_offset) & 0x3fff) != 0`, emitting the affected path and rebuild flags (`-Wl,-z,max-page-size=16384`, `JEMALLOC_SYS_WITH_LG_PAGE=14`).
- **`ddc_i2c_report` in `scripts/groundwork-doctor.py`.** Lightweight bounded read-only scan of `/sys/bus/i2c/devices/i2c-*`: when an Apple DCP / `apple-drm` external display DDC adapter is present, its `/dev/i2c-<N>` node is not user-accessible, and no `*ddc*i2c*.rules` udev rule is installed, emits a non-blocking `info:` hint for `ddcutil` / `uaccess`. Stays silent when no external DDC adapter is present or `uaccess` is active.

## Not done

- No automatic wrapping of interactive shells or IDE processes inside `app-agents.slice`; callers opt in per worker via `groundwork-agent-run -- <command>`.
- No automatic rebuilding or deletion of misaligned user binaries; `groundwork-doctor` only reports them with rebuild flags.
