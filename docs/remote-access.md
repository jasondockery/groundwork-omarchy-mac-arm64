# Tailscale on Omarchy Mac

The [shared Tailscale guide in groundwork-core](https://github.com/jasondockery/groundwork-core/blob/main/docs/tailscale.md) owns tailnet policy, MFA, device approval, key expiry, MagicDNS, platform capabilities, and two-way connection checks. Read it once for all your machines. This page owns only the Omarchy setup steps.

## Install and sign in

`./install.sh` finishes Tailscale the way Omarchy does. It asks `omarchy-runs-tailscale` (falling back to `omarchy-installed-service-tailscale` on older Omarchy releases) whether the service is already there. When that check says the service is missing, setup adds the package with `omarchy-pkg-add tailscale` and enables `tailscaled`. Sign-in stays a command you run yourself, so setup can finish when nobody is at the keyboard.

When this machine still needs a tailnet login, setup prints this command and exits successfully:

```bash
sudo tailscale up --accept-routes --timeout=5m
```

Open the URL it prints and approve the device in your tailnet if required. If it times out waiting for approval, finish approval and retry. On an already configured device, preserve its current options if `tailscale up` asks for them; do not add `--reset` to silence that message.

After that login, run `groundwork-update`. Setup then sets your user as the Tailscale operator, enables Taildrop so received files land in `~/Downloads`, enables the `omarchy.tailscale` bar plugin, and installs the Tailscale Admin Console app. A machine that is already signed in gets those four steps during setup. A later run leaves them alone when they are already in place.

`--without-tailscale` saves `"tailscale": false` in `~/.config/groundwork/omarchy.json` and leaves an existing Tailscale install alone. `--with-tailscale` is the default and removes that saved opt-out. See [decision 0025](decisions/0025-tailscale-omarchy-setup.md).

Review the shared guide's owner-scoped network grant and SSH check-mode policy before enabling inbound Tailscale SSH:

```bash
sudo tailscale set --ssh
tailscale status
```

`set` changes only the named preference. Tailscale SSH handles port 22 on the Tailscale interface; a public OpenSSH daemon, router forwarding, exit node, and Funnel are unnecessary. Existing ordinary SSH on other interfaces is independent. No tailnet policy, account identifiers, reusable auth keys, or SSH keys are stored here. Upstream Omarchy edge also ships `omarchy-tailscale-bridge` (`/usr/share/omarchy/bin/omarchy-tailscale-bridge`) for bridging a second tailnet via a userspace `tailscaled`; it is available upstream and not adopted by this layer.

## Verify and use

```bash
systemctl is-active tailscaled
tailscale status
```

From another approved machine signed in to the same personal tailnet:

```bash
tailscale ping MACHINE
ssh LOCAL_USER@MACHINE
```

Replace the uppercase placeholders with the Omarchy device's MagicDNS name and local login. Ping checks the Tailscale path, not the SSH access policy. In the remote shell, confirm `hostname`, then run `tmux attach` or `herdr`. Detach with `Ctrl+Space`, then `d`. Test access in both directions using each destination OS's supported SSH setup; the macOS app and Windows host use ordinary SSH servers rather than Tailscale SSH.

Keep T3 Code Nightly on loopback. Use the shared guide's SSH-tunnel pattern with T3's actual listening port, so you can inspect agents remotely without exposing its web interface.

## Automatic desktop sharing

The default installer also installs WayVNC and enables the user service `groundwork-screen-share.service`. It starts with your graphical desktop, waits for Tailscale to be signed in and online, and binds only that machine's current Tailscale IPv4 address on TCP 5900. The listening socket is also restricted to the `tailscale0` interface with `SO_BINDTODEVICE` before WayVNC inherits it; an unsupported or denied interface binding fails closed. This rejects LAN-routed traffic to the Tailscale address even without UFW. The socket sets `SO_REUSEADDR` before binding, so a restart can take the same address while a previous client connection is in `TIME_WAIT`. This service waits when the previous listener didn't set `SO_REUSEADDR`, then binds. The journal line `Screen sharing is waiting for TCP 5900 to be released.` means that wait is in progress. It stops the listener on logout from Tailscale and rebinds when the address changes. It never falls back to a LAN address or `0.0.0.0`. `./install.sh --without-screen-sharing` skips this setup and leaves an existing service unchanged.

In a local terminal, show the generated password:

```bash
groundwork-screen-share password
```

Save it in your password manager. Setup preserves it on rerun and stores it only in `~/.config/groundwork/remote-desktop/wayvnc.conf`, mode 0600 inside a private directory. Do not paste that file or password into GitHub, chat, or installation logs. The password command refuses captured output.

On a Mac, use Finder → Go → Connect to Server and enter `vnc://MACHINE`, replacing `MACHINE` with this Mini's MagicDNS name or its current Tailscale address. Use the generated VNC password, not the Linux login password. Apple's Screen Sharing client requires [WayVNC's legacy VNC authentication mode](https://github.com/any1/wayvnc#des-authentication-legacy), which uses only eight password characters and does not encrypt the VNC session itself. This service requires Tailscale's encrypted connection and never exposes that mode on the LAN.

Apple Screen Sharing sends Command as Alt and Option as Super, because that is how its VNC keyboard message addresses a Mac. Filling the viewer's display does not change those symbols. This service gives WayVNC a private keymap, used only by the virtual keyboard WayVNC creates, that makes Command set Super and Option set Alt. The translation is per WayVNC process, not per viewer: WayVNC applies that keymap to every client and to QEMU extended key events, so a Linux or Windows viewer gets the swapped modifiers as well. Set `GROUNDWORK_SCREEN_SHARE_APPLE_MODIFIERS=0` in the user service environment to skip appending the option and leave WayVNC's own modifiers in place; any other value leaves the swap on. Existing Omarchy bindings then match the labels on the viewing keyboard: Command+1 through Command+9 select workspaces, Command+Tab goes to the next workspace, and Option+Tab goes to the next window. Command+Minus expands the window left, Command+Equal shrinks it left, and Command+Shift+Equal expands it down. Screen zoom is Command+Ctrl+Z; press it again to zoom further. Command+Ctrl+Option+Z zooms fully out. Shift and Control are unchanged. Right Alt stays AltGr on layouts that use it for level-3 characters. A keyboard attached to the Omarchy machine keeps Omarchy's keymap, and Omarchy's stock bindings are left in place. See [Learn Omarchy's keys](keybindings.md) for the same chords.

The keymap is installed when the user service starts WayVNC. `update-all` and `groundwork-update` write a restart record at `~/.local/state/groundwork/screen-share-restart-needed` as soon as the unit, helper, or WayVNC config changes, before reloading the user service manager. They restart `groundwork-screen-share.service` when `WAYLAND_DISPLAY` is set or when `ActiveState` is `active`, `reloading`, or `failed`, including an update over SSH or from cron, and print `Restarting screen sharing; an active remote session will drop.` The record is removed after that restart succeeds. When `WAYLAND_DISPLAY` is unset (SSH or cron), an `inactive` unit stays stopped, the record is cleared, and the next desktop login starts the new files. When `WAYLAND_DISPLAY` is set, the unit restarts even if it is `inactive`, without reading `ActiveState`. When `WAYLAND_DISPLAY` is unset, `activating` and `deactivating` leave the record in place, as does any other result from that check. An unchanged `active` or `reloading` unit is left alone, and a `failed` unit is restarted. To turn the Apple modifier swap off, add a drop-in and restart:

```bash
mkdir -p ~/.config/systemd/user/groundwork-screen-share.service.d
printf '%s\n' '[Service]' 'Environment=GROUNDWORK_SCREEN_SHARE_APPLE_MODIFIERS=0' > ~/.config/systemd/user/groundwork-screen-share.service.d/apple-modifiers.conf
systemctl --user daemon-reload
systemctl --user restart groundwork-screen-share.service
```

Remove that drop-in, run `daemon-reload`, and restart the service to turn the swap back on. Connect again and press Command+1. Workspace 1 should focus. Option+1 selects a tmux window or Herdr tab instead.

### Clipboard over desktop sharing

WayVNC shares the clipboard on its own. It has no clipboard config key, so this layer has nothing to switch on. It reads and writes the Wayland clipboard through `ext-data-control-v1` or `wlr-data-control`, which Hyprland provides. WayVNC 0.10 and neatvnc 1.0 speak both the classic RFB cut-text messages and the TigerVNC-style extended clipboard (UTF-8, text only). The classic messages carry Latin-1, so a client that only uses them cannot carry other characters.

macOS Screen Sharing is the weak link. Apple documents Edit > Use Shared Clipboard only for sharing between two Macs ([Apple Support: Share the screen of another Mac](https://support.apple.com/guide/mac-help/share-the-screen-of-another-mac-mh14066/mac)), and nothing in WayVNC's or neatvnc's source treats an Apple client specially. Whether Screen Sharing sends or accepts any clipboard message against WayVNC is not established. Treat copy and paste as unsupported with Screen Sharing.app until a live check says otherwise. Mouse, keyboard and the Command/Option mapping above are unaffected.

Workarounds, in order of effort:

- Use a viewer that implements the extended clipboard, such as TigerVNC Viewer or RealVNC Viewer. Both authenticate with the same VNC password. Their modifier handling differs from Screen Sharing, and the Command/Option swap above is applied for every client unless you turn it off.
- Keep Screen Sharing and move text over SSH. Run these on the Mac, replacing `LOCAL_USER` and `MACHINE`. The Wayland variables are needed because an SSH shell has no desktop session; the socket name `wayland-1` is the usual one, so check `ls /run/user/$(id -u)` if it fails.

```bash
pbpaste | ssh LOCAL_USER@MACHINE 'WAYLAND_DISPLAY=wayland-1 XDG_RUNTIME_DIR=/run/user/$(id -u) wl-copy >/dev/null 2>&1'
ssh LOCAL_USER@MACHINE 'WAYLAND_DISPLAY=wayland-1 XDG_RUNTIME_DIR=/run/user/$(id -u) wl-paste' | pbcopy
```

The redirect on `wl-copy` matters: it forks a background server that would otherwise hold SSH's output open and hang the command. This has not been run live yet; check that the first command returns (checklist step 5). Text moved this way or over VNC, passwords included, is kept in Omarchy's clipboard history.

Omarchy's clipboard history only watches the Wayland clipboard with `wl-paste --watch`, so it does not conflict with WayVNC and it records text pasted in by a client. WayVNC replaces the Omarchy clipboard with whatever a client sends ([any1/wayvnc#464](https://github.com/any1/wayvnc/issues/464) asks for a switch to stop that).

The [shared guide](https://github.com/jasondockery/groundwork-core/blob/main/docs/tailscale.md#agent-tools-and-screens) owns the owner-scoped desktop port grant. TCP 5900 needs a network grant in addition to any SSH rule; an SSH check-mode rule does not authenticate VNC. Setup adds an idempotent UFW allow rule for TCP 5900 on `tailscale0` only when UFW is installed. It does not disable the firewall or open LAN/public interfaces. Another firewall needs an equivalent interface-scoped rule. No public port forwarding or Funnel is needed.

Check startup and troubleshoot locally:

```bash
systemctl --user status groundwork-screen-share.service
journalctl --user -u groundwork-screen-share.service -b --no-pager
ss -ltn 'sport = :5900'
```

After desktop login and Tailscale enrollment, the listener should show only the Tailscale IPv4 address. Then verify viewing and control from another approved computer. A running service while logged out of Tailscale is waiting, not proof of a reachable desktop. It shares your existing logged-in desktop; it does not unlock disk encryption, boot a powered-off Mac, create a headless display, or bypass the lock screen. Keep the physical display attached for this normal path.

To turn sharing off, run `systemctl --user disable --now groundwork-screen-share.service` and use `--without-screen-sharing` on later installer runs. Local credentials remain for recovery; remove only the private config if you deliberately want to discard them. The service and helper use Groundwork-specific names and do not replace an existing generic WayVNC config.

## Controlling Macs with Remmina

In the other direction—controlling a remote Mac from this Omarchy machine—setup installs `remmina` and `libvncserver` from Arch Linux ARM `extra` (`omarchy pkg add remmina` and `omarchy pkg add libvncserver`). `libvncserver` supplies the VNC client library Remmina's VNC plugin requires.

1. On each target Mac, enable macOS Screen Sharing in **System Settings → General → Sharing → Screen Sharing**. macOS listens on TCP 5900. Keep that port off public networks and connect over your personal Tailscale tailnet.
2. On Omarchy, open **Remmina** from `Super+Space`, choose protocol **VNC**, and enter `<mac-tailscale-name>:5900` (the Mac's Tailscale MagicDNS name or Tailscale IPv4 address). Sign in with the macOS user account when prompted.
3. While Remmina is focused, press `Super+F12` to enter Hyprland's `passthrough` submap. Local Hyprland `Super` shortcuts pause so Command and system shortcuts go straight to the remote Mac instead of being intercepted locally. Press `Super+F12` again to exit passthrough and return to Omarchy's normal keymap. (From a terminal, `hyprctl dispatch 'hl.dsp.submap("reset")'` exits passthrough if needed.)

`groundwork-doctor` checks read-only that `remmina`, its VNC plugin (`/usr/lib/remmina/plugins/remmina-plugin-vnc.so`), and `libvncserver` (`/usr/lib/libvncclient.so*`) are installed.

For lower latency or higher frame rates (video, animation, or heavy scrolling), `moonlight-qt` on Omarchy paired with Sunshine on the Mac is an optional higher-FPS alternative outside this default VNC setup.

## Update and recover

`omarchy update` owns the Arch Tailscale package; Git updates only this configuration layer. Use `sudo journalctl -u tailscaled -b` for daemon errors, then check sign-in, device approval, DNS settings, key expiry, and the effective tailnet policy. Avoid changing those through your only remote connection. Disabling inbound Tailscale SSH uses `sudo tailscale set --ssh=false`; it does not disable ordinary SSH or Tailscale networking.

The [shared guide](https://github.com/jasondockery/groundwork-core/blob/main/docs/tailscale.md) has the current security and recovery details, including sleep/reboot limitations and platform-specific destinations. Never mark this machine remotely accepted until the cross-machine SSH test has actually passed.
