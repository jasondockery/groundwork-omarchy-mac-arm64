# Syncthing: agent rules

Moved from `AGENTS.md`. Decision: [0013](../decisions/0013-syncthing-shared-folders.md). Shared contract: `groundwork-core/docs/syncthing.md`. Machine steps: [mini checklist](../syncthing-mini-checklist.md).

- Syncthing is a default. `scripts/groundwork-syncthing.py` owns the apply, `groundwork syncthing-pair` (`show`, `add`, `obsidian-vault`, `obsidian-promote`, `status`), and the read-only `groundwork-doctor` Syncthing report.
- `groundwork-obsidian` uses the per-machine local state key `syncthing.obsidian_vault` in `$XDG_STATE_HOME/groundwork/syncthing.json` (absolute path or `none`, outside any git checkout). Manage it with `groundwork syncthing-pair obsidian-vault PATH | --none | --clear`.
- Never add `groundwork-obsidian` during `apply`; only `groundwork syncthing-pair add` creates it, always as `receiveonly` with trash-can versioning (`cleanoutDays` `0`), after writing the three anchored ignore lines (`/.obsidian/workspace.json`, `/.obsidian/workspace-mobile.json`, `/.obsidian/cache`) to `<vault>/.stignore` before the first scan.
- `groundwork-obsidian` is shared only with devices paired by `groundwork syncthing-pair add` (`autoAcceptFolders` and `introducer` stay `false`). `groundwork syncthing-pair obsidian-promote` is the only path from `receiveonly` to `sendreceive`. Never call `POST /rest/db/revert` on `groundwork-obsidian`.
- When the saved vault path is unset, `none`, missing, or invalid, skip `groundwork-obsidian` report-only without creating, moving, or merging notes, and without retargeting an existing folder.
- Never set `STGUIADDRESS` or `--gui-address`, never leave Syncthing on the upstream `default` listen addresses, never PUT a default folder object over an existing folder, never pause or unpause `groundwork-shared`, and never write a device ID, API key, vault path, or Tailscale address into this repo.
- The FreeTube wrapper is not implemented yet.
- Tests use a fake Syncthing; they are not proof of the real REST API, 16 KiB pages or cross-machine sync.
