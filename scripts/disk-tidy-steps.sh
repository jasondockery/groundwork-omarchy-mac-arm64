# shellcheck shell=bash
# Omarchy steps for the shared disk cleanup in core/disk-cleanup (decision 0019).
# core/disk-cleanup/disk-cleanup.sh sources this file; its README has the step API.
# shellcheck disable=SC2034,SC2154,SC2317,SC2329 # The runner calls these and owns dc_*.

DC_TRASH_DIR="$HOME/.local/share/Trash"
DC_TRASH_LAYOUT=freedesktop
DC_LOW_SPACE_HINT="Open Disktree to see what fills the disk: disktree"

dc_adapter_steps() {
  # The exact commands these steps run. The helper refuses anything else.
  dc_allow_command sudo -n paccache -ruk1 --nocolor
  dc_allow_command yay -Sc --aur --noconfirm
  dc_step auto any pacman-versions "Pacman cache"
  dc_step auto tool pacman-uninstalled "Pacman cache for removed packages"
  dc_step auto tool yay-cache "AUR helper cache (yay)"
  dc_step auto tool mise-cache "mise download cache"
  dc_step auto tool npm-cache "npm cache"
  dc_step auto tool pnpm-store "pnpm store"
  dc_step auto tool docker-build-cache "Docker build cache"
  dc_step auto any t3-scratch "T3 scratch"
  dc_step ask tool docker-images "Unused Docker images"
  dc_step ask any trash "Trash"
}

# Act on the npm and pnpm the user works with, not whichever one a wrapper leaves on PATH.
dc_adapter_prepare() {
  dc_prefer_mise_tool npm
  dc_prefer_mise_tool pnpm
}

# update-all holds the update lock for its whole run and stays alive through this
# stage, so it says so. A direct groundwork-disk-tidy takes the same lock itself,
# and never during a question.
dc_adapter_lock_acquire() {
  [[ "${GROUNDWORK_DISK_TIDY_LOCK_HELD:-}" != 1 ]] || return 0
  local state="${XDG_STATE_HOME:-$HOME/.local/state}/groundwork"
  command -v flock >/dev/null 2>&1 || return 1
  mkdir -p "$state" || return 1
  exec 9>>"$state/update.lock" || return 1
  flock -n 9
}

dc_adapter_lock_release() {
  [[ "${GROUNDWORK_DISK_TIDY_LOCK_HELD:-}" != 1 ]] || return 0
  flock -u 9 2>/dev/null || true
  exec 9>&-
}

# ---- Pacman ----------------------------------------------------------------------

# omarchy update runs omarchy-update-pkg-prune, paccache -rk2, and keeps two versions
# as the offline downgrade path. This layer does not repeat or change that.
dc_plan_pacman_versions() {
  DC_PLAN_STATE="elsewhere"
  DC_PLAN_TEXT="omarchy update keeps two versions of each package with paccache -rk2."
}

dc_act_pacman_versions() {
  return 0
}

# Packages no longer installed are not a downgrade path. The newest copy of each
# stays, so a reinstall still works offline.
dc_plan_pacman_uninstalled() {
  local status=0 summary
  if ! command -v paccache >/dev/null 2>&1; then
    DC_PLAN_STATE="nothing"
    DC_PLAN_TEXT="paccache is not installed"
    return 0
  fi
  dc_query "paccache dry run" paccache -duk1 --nocolor || status=$?
  if [[ "$status" -ne 0 ]]; then
    DC_PLAN_TEXT="paccache could not read the cache"
    return 0
  fi
  # paccache's messages may go to either stream, depending on the pacman version.
  if grep -qF 'no candidate packages found' "$dc_output" "$dc_output.err"; then
    DC_PLAN_STATE="nothing"
    DC_PLAN_TEXT="no extra copies of removed packages"
    return 0
  fi
  summary="$(cat "$dc_output" "$dc_output.err" \
    | sed -n 's/.*finished dry run: \([0-9]* candidates\) (disk space saved: \(.*\)).*/\1, \2/p' \
    | tail -n 1 | dc_clean_text)"
  if [[ -z "$summary" ]]; then
    DC_PLAN_TEXT="paccache's dry run could not be read"
    return 0
  fi
  status=0
  dc_sudo_active || status=$?
  if [[ "$status" -ne 0 ]]; then
    DC_PLAN_TEXT="$summary, but clearing them needs administrator permission and cleanup never asks for it. To clear them: sudo paccache -ruk1"
    return 0
  fi
  DC_PLAN_STATE="ready"
  DC_PLAN_TEXT="$summary; the newest copy of each stays."
  DC_PLAN_COMMAND="sudo -n paccache -ruk1"
}

dc_act_pacman_uninstalled() {
  dc_mutate "paccache" sudo -n paccache -ruk1 --nocolor
}

# ---- yay -------------------------------------------------------------------------

# Sets dc_tidy_yay_cache to where yay itself says it builds, since a config or AURDEST
# can move it. Returns nonzero with DC_PLAN_TEXT set when that cannot be read.
dc_yay_cache_dir() {
  local status=0
  dc_query "yay -Pg" yay -Pg || status=$?
  if [[ "$status" -ne 0 ]] || ! command -v jq >/dev/null 2>&1 \
    || ! dc_tidy_yay_cache="$(jq -er '.buildDir | select(type == "string" and startswith("/"))' "$dc_output" 2>/dev/null)"; then
    DC_PLAN_TEXT="yay did not say where it builds"
    return 1
  fi
  case "$dc_tidy_yay_cache" in
    *[[:cntrl:]]*)
      DC_PLAN_TEXT="yay returned an unsafe build path"
      return 1
      ;;
  esac
}

# Returns 0 when yay's build directory has something `yay -Sc --aur` would actually
# clear (a non-git build dir, an uninstalled AUR package dir, or untracked/ignored
# build artifacts inside a git repo). Returns 1 when only metadata/clean repos remain.
dc_yay_cache_has_cleanable() {
  local cache_dir="$1" entry pkg status_out git_rc
  while IFS= read -r -d '' entry; do
    [[ -n "$entry" ]] || continue
    if [[ ! -e "$entry/.git" ]]; then
      return 0
    fi
    pkg="${entry##*/}"
    if command -v pacman >/dev/null 2>&1 && ! pacman -Qq -- "$pkg" >/dev/null 2>&1; then
      return 0
    fi
    if command -v git >/dev/null 2>&1; then
      git_rc=0
      status_out="$(git -C "$entry" status --porcelain --ignored=matching --untracked-files=normal 2>/dev/null)" || git_rc=$?
      if [[ "$git_rc" -eq 0 ]]; then
        if [[ -n "$status_out" ]]; then
          return 0
        fi
        continue
      fi
    fi
    if [[ -n "$(find "$entry" -maxdepth 2 \( -name '*.pkg.tar*' -o -name 'src' -o -name 'pkg' \) -print -quit 2>/dev/null)" ]]; then
      return 0
    fi
  done < <(find "$cache_dir" -mindepth 1 -maxdepth 1 -type d -print0 2>/dev/null)
  return 1
}

# yay -Sc --aur leaves pacman's cache alone, so it needs no administrator permission.
dc_plan_yay_cache() {
  local status=0
  if ! command -v yay >/dev/null 2>&1; then
    DC_PLAN_STATE="nothing"
    DC_PLAN_TEXT="yay is not installed"
    return 0
  fi
  dc_yay_cache_dir || return 0
  if [[ ! -d "$dc_tidy_yay_cache" ]]; then
    DC_PLAN_STATE="nothing"
    DC_PLAN_TEXT="there is no cache yet"
    return 0
  fi
  if dc_path_protected "$dc_tidy_yay_cache"; then
    DC_PLAN_TEXT="its cache is at a protected path: $DC_PROTECT_REASON"
    return 0
  fi
  if ! dc_yay_cache_has_cleanable "$dc_tidy_yay_cache"; then
    DC_PLAN_STATE="nothing"
    DC_PLAN_TEXT="only yay metadata remains; nothing to clear"
    return 0
  fi
  dc_measure_kib "$dc_tidy_yay_cache" || status=$?
  if [[ "$status" -ne 0 ]]; then
    DC_PLAN_TEXT="the cache size could not be measured"
    return 0
  fi
  DC_PLAN_STATE="ready"
  DC_PLAN_TEXT="$(dc_format_kib "$dc_kib"); yay builds again what it needs."
  DC_PLAN_COMMAND="yay -Sc --aur --noconfirm"
}

dc_act_yay_cache() {
  local before="$dc_kib" status=0 after_status=0
  dc_mutate "yay -Sc" yay -Sc --aur --noconfirm || status=$?
  [[ "$status" -eq 0 ]] || return "$status"
  dc_measure_kib "$dc_tidy_yay_cache" || after_status=$?
  if [[ "$after_status" -eq 0 && "$dc_kib" -le "$before" ]]; then
    DC_ACT_TEXT="Freed $(dc_format_kib "$((before - dc_kib))")."
  else
    DC_ACT_TEXT="The size afterwards could not be measured."
  fi
}
