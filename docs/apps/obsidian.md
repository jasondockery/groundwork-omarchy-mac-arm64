# Obsidian: agent rules

Moved from `AGENTS.md`. Vault and sync guidance: [apps guide](../apps.md). Syncthing folder contract: `core/docs/syncthing.md` (Obsidian vault) and [Syncthing rules](syncthing.md).

- The default ensures Obsidian.
- `scripts/seed-obsidian.py` seeds Vim mode only when app settings are absent. Never automatically move notes, replace existing settings, enable broad community plugins, or enroll a cloud account.
- `GROUNDWORK_OBSIDIAN_VAULT` selects the local folder seeded by `scripts/seed-obsidian.py`.
- Syncthing vault sharing (`groundwork-obsidian`) is opt-in per machine via `syncthing.obsidian_vault` (`groundwork syncthing-pair obsidian-vault PATH | --none | --clear`) in `$XDG_STATE_HOME/groundwork/syncthing.json`, never guessed from `GROUNDWORK_OBSIDIAN_VAULT` and never committed to the repo. Missing or invalid vaults are skipped report-only.
