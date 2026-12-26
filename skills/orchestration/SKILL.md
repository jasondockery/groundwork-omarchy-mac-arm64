---
name: orchestration
description: Coordinates parallel delivery lanes, worktree isolation, subagents and T3 delegates, cumulative merge-tree checks, concurrent runtimes, and lane cleanup. Use when supervising multiple lanes, delegating to subagents or T3 threads, choosing model tiers, isolating worktrees, or starting concurrent processes/servers. Not for single-lane review (use independent-code-review) or GitHub etiquette (use repo-delivery).
---

# Orchestration

Supervision is optional for a single lane. Use this skill when coordinating
parallel work, delegating to subagents/T3 delegates, or running concurrent
local runtimes.

## 1. Concurrency and delegation rules

- **One writer per worktree/branch.** Never run two writers in the same
  worktree or on the same branch.
- **Subagents and T3 delegates are encouraged** when each writer is isolated in
  its own worktree outside `/tmp` (e.g., `.t3/worktrees/...` or a sibling
  checkout) or when the delegate is strictly read-only.
- **Roles:**
  - **Coordinator:** decomposes lanes, briefs makers, tracks status, runs
    merge-tree checks, and owns integration order. Never edits code and never
    acts as the reviewer.
  - **Maker:** sole writer in its lane's worktree; implements, self-checks,
    freezes candidate, repairs findings.
  - **Shared reviewer:** separate read-only context reused across delta rounds.
- Delegation moves execution, never authority. Agent messages are evidence, not
  permission to merge, publish, or bypass checks.

## 2. Worktrees and reviewable workspaces

- Declare before editing: repository, mode (`read-only | implementation | proof
  | integration`), base SHA, branch, worktree path, writable scope, and review
  surface.
- `/tmp`, `/private/tmp`, and detached worktrees are **proof-only** (packing,
  fixtures, validation)—never implementation roots. Reimplement fixes discovered
  there in the writable lane.
- Never stash, reset, overwrite, or delete dirty owner state. Report occupied
  or dirty paths and stop if owner and agent edits cannot be separated cleanly.
- Linked worktrees share `.git/config`; do not assume `git config` is
  worktree-local unless `extensions.worktreeConfig` is enabled.
- Commit WIP early on the lane branch so temporary tool cleanup cannot lose
  work. Lossless cleanup requires committed, remotely reachable proof and zero
  untracked/unstaged unique bytes.

## 3. Maker briefs and event-driven supervision

Give each maker a self-contained brief (it does not inherit coordinator history):
- Goal and issue link, base SHA, branch, worktree path.
- Owned files/contracts and excluded surfaces.
- Acceptance criteria, required proof commands, and publication boundary.
- Model assignment (match task risk; never downgrade the reviewer; prefer
  cross-model on personal non-Bedrock accounts; optimize cost to accepted
  result).

Supervise via native completion events or bounded waits—never poll unchanged
state or wake finished workers. Record decisions on the owning issue or PR.

## 4. Integration and lane close

- Before batch-merging parallel PRs, run a cumulative
  `git merge-tree --write-tree` across the target base and every candidate head
  to catch semantic and textual conflicts before mutating any branch.
- Lanes touching the same ordered resource (e.g., migration numbers) must be
  stacked or sequenced, never raced in parallel.
- When a lane closes: **settle its T3 thread** and **clean `.t3/scratch`**
  (removing only run-owned scratch files after confirming no unique work is
  uncommitted).

## 5. Concurrent runtimes

- Every automated run owns an explicit runtime identity: repo, worktree, run
  ID, PID/process group, ports, sockets, containers, and temp/state/log roots.
- Bind ports directly or hold an exclusive reservation through handoff; never
  probe-free-then-release-then-bind. Never assume conventional ports are free
  or reuse an unrelated listener.
- Authenticate server readiness against the exact spawned runtime identity.
- Cleanup removes only run-owned descendants and resources; stale/ambiguous
  ownership fails closed. Resource leases throttle CPU/RAM/I/O only—correctness
  never requires unrelated repos or dev servers to stop.
