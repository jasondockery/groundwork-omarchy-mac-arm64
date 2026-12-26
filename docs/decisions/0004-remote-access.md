# 0004. Remote access and AI workbench

Use Tailscale for private recovery and Herdr/T3 Code for AI-assisted development. `./install.sh` installs Herdr, finishes Tailscale through Omarchy's service helpers ([0025](0025-tailscale-omarchy-setup.md)), and reconciles the official T3 Code Nightly CLI. It does not sign in to the user's tailnet or enable a public endpoint.

Follow [private access between your machines](../remote-access.md) for Omarchy installation, and the [shared guide](https://github.com/jasondockery/groundwork-core/blob/main/docs/tailscale.md) for policy, platform differences, and two-way acceptance checks. After reviewing that policy, complete these steps in the local terminal:

```bash
sudo tailscale up --accept-routes --timeout=5m
sudo tailscale set --ssh
tailscale status
```

Use the device's MagicDNS name from another approved tailnet device. Keep personal-device key expiry enabled, use device approval and multi-factor authentication, and use owner-scoped grants plus SSH check mode. Tailscale SSH needs both network access to port 22 and an SSH policy; a default allow-all rule is broader than this setup needs. Do not put device names, addresses, auth keys, or account identifiers in this repo. GitHub SSH remains a separate credential and continues to use the user's own `~/.ssh/config` and key.

On the Omarchy desktop, the edge image already includes Herdr and tmux. Start Herdr with Omarchy's `Super+Ctrl+Return` shortcut, or start it from a terminal. Keep Omarchy's stock `Ctrl+Space` tmux prefix, `Super+K` desktop help, and `Super+Alt+K` tmux help. T3 Code's `t3` command starts the local web interface; install and authenticate at least one coding-agent provider separately before creating agent threads.

WayVNC is now included by default for the requested Mac-to-Omarchy screen sharing. Its user service starts with the desktop, generates a local password once, and listens only on an online Tailscale IPv4 address. Apple's client needs legacy VNC authentication; Tailscale supplies transport encryption. See [automatic desktop sharing](../remote-access.md#automatic-desktop-sharing) for access policy, credentials, startup, acceptance, and removal. `--without-screen-sharing` leaves an existing setup unchanged. RustDesk, Sunshine, and external KVM devices remain outside Groundwork's defaults, and Groundwork does not configure Moonlight, which Omarchy offers under Install → Gaming (upgraded installs from earlier Omarchy versions keep it). See the shared [Groundwork AI tools and remote access guide](https://github.com/jasondockery/groundwork-core/blob/main/docs/ai-tools-and-remote-access.md) and Tailscale's [security best practices](https://tailscale.com/docs/reference/best-practices/security).

Apple Screen Sharing sends Command as Alt and Option as Super. The WayVNC process loads a private XKB option, `groundwork:apple_vnc`, through `XKB_CONFIG_EXTRA_PATH`, so Command sets Super and Option sets Alt on the virtual keyboard WayVNC publishes. Existing Super and Alt bindings then match the viewing keyboard's labels. Shift, Control, attached keyboards, and Omarchy's stock bindings stay as shipped. Right Alt remains AltGr where a layout uses it for level 3. `lv3:lalt_switch` is replaced (left Alt is no longer level 3) while Right Alt keeps working. The password file is unchanged.

## Upstream direction on remote desktop (checked 2026-10-28)

WayVNC stays the default here, unchanged. Omarchy has not adopted it, and its direction differs:

- **gliff over SSH.** [omacom/omarchy#14712](https://github.com/omacom/omarchy/pull/14712) (merged 2026-10-09) put `gliff`, a Hyprland remote desktop over SSH, in the base package set, and Omarchy's edge repository now builds it for aarch64. The same change adds the `omarchy.remote-session` service and a Remote Session bar indicator that lights up while a `gliff-server` process runs and names the SSH client. It detects gliff by process name, so a WayVNC session does not light it. This is merged to `quattro` (so on edge) and in the v4.5.0 release candidates; the newest stable release is v4.0.6. gliff needs Hyprland on both machines, so macOS cannot be its client.
- **Sunshine and Moonlight.** `plans/remote.md` in omacom/omarchy is a plan, not shipped behavior. It would finish Sunshine hosting with Moonlight (which Omarchy offers under Install → Gaming; earlier installs preinstalled it) as Omarchy's one blessed path, with a virtual headless display and a terminal PIN pairing flow. Its rejected approaches name WayVNC ("unencrypted-by-default, software-encoded") and RustDesk.

Both were read at Omarchy v4.5.0-rc2. Neither changes this repo's behavior: Apple's Screen Sharing needs a VNC server, which gliff and Sunshine are not, and the Tailscale-only binding above is what makes legacy VNC authentication acceptable. Revisit if Sunshine hosting ships in a stable Omarchy release and we want to drop legacy VNC authentication, which means replacing Apple's Screen Sharing with another client: Moonlight (a macOS build exists today) or a VNC viewer that supports WayVNC's VeNCrypt or RSA-AES security types (not tested here), or if Omarchy's remote-session indicator starts covering VNC servers.
