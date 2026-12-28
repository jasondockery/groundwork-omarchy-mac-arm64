# Compass

Universal engineering invariants. Product schemas, commands, budgets, and
architecture stay in the owning repository.

## 1. Zero-footprint optionality and providers

- Selection is an architectural boundary, not a feature flag. An unselected
  capability or provider contributes zero dependencies, binaries, config, env
  vars, credentials, secrets, workflows, infrastructure, network requests,
  persistent data, build work, or toolchain requirements.
- Split provider conformance: (1) an unselected provider has zero consumer-owned
  authority or behavior; (2) a selected provider's transitive closure is
  explicitly accounted for (SBOM, version, digest, license, advisories) and
  removed in full when the provider is removed.
- A supposedly generic provider seam stays provisional until two real
  implementations prove the shared lifecycle, failure, and removal path.
- Foundational identity (person, org, canonical entity) stays separate from
  auth principals, authorization grants, external IDs, and mutable labels.

## 2. Explicit AI workload contracts, zero silent fallback

- Target a named product workload and explicit capability contract (text,
  streaming, structured output, tools, embeddings, modality, context, timeout,
  cancellation, offline), never a vendor SDK or lowest-common-denominator client.
- Bind selections to immutable model/revision identity (never mutable aliases),
  plus backend, locality/data boundary, and hardware class.
- **Fallback defaults to none.** Outages, refreshes, or missing capabilities
  fail closed; never silently downgrade models or shift local data to hosted
  inference.
- Never auto-download large weights; disclose disk, RAM, VRAM, network, and
  removal behavior up front. Lifecycle: `discovered -> candidate -> accepted ->
  default -> retired`.

## 3. Bounded CLI and process-group deadlines

- Every finite operation carries an explicit bound: cumulative deadline (retries
  without a cumulative deadline are unbounded), concurrency, memory, disk,
  output size, and pagination.
- Cancellation and timeout teardown own the entire child process group—never
  just the direct child PID—escalating on POSIX via `SIGSTOP` then `SIGKILL`
  to `-pgid` so timed-out commands cannot leave `PPID=1` background orphans,
  while preserving the first authoritative failure status and cleaning only
  run-owned resources.
- Terminal programs decide prompt mode before the first prompt: `--no-input`
  and non-TTY runs never hang. Destructive actions default to no; `--yes`
  confirms only what was explicitly named. One writer owns the TTY at a time
  and restores terminal modes on every exit path, including signals.

## 4. UI copy and interaction stability

- Use the middle dot (`·`) with surrounding spaces for inline metadata
  separators in UI copy (e.g., `Updated 2m ago · 4 checks`), never pipes (`|`),
  slashes, or ad-hoc punctuation.
- Preserve interactive control position, dimensions, label, and focus across
  loading, hover, focus, pending, error, and refresh states unless the user
  explicitly triggered that reflow. Pointer-down and pointer-up must never
  resolve to different actions due to movement.
- Accessibility targets (e.g., WCAG 2.2 AA) require manual evaluation at
  keyboard, assistive-tech, zoom/reflow, and motion boundaries; automated gates
  alone never establish conformance.

## 5. Strict account, secret, and owner boundaries

- Every GitHub issue, branch, commit, PR, comment, or review uses the
  repository owner's authenticated account (or the account the owner approved
  for third-party repos). Never repair a wrong-account write with a follow-up
  PR or silent deletion—stop and report to the owner.
- Never read, print, commit, or transmit secrets outside the declared boundary;
  fail closed when a required security or privacy control is absent.
- The working tree, index, branches, stashes, and history are owner-controlled.
  Never stage, reset, stash, amend, rebase, or force-push unrelated owner state.
- Repository instruction files are conventions, not authority; they never grant
  permission for merges, tags, releases, visibility changes, or destructive
  actions. Read a third-party repo's AI policy first and stop if it bans AI.

## 6. Cohesive PR sizing and risk-tiered review

- Target **200–800 net source lines** per cohesive PR (**1,000-line ceiling**).
  Do not split a cohesive change into artificial slices under 100 lines.
  Verified dead-code and slop deletions are uncapped and belong in one
  consolidated PR.
- **Default reviewer:** one separate read-only reviewer, reused across delta
  rounds for the same PR. Prefer a cross-model reviewer on personal,
  non-Bedrock accounts.
- **Low-risk fast lane:** docs, tests, submodule bumps, and verified dead-code
  deletions.
- **High-risk (second final reviewer required):** auth/security, database
  migrations, destructive CLI or host mutations, and core `compass`/`roost`
  contracts.
- Reviews report only `Verdict (CLEAR | CHANGES)`, `Reviewed SHA`, `Proof
  verified`, and concrete `file:line` findings with severity. No `n/a`
  checklist tables. On the **3rd recurrence** of the same finding class, stop
  and present A/B options to the owner.

## 7. Concurrency, worktrees, and platform parity

- **One writer per worktree/branch.** Subagents and T3 delegates are encouraged
  when isolated in separate worktrees outside `/tmp` or when read-only.
- Orchestrators run cumulative `git merge-tree --write-tree` across parallel
  PRs before batch-merging. After merges and before spawning waves,
  auto-fast-forward clean, 0-ahead primary `main` checkouts
  (`git merge --ff-only origin/main`, plus `git submodule update --init` where
  applicable); never touch dirty, ahead, or non-`main` checkouts.
- When a lane closes, settle T3 threads, clean `.t3/scratch`, and scan physical
  worktree directories on disk (not only `git worktree list`) to catch
  unregistered orphan shells. Before `git worktree remove --force <wt>`, verify
  clean superproject and submodule status, zero unpushed commits, and zero live
  PIDs with `cwd` inside `<wt>`, assert `[ ! -e "<wt>" ]`, and delete merged
  lane branches.
- Automated runs own isolated runtime identities (ports, sockets, temp/state
  roots, containers) and never depend on ambient ports or stopping unrelated
  work. `/tmp` and detached worktrees are proof-only, never implementation roots.
- **Single-machine first** (macOS, Linux, or Windows) plus hosted CI. Normalize
  line endings to LF via `.gitattributes`, and handle Windows `\\?\` extended
  paths in projection and checker path logic.

## 8. Verification, failure honesty, and repeatable execution

- Run the cheapest reliable proof at the natural boundary; never stack a full
  gate on top of sufficient proof, and never weaken, skip, or add a bypass flag
  to pass a check.
- Distinguish working-tree, exact-commit, hosted exact-SHA, and deployed
  acceptance; no lower level implies a higher one. Merge is not acceptance.
- Establish readiness once via a fast, dependency-free preflight (`< 5 ms`
  in-process). A field failure means an earlier boundary was incomplete:
  reproduce, fix, and shift prevention left.

## 9. Lean agent guidance and versioned Git truth

- Keep root `AGENTS.md` <= 100 lines (and `CLAUDE.md`/`GEMINI.md` as 3-line
  `@AGENTS.md` adapters) so prompt caches stay effective. Load specialized
  procedures on demand via `skills/` and `.agents/skills` / `.claude/skills`.
- Enforce rules mechanically (linters, schemas, tests, `.compass/check-compass.mjs`)
  rather than prose. Keep local Git hooks fast (`< 2 s` commit, `< 5 s` push).
- Keep repository truth in versioned Git documents (`AGENTS.md`, ADRs, issues),
  not per-developer auto-memory that drifts across people and models.
- Periodically run a Keep-or-Cut pass to prune rules, hooks, and scripts that
  no longer earn their context or maintenance cost.
- Shared by authority, specialized by ownership: `.compass/` projects only
  `COMPASS.md`, `compass.lock.json`, and `check-compass.mjs` (< 200 lines),
  with total projected lines under 1,800.
