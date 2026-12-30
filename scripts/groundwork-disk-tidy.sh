#!/usr/bin/env bash
# Regular disk cleanup at the end of update-all (decision 0019). The rules live in
# core/disk-cleanup; this calls that helper in place from the pinned core checkout,
# with this layer's steps in scripts/disk-tidy-steps.sh.
set -euo pipefail

usage() {
  cat <<'EOF'
Clear what its tool can rebuild, ask before anything bigger, and report the disk.
update-all runs this last.

Usage:
  groundwork-disk-tidy               clean, ask, then report
  groundwork-disk-tidy --dry-run     show what would be cleared; change nothing
  groundwork-disk-tidy --report-only print only the disk report
  groundwork-disk-tidy -h|--help     show this help

Automatic (nothing is lost; each tool rebuilds what goes):
  Removed packages      sudo -n paccache -ruk1, only while administrator permission
                        is already active; it never asks for a password
  yay cache             yay -Sc --aur --noconfirm
  mise download cache   mise cache clear (download archives only; runtimes stay)
  npm cache             npm cache clean --force on the path it checked, over 3 GiB
  pnpm store            pnpm store prune (unreferenced packages only)
  Docker build cache    docker builder prune, for cache unused for over a week
  T3 scratch            prunes ~/.t3/scratch entries older than 7 days with no
                        dirty/unpushed Git work or open files
  omarchy update keeps two versions of each package with paccache -rk2.

Ask first (shows the size; the default is no; needs a terminal):
  Unused Docker images  docker image prune --all
  Trash                 empties it, keeping any item that holds a Git checkout

Report: free space with a warning under 15%, the 10 biggest folders under ~
and ~/code (plus ~/.cache when >= 5 GiB), read-only AI-agent footprints
(~/.t3/worktrees, ~/.t3/scratch with stale-entry counts, ~/.t3/logs,
~/.claude/projects), and read-only warnings for stray Git checkouts under
~/.cache or $XDG_CACHE_HOME.

Never touched: ~/.t3 (except stale ~/.t3/scratch entries via t3-scratch;
threads, state, settings, logs, and worktrees stay untouched), ~/.aws, ~/.ssh,
~/.config/gh, Docker volumes, any pnpm store (only pnpm store prune), and the
contents of any repo checkout or its .git.

Docker and tool-cache steps stand down, and say why, while test processes run.
Docker is never started, and a remote endpoint or builder is refused. A failed step
is named at the end and does not change update-all's result.
EOF
}

mode_args=()
while (($#)); do
  case "$1" in
    --dry-run | --report-only)
      if [[ "${#mode_args[@]}" -gt 0 ]]; then
        echo "groundwork-disk-tidy: choose either --dry-run or --report-only." >&2
        exit 64
      fi
      mode_args=("$1")
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    -*)
      echo "groundwork-disk-tidy: unknown option: $1" >&2
      echo "Run 'groundwork-disk-tidy --help' for usage." >&2
      exit 64
      ;;
    *)
      echo "groundwork-disk-tidy: unexpected argument: $1 (this command takes no positional arguments)" >&2
      exit 64
      ;;
  esac
  shift
done

if [[ "$(uname -s)" != Linux ]] || ! command -v pacman >/dev/null 2>&1; then
  echo "groundwork-disk-tidy: this layer's cleanup is for Omarchy. Nothing was changed." >&2
  exit 1
fi

scripts="$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
root="${scripts%/*}"
helper="$root/core/disk-cleanup/disk-cleanup.sh"
if [[ ! -r "$helper" ]]; then
  echo "groundwork-disk-tidy: the shared helper is missing: $helper" >&2
  echo "Check it out with: git -C '$root' submodule update --init -- core. Nothing was changed." >&2
  exit 69
fi

if [[ -t 1 || "${GROUNDWORK_DISK_TIDY_LOCK_HELD:-}" == 1 ]]; then
  echo "Scanning cache and folder sizes..."
fi

exec bash "$helper" run --steps "$scripts/disk-tidy-steps.sh" ${mode_args[@]+"${mode_args[@]}"}
