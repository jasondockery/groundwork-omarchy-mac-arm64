---
name: runtime-and-cli
description: Governs bounded CLI/process-group deadlines, terminal UX, portable shell scripts, operable developer tools, replaceable AI workloads, structured operator logs, runtime feature flags, and file-size modularity. Use when writing CLIs, scripts, prompts, tool configs, AI adapters, log events, feature flags, or splitting oversized files. Not for web UI/forms (use product-ux) or SQL/API/deploy stacks (use data-and-web).
---

# Runtime and CLI

## 1. Bounded CLI and process-group deadlines

- Bound every finite operation: cumulative deadline (retries without a
  cumulative deadline are unbounded), concurrency, memory, disk, output bytes,
  and pagination.
- Cancellation and timeout teardown own the entire child process group—never
  just the direct child PID. On POSIX, spawn managed subprocesses detached in
  their own process group and reap timed-out or cancelled groups via `-pgid`
  (`SIGSTOP` -> `SIGKILL` on `-pgid` after any bounded grace period, so
  timed-out commands cannot fork during teardown or leave `PPID=1` background
  orphans). Preserve the first authoritative failure status and clean only
  run-owned resources.
- Distinguish hard deadlines, stall thresholds, performance budgets, and outer
  CI timeouts; handle each explicitly.

## 2. Terminal UX

- Decide prompt mode before the first prompt: interactive TTY may ask;
  `--no-input`, missing TTY, and unattended CI never hang.
- Precedence: `flags > config > prompt > built-in default`.
- Destructive actions default to **no**. `--yes` accepts confirmations only—it
  never grants new authorization, migrates, or deletes beyond what was named.
- One writer owns the TTY at a time; hand the foreground process group to an
  interactive child and restore terminal modes on every exit path (including
  signals). Color never carries meaning alone. Test Ctrl+C during a spinner.

## 3. Portable shell scripts

- Declare target shell and minimum version at the top. Switch to Python (or
  Node) once a script needs data structures or non-trivial control flow.
- Fail closed (`set -euo pipefail`), quote expansions, pass arguments as arrays
  (never `eval`), and leave state clean on success, failure, and interrupt.
- Never source bash helpers into zsh; invoke them as separate processes with
  an explicit shebang. Prove with syntax check + repo linter/test runner.

## 4. Operable developer tools

- Installed binary != operable tool. Review upstream defaults at the exact
  pinned version (record date, disposition, upgrade trigger).
- Merge or report conflicts in user-owned config; never silently overwrite.
  Inspect every parent path component before mutating.
- Hidden-aware search/pickers exclude `.git`, caches, ignored outputs, and
  binaries by default; broader discovery never widens destructive actions.
- Prove installed user-facing behavior in isolated home/config state on every
  claimed platform, with race-safe rollback and authority-scoped removal.

## 5. Replaceable AI workloads

- Target a named product workload and explicit capability contract (text,
  streaming, structured output, tools, embeddings, modality, context, timeout,
  cancellation, offline), not a vendor SDK or lowest-common-denominator client.
- Bind selections to immutable model/revision identity (never mutable aliases),
  backend, locality/data boundary, and hardware class.
- **Fallback defaults to none.** Missing capabilities or outages fail closed;
  never silently downgrade models or shift local data to hosted inference.
- Unselected adapters/backends/models contribute zero footprint. Never
  auto-download large weights; disclose disk/RAM/VRAM/network and removal up
  front. Lifecycle: `discovered -> candidate -> accepted -> default -> retired`.

## 6. Operator logs, feature flags, and modularity

- **Logs:** stable dotted event names (renaming is an interface change);
  propagate one request ID across logical work and keep attempt IDs distinct;
  levels describe outcome (alert rules decide paging); structured allowlisted
  metadata; allowlist (never denylist) captured free text.
- **Feature flags:** create only when an owner/issue asks, with owner, safe
  default, outage behavior, and removal condition. Never use flags for auth,
  entitlements, secrets, cutover, or single-writer locks. One registry, one
  value store; delete in one change when the removal trigger is met.
- **Modularity:** fix size-budget failures by splitting along domain seams and
  extracting pure helpers—never raise a baseline or grandfather a file you
  changed.
