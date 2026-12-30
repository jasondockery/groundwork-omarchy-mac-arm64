#!/bin/bash
# Link the personal Hyprland override into $HOME.
# For any Apple Silicon Omarchy Mac (aarch64). Reads the core/ checkout and
# does not write it. Does not touch SSH, groundwork-mac, or /usr/share/omarchy.
# Git config writes are an includeIf in ~/.config/git/config that enables
# the commit identity guard hooks in owned repositories (decision 0017), and
# one include of the Groundwork-owned grep.threads cap (decision 0001).
set -euo pipefail

usage() {
  echo "Usage: ./install.sh [--with-keyd|--without-keyd] [--with-screen-sharing|--without-screen-sharing] [--with-blip|--without-blip] [--with-local-inference|--without-local-inference] [--with-git-filter-repo|--without-git-filter-repo] [--with-tmp-on-disk|--without-tmp-on-disk] [--with-easyeffects|--without-easyeffects] [--with-tailscale|--without-tailscale] [--with-antigravity|--without-antigravity] [--with-rex|--without-rex] [--with-agent-tuning|--without-agent-tuning] [--migrate-to-omarchy-installers] [--keep-standalone-t3]"
  echo "Caps Lock defaults to Escape on tap and Control while held."
  echo "Saved setup choices are reused; explicit options change those choices."
  echo "--without-keyd leaves any existing keyd configuration and service unchanged."
  echo "--without-screen-sharing leaves any existing desktop-sharing service unchanged."
  echo "--with-blip installs the Blip iMessage client. It is off by default."
  echo "--without-blip leaves any existing Blip install unchanged."
  echo "--with-local-inference installs ollama and ollama-vulkan. It is off by default."
  echo "--without-local-inference records that preference as off. See docs/local-inference.md."
  echo "--with-git-filter-repo installs git-filter-repo for your user with mise, never with sudo. It is off by default."
  echo "--without-git-filter-repo records that preference as off and leaves an installed copy alone. See docs/git-filter-repo.md."
  echo "--with-tmp-on-disk (the default) masks tmp.mount, so /tmp is on the root filesystem after the next reboot."
  echo "--without-tmp-on-disk records that preference as off and leaves an existing mask alone. See docs/decisions/0022-tmp-on-disk.md."
  echo "--with-easyeffects (the default) installs EasyEffects and lsp-plugins-lv2 and enables the user unit groundwork-easyeffects.service for the next desktop login. It does not start EasyEffects during setup."
  echo "--without-easyeffects records that preference as off and leaves an existing install and user unit alone. See docs/decisions/0024-easyeffects-equalizer.md."
  echo "--with-tailscale (the default) finishes Tailscale with Omarchy's service helpers. Once this machine is signed in, that includes the operator, Taildrop receive service, bar plugin, and Admin Console app. Sign-in stays a command you run yourself."
  echo "--without-tailscale records that preference as off and leaves an existing Tailscale install alone. See docs/decisions/0025-tailscale-omarchy-setup.md."
  echo "--with-antigravity (the default) installs the agy CLI and the Antigravity desktop app, checks both for this kernel's pages, and pins T3 Code's Antigravity provider at the pacman-owned agy. It does not launch either app."
  echo "--without-antigravity records that preference as off and leaves an existing install, T3 Code provider entry, and key binding alone. See docs/apps/antigravity.md."
  echo "--with-rex (the default) installs rex via Superlogical's Omarchy-aware installer, runs rex server install when systemd --user is active, installs little-arms from the omarchy repo, and seeds ~/.config/rex/init.lua when absent."
  echo "--without-rex records that preference as off and leaves an existing install, user service, and config alone. See docs/apps/rex.md."
  echo "--with-agent-tuning (the default) applies agent-host sysctl (64 MiB / 256 MiB dirty writeback, vfs_cache_pressure=50), USB BDI 64 MiB cap, external NVMe scheduler=none (leaving Apple ANS2 nvme-apple to omarchy-mac), lazy docker.socket boot activation, default /etc/docker/daemon.json log rotation when absent, and user app-agents.slice / groundwork-agent-run OOM isolation."
  echo "--without-agent-tuning records that preference as off and leaves existing sysctl, udev, Docker, and app-agents.slice files and units alone. See docs/decisions/0027-agent-host-tuning.md and docs/decisions/0028-agent-slice-and-16k-elf-diagnostics.md."
  echo "--migrate-to-omarchy-installers moves apps installed another way to Omarchy's own installer,"
  echo "  even after an earlier no. Without it, setup asks first and updates only report."
  echo "--keep-standalone-t3 points ~/.local/bin/t3 back at the standalone t3 CLI that setup switched"
  echo "  away from on its own, and saves that choice so it is not switched again."
}

with_keyd=1
with_screen_sharing=1
with_blip=0
with_local_inference=0
with_git_filter_repo=0
with_tmp_on_disk=1
with_easyeffects=1
with_tailscale=1
with_antigravity=1
with_rex=1
with_agent_tuning=1
antigravity_bound=0
keyd_choice=""
sharing_choice=""
blip_choice=""
local_inference_choice=""
git_filter_repo_choice=""
tmp_on_disk_choice=""
easyeffects_choice=""
tailscale_choice=""
antigravity_choice=""
rex_choice=""
agent_tuning_choice=""
updating=0
update_plugins=0
migrate_requested=0
keep_standalone_t3=0
for arg in "$@"; do
  case "$arg" in
    --with-keyd | --without-keyd)
      if [[ -n $keyd_choice && $keyd_choice != "$arg" ]]; then
        echo "Choose only one of --with-keyd and --without-keyd." >&2
        exit 1
      fi
      keyd_choice=$arg
      [[ $arg == --with-keyd ]] && with_keyd=1 || with_keyd=0
      ;;
    --help | -h)
      usage
      exit 0
      ;;
    --with-screen-sharing | --without-screen-sharing)
      if [[ -n $sharing_choice && $sharing_choice != "$arg" ]]; then
        echo "Choose only one screen-sharing option." >&2
        exit 64
      fi
      sharing_choice=$arg
      [[ $arg == --with-screen-sharing ]] && with_screen_sharing=1 || with_screen_sharing=0
      ;;
    --with-blip | --without-blip)
      if [[ -n $blip_choice && $blip_choice != "$arg" ]]; then
        echo "Choose only one of --with-blip and --without-blip." >&2
        exit 64
      fi
      blip_choice=$arg
      [[ $arg == --with-blip ]] && with_blip=1 || with_blip=0
      ;;
    --with-local-inference | --without-local-inference)
      if [[ -n $local_inference_choice && $local_inference_choice != "$arg" ]]; then
        echo "Choose only one of --with-local-inference and --without-local-inference." >&2
        exit 64
      fi
      local_inference_choice=$arg
      [[ $arg == --with-local-inference ]] && with_local_inference=1 || with_local_inference=0
      ;;
    --with-git-filter-repo | --without-git-filter-repo)
      if [[ -n $git_filter_repo_choice && $git_filter_repo_choice != "$arg" ]]; then
        echo "Choose only one of --with-git-filter-repo and --without-git-filter-repo." >&2
        exit 64
      fi
      git_filter_repo_choice=$arg
      [[ $arg == --with-git-filter-repo ]] && with_git_filter_repo=1 || with_git_filter_repo=0
      ;;
    --with-tmp-on-disk | --without-tmp-on-disk)
      if [[ -n $tmp_on_disk_choice && $tmp_on_disk_choice != "$arg" ]]; then
        echo "Choose only one of --with-tmp-on-disk and --without-tmp-on-disk." >&2
        exit 64
      fi
      tmp_on_disk_choice=$arg
      [[ $arg == --with-tmp-on-disk ]] && with_tmp_on_disk=1 || with_tmp_on_disk=0
      ;;
    --with-easyeffects | --without-easyeffects)
      if [[ -n $easyeffects_choice && $easyeffects_choice != "$arg" ]]; then
        echo "Choose only one of --with-easyeffects and --without-easyeffects." >&2
        exit 64
      fi
      easyeffects_choice=$arg
      [[ $arg == --with-easyeffects ]] && with_easyeffects=1 || with_easyeffects=0
      ;;
    --with-tailscale | --without-tailscale)
      if [[ -n $tailscale_choice && $tailscale_choice != "$arg" ]]; then
        echo "Choose only one of --with-tailscale and --without-tailscale." >&2
        exit 64
      fi
      tailscale_choice=$arg
      [[ $arg == --with-tailscale ]] && with_tailscale=1 || with_tailscale=0
      ;;
    --with-antigravity | --without-antigravity)
      if [[ -n $antigravity_choice && $antigravity_choice != "$arg" ]]; then
        echo "Choose only one of --with-antigravity and --without-antigravity." >&2
        exit 64
      fi
      antigravity_choice=$arg
      [[ $arg == --with-antigravity ]] && with_antigravity=1 || with_antigravity=0
      ;;
    --with-rex | --without-rex)
      if [[ -n $rex_choice && $rex_choice != "$arg" ]]; then
        echo "Choose only one of --with-rex and --without-rex." >&2
        exit 64
      fi
      rex_choice=$arg
      [[ $arg == --with-rex ]] && with_rex=1 || with_rex=0
      ;;
    --with-agent-tuning | --without-agent-tuning)
      if [[ -n $agent_tuning_choice && $agent_tuning_choice != "$arg" ]]; then
        echo "Choose only one of --with-agent-tuning and --without-agent-tuning." >&2
        exit 64
      fi
      agent_tuning_choice=$arg
      [[ $arg == --with-agent-tuning ]] && with_agent_tuning=1 || with_agent_tuning=0
      ;;
    --update) updating=1 ;;
    --update-plugins) update_plugins=1 ;;
    --migrate-to-omarchy-installers) migrate_requested=1 ;;
    --keep-standalone-t3) keep_standalone_t3=1 ;;
    *)
      echo "Unknown argument: $arg" >&2
      usage >&2
      exit 1
      ;;
  esac
done
if [[ $updating -eq 1 && $migrate_requested -eq 1 ]]; then
  echo "--migrate-to-omarchy-installers is a setup option. Run ./install.sh --migrate-to-omarchy-installers; nothing was changed." >&2
  exit 64
fi
if [[ $keep_standalone_t3 -eq 1 && ( $updating -eq 1 || $migrate_requested -eq 1 ) ]]; then
  echo "--keep-standalone-t3 is a setup option on its own. Run ./install.sh --keep-standalone-t3; nothing was changed." >&2
  exit 64
fi

# GROUNDWORK_TEST_ROOT lets the isolated fixtures relocate system paths. It is
# honoured only together with the harness's GROUNDWORK_TESTING=1.
test_root=""
if [[ -n ${GROUNDWORK_TEST_ROOT:-} ]]; then
  if [[ ${GROUNDWORK_TESTING:-} != 1 ]]; then
    echo "GROUNDWORK_TEST_ROOT is a test-only variable. Unset it and rerun; nothing was changed." >&2
    exit 64
  fi
  test_root=$GROUNDWORK_TEST_ROOT
fi

apply_source_only=0
if [[ ${GROUNDWORK_APPLY_SOURCE_ONLY:-0} -eq 1 && ${GROUNDWORK_TESTING:-0} -eq 1 ]]; then
  apply_source_only=1
fi

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root"
if [[ $apply_source_only -eq 0 ]]; then
  python3 "$root/scripts/groundwork-update.py" verify-lock

  if [[ $(uname -m) != aarch64 ]]; then
    echo "This layer is for Apple Silicon Omarchy (aarch64). This machine is $(uname -m)." >&2
    exit 1
  fi

  if ! command -v omarchy >/dev/null; then
    echo "omarchy is not installed. This layer is for Omarchy Mac." >&2
    exit 1
  fi

  if ! command -v stow >/dev/null; then
    echo "stow is not installed. Install it with: omarchy pkg add stow" >&2
    exit 1
  fi
fi

preference_mode=setup
[[ $updating -eq 0 ]] || preference_mode=update
if [[ $apply_source_only -eq 0 ]]; then
  python3 "$root/scripts/groundwork-update.py" validate "$root"
fi
if [[ $apply_source_only -eq 0 || ${GROUNDWORK_APPLY_SKIP_PREFS:-0} -ne 1 ]]; then
  stored=$(python3 "$root/scripts/groundwork-update.py" preferences "$preference_mode")
else
  stored=""
fi
# Comma-separated migration offers the person declined (decision 0014).
declined_migrations=""
if [[ -n $stored ]]; then
  mapfile -t preferences <<<"$stored"
  [[ -n $keyd_choice ]] || with_keyd=${preferences[0]}
  [[ -n $sharing_choice ]] || with_screen_sharing=${preferences[1]}
  export GROUNDWORK_OBSIDIAN_VAULT="${GROUNDWORK_OBSIDIAN_VAULT:-${preferences[2]}}"
  if [[ -z $blip_choice ]]; then
    case ${preferences[3]-} in
      '') ;;
      0|1) with_blip=${preferences[3]} ;;
      *)
        echo "Saved Blip choice is invalid. Preserve ~/.config/groundwork/omarchy.json and repair it before rerunning." >&2
        exit 1
        ;;
    esac
  fi
  if [[ -z $local_inference_choice ]]; then
    case ${preferences[4]-} in
      '') ;;
      0|1) with_local_inference=${preferences[4]} ;;
      *)
        echo "Saved local inference choice is invalid. Preserve ~/.config/groundwork/omarchy.json and repair it before rerunning." >&2
        exit 1
        ;;
    esac
  fi
  declined_migrations=${preferences[5]-}
  if [[ -z $git_filter_repo_choice ]]; then
    case ${preferences[6]-} in
      '') ;;
      1) with_git_filter_repo=1 ;;
      *)
        echo "Saved git-filter-repo choice is invalid. Preserve ~/.config/groundwork/omarchy.json and repair it before rerunning." >&2
        exit 1
        ;;
    esac
  fi
  # Only an opt-out is saved; no line means on (decision 0022).
  if [[ -z $tmp_on_disk_choice ]]; then
    case ${preferences[7]-} in
      '') ;;
      0) with_tmp_on_disk=0 ;;
      *)
        echo "Saved /tmp on disk choice is invalid. Preserve ~/.config/groundwork/omarchy.json and repair it before rerunning." >&2
        exit 1
        ;;
    esac
  fi
  # Only an opt-out is saved; no line means on (decision 0024).
  if [[ -z $easyeffects_choice ]]; then
    case ${preferences[8]-} in
      '') ;;
      0) with_easyeffects=0 ;;
      *)
        echo "Saved EasyEffects choice is invalid. Preserve ~/.config/groundwork/omarchy.json and repair it before rerunning." >&2
        exit 1
        ;;
    esac
  fi
  # Only an opt-out is saved; no line means on (decision 0025).
  if [[ -z $tailscale_choice ]]; then
    case ${preferences[9]-} in
      '') ;;
      0) with_tailscale=0 ;;
      *)
        echo "Saved Tailscale choice is invalid. Preserve ~/.config/groundwork/omarchy.json and repair it before rerunning." >&2
        exit 1
        ;;
    esac
  fi
  # Only an opt-out is saved; no line means on (issue 162).
  if [[ -z $antigravity_choice ]]; then
    case ${preferences[10]-} in
      '') ;;
      0) with_antigravity=0 ;;
      *)
        echo "Saved Antigravity choice is invalid. Preserve ~/.config/groundwork/omarchy.json and repair it before rerunning." >&2
        exit 1
        ;;
    esac
  fi
  # Only an opt-out is saved; no line means on (issue 164).
  if [[ -z $rex_choice ]]; then
    case ${preferences[11]-} in
      '') ;;
      0) with_rex=0 ;;
      *)
        echo "Saved Rex choice is invalid. Preserve ~/.config/groundwork/omarchy.json and repair it before rerunning." >&2
        exit 1
        ;;
    esac
  fi
  # Only an opt-out is saved; no line means on (decision 0027).
  if [[ -z $agent_tuning_choice ]]; then
    case ${preferences[12]-} in
      '') ;;
      0) with_agent_tuning=0 ;;
      *)
        echo "Saved agent-host tuning choice is invalid. Preserve ~/.config/groundwork/omarchy.json and repair it before rerunning." >&2
        exit 1
        ;;
    esac
  fi
fi

# An updater installed before the Brave spec fast-forwards and then runs this
# script. That copy does not check out submodules, and register_choices (which
# replaces it) is below this check. Check out core first when the spec is missing.
if [[ ! -f "$root/core/browser/brave.json" || -L "$root/core/browser/brave.json" ]]; then
  PATH="/usr/bin:/bin${PATH:+:$PATH}" git --no-optional-locks -C "$root" submodule update --init -- core
fi

# Fail before installing packages or moving files when the checkout is incomplete.
# The Bitwarden extension id and Brave policies are read from core, not a copy here.
[[ -f "$root/keyd/default.conf" && -f "$root/packages/hypr/.config/hypr/input.lua" && -f "$root/packages/hypr/.config/hypr/passthrough.lua" && -f "$root/scripts/seed-obsidian.py" && -f "$root/scripts/groundwork-screen-share.py" && -f "$root/scripts/groundwork-syncthing.py" && -f "$root/scripts/omarchy-plugins.py" && -f "$root/scripts/groundwork-node-pin.py" && -f "$root/scripts/groundwork-commit-guard.py" && -f "$root/scripts/groundwork-git-credential.py" && -f "$root/scripts/groundwork-grep-threads.py" && -f "$root/scripts/groundwork-tmp.py" && -f "$root/scripts/groundwork-storage.py" && -f "$root/scripts/groundwork-agent-host.py" && -f "$root/scripts/groundwork-agent-run" && -f "$root/scripts/groundwork-antigravity.py" && -f "$root/scripts/groundwork-rex.py" && -f "$root/config/plocate-updatedb.service.d.conf" && -f "$root/config/groundwork-easyeffects.service" && -f "$root/config/groundwork-antigravity.lua" && -f "$root/config/rex-init.lua" && -f "$root/config/99-zzz-groundwork-agent-host.conf" && -f "$root/config/99-groundwork-usb-bdi.rules" && -f "$root/config/70-groundwork-nvme-scheduler.rules" && -f "$root/config/app-agents.slice" && -f "$root/core/browser/brave.json" && ! -L "$root/core/browser/brave.json" ]] || {
  echo "The checkout is incomplete: keyd config, Hyprland input override, Hyprland passthrough override, Obsidian helper, Syncthing helper, plugin helper, Node pin helper, commit guard helper, git credential helper, grep threads helper, temp storage helper, storage helper, agent-host helper, agent-run wrapper, Antigravity helper, Rex helper, plocate drop-in, EasyEffects unit, Antigravity binding, Rex default config, agent-host configs, app-agents.slice, or Brave spec is missing." >&2
  exit 1
}

# Ask once, before the first install or privileged write. The timestamp is
# refreshed until this script exits so Tailscale, the browser extension, and
# keyd do not each stop for a password. Nothing is installed if this fails.
bun_preview_dir=""
sudo_keepalive_pid=""
brave_render_temps=()
stop_sudo_keepalive() {
  if [[ -n "${sudo_keepalive_pid}" ]]; then
    kill "$sudo_keepalive_pid" 2>/dev/null || true
    wait "$sudo_keepalive_pid" 2>/dev/null || true
    sudo_keepalive_pid=""
  fi
}
cleanup() {
  stop_sudo_keepalive
  if [[ -n ${bun_preview_dir} ]]; then
    rm -rf -- "$bun_preview_dir"
    bun_preview_dir=""
  fi
  if [[ ${#brave_render_temps[@]} -gt 0 ]]; then
    rm -f -- "${brave_render_temps[@]}"
    brave_render_temps=()
  fi
}
prepare_brave_render_sources() {
  extension_id=$(python3 "$root/scripts/groundwork-update.py" brave-extension-id)
  bitwarden_extension=${extension_id}.json
  extension_source=$(mktemp)
  brave_policy_source=$(mktemp)
  brave_render_temps=("$extension_source" "$brave_policy_source")
  python3 "$root/scripts/groundwork-update.py" render-brave-extension >"$extension_source"
  python3 "$root/scripts/groundwork-update.py" render-brave-policy >"$brave_policy_source"
}
if [[ $apply_source_only -eq 0 ]]; then
  trap cleanup EXIT
  prepare_brave_render_sources
fi

# Each privileged step has a check that needs no sudo. A routine update uses
# them to ask for administrator permission only when something must change.
chromium_dir=$test_root/usr/share/chromium
keyd_config=$test_root/etc/keyd/default.conf
extension_dir=$chromium_dir/extensions
screen_share_rule=(allow in on tailscale0 to any port 5900 proto tcp comment 'Groundwork screen sharing')
screen_share_rule_marker="${XDG_STATE_HOME:-$HOME/.local/state}/groundwork/ufw-screen-share-rule"
service_ready() {
  systemctl is-enabled --quiet "$1" 2>/dev/null && systemctl is-active --quiet "$1" 2>/dev/null
}
# Tailscale (decision 0025). Omarchy's installed-helper reports the daemon.
# The operator, Taildrop receive service, bar plugin, and Admin Console app
# are the rest of omarchy-install-service-tailscale. Setup never runs
# `tailscale up`. Status and prefs are read only to choose the next step;
# nothing from them is stored.
tailscale_login_command='sudo tailscale up --accept-routes --timeout=5m'
tailscale_admin_url='https://login.tailscale.com/admin/machines'
tailscale_admin_icon='https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/tailscale-light.png'
tailscale_signed_in() {
  local status_json
  status_json=$(timeout --kill-after=2s 15 tailscale status --json 2>/dev/null) || return 1
  printf '%s' "$status_json" | python3 -c 'import json,sys
try:
    data=json.loads(sys.stdin.read())
except json.JSONDecodeError:
    raise SystemExit(1)
raise SystemExit(0 if isinstance(data, dict) and data.get("BackendState")=="Running" else 1)'
}
tailscale_operator_current() {
  local prefs
  [[ -n ${USER:-} ]] || return 1
  prefs=$(timeout --kill-after=2s 15 tailscale debug prefs 2>/dev/null) || return 1
  printf '%s' "$prefs" | python3 -c 'import json,os,sys
try:
    data=json.loads(sys.stdin.read())
except json.JSONDecodeError:
    raise SystemExit(1)
operator=data.get("OperatorUser") if isinstance(data, dict) else None
raise SystemExit(0 if isinstance(operator, str) and operator==os.environ.get("USER") else 1)'
}
tailscale_receive_current() {
  systemctl --user is-enabled --quiet omarchy-tailscale-receive.service &&
    systemctl --user is-active --quiet omarchy-tailscale-receive.service
}
tailscale_plugin_enabled() {
  local listed
  listed=$(omarchy-plugin-list --json 2>/dev/null) || return 1
  printf '%s' "$listed" | python3 -c 'import json,sys
try:
    data=json.loads(sys.stdin.read())
except json.JSONDecodeError:
    raise SystemExit(1)
ok=isinstance(data, list) and any(isinstance(item, dict) and item.get("id")=="omarchy.tailscale" and item.get("enabled") is True for item in data)
raise SystemExit(0 if ok else 1)'
}
tailscale_admin_desktop() {
  printf '%s\n' "${XDG_DATA_HOME:-$HOME/.local/share}/applications/Tailscale.desktop"
}
tailscale_admin_app_current() {
  local desktop
  desktop=$(tailscale_admin_desktop)
  if [[ -L $desktop || ! -f $desktop ]]; then
    return 1
  fi
  python3 -c 'import pathlib,sys
text=pathlib.Path(sys.argv[1]).read_text(errors="replace")
raise SystemExit(0 if sys.argv[2] in text else 1)' "$desktop" "$tailscale_admin_url"
}
tailscale_status_helper() {
  if command -v omarchy-runs-tailscale >/dev/null; then
    printf '%s\n' omarchy-runs-tailscale
  elif command -v omarchy-installed-service-tailscale >/dev/null; then
    printf '%s\n' omarchy-installed-service-tailscale
  else
    return 1
  fi
}
tailscale_login_needed() {
  echo "Complete tailnet sign-in with: $tailscale_login_command"
  echo "Run that command on this machine when you can sign in. Then rerun groundwork-update to set the operator and enable Taildrop, the bar plugin, and the Admin Console app."
}
install_tailscale() {
  local helper helper_status=0 installed=0 desktop
  if ! helper=$(tailscale_status_helper); then
    echo "Neither omarchy-runs-tailscale nor omarchy-installed-service-tailscale is on PATH. Update Omarchy, then rerun ./install.sh. Tailscale was left unchanged." >&2
    exit 1
  fi
  timeout --kill-after=2s 15 "$helper" >/dev/null 2>&1 || helper_status=$?
  if [[ $helper_status -eq 124 ]]; then
    echo "Omarchy's Tailscale check did not finish within 15 seconds, so setup left Tailscale unchanged." >&2
    tailscale_login_needed
    return 0
  fi
  if [[ $helper_status -eq 0 ]]; then
    installed=1
  fi
  if [[ $installed -eq 0 ]]; then
    omarchy-pkg-add tailscale
    if ! command -v tailscale >/dev/null; then
      echo "tailscale is still unavailable after omarchy-pkg-add. Update Omarchy and its package feed, resolve the package error, then rerun ./install.sh." >&2
      exit 1
    fi
    sudo systemctl enable --now tailscaled.service
  fi
  if ! tailscale_signed_in; then
    tailscale_login_needed
    return 0
  fi
  if [[ -z ${USER:-} ]]; then
    echo "USER is unset, so the Tailscale operator was left unchanged. Rerun from a login session." >&2
  elif ! tailscale_operator_current; then
    sudo tailscale set --operator="$USER"
    echo "Tailscale operator is the current user."
  fi
  if ! tailscale_receive_current; then
    if systemctl --user enable --now omarchy-tailscale-receive.service; then
      echo "Taildrop receive is enabled. Files land in ~/Downloads."
    else
      echo "Taildrop receive was not enabled. When the user service manager is available, run: systemctl --user enable --now omarchy-tailscale-receive.service" >&2
    fi
  fi
  if ! tailscale_plugin_enabled; then
    if omarchy-plugin-enable omarchy.tailscale; then
      echo "The Tailscale bar plugin is enabled."
    else
      echo "The Tailscale bar plugin was not enabled. Run: omarchy-plugin-enable omarchy.tailscale" >&2
    fi
  fi
  desktop=$(tailscale_admin_desktop)
  if [[ -L $desktop ]]; then
    echo "Leaving $desktop alone because it is a symlink. The Tailscale Admin Console app was not replaced." >&2
  elif ! tailscale_admin_app_current; then
    if omarchy-webapp-install "Tailscale" "$tailscale_admin_url" "$tailscale_admin_icon"; then
      echo "The Tailscale Admin Console app is installed."
    else
      echo "The Tailscale Admin Console app was not installed. Run: omarchy-webapp-install \"Tailscale\" \"$tailscale_admin_url\" \"$tailscale_admin_icon\"" >&2
    fi
  fi
}
chromium_extension_current() {
  [[ $(stat -c %a "$chromium_dir" 2>/dev/null) == 755 && $(stat -c %a "$extension_dir" 2>/dev/null) == 755 ]] &&
    cmp -s "$extension_source" "$extension_dir/$bitwarden_extension" &&
    [[ $(stat -c %a "$extension_dir/$bitwarden_extension" 2>/dev/null) == 644 ]]
}
# ufw cannot list rules without root, so remember the rule this layer added.
screen_share_rule_current() {
  [[ ! -L $screen_share_rule_marker && -f $screen_share_rule_marker &&
    $(<"$screen_share_rule_marker") == "${screen_share_rule[*]}" ]]
}
keyd_current() {
  cmp -s "$root/keyd/default.conf" "$keyd_config" && service_ready keyd
}
# The desktop ICD is installed by Omarchy (vulkan-aurora provides vulkan-asahi).
# A symlink is refused so a private ICD cannot satisfy this check.
honeykrisp_icd_present() {
  local icd
  for icd in "$test_root"/usr/share/vulkan/icd.d/*asahi*.json; do
    [[ -f $icd && ! -L $icd ]] && return 0
  done
  return 1
}
# Omarchy's Install > Service > Bitwarden adds the bitwarden package. The
# aarch64 feed first had it on 2026-10-28; before that only the Flatpak worked.
# pacman -Si reads the local sync database and needs no sudo. Present is exit
# 0. Absent is stderr "was not found" without "does not exist", the same split
# as pacman_si in omarchy-feed-watch.py. Any other failure is unknown, and an
# unknown query does not install the user Flatpak. A version that already
# failed setup's checks on this kernel counts as unavailable, so it is not
# retried, offered, or asked sudo for until the feed has another version.
# The user Flatpak is installed only when the query proves the feed has no
# bitwarden package. LC_ALL=C matches the updater. A translated Version label
# is not the signal, so it cannot hide a package.
bitwarden_flatpak=com.bitwarden.desktop
bitwarden_feed_state() {
  local status stderr
  if ! command -v pacman >/dev/null 2>&1; then
    printf '%s\n' unknown
    return 0
  fi
  status=0
  stderr=$(LC_ALL=C pacman -Si bitwarden 2>&1 >/dev/null) || status=$?
  if [[ $status -eq 0 ]]; then
    printf '%s\n' present
  elif [[ $stderr == *'was not found'* && $stderr != *'does not exist'* ]]; then
    printf '%s\n' absent
  else
    printf '%s\n' unknown
  fi
}
bitwarden_in_feed() {
  [[ $(bitwarden_feed_state) == present ]]
}
bitwarden_feed_absent() {
  [[ $(bitwarden_feed_state) == absent ]]
}
bitwarden_native_available() {
  bitwarden_in_feed &&
    ! python3 "$root/scripts/groundwork-update.py" bitwarden-rejected
}
bitwarden_flatpak_installed() {
  command -v flatpak >/dev/null && flatpak --user info "$bitwarden_flatpak" >/dev/null 2>&1
}
# Omarchy's bitwarden package installs /usr/bin/bitwarden-desktop; also accept
# a bitwarden command if a package build provides one.
bitwarden_command_present() {
  command -v bitwarden-desktop >/dev/null || command -v bitwarden >/dev/null
}
# The Bitwarden desktop command on PATH must be the package's own file. A user
# wrapper, for example one that runs the Flatpak, does not count as the native app.
bitwarden_package_command() {
  local name executable owner
  for name in bitwarden-desktop bitwarden; do
    if executable=$(command -v "$name"); then
      owner=$(pacman -Qoq "$executable" 2>/dev/null) || continue
      [[ $owner == bitwarden ]] && return 0
    fi
  done
  return 1
}
# Print the first Bitwarden desktop command on PATH that Omarchy's bitwarden
# package does not own.
bitwarden_foreign_command() {
  local name executable owner
  for name in bitwarden-desktop bitwarden; do
    if executable=$(command -v "$name"); then
      owner=$(pacman -Qoq "$executable" 2>/dev/null) || owner=""
      if [[ $owner != bitwarden ]]; then
        printf '%s\n' "$executable"
        return 0
      fi
    fi
  done
  return 1
}
local_inference_ready() {
  local vulkan_dir=$test_root/usr/lib/ollama/vulkan
  command -v ollama >/dev/null || return 1
  command -v vulkaninfo >/dev/null || return 1
  [[ -d $vulkan_dir ]] || return 1
  compgen -G "$vulkan_dir/*" >/dev/null
}
# Lingering lets the user service start at boot without a graphical login. Only
# a machine with no system battery (a desktop such as the Mac mini) is the
# always-on peer; a MacBook (the Asahi SMC registers macsmc-battery) starts Syncthing at
# login like every other machine.
syncthing_user=$(id -un)
syncthing_always_on() {
  local supply
  for supply in "$test_root"/sys/class/power_supply/*; do
    [[ -r $supply/type && $(<"$supply/type") == Battery ]] || continue
    # A Bluetooth keyboard or mouse is a Battery with device scope, not this machine's.
    [[ -r $supply/scope && $(<"$supply/scope") == Device ]] && continue
    return 1
  done
  return 0
}
syncthing_linger_enabled() {
  [[ -e $test_root/var/lib/systemd/linger/$syncthing_user ]]
}
syncthing_linger_needed() {
  syncthing_always_on && ! syncthing_linger_enabled
}
# /tmp on disk (decision 0022). systemd's tmp.mount puts /tmp in RAM, capped at
# half of it, on machines whose only swap is zram. Masking it leaves /tmp a
# directory on the root filesystem from the next boot. systemctl reads the mask
# without sudo. An /etc/fstab line for /tmp would defeat the mask, so this
# layer never writes one, and it does not mask while one exists. A unit file
# of its own at /etc/systemd/system/tmp.mount (systemctl edit --full) makes
# systemctl mask fail, so that is reported and not masked either.
tmp_mount_masked() {
  [[ $(systemctl is-enabled tmp.mount 2>/dev/null || true) == masked ]]
}
# Exit 0 (a conflict) on an fstab /tmp line, and on any error reading fstab.
tmp_fstab_conflict() {
  local status=0
  python3 "$root/scripts/groundwork-tmp.py" fstab-tmp >/dev/null || status=$?
  [[ $status -ne 1 ]]
}
# Exit 0 (a conflict) on a custom tmp.mount unit, and on any error checking it.
tmp_unit_conflict() {
  local status=0
  python3 "$root/scripts/groundwork-tmp.py" tmp-unit >/dev/null || status=$?
  [[ $status -ne 1 ]]
}
tmp_mask_needed() {
  [[ $with_tmp_on_disk -eq 1 ]] && ! tmp_mount_masked && ! tmp_fstab_conflict && ! tmp_unit_conflict
}
# EasyEffects (decision 0024). lsp-plugins-lv2 has no command; the equalizer
# lives as LV2 bundles under /usr/lib/lv2 whose names contain "lsp".
# The installed unit name is ours. easyeffects.service is never read or written.
easyeffects_unit_name=groundwork-easyeffects.service
easyeffects_unit_src=$root/config/groundwork-easyeffects.service
easyeffects_unit_dir=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
easyeffects_unit=$easyeffects_unit_dir/$easyeffects_unit_name
easyeffects_ownership_marker='# Groundwork EasyEffects (decision 0024)'
easyeffects_enable_marker=${XDG_STATE_HOME:-$HOME/.local/state}/groundwork/easyeffects-enable-needed
# Previous revisions recorded a failed restart under this name. Clear it once
# enable succeeds so a pending restart still finishes as an enable.
easyeffects_legacy_restart_marker=${XDG_STATE_HOME:-$HOME/.local/state}/groundwork/easyeffects-restart-needed
easyeffects_plugins_present() {
  local dir="$test_root/usr/lib/lv2"
  [[ -d "$dir" ]] && compgen -G "$dir/*lsp*" >/dev/null
}
# Remmina VNC client (issue #173). libvncserver has no command; it provides
# /usr/lib/libvncclient.so* so Remmina's VNC plugin can load.
remmina_vnc_lib_present() {
  local dir="$test_root/usr/lib"
  [[ -d "$dir" ]] && compgen -G "$dir/libvncclient.so*" >/dev/null
}
easyeffects_unit_current() {
  [[ -f $easyeffects_unit && ! -L $easyeffects_unit ]] && cmp -s "$easyeffects_unit_src" "$easyeffects_unit"
}
easyeffects_unit_owned() {
  local line
  [[ -f $easyeffects_unit && ! -L $easyeffects_unit ]] || return 1
  while IFS= read -r line || [[ -n ${line-} ]]; do
    if [[ $line == "$easyeffects_ownership_marker" ]]; then
      return 0
    fi
  done < "$easyeffects_unit"
  return 1
}
easyeffects_refuse_whitespace_path() {
  local found
  found=$(command -v easyeffects || true)
  if [[ -z $found ]]; then
    echo "easyeffects is not on PATH. Install it with: omarchy pkg add easyeffects" >&2
    exit 1
  fi
  # Fail closed before writing or enabling the unit. The command that would
  # run is this path, and a path with whitespace is not accepted.
  if [[ $found == *[[:space:]]* ]]; then
    echo "Refusing to enable EasyEffects: the executable path contains whitespace: $found" >&2
    echo "Put easyeffects on PATH at a path without spaces, then rerun ./install.sh." >&2
    exit 1
  fi
}
easyeffects_mark_enable_needed() {
  python3 "$root/scripts/groundwork-update.py" marker write easyeffects-enable-needed pending || true
}
easyeffects_clear_enable_needed() {
  if [[ -e $easyeffects_enable_marker || -L $easyeffects_enable_marker ]]; then
    python3 "$root/scripts/groundwork-update.py" marker remove easyeffects-enable-needed || true
  fi
  if [[ -e $easyeffects_legacy_restart_marker || -L $easyeffects_legacy_restart_marker ]]; then
    python3 "$root/scripts/groundwork-update.py" marker remove easyeffects-restart-needed || true
  fi
}
# Brave (decision 0015). Install with Omarchy's browser installer, then keep it
# only when its ELF files and a short launch work on this kernel. Chromium stays.
# A Flatpak or another brave command is offered later and is not replaced here.
brave_flatpak=com.brave.Browser
brave_added=0
brave_usable=0
# 1 when this run is the first to see a brave-bin pass both checks on this
# page size. Only then does Groundwork make Brave the default by itself.
brave_first_acceptance=0
brave_installer_supports_result=
brave_policy_root=$test_root/etc/brave
brave_policy_dir=$brave_policy_root/policies/managed
brave_policy_file=$brave_policy_dir/groundwork.json
brave_installer_supports() {
  if [[ -n $brave_installer_supports_result ]]; then
    return "$brave_installer_supports_result"
  fi
  local usage result=1
  if command -v omarchy-install-browser >/dev/null; then
    usage=$(omarchy-install-browser 2>&1 || true)
    [[ $usage == *'|brave|'* ]] && result=0
  fi
  brave_installer_supports_result=$result
  return "$result"
}
brave_flatpak_installed() {
  command -v flatpak >/dev/null && flatpak --user info "$brave_flatpak" >/dev/null 2>&1
}
brave_package_command() {
  local executable owner
  executable=$(command -v brave 2>/dev/null) || return 1
  command -v pacman >/dev/null || return 1
  owner=$(pacman -Qoq "$executable" 2>/dev/null) || return 1
  [[ $owner == brave-bin ]]
}
brave_page_kib() {
  local page
  page=$(getconf PAGESIZE 2>/dev/null || true)
  if [[ ! $page =~ ^[0-9]+$ || $page -lt 1 ]]; then
    echo unknown
    return 0
  fi
  echo $((page / 1024))
}
# Exit 0 when the version is listed, 1 when it is not. Any other status is a
# damaged brave-rejected or brave-accepted file: stop before installing Brave.
brave_remembered() {
  local status=0
  python3 "$root/scripts/groundwork-update.py" "$1" || status=$?
  if [[ $status -ne 0 && $status -ne 1 ]]; then
    exit "$status"
  fi
  return "$status"
}
brave_root_owned() {
  [[ $(stat -c '%U:%G' "$1" 2>/dev/null) == root:root ]]
}
brave_policy_current() {
  local dir
  for dir in "$brave_policy_root" "$brave_policy_root/policies" "$brave_policy_dir"; do
    [[ -d $dir && ! -L $dir && $(stat -c %a "$dir" 2>/dev/null) == 755 ]] || return 1
    brave_root_owned "$dir" || return 1
  done
  [[ -f $brave_policy_file && ! -L $brave_policy_file && $(stat -c %a "$brave_policy_file" 2>/dev/null) == 644 ]] || return 1
  brave_root_owned "$brave_policy_file" || return 1
  cmp -s "$brave_policy_source" "$brave_policy_file"
}
brave_changes_needed() {
  brave_installer_supports || return 1
  if ! brave_package_command; then
    # Someone else's Brave is an offer, not an install, and needs no sudo.
    if brave_flatpak_installed || command -v brave >/dev/null 2>&1; then
      brave_remembered brave-rejected || true
      brave_remembered brave-accepted || true
      return 1
    fi
    if brave_remembered brave-rejected; then
      return 1
    fi
    brave_remembered brave-accepted || true
    return 0
  fi
  # An installed brave-bin needs sudo only to repair policy. A launch retry does not.
  brave_remembered brave-rejected || true
  brave_remembered brave-accepted || true
  brave_policy_current && return 1
  return 0
}
# The default browser as Omarchy names it (brave, chromium, chrome, ...), or nothing.
# `omarchy default browser` runs omarchy-default-browser.
brave_current_default() {
  command -v omarchy-default-browser >/dev/null 2>&1 || return 0
  omarchy default browser 2>/dev/null || true
}
# Omarchy 4.6 fresh installs ship Google Chrome (default "chrome") instead of
# Chromium; upgraded installs keep Chromium.
is_omarchy_base_browser() {
  case "${1:-}" in
    chromium|chrome|google-chrome) return 0 ;;
    *) return 1 ;;
  esac
}
omarchy_base_browser_id() {
  local current
  current=$(brave_current_default)
  if [[ $current == chrome || $current == google-chrome ]]; then
    echo chrome
  elif ! command -v chromium >/dev/null 2>&1 &&
    (command -v google-chrome-stable >/dev/null 2>&1 || command -v google-chrome >/dev/null 2>&1); then
    echo chrome
  else
    echo chromium
  fi
}
omarchy_base_browser_name() {
  if [[ $(omarchy_base_browser_id) == chrome ]]; then
    echo "Google Chrome"
  else
    echo "Chromium"
  fi
}
# Say what the default actually is. A later brave-bin that fails its checks
# stays installed when this run did not add it, and the default stays Brave.
brave_default_sentence() {
  local base_id base_name
  base_id=$(omarchy_base_browser_id)
  base_name=$(omarchy_base_browser_name)
  if [[ $(brave_current_default) == brave ]]; then
    echo "Brave stays the default. To put $base_name back, run omarchy default browser $base_id."
  else
    echo "$base_name stays the default."
  fi
}
brave_fail() {
  local remember=$1
  local reason=$2
  # A timeout or other non-signal launch failure is retried next run, so the
  # package this run added stays. Alignment and a signal crash are remembered
  # and, only then, removed when this run added them. Pass 1 as the third
  # argument to remove without remembering (a copy this run added that is
  # already rejected, or that never put brave-bin's command on PATH).
  # Everything this run did about it is said in one line, after the removal.
  local remove=${3:-$remember}
  local version message=$reason
  brave_usable=0
  if [[ $remember -eq 1 ]]; then
    if version=$(python3 "$root/scripts/groundwork-update.py" reject-brave); then
      message+=" Remembered brave-bin $version as unusable on this kernel. Setup will not try that version again."
    fi
  fi
  if [[ $remove -eq 1 && $brave_added -eq 1 ]]; then
    if omarchy-remove-browser brave; then
      message+=" Removed the Brave browser this run had added."
    else
      message+=" Could not remove the Brave browser this run added. Remove it with: omarchy-remove-browser brave"
    fi
    hash -r
    brave_added=0
  fi
  echo "$message $(brave_default_sentence)" >&2
}
assess_brave() {
  local launch_status launch_reason align_reason
  if brave_remembered brave-rejected; then
    brave_fail 0 "This brave-bin version already failed on this $(brave_page_kib) KiB-page kernel, so it was not tried again." 1
    return 0
  fi
  if brave_remembered brave-accepted; then
    brave_usable=1
    return 0
  fi
  align_reason=$(python3 "$root/scripts/groundwork-update.py" check-package-alignment brave-bin 2>&1) || {
    brave_fail 1 "$align_reason"
    return 0
  }
  launch_status=0
  echo "Checking that Brave starts: a Brave window with a throwaway profile opens for a few seconds and closes by itself."
  launch_reason=$(python3 "$root/scripts/groundwork-update.py" check-brave-launch "$(command -v brave)" 2>&1) || launch_status=$?
  if [[ $launch_status -eq 0 ]]; then
    # A first acceptance is recorded only after the default step below, so a
    # run stopped in between checks again and still makes the one switch.
    if brave_remembered brave-accepted-any; then
      python3 "$root/scripts/groundwork-update.py" accept-brave >/dev/null
    else
      brave_first_acceptance=1
    fi
    brave_usable=1
    return 0
  fi
  # 1 is a remembered Brave crash. 2 is a retryable launch result. Anything
  # above 128 is this process being cancelled (Ctrl+C is 130); stop setup.
  if [[ $launch_status -gt 128 ]]; then
    exit "$launch_status"
  fi
  if [[ $launch_status -eq 1 ]]; then
    brave_fail 1 "$launch_reason"
  else
    brave_fail 0 "${launch_reason:-Brave did not finish its launch check on this $(brave_page_kib) KiB-page kernel.}"
  fi
}
# omarchy-install-browser ends with a blank line and "Brave browser installed.
# Make it the default via Setup > Defaults > Browser." Groundwork checks Brave
# next and then sets or keeps the default itself, saying which, so those two
# lines are dropped. Every other line passes through unchanged.
brave_install_announcement='Brave browser installed. Make it the default via Setup > Defaults > Browser.'
run_brave_installer() {
  local line blank=0 status
  omarchy-install-browser brave | while IFS= read -r line || [[ -n $line ]]; do
    if [[ -z $line ]]; then
      ((blank == 0)) || echo
      blank=1
      continue
    fi
    if [[ $line == "$brave_install_announcement" ]]; then
      blank=0
      continue
    fi
    ((blank == 0)) || echo
    blank=0
    printf '%s\n' "$line"
  done
  status=${PIPESTATUS[0]}
  return "$status"
}
add_and_assess_brave() {
  if ! run_brave_installer; then
    echo "omarchy-install-browser brave failed, so $(omarchy_base_browser_name) stays the default." >&2
    brave_usable=0
    return 1
  fi
  brave_added=1
  hash -r
  if ! brave_package_command; then
    brave_fail 0 "omarchy-install-browser brave did not put the brave-bin command first on PATH." 1
    return 1
  fi
  assess_brave
  [[ $brave_usable -eq 1 ]]
}
install_missing_brave() {
  brave_installer_supports || return 0
  if brave_package_command; then
    assess_brave
    return 0
  fi
  if brave_flatpak_installed || command -v brave >/dev/null 2>&1; then
    return 0
  fi
  if brave_remembered brave-rejected; then
    echo "The brave-bin version available here already failed on this $(brave_page_kib) KiB-page kernel, so it was not installed again. $(brave_default_sentence)" >&2
    return 0
  fi
  brave_remembered brave-accepted || true
  add_and_assess_brave || true
}
write_brave_policy() {
  local dir=$brave_policy_root
  local policies=$dir/policies
  local managed=$brave_policy_dir
  local dest=$brave_policy_file
  if [[ -L $dir || -L $policies || -L $managed || -L $dest ]]; then
    echo "Refusing to write Brave policy through a symlink under /etc/brave. Nothing there was changed." >&2
    exit 1
  fi
  if [[ -e $dest && ! -f $dest ]]; then
    echo "Refusing to replace /etc/brave/policies/managed/groundwork.json because it is not a regular file." >&2
    exit 1
  fi
  sudo install -d -m 0755 -o root -g root "$dir" "$policies" "$managed"
  if ! sudo cmp -s "$brave_policy_source" "$dest"; then
    sudo install -o root -g root -m 0644 -T "$brave_policy_source" "$dest"
  else
    # install -d fixes the directories. A byte-identical file still needs root:root
    # so browser_policy_purge_dir does not delete it, and 0644 when the mode drifted.
    if ! brave_root_owned "$dir" || ! brave_root_owned "$policies" || ! brave_root_owned "$managed" || ! brave_root_owned "$dest"; then
      sudo chown root:root "$dir" "$policies" "$managed" "$dest"
    fi
    if [[ $(stat -c %a "$dest" 2>/dev/null) != 644 ]]; then
      sudo chmod 644 "$dest"
    fi
  fi
}
publish_brave_policy() {
  brave_package_command || return 0
  if brave_policy_current; then
    return 0
  fi
  write_brave_policy
}
# T3 Code (decision 0020). Omarchy's omarchy-install-ai-t3-code owns the app,
# its desktop entry, and the ~/.local/bin/t3 link to the app's bundled CLI.
# The standalone bun CLI from t3.codes/install.sh is retired: an existing one
# is offered a move (t3-cli). The one exception, a switch made without asking,
# is decision 0020's and is guarded by auto_switch_t3_cli below.
t3_home=${T3CODE_HOME:-$HOME/.t3}
t3_appimage=$HOME/.local/share/t3code/T3-Code.AppImage
t3_link=$HOME/.local/bin/t3
t3_app_cli=$t3_home/bin/t3
t3_switch_marker=${XDG_STATE_HOME:-$HOME/.local/state}/groundwork/t3-cli-switched
t3_problem=""
# 0 when ~/.local/bin/t3 is the bun CLI's link into ~/.t3/runtime/versions.
t3_cli_installed() {
  local target
  [[ -L $t3_link ]] || return 1
  target=$(readlink "$t3_link") || return 1
  [[ $target == "$t3_home/runtime/versions/"* ]]
}
# A new install: no app, and no bun CLI that the offer below would move.
t3_install_needed() {
  [[ ! -e $t3_appimage ]] && ! t3_cli_installed
}
privileged_changes_needed() {
  local executable
  # Missing tools are installed through omarchy pkg add or Omarchy's installers.
  # readelf (binutils) is what update-all uses to check T3 Code builds.
  # lsof is a default host tool (decision 0021). shellcheck and the optional
  # provider CLIs (claude, codex, opencode, grok) are not listed: they are
  # optional and never the reason for a sudo prompt (install_shellcheck,
  # install_provider_cli).
  for executable in cursor herdr syncthing obsidian bw readelf lsof; do
    command -v "$executable" >/dev/null || return 0
  done
  # Remmina VNC client and its libvncserver backend (issue #173).
  command -v remmina >/dev/null || return 0
  remmina_vnc_lib_present || return 0
  tmp_mask_needed && return 0
  # FreeTube is a user Flatpak, so a missing flatpak package still needs
  # administrator permission even when a native Bitwarden desktop is present.
  if ! command -v flatpak >/dev/null; then
    return 0
  fi
  # Omarchy's T3 Code installer adds fuse3, so a new install needs sudo.
  # (Setup always asks once up front, which covers a t3-cli migration.)
  t3_install_needed && return 0
  # A missing Bitwarden desktop becomes Omarchy's package when the feed has it.
  if ! bitwarden_command_present && ! bitwarden_flatpak_installed && bitwarden_native_available; then
    return 0
  fi
  # A missing Brave install or a policy that is not root:root and current needs
  # administrator permission. Retrying a launch of an installed brave-bin does not.
  brave_changes_needed && return 0
  local tailscale_helper
  if [[ $with_tailscale -eq 1 ]] && tailscale_helper=$(tailscale_status_helper); then
    # 124 is the 15-second timeout, and decision 0025 does not ask for administrator permission.
    local helper_status=0
    timeout --kill-after=2s 15 "$tailscale_helper" >/dev/null 2>&1 || helper_status=$?
    if [[ $helper_status -eq 0 ]]; then
      if tailscale_signed_in && ! tailscale_operator_current; then
        return 0
      fi
    elif [[ $helper_status -ne 124 ]]; then
      return 0
    fi
  fi
  ! syncthing_linger_needed || return 0
  if command -v chromium >/dev/null || brave_package_command; then
    chromium_extension_current || return 0
  fi
  if [[ $with_screen_sharing -eq 1 ]]; then
    command -v wayvnc >/dev/null || return 0
    if command -v ufw >/dev/null; then
      screen_share_rule_current || return 0
    fi
  fi
  if [[ $with_keyd -eq 1 ]]; then
    command -v keyd >/dev/null || return 0
    keyd_current || return 0
  fi
  # Same executables install_blip adds. bun is a per-user mise tool and needs no sudo.
  if [[ $with_blip -eq 1 ]]; then
    for executable in jq ssh notify-send wl-copy xdg-open socat; do
      command -v "$executable" >/dev/null || return 0
    done
  fi
  if [[ $with_local_inference -eq 1 ]] && ! local_inference_ready; then
    return 0
  fi
  if [[ $with_easyeffects -eq 1 ]]; then
    command -v easyeffects >/dev/null || return 0
    easyeffects_plugins_present || return 0
  fi
  # agy and the Antigravity desktop app (issue 162). A version already refused
  # on this kernel is not a reason to ask for administrator permission.
  if [[ $with_antigravity -eq 1 ]]; then
    if ! command -v agy >/dev/null; then
      python3 "$root/scripts/groundwork-update.py" package-rejected antigravity-cli || return 0
    fi
    if ! command -v antigravity >/dev/null; then
      python3 "$root/scripts/groundwork-update.py" package-rejected antigravity || return 0
    fi
  fi
  if [[ $with_rex -eq 1 ]]; then
    if ! command -v rex >/dev/null || ! command -v little-arms >/dev/null; then
      return 0
    fi
  fi
  # TRIM, fstrim.timer, or the plocate drop-in still pending (decision 0023).
  # Read-only. A directory zstd level is not applied.
  if python3 "$root/scripts/groundwork-storage.py" needed; then
    return 0
  fi
  # Agent-host sysctl, udev rules, or Docker lazy-socket/log-rotation defaults (decision 0027).
  if [[ $with_agent_tuning -eq 1 ]] && python3 "$root/scripts/groundwork-agent-host.py" needed; then
    return 0
  fi
  return 1
}

needs_privilege=1
if [[ $apply_source_only -eq 0 ]]; then
  if [[ $updating -eq 1 ]] && ! privileged_changes_needed; then
    needs_privilege=0
    echo "No administrator changes are needed for this update; sudo was not used."
  fi

  if [[ "$EUID" -ne 0 && $needs_privilege -eq 1 && $updating -eq 1 ]]; then
    # Prime sudo once in the foreground terminal before the first privileged step.
    if [[ -r /dev/tty && -w /dev/tty ]] && : </dev/tty >/dev/null; then
      echo "This update changes system settings and needs administrator permission."
      # Read-only. When discards are still off, this says the disk passphrase is
      # a separate prompt from the administrator password.
      python3 "$root/scripts/groundwork-storage.py" explain || true
      sudo_status=0
      # shellcheck disable=SC2024
      sudo /usr/bin/true </dev/tty >/dev/tty 2>/dev/tty || sudo_status=$?
      if [[ "$sudo_status" -ne 0 ]]; then
        echo "Administrator permission was not granted, so nothing was changed." >&2
        exit "$sudo_status"
      fi
    elif ! sudo -n /usr/bin/true 2>/dev/null; then
      echo "This update needs administrator permission, and no terminal is available to ask for it." >&2
      python3 "$root/scripts/groundwork-storage.py" explain >&2 || true
      echo "Nothing was changed. Run update-all or groundwork-update from a terminal." >&2
      exit 1
    fi
  fi

  if [[ "$EUID" -ne 0 && $needs_privilege -eq 1 ]]; then
    if [[ $updating -eq 0 ]] && ! sudo -n true 2>/dev/null; then
      if [[ -r /dev/tty && -w /dev/tty ]] && : </dev/tty >/dev/null; then
        echo "This install needs an administrator password for Tailscale, the browser extension, keyd, lingering, and masking tmp.mount."
        echo "Enter your password when asked. This approval covers the privileged steps in this run."
        sudo_status=0
        # sudo -v reads the password on its own standard input. Point that prompt
        # at the terminal. These redirects are not a command run under sudo.
        # shellcheck disable=SC2024
        sudo -v </dev/tty >/dev/tty 2>/dev/tty || sudo_status=$?
        if [[ "$sudo_status" -ne 0 ]]; then
          echo "Administrator permission was not granted, so nothing was changed." >&2
          echo "Run ./install.sh from a terminal and enter your password when asked." >&2
          exit "$sudo_status"
        fi
      else
        echo "This install needs an administrator password, and no terminal is available to ask for it." >&2
        echo "Nothing was changed. Run ./install.sh from a terminal and enter your password when asked." >&2
        exit 1
      fi
    fi
    sudo_keepalive_pid=""
    # Own the sleeper so the exit trap can stop the refresh immediately.
    (
      sleep_pid=""
      trap 'if [[ -n "$sleep_pid" ]]; then kill "$sleep_pid" 2>/dev/null || true; fi; exit 0' TERM INT
      while kill -0 "$$" 2>/dev/null; do
        sleep 50 &
        sleep_pid=$!
        wait "$sleep_pid" || exit 0
        sleep_pid=""
        sudo -n true 2>/dev/null || exit 0
      done
    ) &
    sudo_keepalive_pid=$!
  fi
fi

# Keep the AI workbench and private recovery path available on every Apple
# Silicon Omarchy install. Authentication stays manual; no tailnet identity or
# reusable auth key belongs in this repo.
install_package() {
  local package=$1 executable=${2:-$1}
  if [[ $updating -eq 1 ]] && command -v "$executable" >/dev/null; then
    return 0
  fi
  omarchy pkg add "$package"
  if ! command -v "$executable" >/dev/null; then
    echo "$package is still unavailable after omarchy pkg add. The helper may skip packages absent from the current feed." >&2
    echo "Update Omarchy and its package feed, resolve the package error, then rerun ./install.sh." >&2
    exit 1
  fi
}
# Omarchy owns Cursor. Older Omarchy Mac builds ship omarchy-install-cursor;
# current Omarchy installs the cursor-bin package. An existing cursor command
# stays put, and no migration is offered for it (decision 0014). This only fills
# a missing password-store key and never replaces a value already written.
ensure_cursor_password_store() {
  python3 - "$HOME/.config/Cursor/argv.json" <<'PY'
import json
import sys
from pathlib import Path

def strip_jsonc(text):
    out = []
    i = 0
    n = len(text)
    in_string = False
    escape = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
        elif ch == "/" and nxt == "/":
            i += 2
            while i < n and text[i] not in "\r\n":
                i += 1
            continue
        elif ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        else:
            out.append(ch)
        i += 1
    return "".join(out)

path = Path(sys.argv[1])
if path.is_symlink() or (path.exists() and not path.is_file()):
    print(f"Refusing to edit Cursor argv.json because it is not a regular file: {path}", file=sys.stderr)
    sys.exit(1)
try:
    text = path.read_text() if path.exists() else ""
    if not text.strip():
        data = {}
    else:
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            stripped = strip_jsonc(text)
            if not stripped.strip():
                raise
            data = json.loads(stripped)
except (OSError, json.JSONDecodeError) as error:
    print(f"Cursor argv.json was left unchanged: {path} ({error})", file=sys.stderr)
    sys.exit(1)
if not isinstance(data, dict):
    print(f"Cursor argv.json must be a JSON object: {path}", file=sys.stderr)
    sys.exit(1)
current = data.get("password-store")
if current == "gnome-libsecret":
    sys.exit(0)
if current is not None:
    print(f"Cursor password-store is already {current}; argv.json was left unchanged.")
    sys.exit(0)
data["password-store"] = "gnome-libsecret"
try:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
except OSError as error:
    print(f"Cursor argv.json was left unchanged: {path} ({error})", file=sys.stderr)
    sys.exit(1)
PY
}
install_cursor() {
  if ! command -v cursor >/dev/null; then
    if ! command -v omarchy-install-cursor >/dev/null; then
      # Since Omarchy Mac converged into upstream (omacom/omarchy#14431), the
      # Install menu adds cursor-bin; the password store is filled in below.
      install_package cursor-bin cursor
    else
      omarchy-install-cursor
      hash -r
      if ! command -v cursor >/dev/null; then
        echo "omarchy-install-cursor did not provide a cursor command." >&2
        exit 1
      fi
    fi
  fi
  ensure_cursor_password_store
}
# Omarchy ships coding agent CLIs as packages in its repository and installs
# them through omarchy-install-ai-cli (which also writes agent-account
# dispatchers under ~/.local/state/omarchy/agent-accounts/bin). Checked
# 2026-12-25: /etc/mise/conf.d/omarchy-tools.toml declares no mise tools.
# Existing provider commands retain their owner, and an optional provider that
# cannot be installed is reported without aborting setup (issue #179).
provider_ready() {
  local provider=$1 executable candidate underlying
  executable=$(command -v "$provider") || return 1
  case "$executable" in
    */omarchy/agent-accounts/bin/*)
      # An account dispatcher can outlive a removed CLI; verify a real
      # executable exists behind it on PATH.
      executable=""
      while IFS= read -r candidate; do
        case "$candidate" in
          */omarchy/agent-accounts/bin/*) continue ;;
        esac
        if [[ -x $candidate ]]; then
          executable=$candidate
          break
        fi
      done < <(type -aP "$provider" 2>/dev/null || true)
      [[ -n $executable ]] || return 1
      ;;
  esac
  case "$executable" in
    "${MISE_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/mise}"/shims/* | \
      "${MISE_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/mise}"/command-wrappers/bin/*)
      # A user's own mise shim or wrapper can exist before its tool is installed.
      underlying=$(timeout --kill-after=2s 15 mise which "$provider") || return 1
      [[ -x $underlying ]]
      ;;
    *) return 0 ;;
  esac
}
provider_package() {
  case "$1" in
    claude) printf '%s\n' claude-code ;;
    codex) printf '%s\n' openai-codex ;;
    opencode) printf '%s\n' opencode ;;
    grok) printf '%s\n' grok-cli ;;
    *) return 1 ;;
  esac
}
install_provider_cli() {
  local provider=$1 package
  package=$(provider_package "$provider") || return 1
  if [[ $updating -eq 1 ]] && { [[ $needs_privilege -eq 0 ]] || ! sudo -n true 2>/dev/null; }; then
    echo "$provider is missing. It was not installed because administrator permission was not already granted for this update." >&2
    if command -v omarchy-install-ai-cli >/dev/null; then
      echo "Install it with: omarchy-install-ai-cli $provider (or Install > AI > CLI)." >&2
    else
      echo "Install it with: omarchy-install-ai-cli $provider (or omarchy pkg add $package)." >&2
    fi
    return 0
  fi
  if command -v omarchy-install-ai-cli >/dev/null; then
    if timeout --kill-after=5s 600 omarchy-install-ai-cli "$provider"; then
      hash -r
      if provider_ready "$provider"; then
        return 0
      fi
    fi
    echo "$provider could not be installed through Omarchy (omarchy-install-ai-cli $provider). Setup continues without it." >&2
    echo "Install it later with: omarchy-install-ai-cli $provider (or Install > AI > CLI)." >&2
    return 0
  fi
  if omarchy pkg add "$package"; then
    hash -r
    if provider_ready "$provider"; then
      return 0
    fi
  fi
  echo "$provider could not be installed (package $package). Setup continues without it." >&2
  echo "Install it later with: omarchy-install-ai-cli $provider (or omarchy pkg add $package)." >&2
  return 0
}
apply_provider_clis_step() {
  for provider in claude codex opencode grok; do
    if ! provider_ready "$provider"; then
      install_provider_cli "$provider"
    fi
  done
}
if [[ $apply_source_only -eq 0 ]]; then
  apply_provider_clis_step
  install_cursor

  # update-all checks T3 Code builds with readelf before they are applied.
  install_package binutils readelf

  # Default host tools that scripts and test harnesses assume and Omarchy does not
  # ship (decision 0021, issue #130). groundwork-doctor checks the full list.
install_package lsof
fi
# No aarch64 shellcheck build exists in Arch Linux ARM or the Omarchy feed (checked
# 2026-11-03), so it comes from the AUR's shellcheck-bin, upstream's static
# release. An existing shellcheck from any source is kept. It is optional: it is
# tried only when administrator permission is already available (setup asks
# up front; an update asks only for other changes), and a skip or failure is
# reported while setup continues. groundwork-doctor names the fix until then.
doctor_report_follows() {
  # update-all passes --update --update-plugins and runs groundwork-doctor --brief
  # at the end unless GROUNDWORK_SKIP_REPORTS disables closing reports.
  [[ $updating -eq 1 && $update_plugins -eq 1 && ( -z ${GROUNDWORK_SKIP_REPORTS:-} || ${GROUNDWORK_SKIP_REPORTS:-} == 0 ) ]]
}
install_shellcheck() {
  command -v shellcheck >/dev/null && return 0
  if ! sudo -n true 2>/dev/null; then
    echo "shellcheck is missing. It was not installed because administrator permission was not already granted for this run." >&2
    if doctor_report_follows; then
      echo "The host-tools report at the end of this update names the fix; or run groundwork-doctor." >&2
    else
      echo "Install it with: omarchy pkg aur add shellcheck-bin" >&2
    fi
    return 0
  fi
  if omarchy pkg aur add shellcheck-bin && command -v shellcheck >/dev/null && shellcheck --version >/dev/null; then
    return 0
  fi
  echo "shellcheck could not be installed from the AUR (shellcheck-bin). Setup continues without it." >&2
  if doctor_report_follows; then
    echo "The host-tools report at the end of this update names the fix; or run groundwork-doctor." >&2
  else
    echo "Install it later with: omarchy pkg aur add shellcheck-bin" >&2
  fi
}
if [[ $apply_source_only -eq 0 ]]; then
install_shellcheck
fi

# Mask tmp.mount once. The live /tmp is not stopped, unmounted, resized, or
# emptied: the change takes effect at the next boot. Upstream systemd-tmpfiles
# keeps ageing the on-disk /tmp (q /tmp 1777 root root 10d), which
# groundwork-doctor checks.
apply_tmp_on_disk() {
  local lines line status=0
  if [[ $with_tmp_on_disk -eq 0 ]]; then
    if [[ $updating -eq 0 ]] && tmp_mount_masked; then
      echo "/tmp on disk is off, and tmp.mount stays masked. To put /tmp back in RAM: sudo systemctl unmask tmp.mount, then reboot."
    fi
    return 0
  fi
  lines=$(python3 "$root/scripts/groundwork-tmp.py" fstab-tmp) || status=$?
  if [[ $status -eq 0 ]]; then
    echo "/etc/fstab mounts /tmp, which would defeat masking tmp.mount, so it was not masked and fstab was not edited:" >&2
    while IFS= read -r line; do printf '  %s\n' "$line"; done <<<"$lines" >&2
    echo "To put /tmp on disk, remove that line yourself, then rerun groundwork-update and reboot." >&2
    return 0
  elif [[ $status -ne 1 ]]; then
    echo "/etc/fstab could not be read, so tmp.mount was not masked. Fix the message above, then rerun." >&2
    return 0
  fi
  status=0
  lines=$(python3 "$root/scripts/groundwork-tmp.py" tmp-unit) || status=$?
  if [[ $status -eq 0 ]]; then
    echo "$lines is a tmp.mount unit of its own (from systemctl edit --full or a copy), which systemctl mask cannot replace, so tmp.mount was not masked." >&2
    echo "Review it. To drop it: sudo systemctl revert tmp.mount, then rerun groundwork-update and reboot." >&2
    return 0
  elif [[ $status -ne 1 ]]; then
    echo "/etc/systemd/system/tmp.mount could not be checked, so tmp.mount was not masked. Fix the message above, then rerun." >&2
    return 0
  fi
  if ! tmp_mount_masked; then
    if ! sudo systemctl mask tmp.mount; then
      tmp_problem="tmp.mount could not be masked, so /tmp stays in RAM. Fix the message above, then rerun groundwork-update."
      return 0
    fi
    echo "Masked tmp.mount. /tmp stays in RAM until the next reboot, which moves it to disk. Nothing in /tmp was moved or removed."
  fi
  if [[ $(python3 "$root/scripts/groundwork-tmp.py" tmp-backing) == tmpfs ]]; then
    echo "Reboot to move /tmp to disk. Then check it with: findmnt -T /tmp"
  fi
}
tmp_problem=""
[[ $apply_source_only -eq 0 ]] && apply_tmp_on_disk

# Journal size limit (decision 0019). It is tried only when administrator permission
# is already available (setup asks up front), so on its own it never prompts for a
# password or fails an update. A skip prints the command, and later runs try again.
journald_source=$root/journald/50-groundwork-size.conf
journald_dir=$test_root/etc/systemd/journald.conf.d
journald_config=$journald_dir/50-groundwork-size.conf
apply_journald_limit() {
  cmp -s "$journald_source" "$journald_config" && return 0
  if ! sudo -n true 2>/dev/null; then
    echo "The journal size limit was not applied because administrator permission was not already granted for this run." >&2
    printf 'Apply it with: sudo install -D -m 0644 %q /etc/systemd/journald.conf.d/50-groundwork-size.conf && sudo systemctl try-restart systemd-journald\n' "$journald_source" >&2
    return 0
  fi
  if ! sudo install -d -m 0755 -o root -g root "$journald_dir" ||
    ! sudo install -o root -g root -m 0644 -T "$journald_source" "$journald_config"; then
    echo "The journal size limit could not be written. Setup continues without it, and the next run tries again." >&2
    return 0
  fi
  if ! sudo systemctl try-restart systemd-journald; then
    echo "The journal size limit is written, but systemd-journald could not restart. It applies at the next boot." >&2
    return 0
  fi
  echo "Capped the journal at 1 GiB. Older logs beyond that are removed; upstream's limit is 4 GiB."
}
[[ $apply_source_only -eq 0 ]] && apply_journald_limit

# Scratch roots under ~/.cache named in this machine's omarchy.json
# (scratch_dirs, decision 0022). Each is created with mode 0700 on disk, and a
# name that resolves onto tmpfs, into a git work tree, ~/code, or a Syncthing
# folder this layer manages is refused. No sudo.
scratch_problem=""
if [[ $apply_source_only -eq 0 ]]; then
  if ! python3 "$root/scripts/groundwork-tmp.py" apply-scratch; then
    scratch_problem="A scratch root in omarchy.json was refused. Fix the message above and rerun."
  fi
  install_package herdr
  if [[ $with_tailscale -eq 1 ]]; then
    install_tailscale
  else
    echo "Skipped Tailscale setup; any existing Tailscale install was left alone."
  fi
fi

# Omarchy owns Obsidian's package, theme, and launch shortcut. A new Bitwarden
# desktop install uses Omarchy's bitwarden package when the feed has it and the
# page-size and ownership checks pass. The user Flatpak is the fallback only
# when the feed has no bitwarden package. An existing native app or user
# Flatpak is kept, and that Flatpak is not updated while the feed has the
# package. Moving it is only offered (decision 0014). Sign-in remains
# user-owned, with no vault export in this repo.
# FreeTube is the same kind of gap. Checked 2026-10-24: freetube is absent
# from Arch Linux, Arch Linux ARM, pkgs.omarchy.org/edge/aarch64, and ALARM's
# prebuilt aur database. AUR freetube-bin is a PKGBUILD, and omarchy pkg add
# is pacman-only. Flathub io.freetubeapp.FreeTube unpacks upstream's
# linux-arm64 portable zip (FreeTube 0.25.3-beta, Electron 42.5.2). Every ELF
# in that zip has LOAD alignment 0x10000. The deployed app's merged Electron
# BaseApp ELFs, and org.freedesktop.Platform 25.08 aarch64 including libc.so.6
# and ld-linux-aarch64.so.1, are also aligned to 0x10000. This build has not
# been launched on the reference M1 mini yet. Settings stay upstream.
# A missing flatpak package still stops setup inside install_package. A
# FreeTube remote or install failure is non-critical and must not skip the
# rest of setup.
flathub_ready=0
ensure_user_flatpak() {
  local app=$1
  if command -v flatpak >/dev/null && flatpak --user info "$app" >/dev/null 2>&1; then
    return 0
  fi
  if [[ $flathub_ready -eq 0 ]]; then
    install_package flatpak
    if ! flatpak --user remote-add --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo; then
      return 1
    fi
    flathub_ready=1
  fi
  if ! flatpak --user info "$app" >/dev/null 2>&1; then
    if ! flatpak --user install --noninteractive flathub "$app"; then
      return 1
    fi
  fi
  flatpak --user info "$app" >/dev/null
}
# Keep Omarchy's bitwarden package only when it provides that command and every
# ELF file it installed loads on this kernel's pages (the local-inference check).
# A package this call added is dropped again when either check fails.
install_native_bitwarden() {
  local added=0 version
  if ! pacman -Q bitwarden >/dev/null 2>&1; then
    if ! omarchy pkg add bitwarden; then
      echo "omarchy pkg add bitwarden failed." >&2
      return 1
    fi
    added=1
  fi
  hash -r
  if ! bitwarden_package_command; then
    echo "Omarchy's bitwarden package did not put its bitwarden-desktop command first on PATH." >&2
  elif python3 "$root/scripts/groundwork-update.py" check-package-alignment bitwarden; then
    return 0
  fi
  if version=$(python3 "$root/scripts/groundwork-update.py" reject-bitwarden); then
    echo "Remembered bitwarden $version as unusable here. Setup will not try it again until the feed has another version." >&2
  fi
  if [[ $added -eq 1 ]]; then
    if omarchy pkg drop bitwarden; then
      echo "Removed the bitwarden package this run had added." >&2
    else
      echo "Could not remove the bitwarden package this run added. Remove it with: omarchy pkg drop bitwarden" >&2
    fi
    hash -r
  fi
  return 1
}
# Set when the package was tried and refused here, so this run does not offer it.
# bitwarden_ready is 1 when a desktop Bitwarden this layer accepts is already here.
bitwarden_native_failed=0
bitwarden_ready=0
apply_bitwarden_step() {
  bitwarden_native_failed=0
  bitwarden_ready=0
  if bitwarden_command_present || bitwarden_flatpak_installed; then
    bitwarden_ready=1
  elif bitwarden_native_available; then
    if install_native_bitwarden; then
      bitwarden_ready=1
    else
      bitwarden_native_failed=1
      echo "Omarchy's bitwarden package is not usable here. The user Flatpak is installed only when the feed has no bitwarden package, so Bitwarden desktop was not installed." >&2
    fi
  elif bitwarden_in_feed; then
    # The feed still has a version this kernel already refused. Stay quiet and
    # leave the Flatpak uninstalled until that version changes.
    bitwarden_native_failed=1
  elif bitwarden_feed_absent; then
    # A failing fallback install stops setup, as it did when the Flatpak was the
    # only desktop path. set -e exits on that failure.
    ensure_user_flatpak "$bitwarden_flatpak"
    bitwarden_ready=1
  else
    bitwarden_native_failed=1
    echo "pacman -Si bitwarden could not be read, so the user Flatpak was not installed. Rerun ./install.sh once that query succeeds." >&2
  fi
}
freetube_ready=1
obsidian_changed=0
if [[ $apply_source_only -eq 0 ]]; then
  command -v obsidian >/dev/null || obsidian_changed=1
  install_package obsidian
  install_package bitwarden-cli bw
  apply_bitwarden_step
  if ! ensure_user_flatpak io.freetubeapp.FreeTube; then
    freetube_ready=0
    echo "FreeTube could not be installed. Setup continues. Resolve the Flatpak error and rerun ./install.sh." >&2
  fi
fi

# EasyEffects equalizer (decision 0024). On by default. No ~/.config/easyeffects
# files are written: the empty upstream pipeline stays flat. The user unit is
# enabled for the next graphical login and is not started during apply.
install_easyeffects() {
  local reload_ok=0 enable_ok=0 changed=0
  command -v easyeffects >/dev/null || changed=1
  install_package easyeffects
  if [[ $updating -eq 0 ]] || ! easyeffects_plugins_present; then
    easyeffects_plugins_present || changed=1
    omarchy pkg add lsp-plugins-lv2
    if ! easyeffects_plugins_present; then
      echo "lsp-plugins-lv2 is still unavailable after omarchy pkg add. The helper may skip packages absent from the current feed." >&2
      echo "Update Omarchy and its package feed, resolve the package error, then rerun ./install.sh." >&2
      exit 1
    fi
  fi
  easyeffects_refuse_whitespace_path
  mkdir -p -- "$easyeffects_unit_dir"
  if [[ -L $easyeffects_unit ]]; then
    echo "Refusing to replace a symlink: $easyeffects_unit" >&2
    echo "Move that symlink aside, then rerun ./install.sh." >&2
    exit 1
  fi
  if [[ -e $easyeffects_unit && ! -f $easyeffects_unit ]]; then
    echo "Refusing to replace $easyeffects_unit because it is not a regular file." >&2
    echo "Move it aside, then rerun ./install.sh." >&2
    exit 1
  fi
  # A file at our unit name that this layer did not write stays put. Enabling
  # it could start something else at the next login.
  if [[ -f $easyeffects_unit ]] && ! easyeffects_unit_current && ! easyeffects_unit_owned; then
    echo "Leaving $easyeffects_unit alone because Groundwork did not write it." >&2
    echo "Move that file aside if you want Groundwork to enable EasyEffects, then rerun ./install.sh." >&2
    exit 1
  fi
  if ! easyeffects_unit_current; then
    changed=1
    if [[ -e $easyeffects_unit ]]; then
      mv --backup=numbered -- "$easyeffects_unit" "${easyeffects_unit}.bak-omarchy-groundwork"
      echo "Backed up $easyeffects_unit as ${easyeffects_unit}.bak-omarchy-groundwork (or a numbered predecessor)."
    fi
    cp -- "$easyeffects_unit_src" "$easyeffects_unit"
  fi
  # Remove any stale default.target enablement symlink for our unit so it only
  # starts with graphical-session.target; never touch easyeffects.service.
  if [[ -L "$easyeffects_unit_dir/default.target.wants/$easyeffects_unit_name" ]]; then
    rm -f -- "$easyeffects_unit_dir/default.target.wants/$easyeffects_unit_name"
    changed=1
  fi
  if [[ -e $easyeffects_enable_marker || -L $easyeffects_enable_marker || -e $easyeffects_legacy_restart_marker || -L $easyeffects_legacy_restart_marker ]]; then
    changed=1
  fi
  if [[ $updating -eq 1 && $changed -eq 0 ]]; then
    systemctl --user is-enabled --quiet "$easyeffects_unit_name" 2>/dev/null || changed=1
  fi
  # Enable only. start, --now, and try-restart would insert filters into a live
  # session, or launch a process with no display. The unit starts at the next
  # graphical login. A failed reload or enable is recorded so the next run
  # finishes the enable after the file already matches.
  if systemctl --user daemon-reload; then
    reload_ok=1
  fi
  if systemctl --user enable "$easyeffects_unit_name"; then
    enable_ok=1
  fi
  if [[ $reload_ok -eq 1 && $enable_ok -eq 1 ]]; then
    easyeffects_clear_enable_needed
    if [[ $updating -eq 0 || $changed -eq 1 ]]; then
      echo "EasyEffects is installed. Its user service $easyeffects_unit_name is enabled and starts at the next desktop login. The default pipeline is empty, so sound stays uncolored until you add a preset. Open it from Super+Space. Per-output presets: docs/apps.md#easyeffects"
    fi
  else
    easyeffects_mark_enable_needed
    echo "EasyEffects is installed. Its user service is not enabled yet. From a desktop login, run:" >&2
    echo "  systemctl --user daemon-reload" >&2
    echo "  systemctl --user enable $easyeffects_unit_name" >&2
    echo "The next ./install.sh or update-all retries this enable." >&2
  fi
}
if [[ $apply_source_only -eq 0 ]]; then
  if [[ $with_easyeffects -eq 1 ]]; then
    install_easyeffects
  else
    echo "Skipped EasyEffects setup; any existing EasyEffects install and service were left alone."
  fi
fi

# Antigravity CLI and desktop (issue 162). On by default. agy comes from
# Omarchy's omarchy-install-ai-cli when that command exists, otherwise from
# the antigravity-cli package. When Omarchy's mise tools declare agy, that
# install is used instead. The desktop package is installed without launching
# it. Both are checked with decision 0018's LOAD rule on aarch64 ELF files.
# A failure is remembered like Bitwarden. A desktop failure does not drop a
# passing agy and does not skip the T3 Code pin. --without-antigravity does
# not call this, so an existing install, settings entry, and binding stay.
agy_added=0
desktop_added=0
agy_resolved_path() {
  local executable resolved
  executable=$(command -v agy) || return 1
  resolved=$(readlink -f -- "$executable") || return 1
  [[ $resolved == /* && $resolved != *$'\n'* && -f $resolved && ! -L $resolved ]] || return 1
  printf '%s\n' "$resolved"
}
agy_package_path() {
  local resolved owner
  resolved=$(agy_resolved_path) || return 1
  owner=$(pacman -Qoq "$resolved" 2>/dev/null) || return 1
  [[ $owner == antigravity-cli ]] || return 1
  printf '%s\n' "$resolved"
}
antigravity_resolved_path() {
  local executable resolved
  executable=$(command -v antigravity) || return 1
  resolved=$(readlink -f -- "$executable") || return 1
  [[ $resolved == /* && $resolved != *$'\n'* && -f $resolved && ! -L $resolved ]] || return 1
  printf '%s\n' "$resolved"
}
antigravity_package_path() {
  local resolved owner
  resolved=$(antigravity_resolved_path) || return 1
  owner=$(pacman -Qoq "$resolved" 2>/dev/null) || return 1
  [[ $owner == antigravity ]] || return 1
  printf '%s\n' "$resolved"
}
install_agy_command() {
  local had=0
  if pacman -Q antigravity-cli >/dev/null 2>&1; then
    had=1
  fi
  if command -v omarchy-mise-default-tools >/dev/null && omarchy-mise-default-tools declares agy; then
    if ! command -v mise >/dev/null; then
      echo "Omarchy's mise tool manager is unavailable, so agy was not installed. Update Omarchy, then rerun ./install.sh." >&2
      return 1
    fi
    if ! timeout --kill-after=5s 300 mise install agy; then
      echo "mise install agy failed." >&2
      return 1
    fi
    hash -r
  elif command -v omarchy-install-ai-cli >/dev/null; then
    if ! timeout --kill-after=5s 600 omarchy-install-ai-cli agy; then
      echo "omarchy-install-ai-cli agy failed." >&2
      return 1
    fi
    hash -r
  elif ! omarchy pkg add antigravity-cli; then
    echo "omarchy pkg add antigravity-cli failed." >&2
    return 1
  else
    hash -r
  fi
  if ! provider_ready agy; then
    echo "agy is still unavailable after install." >&2
    return 1
  fi
  if [[ $had -eq 0 ]] && pacman -Q antigravity-cli >/dev/null 2>&1; then
    agy_added=1
  fi
}
install_antigravity_desktop_command() {
  local had=0
  if pacman -Q antigravity >/dev/null 2>&1; then
    had=1
  fi
  if command -v omarchy-pkg-add-curated >/dev/null; then
    if ! omarchy-pkg-add-curated antigravity; then
      echo "omarchy-pkg-add-curated antigravity failed." >&2
      return 1
    fi
  elif ! omarchy pkg add antigravity; then
    echo "omarchy pkg add antigravity failed." >&2
    return 1
  fi
  hash -r
  if ! command -v antigravity >/dev/null; then
    echo "antigravity is still unavailable after install." >&2
    return 1
  fi
  if [[ $had -eq 0 ]] && pacman -Q antigravity >/dev/null 2>&1; then
    desktop_added=1
  fi
}
reject_added_antigravity_package() {
  local package=$1 added=$2 version
  if version=$(python3 "$root/scripts/groundwork-update.py" reject-package "$package"); then
    echo "Remembered $package $version as unusable on this kernel's pages. Setup will not try that version again until the feed has another." >&2
  fi
  if [[ $added -eq 1 ]]; then
    if omarchy pkg drop "$package"; then
      echo "Removed the $package package this run had added." >&2
    else
      echo "Could not remove the $package package this run added. Remove it with: omarchy pkg drop $package" >&2
    fi
    hash -r
  fi
}
install_antigravity() {
  local binary="" desktop_binary="" cli_ok=0 desktop_ok=0 bind_status=0
  local merge_status=0 merge_report=""
  if provider_ready agy; then
    if ! agy_package_path >/dev/null; then
      echo "agy is already installed at $(command -v agy), so the antigravity-cli package was not installed."
    fi
  elif python3 "$root/scripts/groundwork-update.py" package-rejected antigravity-cli; then
    echo "antigravity-cli already failed its page-size check on this kernel. Setup will not try it again until the feed has another version." >&2
  elif ! install_agy_command; then
    echo "agy was not installed." >&2
    exit 1
  fi
  if binary=$(agy_package_path); then
    if python3 "$root/scripts/groundwork-update.py" check-package-pages antigravity-cli; then
      cli_ok=1
    else
      reject_added_antigravity_package antigravity-cli "$agy_added"
      binary=""
    fi
  elif provider_ready agy; then
    echo "agy is not pacman package antigravity-cli, so T3 Code's Antigravity binaryPath was not set."
    if binary=$(agy_resolved_path); then
      python3 "$root/scripts/groundwork-update.py" check-elf-pages "$binary" || true
    fi
    binary=""
  fi
  if command -v antigravity >/dev/null; then
    if ! antigravity_package_path >/dev/null; then
      echo "antigravity is already installed at $(command -v antigravity), so the antigravity package was not installed."
    fi
  elif python3 "$root/scripts/groundwork-update.py" package-rejected antigravity; then
    echo "antigravity already failed its page-size check on this kernel. Setup will not try it again until the feed has another version." >&2
  elif ! install_antigravity_desktop_command; then
    echo "Antigravity Desktop was not installed. A passing agy and the T3 Code provider are not affected." >&2
  fi
  if desktop_binary=$(antigravity_package_path); then
    if python3 "$root/scripts/groundwork-update.py" check-package-pages antigravity; then
      desktop_ok=1
    else
      reject_added_antigravity_package antigravity "$desktop_added"
      echo "Antigravity Desktop cannot be mapped on this kernel's pages. agy and the T3 Code provider are not affected." >&2
    fi
  elif desktop_binary=$(antigravity_resolved_path); then
    if python3 "$root/scripts/groundwork-update.py" check-elf-pages "$desktop_binary"; then
      desktop_ok=1
    else
      echo "Antigravity Desktop cannot be mapped on this kernel's pages, so its key binding was not added." >&2
    fi
  fi
  if [[ $cli_ok -eq 1 && -n $binary ]]; then
    # stdout is added, already-present, already-present pinned, or left-untouched.
    # The pinned sentence is true only for added, or for an existing instance
    # that is already enabled at this agy. The settings file is not printed.
    # A nonzero status is a refused path or a failed write: stop before the
    # desktop binding. left-untouched is exit 0; its warning is already on
    # stderr, and setup continues without the pin sentence.
    merge_status=0
    merge_report=$(python3 "$root/scripts/groundwork-antigravity.py" merge-settings "$binary") || merge_status=$?
    if [[ $merge_status -ne 0 ]]; then
      echo "T3 Code's Antigravity provider was not pinned. Fix the message above, then rerun ./install.sh or update-all." >&2
      exit 1
    elif [[ $merge_report == added || $merge_report == 'already-present pinned' ]]; then
      if [[ $updating -eq 0 || $agy_added -eq 1 || $merge_report == added ]]; then
        echo "agy is installed. T3 Code's Antigravity provider is enabled with binaryPath pinned to that agy. Sign in from T3 Code: Settings, Providers, Antigravity, Sign in. See docs/apps/antigravity.md."
      fi
    elif [[ $merge_report == already-present ]]; then
      if [[ $updating -eq 0 || $agy_added -eq 1 ]]; then
        echo "agy is installed. T3 Code already has an Antigravity provider entry, so settings.json was left unchanged."
      fi
    fi
  fi
  if [[ $desktop_ok -eq 1 ]]; then
    # 0 and 10 mean the dofile line is in the regular bindings.lua. 11 means
    # it is not, including a symlink that was left unedited.
    bind_status=0
    python3 "$root/scripts/groundwork-antigravity.py" bind || bind_status=$?
    if [[ $bind_status -eq 0 || $bind_status -eq 10 ]]; then
      [[ $bind_status -ne 10 ]] || antigravity_bound=1
      if [[ $updating -eq 0 || $desktop_added -eq 1 || $bind_status -eq 10 ]]; then
        echo "Antigravity Desktop is installed. Open it from the app launcher. Super+Shift+V focuses it after Hyprland loads the binding."
      fi
    else
      echo "Antigravity Desktop is installed. Its key binding was not applied." >&2
    fi
  else
    python3 "$root/scripts/groundwork-antigravity.py" unbind || true
  fi
}
if [[ $apply_source_only -eq 0 ]]; then
  if [[ $with_antigravity -eq 1 ]]; then
    install_antigravity
  else
    echo "Skipped Antigravity setup; any existing agy, Antigravity Desktop, T3 Code provider, and key binding were left alone."
  fi
fi

# Rex server/CLI and Omarchy native desktop client little-arms (issue 164).
# Superlogical's official install.sh detects Omarchy and adds its pacman repo
# without performing a partial/full upgrade, so `omarchy update` keeps `rex` up
# to date. `little-arms` ships in Omarchy's official `omarchy` pacman repo.
rex_installer_url='https://pkgs.superlogical.com/rex/install.sh'
install_rex() {
  local rex_installer="" seed_report="" seed_status=0 rex_changed=0
  if ! command -v rex >/dev/null; then
    rex_changed=1
    rex_installer=$(mktemp)
    if ! curl --proto '=https' --proto-redir '=https' --tlsv1.2 --connect-timeout 10 --max-time 60 \
      -fsSL -o "$rex_installer" "$rex_installer_url"; then
      rm -f -- "$rex_installer"
      echo "Could not download the Rex installer ($rex_installer_url). Check your network and rerun ./install.sh." >&2
      exit 1
    fi
    if ! sh "$rex_installer" </dev/null; then
      rm -f -- "$rex_installer"
      echo "The Rex installer failed. Fix the message above and rerun ./install.sh." >&2
      exit 1
    fi
    rm -f -- "$rex_installer"
    if ! command -v rex >/dev/null; then
      echo "rex is still unavailable after running $rex_installer_url." >&2
      exit 1
    fi
  fi

  if command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1; then
    if ! systemctl --user is-enabled --quiet rex.socket 2>/dev/null &&
      ! systemctl --user is-enabled --quiet rex.service 2>/dev/null; then
      if rex server install </dev/null; then
        rex_changed=1
      else
        echo "Rex user service could not be installed; run 'rex server install' once your systemd user session is active." >&2
      fi
    fi
  else
    echo "No active systemd user session; skipping 'rex server install'. Run 'rex server install' once your desktop session is active."
  fi

  if ! command -v little-arms >/dev/null; then
    rex_changed=1
    omarchy pkg add little-arms
    if ! command -v little-arms >/dev/null; then
      echo "little-arms is still unavailable after installing from the omarchy repository." >&2
      exit 1
    fi
  fi

  seed_report=$(python3 "$root/scripts/groundwork-rex.py" seed-config) || seed_status=$?
  if [[ $seed_status -ne 0 ]]; then
    echo "Rex default configuration (~/.config/rex/init.lua) could not be seeded. Fix the message above and rerun ./install.sh." >&2
    exit 1
  elif [[ $seed_report == seeded ]]; then
    echo "Rex is installed with little-arms and a default ~/.config/rex/init.lua. See docs/apps/rex.md."
  elif [[ $updating -eq 0 || $rex_changed -eq 1 ]]; then
    echo "Rex is installed with little-arms; existing ~/.config/rex/init.lua was left unchanged. See docs/apps/rex.md."
  fi
}
apply_brave_extension_step() {
  # Use the same external-extension mechanism as Omarchy's 1Password service.
  # Chromium fetches and updates the official Web Store extension per profile.
  # Brave is not Google-branded, so this same /usr/share/chromium/extensions path
  # is the one Chromium's standalone lookup uses. No account state, profile
  # database, or forced-install policy is written. If Brave ignores the manifest,
  # that is reported from the machine; it is not fixed by forcing the extension.
  local extension_changed=0
  if command -v chromium >/dev/null || brave_package_command; then
    if [[ $updating -eq 0 ]] || ! chromium_extension_current; then
      extension_changed=1
      # Chromium and Brave must traverse both directories even when setup uses umask 077.
      # Explicit modes also repair directories created by an earlier setup run.
      sudo install -d -m 755 "$chromium_dir" "$extension_dir"
      if ! sudo cmp -s "$extension_source" "$extension_dir/$bitwarden_extension"; then
        sudo cp --backup=numbered --remove-destination "$extension_source" "$extension_dir/$bitwarden_extension"
      fi
      sudo chmod 644 "$extension_dir/$bitwarden_extension"
    fi
    # Brave's brave-bin reads the same /usr/share/chromium/extensions manifest.
    # A Brave Flatpak or another brave command does not.
    if [[ $updating -eq 0 || $extension_changed -eq 1 ]]; then
      if command -v chromium >/dev/null && brave_package_command; then
        echo "Bitwarden's official extension is registered for Chromium and Brave. Restart each of them, approve it if prompted, and sign in in each profile."
      elif brave_package_command; then
        echo "Bitwarden's official extension is registered for Brave. Restart Brave, approve it if prompted, and sign in in each profile."
      else
        echo "Bitwarden's official extension is registered for Chromium. Restart Chromium, approve it if prompted, and sign in in each profile."
      fi
    fi
  else
    echo "Neither Chromium nor Brave is installed, so the Bitwarden extension was not registered. Google Chrome is not covered; install Bitwarden from the Chrome Web Store, or rerun setup after installing Brave."
  fi
}
if [[ $apply_source_only -eq 0 ]]; then
  if [[ $with_rex -eq 1 ]]; then
    install_rex
  else
    echo "Skipped Rex setup; any existing rex, little-arms, user service, and ~/.config/rex/init.lua were left alone."
  fi

  # Brave's release channel, through Omarchy. Brave Origin is a different browser
  # and is not installed here. Chromium is part of the base system and is kept.
  install_missing_brave
  apply_brave_extension_step
fi

# T3 Code comes from Omarchy's installer (decision 0020), the self-updating
# AppImage. On kernels with pages larger than 4 KiB, its build is checked right
# after (pingdotgg/t3code#23433), and update-all checks each staged update. An
# existing bun CLI install is kept until the t3-cli offer below moves it.
t3_check_installed() {
  local page
  page=$(getconf PAGESIZE 2>/dev/null || true)
  [[ $page =~ ^[0-9]+$ ]] || page=0
  # The updater checks only above 4 KiB. 0 (unknown) makes it read the size itself.
  python3 "$root/scripts/groundwork-update.py" t3-check-installed "$page"
}
# Returns 0 when the app is installed and passed, 1 when Omarchy's installer
# left no app, 2 when the app is in place but no build that passes on this
# kernel is, and 3 when the build passed but the installer did not finish.
# omarchy-install-t3code-app moves the AppImage into place before the rest of
# omarchy-install-ai-t3-code runs it (its theme step), so a failure there can
# leave a new, unchecked build. Whatever the installer's status, a build that
# is in place is checked.
t3_checked=0
run_t3_installer() {
  local status=0
  if ! command -v omarchy-install-ai-t3-code >/dev/null; then
    echo "omarchy-install-ai-t3-code is missing, so T3 Code was not installed. Update Omarchy, then rerun ./install.sh." >&2
    return 1
  fi
  # --no-launch: setup does not start apps. nightly: this layer's channel.
  timeout --kill-after=5s 600 omarchy-install-ai-t3-code nightly --no-launch || status=$?
  if [[ ! -f $t3_appimage ]]; then
    if [[ $status -ne 0 ]]; then
      echo "omarchy-install-ai-t3-code failed (exit $status), so T3 Code was not installed. Fix the error above, then rerun ./install.sh." >&2
    else
      echo "omarchy-install-ai-t3-code finished, but $t3_appimage is missing. Rerun ./install.sh." >&2
    fi
    return 1
  fi
  if [[ $status -ne 0 ]]; then
    echo "omarchy-install-ai-t3-code failed (exit $status) after it put $t3_appimage in place. Checking that build." >&2
  fi
  t3_checked=1
  if ! t3_check_installed; then
    echo "T3 Code is installed, but it does not pass on this kernel and was not replaced. See the warning above." >&2
    return 2
  fi
  if [[ $status -ne 0 ]]; then
    echo "The installed T3 Code passed, but omarchy-install-ai-t3-code did not finish (exit $status): its theme and package cleanup may be missing. Fix the error above, then run omarchy-install-ai-t3-code nightly --no-launch and rerun ./install.sh." >&2
    return 3
  fi
}
apply_t3_step() {
  if t3_install_needed; then
    echo "Installing T3 Code with omarchy-install-ai-t3-code nightly…"
    t3_status=0
    run_t3_installer || t3_status=$?
    # Like a missing package, no app at all stops before home changes. A build
    # that is in place but failed its check, or an unfinished installer, leaves
    # the rest of setup to finish first.
    [[ $t3_status -ne 1 ]] || exit 1
    case $t3_status in
      2) t3_problem="T3 Code did not pass its check on this kernel; see the warning above." ;;
      3) t3_problem="omarchy-install-ai-t3-code did not finish; see the message above." ;;
    esac
  fi
  # Setup checks any installed AppImage that has not passed yet: one from
  # Omarchy's menu, or one an earlier, failed install left behind. The check
  # returns at once for a file that matches the kept last-good copy, and does
  # nothing on 4 KiB pages. update-all checks it in its own T3 step.
  if [[ $updating -eq 0 && $t3_checked -eq 0 && -f $t3_appimage ]]; then
    t3_checked=1
    if ! t3_check_installed; then
      t3_problem="The installed T3 Code did not pass its check on this kernel; see the warning above."
    fi
  fi

  # The t3 command is the app's bundled CLI, ~/.t3/bin/t3, which the app writes
  # on its first launch. Omarchy's installer links ~/.local/bin/t3 to it unless a
  # t3 of the user's own is there. A bun CLI link is the t3-cli switch's or offer's job.
  hash -r
  if t3_cli_installed; then
    :
  elif [[ ! -e $t3_link && ! -L $t3_link ]] || [[ $(readlink "$t3_link" 2>/dev/null) != "$t3_app_cli" ]]; then
    if [[ $updating -eq 0 && ( -e $t3_link || -L $t3_link ) ]]; then
      echo "$t3_link is not T3 Code's t3 ($t3_app_cli), so it was left alone."
    fi
  elif [[ ! -x $t3_app_cli ]]; then
    [[ ! -f $t3_appimage ]] || echo "Open T3 Code once from the app launcher. It then installs its t3 command at $t3_app_cli."
  else
    effective_t3="$(command -v t3 || true)"
    if [[ -z $effective_t3 || ! $effective_t3 -ef $t3_link ]]; then
      printf 'T3 command shadowing or missing PATH entry: effective=%s, installed=%s\n' "${effective_t3:-none}" "$t3_link" >&2
      # The PATH-shadow report (issue #107) names the shell file that puts the
      # winning directory first. It only reads, and it cannot change this outcome.
      T3CODE_INSTALL_BIN_DIR=$(dirname "$t3_link") timeout --kill-after=5s 30 \
        python3 "$root/scripts/groundwork-path-shadow.py" t3 >&2 || true
      printf 'Prepend %q to PATH in your user shell configuration, start a fresh shell, and rerun ./install.sh.\n' "$(dirname "$t3_link")" >&2
      echo "The existing npm/system installation was preserved; remove it only through its original package manager if desired." >&2
      exit 1
    fi
    if ! t3_reported=$(timeout --kill-after=5s 30 "$t3_link" --version 2>/dev/null) || [[ -z $t3_reported ]]; then
      echo "T3 Code's t3 command ($t3_app_cli) did not report a version. Open T3 Code once, then rerun ./install.sh." >&2
      exit 1
    fi
  fi
}
if [[ $apply_source_only -eq 0 ]]; then
  apply_t3_step

  # The running app registers a second, hidden launcher entry. Keep one; this
  # skips, and says so, while T3 Code is running. update-all runs the same check
  # after it updates T3, so an update run leaves it to that step.
  if [[ $updating -eq 0 ]]; then
    python3 "$root/scripts/groundwork-t3-launcher.py" reconcile || echo "T3 Code launcher check failed; setup continues." >&2
  fi

  # Pin Node in the user's mise config so Omarchy's node = "latest" does not move
  # to the next major on its own (decision 0016). A failure here never stops setup.
  if command -v mise >/dev/null; then
    node_pin_status=0
    python3 "$root/scripts/groundwork-node-pin.py" apply || node_pin_status=$?
    if [[ $node_pin_status -eq 3 ]]; then
      node_pin_version=$(python3 "$root/scripts/groundwork-node-pin.py" version)
      if timeout --kill-after=5s 600 mise install "node@$node_pin_version" </dev/null; then
        echo "Node $node_pin_version is pinned and installed."
      else
        echo "Node $node_pin_version is pinned in your mise config but NOT installed yet. Run: mise install node@$node_pin_version" >&2
      fi
    elif [[ $node_pin_status -ne 0 ]]; then
      echo "Node pin check failed; setup continues." >&2
    fi
  else
    echo "mise is not installed, so the Node pin was skipped."
  fi

  obsidian_seed_args=()
  if [[ $updating -eq 1 && $obsidian_changed -eq 0 ]]; then
    obsidian_seed_args+=(--quiet-unchanged)
  fi
  python3 "$root/scripts/seed-obsidian.py" "${obsidian_seed_args[@]}" "${GROUNDWORK_OBSIDIAN_VAULT:-$HOME/Documents/Obsidian/my_obsidian_vault}"
fi

# Propagate SIGHUP/SIGINT/SIGTERM exit codes from non-fatal helper steps instead
# of printing a warning and continuing apply.
exit_if_interrupted() {
  case "$1" in
    129 | 130 | 143) exit "$1" ;;
  esac
}

# Remmina VNC client for controlling remote Macs over Tailscale (issue #173).
# Both remmina and libvncserver ship in Arch Linux ARM extra (aarch64).
install_remmina() {
  install_package remmina
  if [[ $updating -eq 0 ]] || ! remmina_vnc_lib_present; then
    omarchy pkg add libvncserver
    if ! remmina_vnc_lib_present; then
      echo "libvncserver is still unavailable after omarchy pkg add. The helper may skip packages absent from the current feed." >&2
      echo "Update Omarchy and its package feed, resolve the package error, then rerun ./install.sh." >&2
      exit 1
    fi
  fi
}
if [[ $apply_source_only -eq 0 ]]; then
  install_remmina

  if [[ $with_screen_sharing -eq 1 ]]; then
    screen_share_changed=0
    command -v wayvnc >/dev/null || screen_share_changed=1
    install_package wayvnc
    screen_share_args=(configure)
    if [[ $updating -eq 1 && $screen_share_changed -eq 0 ]]; then
      screen_share_args+=(--quiet-unchanged)
    fi
    python3 "$root/scripts/groundwork-screen-share.py" "${screen_share_args[@]}"
    if command -v ufw >/dev/null && { [[ $updating -eq 0 ]] || ! screen_share_rule_current; }; then
      sudo ufw "${screen_share_rule[@]}"
      python3 "$root/scripts/groundwork-update.py" marker write ufw-screen-share-rule "${screen_share_rule[*]}"
    fi
  else
    # The rule is left in place; forget it so re-enabling sharing re-adds it.
    python3 "$root/scripts/groundwork-update.py" marker remove ufw-screen-share-rule
  fi

  # Stow will not replace a real file. Move conflicting files aside so this
  # works on a fresh Omarchy install and on a machine that already has them.
  pkg="$root/packages/hypr"
  while IFS= read -r -d '' file; do
    rel=${file#"$pkg/"}
    target="$HOME/$rel"
    if [[ ! -e $target && ! -L $target ]]; then
      continue
    fi
    if [[ -L $target ]]; then
      current=$(readlink -f "$target" || true)
      want=$(readlink -f "$file")
      if [[ $current == "$want" ]]; then
        continue
      fi
    fi
    # Same bytes as the template are this layer's file, not a foreign override.
    # Remove the copy so stow can link the template. Do not back it up.
    if cmp -s -- "$file" "$target"; then
      rm -f -- "$target"
      continue
    fi
    # Numbered backups preserve every previous override, even on rapid reruns.
    mv --backup=numbered "$target" "${target}.bak-omarchy-groundwork"
    echo "Backed up $target as ${target}.bak-omarchy-groundwork (or a numbered predecessor)."
  done < <(find "$pkg" -type f -print0)

  stow --dir "$root/packages" --target "$HOME" --no-folding hypr

  if [[ -n ${HYPRLAND_INSTANCE_SIGNATURE:-} ]]; then
    if ! reload_output=$(hyprctl reload); then
      printf '%s\n' "$reload_output" >&2
      exit 1
    fi
    config_errors=$(hyprctl configerrors)
    if [[ -n $config_errors ]]; then
      printf 'Hyprland reports configuration errors after reload:\n%s\n' "$config_errors" >&2
      echo "Resolve them before continuing. The previous input file is backed up beside input.lua." >&2
      exit 1
    fi
  else
    echo "No Hyprland session detected; validate the input override on the desktop with:"
    echo "  hyprctl reload && hyprctl configerrors"
  fi

  # Shared shell plugins. A failure here stays retryable and does not stop the rest of apply.
  # update-all passes --update-plugins. Configuration-only apply leaves plugin checkouts alone.
  plugin_status=0
  if [[ $update_plugins -eq 1 ]]; then
    python3 "$root/scripts/omarchy-plugins.py" --update || plugin_status=$?
  else
    python3 "$root/scripts/omarchy-plugins.py" || plugin_status=$?
  fi
  exit_if_interrupted "$plugin_status"
  if [[ $plugin_status -ne 0 ]]; then
    echo "Omarchy plugins could not be applied; rerun to retry them." >&2
  fi

  if [[ $with_keyd -eq 1 ]]; then
    keyd_changed=0
    command -v keyd >/dev/null || keyd_changed=1
    install_package keyd
    if [[ $updating -eq 0 ]] || ! keyd_current; then
      keyd_changed=1
      sudo mkdir -p "$(dirname "$keyd_config")"
      if ! sudo cmp -s "$root/keyd/default.conf" "$keyd_config"; then
        # GNU cp keeps a numbered backup of an existing config, including on reruns.
        sudo cp --backup=numbered --remove-destination "$root/keyd/default.conf" "$keyd_config"
      fi
      sudo systemctl enable --now keyd
      sudo keyd reload
    fi
    if [[ $updating -eq 0 || $keyd_changed -eq 1 ]]; then
      echo "keyd is running. A tap of Caps Lock is Escape. Holding it is Control."
    fi
  else
    echo "Skipped keyd setup; any existing keyd configuration and service were left alone."
  fi
fi

# Opt-in Blip iMessage client (decision 0011).
# One block on purpose, so it can move into the shared plugin list once that
# list supports git-URL sources and per-entry opt-in. This is not a second
# plugin installer: Omarchy's own plugin commands do the add and the enable.
# mise's bun install runs `bun -v` while it verifies the download. Fetch the
# release `mise latest` names, over https only, and refuse before that install
# when this kernel cannot map the ELF (oven-sh/bun#17627).
preview_bun_release() {
  local version base extracted preview=$1
  if [[ -z $preview || ! -d $preview ]]; then
    echo "The bun release preview directory is missing. Blip was not enabled." >&2
    return 1
  fi
  if ! command -v mise >/dev/null; then
    echo "mise is unavailable, so bun cannot be checked before install. Blip was not enabled." >&2
    return 1
  fi
  if ! version=$(timeout --kill-after=2s 60 mise latest bun); then
    echo "mise latest bun failed, so Blip was not enabled." >&2
    return 1
  fi
  version=${version//$'\r'/}
  read -r version <<<"$version"
  if [[ ! $version =~ ^[0-9]+\.[0-9]+\.[0-9]+([-.][0-9A-Za-z]+)*$ ]]; then
    printf 'mise latest bun returned an unexpected version (%s). Blip was not enabled.\n' "$version" >&2
    return 1
  fi
  base="https://github.com/oven-sh/bun/releases/download/bun-v${version}"
  case "$base" in
    https://github.com/oven-sh/bun/releases/download/bun-v*) ;;
    *)
      echo "Refusing a bun download that is not the https GitHub release. Blip was not enabled." >&2
      return 1
      ;;
  esac
  if ! curl --proto '=https' --proto-redir '=https' --tlsv1.2 --connect-timeout 10 --max-time 60 \
      -fsSL "${base}/SHASUMS256.txt" -o "${preview}/SHASUMS256.txt"; then
    echo "Could not download the bun checksums over https. Blip was not enabled." >&2
    return 1
  fi
  if ! curl --proto '=https' --proto-redir '=https' --tlsv1.2 --connect-timeout 10 --max-time 180 \
      -fsSL "${base}/bun-linux-aarch64.zip" -o "${preview}/bun-linux-aarch64.zip"; then
    echo "Could not download bun-linux-aarch64.zip over https. Blip was not enabled." >&2
    return 1
  fi
  if ! extracted=$(python3 "$root/scripts/groundwork-update.py" verify-bun-archive "$preview"); then
    echo "The bun release failed verification. Blip was not enabled." >&2
    return 1
  fi
  if [[ ! -f $extracted ]]; then
    echo "The bun release archive has no bun executable. Blip was not enabled." >&2
    return 1
  fi
  # Same readelf -lW helper as T3. Failure already printed oven-sh/bun#17627.
  if ! python3 "$root/scripts/groundwork-update.py" check-load-alignment "$extracted"; then
    return 1
  fi
  printf '%s\n' "$version"
}
install_blip() {
  local package executable pair bun_bin resolved listed list_status added
  local checked_version installed_version installed_bun
  local blip_id=nixfred.blip
  local blip_url=https://github.com/nixfred/blip.git
  local -a packages=(jq:jq openssh:ssh libnotify:notify-send wl-clipboard:wl-copy xdg-utils:xdg-open socat:socat)
  added=0
  # ffmpeg and mpv play voice messages. blip-setup names them; they stay optional.
  for pair in "${packages[@]}"; do
    package=${pair%%:*}
    executable=${pair#*:}
    if ! command -v "$executable" >/dev/null; then
      install_package "$package" "$executable"
    fi
  done
  if ! command -v bun >/dev/null; then
    if ! command -v omarchy-install-dev-env >/dev/null; then
      echo "omarchy-install-dev-env is unavailable, so bun cannot be installed for Blip. Blip was not enabled." >&2
      exit 1
    fi
    # Omarchy's dev-env command runs `mise use -g bun@latest`, and mise then runs
    # `bun -v`. Do not use bun's curl installer. The preview above is the gate.
    # Create the directory here: preview_bun_release runs in a command substitution.
    if ! bun_preview_dir=$(mktemp -d); then
      echo "Could not create a temporary directory for the bun release. Blip was not enabled." >&2
      exit 1
    fi
    if ! checked_version=$(preview_bun_release "$bun_preview_dir"); then
      exit 1
    fi
    omarchy-install-dev-env bun
    hash -r
    if ! command -v bun >/dev/null; then
      echo "bun is still unavailable after omarchy-install-dev-env bun. Blip was not enabled." >&2
      exit 1
    fi
    if ! installed_bun=$(timeout --kill-after=2s 15 mise which bun); then
      echo "mise could not resolve the bun shim after install. Blip was not enabled." >&2
      exit 1
    fi
    if [[ -z $installed_bun || ! -x $installed_bun ]]; then
      echo "The resolved bun binary is not executable: ${installed_bun:-missing}. Blip was not enabled." >&2
      exit 1
    fi
    if ! python3 "$root/scripts/groundwork-update.py" check-load-alignment "$installed_bun"; then
      exit 1
    fi
    # Prefer the version in mise's install path. `mise current` is the fallback
    # when that path does not name a release.
    installed_version=""
    case "$installed_bun" in
      */installs/bun/*/bin/bun)
        installed_version=${installed_bun%/bin/bun}
        installed_version=${installed_version##*/}
        ;;
    esac
    if [[ ! $installed_version =~ ^[0-9]+\.[0-9]+\.[0-9]+([-.][0-9A-Za-z]+)*$ ]]; then
      if ! installed_version=$(timeout --kill-after=2s 15 mise current bun); then
        installed_version=""
      fi
      installed_version=${installed_version//$'\r'/}
      read -r installed_version <<<"${installed_version}"
    fi
    if [[ $installed_version != "$checked_version" ]]; then
      if ! command -v omarchy-remove-dev-env >/dev/null || ! omarchy-remove-dev-env bun; then
        printf 'Installed bun (%s) is not the checked release %s, and it could not be removed. bun --version was not run. Blip was not enabled.\n' \
          "${installed_version:-unknown}" "$checked_version" >&2
        exit 1
      fi
      printf 'Installed bun (%s) is not the checked release %s. It was removed before bun --version. Blip was not enabled.\n' \
        "${installed_version:-unknown}" "$checked_version" >&2
      exit 1
    fi
  fi
  bun_bin=$(command -v bun)
  resolved=$bun_bin
  case "$bun_bin" in
    "${MISE_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/mise}"/shims/* | \
      "${MISE_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/mise}"/command-wrappers/bin/*)
      resolved=$(timeout --kill-after=2s 15 mise which bun) || {
        echo "mise could not resolve the bun shim at $bun_bin. Blip was not enabled." >&2
        exit 1
      }
      ;;
  esac
  if [[ -z $resolved || ! -x $resolved ]]; then
    echo "The resolved bun binary is not executable: ${resolved:-missing}. Blip was not enabled." >&2
    exit 1
  fi
  # Reuse the T3 readelf -lW helper. Do not execute bun when this kernel cannot map it.
  if ! python3 "$root/scripts/groundwork-update.py" check-load-alignment "$resolved"; then
    exit 1
  fi
  if ! timeout --kill-after=2s 15 bun --version >/dev/null; then
    echo "bun --version failed, so Blip was not enabled (oven-sh/bun#17627)." >&2
    echo "https://github.com/oven-sh/bun/issues/17627" >&2
    exit 1
  fi
  local add_command="omarchy plugin add ${blip_url} --enable --yes"
  # Literal tilde: the person runs this in their own home directory.
  # shellcheck disable=SC2088
  local setup_command="~/.config/omarchy/plugins/${blip_id}/scripts/blip-setup GATEWAY_USER@GATEWAY_MAGICDNS_NAME"
  if [[ -z ${HYPRLAND_INSTANCE_SIGNATURE:-} ]]; then
    echo "No Hyprland session detected; Blip stays pending until this runs in the Omarchy desktop:"
    echo "  $add_command"
    echo "If that reports the plugin is already installed, do not add it again. Then run:"
    echo "  $setup_command"
    echo "Answer n to the Inter font prompt. Leave tapbacks off. See docs/imessage.md."
    return 0
  fi
  if ! listed=$(omarchy plugin list --json); then
    echo "omarchy plugin list failed, so Blip was not enabled. On the desktop, run:" >&2
    echo "  $add_command" >&2
    exit 1
  fi
  list_status=0
  printf '%s\n' "$listed" | python3 "$root/scripts/groundwork-update.py" plugin-listed "$blip_id" || list_status=$?
  if [[ $list_status -eq 0 ]]; then
    echo "nixfred.blip is already installed; it was left unchanged."
  elif [[ $list_status -eq 1 ]]; then
    omarchy plugin add "$blip_url" --enable --yes
    added=1
  else
    echo "omarchy plugin list --json could not be read, so Blip was not enabled." >&2
    exit 1
  fi
  if [[ $updating -eq 0 || $added -eq 1 ]]; then
    echo "Next, in this desktop session, run:"
    echo "  $setup_command"
    echo "The wizard needs a person at the Mac. It is not run from this installer. See docs/imessage.md."
  fi
}
if [[ $apply_source_only -eq 0 && $with_blip -eq 1 ]]; then
  install_blip
fi

check_elf_alignment() {
  local elf=$1 status=0
  python3 "$root/scripts/groundwork-update.py" check-elf-alignment "$elf" || status=$?
  if [[ $status -eq 0 ]]; then
    return 0
  fi
  if [[ $status -eq 2 ]]; then
    return 2
  fi
  echo "Refusing to treat local inference as installed. ollama.service was not enabled." >&2
  echo "Remove the packages with: sudo pacman -Rns ollama-vulkan ollama" >&2
  exit 1
}
install_local_inference() {
  local vulkan_dir=$test_root/usr/lib/ollama/vulkan elf bin status checked=0
  echo "Local inference is opt-in. This repository has no completed M1 GPU run."
  echo "See docs/local-inference.md. No model is downloaded and ollama.service is not enabled."
  if [[ $updating -eq 1 ]] && local_inference_ready; then
    return 0
  fi
  if ! honeykrisp_icd_present; then
    echo "No Asahi Vulkan ICD in ${test_root}/usr/share/vulkan/icd.d." >&2
    echo "Omarchy's desktop driver is vulkan-aurora. It provides vulkan-asahi and conflicts with the ALARM vulkan-asahi package." >&2
    echo "This layer does not install a second Mesa. Local inference was not installed." >&2
    exit 1
  fi
  omarchy pkg add ollama
  omarchy pkg add ollama-vulkan
  if ! command -v ollama >/dev/null; then
    echo "ollama is still unavailable after omarchy pkg add. The helper may skip packages absent from the current feed." >&2
    exit 1
  fi
  if [[ ! -d $vulkan_dir ]] || ! compgen -G "$vulkan_dir/*" >/dev/null; then
    echo "ollama-vulkan did not install $vulkan_dir. The base ollama package strips its Vulkan libraries, so inference would use the CPU." >&2
    echo "ollama.service was not enabled." >&2
    exit 1
  fi
  while IFS= read -r -d '' elf; do
    status=0
    check_elf_alignment "$elf" || status=$?
    if [[ $status -eq 0 ]]; then
      checked=$((checked + 1))
    fi
  done < <(find "$vulkan_dir" -type f ! -type l -print0)
  if [[ $checked -lt 1 ]]; then
    echo "ollama-vulkan installed no ELF under $vulkan_dir, so the Vulkan backend is not present." >&2
    exit 1
  fi
  bin=$(command -v ollama)
  status=0
  check_elf_alignment "$bin" || status=$?
  if [[ $status -ne 0 ]]; then
    echo "The ollama executable is not an ELF this kernel can map: $bin" >&2
    exit 1
  fi
  if ! command -v vulkaninfo >/dev/null; then
    omarchy pkg add vulkan-tools
  fi
  if ! command -v vulkaninfo >/dev/null; then
    echo "vulkaninfo is still unavailable after omarchy pkg add vulkan-tools." >&2
    exit 1
  fi
  echo "ollama and ollama-vulkan are installed. GPU use is unproven until you run, on this Mac:"
  echo "  python3 scripts/verify-local-inference.py preflight"
  echo "  python3 scripts/verify-local-inference.py download"
  echo "  python3 scripts/verify-local-inference.py run"
}
if [[ $apply_source_only -eq 0 ]]; then
  if [[ $with_local_inference -eq 1 ]]; then
    install_local_inference
  fi

  # One git-default exception (decision 0001): cap git grep at 4 threads. Agents run
  # many searches, and upstream starts one worker per core. The helper rewrites its
  # include when the text differs, and drops every stale grep-threads.gitconfig path.
  # A failure here is reported but does not stop setup.
  grep_threads_status=0
  python3 "$root/scripts/groundwork-grep-threads.py" apply || grep_threads_status=$?
  exit_if_interrupted "$grep_threads_status"
  if [[ $grep_threads_status -ne 0 ]]; then
    echo "grep.threads was not set. Run groundwork-update after fixing the message above." >&2
  fi

  # Commit identity guard (decision 0017, groundwork-core/docs/commit-identity.md). User-level
  # hooks call the pinned core script in place, are enabled only in owned repositories via includeIf,
  # and Claude Code attribution is filled in only where unset. Opt out with
  # groundwork-commit-guard off. A failure here is reported but does not stop setup.
  commit_guard_status=0
  python3 "$root/scripts/groundwork-commit-guard.py" apply --guard "$root/core/commit-guard/commit-identity-guard.sh" || commit_guard_status=$?
  exit_if_interrupted "$commit_guard_status"
  if [[ $commit_guard_status -ne 0 ]]; then
    echo "The commit identity guard was not fully applied. Run groundwork-update after fixing the message above." >&2
  fi

  # Owner-routed GitHub HTTPS credentials and gh wrapper (issues #187, #191;
  # groundwork-core/git-credential). Calls core/git-credential/setup-github-https.sh
  # with --install-gh-wrapper ~/.local/state/omarchy/agent-accounts/bin (ahead of
  # mise installs, mise shims, ~/.local/bin, and /usr/bin on Omarchy PATH) only for
  # mapped accounts logged in to gh; skips unlogged-in accounts cleanly without
  # leaving the helper active for them or writing SSH-to-HTTPS insteadOf rewrites.
  # A failure here is reported and does not stop setup.
  echo "Checking GitHub HTTPS credential helper..."
  git_cred_status=0
  python3 "$root/scripts/groundwork-git-credential.py" apply || git_cred_status=$?
  exit_if_interrupted "$git_cred_status"
  if [[ $git_cred_status -ne 0 ]]; then
    echo "GitHub HTTPS credentials were not fully applied. Run groundwork-update after fixing the message above." >&2
  fi

  # Opt-in, per-user git-filter-repo for history purges. See docs/git-filter-repo.md. The helper
  # never needs root and never runs a history rewrite.
  if [[ $with_git_filter_repo -eq 1 ]]; then
    bash "$root/scripts/install-git-filter-repo.sh"
  fi
fi

# Syncthing is a default on every Groundwork machine (groundwork-core/docs/syncthing.md).
# This Mac mini is the always-on peer, so lingering starts the user service at boot.
# The helper holds the contract: tailnet-only listen addresses, the two shared
# folders, and groundwork syncthing-pair. It waits, rather than failing setup,
# when Tailscale has no address yet.
syncthing_problem=""
syncthing_pending_note=""
install_syncthing() {
  local bin status=0 apply_status=0 pending="" syncthing_changed=0
  local -a syncthing_args=(apply)
  syncthing_pending_note=""
  command -v syncthing >/dev/null || syncthing_changed=1
  install_package syncthing
  bin=$(command -v syncthing)
  # Apple Silicon kernels use 16 KiB pages. A non-ELF wrapper is skipped here;
  # the helper refuses a PATH copy that is not the one the service runs.
  # Only an ELF needs the check; a wrapper script skips the interpreter start.
  if [[ $(head -c 4 "$bin") == $'\x7f'ELF ]]; then
    python3 "$root/scripts/groundwork-update.py" check-elf-alignment "$bin" || status=$?
  fi
  if [[ $status -ne 0 && $status -ne 2 ]]; then
    echo "Refusing to treat Syncthing as installed. syncthing.service was not enabled." >&2
    echo "If the reason above is the package itself, remove it with: sudo pacman -Rns syncthing" >&2
    exit 1
  fi
  if syncthing_linger_needed; then
    syncthing_changed=1
    if ! sudo loginctl enable-linger "$syncthing_user"; then
      pending="Lingering is not enabled, so Syncthing starts at login instead of boot."
      echo "Could not enable lingering for $syncthing_user. $pending Rerun groundwork-update." >&2
    fi
  fi
  if [[ $updating -eq 1 && $syncthing_changed -eq 0 ]]; then
    syncthing_args+=(--quiet-unchanged)
  fi
  python3 "$root/scripts/groundwork-syncthing.py" "${syncthing_args[@]}" || apply_status=$?
  case $apply_status in
    0) ;;
    75)
      pending="${pending:+$pending }Syncthing is waiting for Tailscale to have an address."
      echo "Syncthing is waiting for Tailscale to have an address. Rerun groundwork-update after tailnet sign-in." >&2
      ;;
    *)
      # Register first so the update commands exist for the retry.
      syncthing_problem="Syncthing could not be applied (exit $apply_status). Fix the message above and rerun."
      pending="${pending:+$pending }$syncthing_problem"
      ;;
  esac
  syncthing_pending_note=$pending
  # An update reads this to report a warning instead of a clean success. The
  # updater validates the path, so only start it when the marker must change.
  local marker=${XDG_STATE_HOME:-$HOME/.local/state}/groundwork/syncthing-pending
  if [[ -n $pending ]]; then
    if [[ -L $marker || ! -f $marker || $(<"$marker") != "$pending" ]]; then
      python3 "$root/scripts/groundwork-update.py" marker write syncthing-pending "$pending"
    fi
  elif [[ -e $marker || -L $marker ]]; then
    python3 "$root/scripts/groundwork-update.py" marker remove syncthing-pending
  fi
}
[[ $apply_source_only -eq 0 ]] && install_syncthing

# Save this run's choices before any offer, so an unanswered or interrupted
# prompt cannot lose them. Offers below save again only when a decline changed.
register_choices() {
  python3 "$root/scripts/groundwork-update.py" register "$root" "$with_keyd" "$with_screen_sharing" \
    "${GROUNDWORK_OBSIDIAN_VAULT:-$HOME/Documents/Obsidian/my_obsidian_vault}" "$with_blip" "$with_local_inference" \
    "$declined_migrations" "$with_git_filter_repo" "$with_tmp_on_disk" "$with_easyeffects" "$with_tailscale" \
    "$with_antigravity" "$with_rex" "$with_agent_tuning"
}
[[ $apply_source_only -eq 0 ]] && register_choices
saved_declines=$declined_migrations

# Detect and offer, never force (decision 0014). An app installed another way
# than Omarchy's own installer is reported. It moves only after consent: a yes
# at the setup prompt, or --migrate-to-omarchy-installers. Updates and runs
# without a terminal only print one line. A no is saved with the setup choices.
# Offers run last so a failed migration never skips the rest of setup. To add
# an app, detect it and call offer_omarchy_migration with an id, the current
# and preferred methods, the plan, and a function that returns nonzero, after
# printing why, on failure.
migration_offered=0
migration_failed=0
migration_declined() {
  [[ ,$declined_migrations, == *",$1,"* ]]
}
remember_migration_decline() {
  migration_declined "$1" || declined_migrations=${declined_migrations:+$declined_migrations,}$1
}
forget_migration_decline() {
  local id kept="" ids=()
  IFS=, read -r -a ids <<<"$declined_migrations"
  for id in "${ids[@]}"; do
    [[ -z $id || $id == "$1" ]] || kept=${kept:+$kept,}$id
  done
  declined_migrations=$kept
}
print_migration_notice() {
  local id=$1 app=$2 current=$3 preferred=$4 command
  printf -v command 'cd %q && ./install.sh --migrate-to-omarchy-installers' "$root"
  echo "$app is installed as $current; Omarchy's preferred method is $preferred (migration $id). To migrate, run: $command"
  if [[ -n ${GROUNDWORK_MIGRATION_NOTICES_FILE:-} && ! -L $GROUNDWORK_MIGRATION_NOTICES_FILE ]]; then
    printf '%s\n' "$id" >>"$GROUNDWORK_MIGRATION_NOTICES_FILE" 2>/dev/null || true
  fi
}
# Seconds the prompt may wait, or 0 to skip it. A yes must leave the move at
# least 180 seconds of the apply deadline that setup passes in, so under 300
# seconds left there is no prompt. The wait is at most 300 seconds. Tests may
# lower the deadline and shorten the wait.
migration_prompt_seconds() {
  local deadline=${GROUNDWORK_APPLY_DEADLINE_SECONDS:-900} remaining budget
  if [[ ${GROUNDWORK_TESTING:-} == 1 && ${GROUNDWORK_TEST_APPLY_DEADLINE_SECONDS:-} =~ ^[0-9]+$ ]]; then
    deadline=$GROUNDWORK_TEST_APPLY_DEADLINE_SECONDS
  fi
  [[ $deadline =~ ^[0-9]+$ ]] || deadline=900
  remaining=$((deadline - SECONDS))
  if ((remaining < 300)); then
    echo 0
    return 0
  fi
  budget=$((remaining - 180))
  if ((budget > 300)); then
    budget=300
  fi
  if [[ ${GROUNDWORK_TESTING:-} == 1 && ${GROUNDWORK_MIGRATION_PROMPT_SECONDS:-} =~ ^[0-9]+$ ]] &&
    ((GROUNDWORK_MIGRATION_PROMPT_SECONDS < budget)); then
    budget=$GROUNDWORK_MIGRATION_PROMPT_SECONDS
  fi
  echo "$budget"
}
offer_omarchy_migration() {
  local id=$1 app=$2 current=$3 preferred=$4 plan=$5 migrate=$6 answer command seconds status
  migration_offered=1
  printf -v command 'cd %q && ./install.sh --migrate-to-omarchy-installers' "$root"
  if [[ $migrate_requested -eq 0 ]]; then
    if migration_declined "$id"; then
      [[ $updating -eq 1 ]] || echo "$app stays on $current, as you chose. To move it to $preferred, run: $command"
      return 0
    fi
    # read -p prompts on stderr, so all three must be the terminal.
    if [[ $updating -eq 1 || ! -t 0 || ! -t 1 || ! -t 2 ]]; then
      print_migration_notice "$id" "$app" "$current" "$preferred"
      return 0
    fi
    seconds=$(migration_prompt_seconds)
    if ((seconds > 0)); then
      printf '%s\n' "$app is installed as $current. Omarchy's preferred method is $preferred." "$plan"
    fi
    while true; do
      if ((seconds < 1)); then
        echo "Too little of this setup run is left to move $app safely, so it was not offered now."
        print_migration_notice "$id" "$app" "$current" "$preferred"
        return 0
      fi
      status=0
      read -r -t "$seconds" -p "Migrate $app now? [y/N] " answer || status=$?
      if [[ $status -ne 0 ]]; then
        echo
        if ((status > 128)); then
          echo "No answer within $seconds seconds, so $app was left as it is. Setup asks again next time."
        else
          echo "No answer, so $app was left as it is. Setup asks again next time."
        fi
        print_migration_notice "$id" "$app" "$current" "$preferred"
        return 0
      fi
      case ${answer,,} in
        y | yes) break ;;
        '' | n | no)
          remember_migration_decline "$id"
          echo "Kept $app as $current. Setup will not ask again. To migrate later, run: $command"
          return 0
          ;;
        *)
          echo "Answer y or n."
          seconds=$(migration_prompt_seconds)
          ;;
      esac
    done
  fi
  echo "Migrating $app to $preferred."
  if ! "$migrate"; then
    migration_failed=1
    return 0
  fi
  forget_migration_decline "$id"
}

migrate_bitwarden_to_native() {
  local running executable
  if ! running=$(flatpak ps --columns=application 2>/dev/null); then
    echo "flatpak ps failed, so this run cannot tell whether Bitwarden is running. Nothing was changed." >&2
    return 1
  fi
  if [[ $'\n'$running$'\n' == *$'\n'"$bitwarden_flatpak"$'\n'* ]]; then
    echo "The Bitwarden Flatpak is running. Quit Bitwarden, then rerun ./install.sh --migrate-to-omarchy-installers. Nothing was changed." >&2
    return 1
  fi
  if executable=$(bitwarden_foreign_command); then
    echo "$executable is not from Omarchy's bitwarden package, so the Bitwarden Flatpak was kept. Move that command aside, then rerun ./install.sh --migrate-to-omarchy-installers. Nothing was changed." >&2
    return 1
  fi
  if ! install_native_bitwarden; then
    echo "Omarchy's bitwarden package is not usable here, so the Bitwarden Flatpak was kept unchanged." >&2
    return 1
  fi
  # No --delete-data: the Flatpak's ~/.var/app directory stays for recovery.
  if ! flatpak --user uninstall --noninteractive "$bitwarden_flatpak" || bitwarden_flatpak_installed; then
    echo "The bitwarden package is installed, but the Flatpak is still there. Finish with: flatpak --user uninstall $bitwarden_flatpak" >&2
    return 1
  fi
  echo "Bitwarden now uses Omarchy's bitwarden package. Sign in again in the app. The Flatpak's data in ~/.var/app/$bitwarden_flatpak was kept."
}
apply_bitwarden_migration_step() {
  if [[ $bitwarden_native_failed -eq 0 ]] && bitwarden_flatpak_installed && bitwarden_native_available; then
    offer_omarchy_migration bitwarden-flatpak "Bitwarden desktop" "the user Flatpak $bitwarden_flatpak" \
      "Omarchy's bitwarden package" \
      "Migrating installs bitwarden with omarchy pkg add, as Omarchy's Install > Service > Bitwarden does, unless that package is already installed. It checks that the package's bitwarden-desktop command and ELF files work on this kernel, then runs flatpak --user uninstall $bitwarden_flatpak. Your vault stays in your Bitwarden account; sign in again in the new app. The Flatpak's local data in ~/.var/app/$bitwarden_flatpak is kept. To undo, run flatpak --user install flathub $bitwarden_flatpak and omarchy pkg drop bitwarden. Quit Bitwarden first." \
      migrate_bitwarden_to_native
  fi
}
[[ $apply_source_only -eq 0 ]] && apply_bitwarden_migration_step
migrate_brave_to_omarchy() {
  if brave_package_command; then
    assess_brave
  elif brave_remembered brave-rejected; then
    echo "The brave-bin version available here already failed on this $(brave_page_kib) KiB-page kernel, so it was not installed again. $(brave_default_sentence)" >&2
    brave_usable=0
    return 1
  else
    brave_remembered brave-accepted || true
    add_and_assess_brave || true
  fi
  # The failed check already printed its one line, naming the default.
  [[ $brave_usable -eq 1 ]] || return 1
  echo "Brave now uses Omarchy's brave-bin package. $(omarchy_base_browser_name) stays installed. The Flatpak and ~/.var/app/$brave_flatpak were kept. Import data at brave://settings/importData."
}
migrate_default_browser_to_brave() {
  local current base_id base_name
  base_id=$(omarchy_base_browser_id)
  base_name=$(omarchy_base_browser_name)
  if ! omarchy default browser brave; then
    echo "omarchy default browser brave failed, so the default browser was not changed. $(brave_default_sentence)" >&2
    return 1
  fi
  current=$(brave_current_default)
  if [[ $current != brave ]]; then
    echo "omarchy default browser brave did not leave Brave as the default (the default is ${current:-unknown})." >&2
    return 1
  fi
  echo "Brave is the default browser. $base_name stays installed. Web apps open in Brave; sign-ins that exist only in $base_name stay there. To switch back, run omarchy default browser $base_id."
}
apply_brave_migration_step() {
  if brave_installer_supports && ! brave_package_command; then
    brave_current=
    if brave_flatpak_installed; then
      brave_current="the user Flatpak $brave_flatpak"
    elif brave_foreign=$(command -v brave 2>/dev/null); then
      brave_current="$brave_foreign, which brave-bin does not own"
    fi
    if [[ -n $brave_current ]] && brave_remembered brave-rejected; then
      # Same rule as a missing Brave: a version that already failed is not installed again.
      echo "The brave-bin version available here already failed on this $(brave_page_kib) KiB-page kernel, so it was not installed again. $(brave_default_sentence)" >&2
      brave_current=
    fi
    if [[ -n $brave_current ]]; then
      offer_omarchy_migration brave-flatpak "Brave" "$brave_current" \
        "omarchy-install-browser brave" \
        "Migrating runs omarchy-install-browser brave, then checks that brave-bin's ELF files and a short launch work on this kernel. $(omarchy_base_browser_name) stays installed. The Flatpak and ~/.var/app/$brave_flatpak are kept. Import bookmarks and passwords at brave://settings/importData. To undo a package this run adds, run omarchy-remove-browser brave." \
        migrate_brave_to_omarchy
    fi
  fi
  # Default browser (decision 0015). The first time a brave-bin passes both
  # checks on this page size, and Omarchy's shipped base browser (Chromium or
  # Google Chrome) is still the default or no default is set (groundwork-core
  # docs/browser.md), Groundwork runs omarchy default browser brave itself, unless
  # that move was declined before. After that a default the user picks is left
  # alone, and a Brave that is not the default is only offered.
  if [[ $brave_usable -eq 1 ]]; then
    if ! command -v omarchy-default-browser >/dev/null; then
      echo "omarchy-default-browser, which omarchy default browser runs, is missing, so Brave was not made the default. $(omarchy_base_browser_name) stays the default." >&2
    else
      brave_default=$(brave_current_default)
      if [[ $brave_default == brave ]]; then
        :
      elif [[ $brave_first_acceptance -eq 1 ]] && (is_omarchy_base_browser "$brave_default" || [[ -z $brave_default ]]) &&
        ! migration_declined default-browser-brave; then
        migrate_default_browser_to_brave || true
      else
        brave_default=${brave_default:-nothing}
        offer_omarchy_migration default-browser-brave "Brave" \
          "not the default browser (the default is $brave_default)" \
          "the default browser via omarchy default browser brave" \
          "This runs omarchy default browser brave. $(omarchy_base_browser_name) stays installed. Web apps then open in Brave, and sign-ins that exist only in $(omarchy_base_browser_name) stay there. To undo, run omarchy default browser $(omarchy_base_browser_id). Import data at brave://settings/importData if you want it." \
          migrate_default_browser_to_brave
      fi
    fi
  fi
  if [[ $brave_first_acceptance -eq 1 && $brave_usable -eq 1 ]]; then
    python3 "$root/scripts/groundwork-update.py" accept-brave >/dev/null
  fi
}
[[ $apply_source_only -eq 0 ]] && apply_brave_migration_step
# T3 Code (decision 0020, id t3-cli). The bun CLI from t3.codes/install.sh
# moves to Omarchy's installer with consent, or on its own in the one case
# below, and never while T3 Code or that CLI runs. ~/.t3, ~/.config/t3code*,
# and ~/.cache/t3code-updater stay.
# Points ~/.local/bin/t3 at the app's CLI, in place of the link to $1. After
# the swap, the old target is recorded: --keep-standalone-t3 restores it, and a
# link that points back into the runtime builds after a switch is never
# switched again without asking. A failed swap records nothing, so a later run
# can still switch; a failed record puts the old link back.
switch_t3_link() {
  local old=$1 temporary
  temporary="$t3_link.groundwork-$$"
  if ! ln -s "$t3_app_cli" "$temporary" || ! mv -Tf "$temporary" "$t3_link"; then
    rm -f -- "$temporary"
    echo "$t3_link could not be pointed at $t3_app_cli. It still points at $old." >&2
    return 1
  fi
  if [[ $(readlink "$t3_link") != "$t3_app_cli" ]]; then
    echo "$t3_link does not point at $t3_app_cli after the change. Check it, then rerun." >&2
    return 1
  fi
  if ! python3 "$root/scripts/groundwork-update.py" marker write t3-cli-switched "$old"; then
    if ln -s "$old" "$temporary" && mv -Tf "$temporary" "$t3_link"; then
      echo "Could not record the old t3 link in $t3_switch_marker, so $t3_link was put back on $old." >&2
    else
      rm -f -- "$temporary"
      echo "Could not record the old t3 link in $t3_switch_marker. $t3_link now points at $t3_app_cli; to go back, point it at $old." >&2
    fi
    return 1
  fi
  echo "t3 now runs T3 Code's bundled CLI ($t3_link -> $t3_app_cli)."
  [[ -x $t3_app_cli ]] || echo "Open T3 Code once from the app launcher; it then writes $t3_app_cli."
  echo "Kept $t3_home (threads, settings, theme), ~/.config/t3code, ~/.config/t3code-v2, ~/.config/t3code-flags.conf, and ~/.cache/t3code-updater."
  echo "The old CLI builds in $t3_home/runtime/versions are safe to delete. To undo, run: $(printf 'cd %q && ./install.sh --keep-standalone-t3' "$root")"
}
migrate_t3_cli_to_omarchy() {
  local old reason temporary
  old=$(readlink "$t3_link") || {
    echo "$t3_link could not be read. Nothing was changed." >&2
    return 1
  }
  if reason=$(python3 "$root/scripts/groundwork-t3-launcher.py" running); then
    echo "${reason:-T3 Code may be running}. Quit T3 Code and stop its t3 CLI, then rerun ./install.sh --migrate-to-omarchy-installers. Nothing was changed." >&2
    return 1
  fi
  if [[ ! -e $t3_appimage ]]; then
    # The app is missing, so Omarchy's installer runs and its build is checked.
    # The CLI link changes only after that passes.
    local status=0
    run_t3_installer || status=$?
    # 3: the build passed, and only Omarchy's theme step did not finish.
    if [[ $status -ne 0 && $status -ne 3 ]]; then
      echo "The bun CLI link $t3_link -> $old was kept." >&2
      return 1
    fi
    [[ $status -ne 3 ]] || t3_problem="omarchy-install-ai-t3-code did not finish; see the message above."
  fi
  # An app that is already installed is not reinstalled: that would download
  # an unchecked newest build over a working one. Only the link changes, to
  # the one Omarchy's installer makes (it leaves a link to elsewhere alone).
  switch_t3_link "$old"
}
# The one move made without asking (decision 0020's exception to 0014). Returns
# 0 when the link was switched, 2 when it waits because T3 Code or the bun CLI
# runs (the next run tries again), and 1 when a condition does not hold, so the
# offer or the notice runs as before. Every condition must hold:
# - no saved decline of t3-cli, and no earlier switch by this layer (an undo sticks);
# - the link is T3's own installer's: T3CODE_INSTALL_BIN_DIR, when set, is
#   ~/.local/bin, and the link resolves to a file inside $t3_home/runtime/versions;
# - the AppImage is installed and matches last-good.json, the record of the
#   build that passed the gate;
# - the app's CLI, $t3_app_cli, is an executable file;
# - neither T3 Code nor the bun CLI runs.
t3_app_checked() {
  [[ -f $t3_appimage && ! -L $t3_appimage ]] || return 1
  # The updater's own helpers read last-good.json and hash the AppImage.
  python3 -B - "$root/scripts/groundwork-update.py" <<'EOF'
import importlib.util
import sys
spec = importlib.util.spec_from_file_location('groundwork_update', sys.argv[1])
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)
try:
    _, record = updater.t3_last_good()
    passed = record is not None and record['sha512'] == updater.t3_sha512(updater.t3_appimage_path())
except (updater.UpdateError, OSError, ValueError):
    passed = False
sys.exit(0 if passed else 1)
EOF
}
auto_switch_t3_cli() {
  local old real versions reason status=0
  ! migration_declined t3-cli || return 1
  [[ ! -e $t3_switch_marker && ! -L $t3_switch_marker ]] || return 1
  [[ -z ${T3CODE_INSTALL_BIN_DIR:-} || $T3CODE_INSTALL_BIN_DIR -ef $(dirname "$t3_link") ]] || return 1
  old=$(readlink "$t3_link") || return 1
  real=$(readlink -e -- "$t3_link" 2>/dev/null) || return 1
  versions=$(readlink -e -- "$t3_home/runtime/versions" 2>/dev/null) || return 1
  [[ $real == "$versions/"* && -f $real ]] || return 1
  [[ -f $t3_app_cli && -x $t3_app_cli ]] || return 1
  t3_app_checked || return 1
  reason=$(python3 "$root/scripts/groundwork-t3-launcher.py" running) || status=$?
  if [[ $status -ne 1 ]]; then
    # An explicit --migrate-to-omarchy-installers gets the offer's refusal.
    [[ $migrate_requested -eq 0 ]] || return 1
    echo "T3 Code's t3 will move to the app's bundled CLI on a later run: ${reason:-T3 Code may be running}."
    return 2
  fi
  echo "Switching $t3_link from the bun CLI ($old) to the T3 Code app's bundled CLI, which passed its check (decision 0020)."
  switch_t3_link "$old" || return 1
}
# --keep-standalone-t3: undo the automatic switch, and save t3-cli as declined
# so no later run switches it again. --migrate-to-omarchy-installers clears it.
keep_standalone_t3_cli() {
  local old real versions temporary
  if t3_cli_installed; then
    old=$(readlink "$t3_link")
  else
    if [[ -L $t3_switch_marker || ! -f $t3_switch_marker ]]; then
      t3_problem+="${t3_problem:+ }--keep-standalone-t3: this layer has not switched $t3_link, so there is nothing to undo. Nothing was changed."
      return 1
    fi
    old=$(<"$t3_switch_marker")
    if [[ $(readlink "$t3_link" 2>/dev/null) != "$t3_app_cli" ]]; then
      t3_problem+="${t3_problem:+ }--keep-standalone-t3: $t3_link no longer points at $t3_app_cli, so it was left alone. Nothing was changed."
      return 1
    fi
    real=$(readlink -e -- "$old" 2>/dev/null) || real=""
    versions=$(readlink -e -- "$t3_home/runtime/versions" 2>/dev/null) || versions=""
    # The record is only trusted for an executable file inside the runtime
    # builds, after every symlink and .. is resolved.
    if [[ $old != "$t3_home/runtime/versions/"* || -z $real || -z $versions || $real != "$versions/"* || ! -f $real || ! -x $real ]]; then
      t3_problem+="${t3_problem:+ }--keep-standalone-t3: the recorded t3 CLI $old is not an executable build in $t3_home/runtime/versions, so $t3_link was left on $t3_app_cli. Nothing was changed."
      return 1
    fi
    temporary="$t3_link.groundwork-$$"
    if ! ln -s "$old" "$temporary" || ! mv -Tf "$temporary" "$t3_link"; then
      rm -f -- "$temporary"
      t3_problem+="${t3_problem:+ }--keep-standalone-t3: $t3_link could not be pointed back at $old. Nothing was changed."
      return 1
    fi
    echo "t3 runs the standalone CLI again ($t3_link -> $old)."
  fi
  remember_migration_decline t3-cli
  echo "Saved t3-cli as declined, so setup and update-all keep $t3_link on the standalone CLI. To move to the app's CLI later, run: $(printf 'cd %q && ./install.sh --migrate-to-omarchy-installers' "$root")"
}
apply_t3_migration_step() {
  [[ $keep_standalone_t3 -eq 0 ]] || keep_standalone_t3_cli || true
  t3_auto_status=1
  if t3_cli_installed; then
    auto_switch_t3_cli || t3_auto_status=$?
    [[ $t3_auto_status -ne 0 ]] || migration_offered=1
  fi
  if [[ $t3_auto_status -eq 1 ]] && t3_cli_installed && command -v omarchy-install-ai-t3-code >/dev/null; then
    offer_omarchy_migration t3-cli "T3 Code" "the standalone t3 CLI from t3.codes/install.sh ($t3_link -> $(readlink "$t3_link"))" \
      "omarchy-install-ai-t3-code nightly, the T3 Code app with its bundled t3" \
      "Migrating points $t3_link at the app's own CLI, $t3_app_cli, as Omarchy's installer does. When the T3 Code app is missing, it first runs omarchy-install-ai-t3-code nightly --no-launch and checks that build on this kernel. An installed app is not reinstalled. $t3_home (threads, settings, theme, and the old CLI builds), ~/.config/t3code*, and ~/.cache/t3code-updater are kept. To undo, run ./install.sh --keep-standalone-t3. Quit T3 Code and its t3 CLI first." \
      migrate_t3_cli_to_omarchy
  fi
}
save_declined_migrations() {
  if [[ $declined_migrations != "$saved_declines" ]]; then
    register_choices
    saved_declines=$declined_migrations
  fi
}
apply_cursor_notice_step() {
  # Cursor is detect-only. On current Omarchy the cursor-bin package is Omarchy's
  # method; a cursor command that no package owns is reported and never removed.
  cursor_command=$(command -v cursor || true)
  if [[ -n $cursor_command ]] && ! command -v omarchy-install-cursor >/dev/null && command -v pacman >/dev/null &&
    pacman -Si cursor-bin >/dev/null 2>&1 && ! pacman -Qo "$cursor_command" >/dev/null 2>&1; then
    echo "Cursor is installed as $cursor_command, which no pacman package owns; Omarchy's preferred method is the cursor-bin package (omarchy pkg add cursor-bin). This move is manual and is not done for you; see Cursor in docs/apps.md."
  fi
}
if [[ $apply_source_only -eq 1 ]]; then
  return 0
fi
apply_t3_migration_step
# Save a decline before publishing policy. A symlink refusal exits, and the no
# from this run has to already be in omarchy.json.
save_declined_migrations
publish_brave_policy
apply_cursor_notice_step
if [[ $migrate_requested -eq 1 && $migration_offered -eq 0 ]]; then
  echo "No app has a migration this layer can run. Nothing was migrated."
fi

if [[ $migration_failed -eq 1 ]]; then
  echo "A migration to Omarchy's installer did not finish. The rest of setup was applied and saved. Fix the error above, then rerun." >&2
  exit 1
fi
if [[ -n $syncthing_problem ]]; then
  echo "$syncthing_problem" >&2
  exit 1
fi
if [[ -n $t3_problem ]]; then
  echo "$t3_problem" >&2
  exit 1
fi
if [[ -n $tmp_problem ]]; then
  echo "$tmp_problem" >&2
  exit 1
fi
if [[ -n $scratch_problem ]]; then
  echo "$scratch_problem" >&2
  exit 1
fi
if [[ $updating -eq 0 && -n $syncthing_pending_note ]]; then
  echo "Not finished: $syncthing_pending_note" >&2
fi
# Storage defaults (decision 0023). Idempotent. A second run prints nothing
# when discards, fstrim.timer, and the plocate drop-in are already set.
# GROUNDWORK_STORAGE_APPLY lets the helper change a real
# machine; without it the helper refuses.
# $? inside `if !` is 0, so a failed apply would be reported as success.
storage_status=0
GROUNDWORK_STORAGE_APPLY=1 python3 "$root/scripts/groundwork-storage.py" apply || storage_status=$?
if [[ $storage_status -ne 0 ]]; then
  echo "Storage defaults were not fully applied. Fix the message above, then rerun groundwork-update." >&2
  exit "$storage_status"
fi
# Agent-host tuning defaults (decisions 0027 and 0028). Idempotent. A second run
# prints nothing when sysctl, udev, Docker, and app-agents.slice defaults are
# already set or preserved.
if [[ $with_agent_tuning -eq 1 ]]; then
  agent_slice_status=0
  python3 "$root/scripts/groundwork-agent-host.py" apply-user || agent_slice_status=$?
  if [[ $agent_slice_status -ne 0 ]]; then
    echo "User app-agents.slice was not applied. Fix the message above, then rerun groundwork-update." >&2
    exit "$agent_slice_status"
  fi
  agent_host_status=0
  GROUNDWORK_AGENT_HOST_APPLY=1 python3 "$root/scripts/groundwork-agent-host.py" apply || agent_host_status=$?
  if [[ $agent_host_status -ne 0 ]]; then
    echo "Agent-host tuning defaults were not fully applied. Fix the message above, then rerun groundwork-update." >&2
    exit "$agent_host_status"
  fi
fi
if [[ $updating -eq 1 ]]; then
  echo "Groundwork settings applied. Saved keyd, screen-sharing, Blip, local inference, EasyEffects, Tailscale, agent-tuning, and vault choices were preserved."
  exit 0
fi
tailscale_clause=""
if [[ $with_tailscale -eq 1 ]]; then
  tailscale_clause=", Tailscale"
fi
if [[ $freetube_ready -eq 1 && $bitwarden_ready -eq 1 ]]; then
  echo "Trackpad configuration, T3 Code, Herdr${tailscale_clause}, Obsidian, Bitwarden, and FreeTube are installed."
elif [[ $freetube_ready -eq 1 ]]; then
  echo "Trackpad configuration, T3 Code, Herdr${tailscale_clause}, Obsidian, and FreeTube are installed."
  echo "Bitwarden desktop was not installed."
elif [[ $bitwarden_ready -eq 1 ]]; then
  echo "Trackpad configuration, T3 Code, Herdr${tailscale_clause}, Obsidian, and Bitwarden are installed."
  echo "FreeTube was not installed."
else
  echo "Trackpad configuration, T3 Code, Herdr${tailscale_clause}, and Obsidian are installed."
  echo "Bitwarden desktop was not installed."
  echo "FreeTube was not installed."
fi
if [[ $brave_usable -eq 1 ]]; then
  echo "Brave is installed, and $(omarchy_base_browser_name) stays. See docs/apps.md."
fi
echo "Next time, run update-all for maintenance or groundwork-update for configuration only."
echo "Open Obsidian with Super+Shift+O; finish vault, sync, and Bitwarden sign-in using docs/apps.md."
if [[ $with_easyeffects -eq 1 ]]; then
  echo "Open Easy Effects from Super+Space. Sound stays uncolored until you add a preset; per-output presets are in docs/apps.md#easyeffects."
fi
echo "Remote access still requires your sign-in and tailnet policy; see docs/remote-access.md."
if [[ $with_tailscale -eq 1 ]]; then
  echo "After reviewing the tailnet policy, enable private SSH with: sudo tailscale set --ssh"
fi
echo "Verify the setup using the first-run checklist in README.md."
if [[ $antigravity_bound -eq 1 ]]; then
  echo "Git and SSH account settings were left alone. Desktop bindings added here are Super+F12 for remote passthrough and Super+Shift+V for Antigravity."
else
  echo "Git and SSH account settings were left alone. The desktop binding added here is Super+F12 for remote passthrough."
fi
