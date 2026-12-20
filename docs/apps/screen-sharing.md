# Desktop sharing (WayVNC): agent rules

Moved from `AGENTS.md`. User guidance: [remote access](../remote-access.md). Decision: [0004](../decisions/0004-remote-access.md).

- Default desktop sharing uses WayVNC via the Groundwork-owned user service/helper. Generate and preserve local credentials, wait for an online Tailscale IPv4 address, and bind only that address.
- When its unit, helper, or WayVNC config changed and `WAYLAND_DISPLAY` is unset (SSH or cron), an inactive unit stays stopped and the restart record is cleared. When `WAYLAND_DISPLAY` is set, the unit restarts even if it is inactive. Print the session-drop warning only when a restart actually runs.
- Never expose legacy Apple-compatible VNC authentication on LAN/all interfaces, publish credentials, disable the lock screen, or claim pre-login/headless recovery.
- `--without-screen-sharing` leaves an existing setup alone; shared port policy stays in Core.
- WayVNC's private keymap makes Apple Screen Sharing's Command follow existing Super bindings and Option follow existing Alt bindings. Leave Omarchy's global keymap and attached keyboards unchanged.
- Outbound VNC control of remote Macs installs `remmina` and `libvncserver` from Arch Linux ARM `extra` via `omarchy pkg add` (issue #173). `packages/hypr/.config/hypr/passthrough.lua` (stowed with `packages/hypr` and loaded from `input.lua` via `pcall(require, "hypr.passthrough")`, ignoring only a missing module so an update interrupted before stow does not break Hyprland while still raising syntax or runtime errors) adds the `Super+F12` `passthrough` submap toggle so local Hyprland `Super` shortcuts do not intercept Mac shortcuts while Remmina is focused. `groundwork-doctor` checks read-only for `remmina`, `/usr/lib/remmina/plugins/remmina-plugin-vnc.so`, and `/usr/lib/libvncclient.so*` without launching Remmina.
