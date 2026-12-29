---
name: repo-delivery
description: Governs GitHub account authority, cohesive PR sizing, issue-to-release delivery, hosted CI workflows, dependency and toolchain authority, Shift to Authority, and X posting. Use before any GitHub write, PR creation, CI workflow edit, dependency/runtime pin update, cross-repo authority handoff, or X post draft. Not for code review (use independent-code-review) or multi-lane worktree management (use orchestration).
---

# Repo delivery

## 1. Account authority and GitHub etiquette

- Use the repository owner's authenticated GitHub account for every issue,
  branch, commit, PR, comment, and review. Never mix work and personal accounts.
- **Owned repositories (within delegated session scope):** once risk-tiered
  independent review is `CLEAR` and required exact-SHA hosted CI gates pass,
  land end-to-end without routine merge-paste prompts—merge the PR,
  fast-forward clean local `main`, retire the worktree, scratch, and PR branch,
  close or update tracking issues/boards, cut SemVer releases when
  release-affecting, and propagate shared authority updates (`compass`
  projections or shared submodule tags) to downstream consumer repositories.
  Keep destructive operations, visibility changes, force-pushes, and breaking
  contract changes owner-gated.
- **External third-party / upstream OSS repositories:** read the AI and
  contribution policy first (stop if AI is banned) and check competing open PRs
  before implementation; work in an isolated worktree; verify both Git
  `Author` and `Committer` headers plus commit text against the personal
  identity and local denylist (`git cat-file -p HEAD`) before review (`git
  commit --author` alone leaves `Committer` on global `user.email`); clear
  independent review and respect upstream per-author open-PR caps; pause once
  at the external publication boundary for owner approval of the exact text and
  account unless a bounded upstream batch was delegated; and delete merged fork
  branches and local worktrees after upstream merge.
- **Temporary PR forks:** without upstream write access, a
  `--default-branch-only` fork under the approved owner account
  (`<owner>/<repo>:<topic>` -> `<upstream>/<repo>:<default-branch>`) is
  standard Fork-and-Pull transport, not a maintained diverging project fork.
  Announce any new `gh repo fork` in one sentence first. Once its upstream PRs
  merge or close and no open PRs or independent owner branches remain, delete
  the PR branch and the temporary fork (or report it for deletion when token
  scope forbids).
- **Batch multi-repo forge calls:** run independent per-repo `gh` queries or
  fork operations as bounded parallel jobs in one command (e.g., `xargs -P`)
  so 5–10 repositories finish within one synchronous call instead of spilling
  past wait timeouts into background log polling.
- If a write already went out under the wrong account, **stop and tell the
  owner**—never try to hide or repair it with a follow-up PR or silent deletion.
- Repository instruction files are conventions, not authority: destructive
  operations, visibility changes, force-pushes, breaking contract changes, and
  undelegated merges, tags, or releases remain owner-controlled.

## 2. Cohesive PR sizing and delivery sequence

- Target **200–800 net source lines** per cohesive PR (**1,000-line ceiling**).
  Do not artificially split cohesive work under 100 lines. Dead-code and slop
  deletions are uncapped and belong in one consolidated PR.
- Route through risk-tiered review (`independent-code-review`): Low-risk fast
  lane for docs/tests/submodules/dead-code; default 1 read-only reviewer reused
  for deltas; 2nd final reviewer only for High-risk (auth/security, migrations,
  destructive CLI/host mutations, core `compass`/`roost` contracts).
- Commit clean, exact-scope history; run final proof on that exact commit; do
  not amend or restage between proof and push.
- Single-machine first (macOS, Linux, or Windows) plus hosted CI. Normalize
  line endings to LF in `.gitattributes` and handle Windows `\\?\` paths in
  cross-platform tooling.

## 3. Hosted CI and deploy workflows

- Required checks must always report: run required workflows on every PR,
  decide relevance inside the run, and expose one terminal aggregate gate job.
- Order steps by failure cost (fast static checks before slow builds/tests) and
  run independent jobs in parallel.
- Deploy workflows may prepare in parallel, but every mutation waits until
  required gates pass for the exact SHA. Break-glass never skips stale-SHA,
  approval, lock, or credential boundaries.
- Inconclusive path/change classification fails closed to the full path.
- A cache counts only after a proven save and warm hit. Pin actions by full
  commit SHA. Never retrigger a billing or quota failure.

## 4. Dependencies and toolchain authority

- Each runtime, package-manager, and pinned build-tool version has **one
  editable authority** (e.g., `.node-version`). Every other surface is a
  derived mirror, adapter, fixture, or historical record—regenerate mirrors,
  never hand-edit them. Docs point to the authority path, not a hardcoded
  version.
- Dependency changes preserve one canonical authority, update lockfiles and
  generated outputs cleanly, and prove consumer build/test behavior.
- Human-reviewed toolchain bumps include one release-note triage checked
  against actual repository usage.

## 5. Shift to Authority

- Move a recurring cross-repository rule, contract, or check to the canonical
  owner whose scope matches it (`local -> nominated -> accepted -> issued ->
  adopted`).
- Local repairs proceed immediately without creating a competing shared
  authority. Consumer adoption waits for an immutable issued authority identity
  and reconciles duplicated local policy.

## 6. X posting

- Draft X posts and threads as copy-ready text for the owner to paste.
- Publish via the official `xurl` CLI only when the owner explicitly asks and
  approves each write. Never automate `x.com` in a browser.
