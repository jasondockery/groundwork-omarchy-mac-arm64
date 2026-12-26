---
name: independent-code-review
description: Runs risk-tiered, read-only independent code review on a frozen candidate with compact verdict output and convergence/escalation rules. Use before marking a PR ready, when reviewing a candidate, repairing review findings, or reconciling bot/reviewer comments. Not for choosing tests (use verification), GitHub write authority (use repo-delivery), or multi-lane coordination (use orchestration).
---

# Independent code review

A candidate is cleared only by a separate read-only reviewer that authored none
of it, reviewing a frozen commit/diff with verified proof. Missing evidence
never counts as clear.

## 1. Risk tiers and reviewer selection

- **Default:** ONE separate read-only reviewer, **reused across delta rounds**
  for the same PR. Prefer a **cross-model** reviewer on personal, non-Bedrock
  accounts.
- **Low-risk fast lane:** docs, tests, submodule bumps, and verified dead-code
  deletions. One lightweight read-only pass (or owner fast-path where repo
  policy allows).
- **Standard:** normal feature, bugfix, refactor, or CI/tooling work. One
  separate read-only reviewer to convergence.
- **High-risk (second final reviewer required):** auth/security boundaries,
  database migrations, destructive CLI or host mutations, and core
  `compass`/`roost` contracts. After the primary reviewer clears, run a second
  independent final review before merge.

Verify the reviewer's effective tools are read-only (no file writes, no shell
mutations). Same-conversation self-review is never independent review.

## 2. PR sizing check

- Target **200–800 net source lines** per cohesive PR (**1,000-line ceiling**).
- Do not ask authors to split a cohesive change into artificial slices under
  100 lines.
- Verified dead-code and slop deletions are **uncapped** and belong in one
  consolidated PR.
- Flag oversized mixed-risk PRs that bundle unrelated features or hide breaking
  contract changes.

## 3. Freezing the candidate

Never review a moving tree. Before requesting review, the maker freezes:
- Exact base SHA and head SHA (plus clean working tree, or explicit patch).
- Proof commands run and their results against that exact SHA.
- Acceptance criteria and any owner decisions.

If the candidate changes during review, invalidate the round and submit the new
frozen SHA.

## 4. Review output format (strict)

Do **not** emit a 24-row `n/a` invariant checklist table. Report **only**:

```markdown
Verdict: CLEAR | CHANGES
Reviewed SHA: <full-40-char-sha>
Proof verified: <commands/checks inspected and status>
Findings:
- [Critical|High|Medium|Low] <path>:<line> — <concrete defect and required fix>
```

If `Verdict: CLEAR`, omit findings or note `None` (optional brief Low
observations only if non-blocking).

## 5. Delta rounds, convergence, and escalation

- **Delta rounds:** send the updated SHA and fix summary back to the **same
  reviewer session**. The maker sweeps each finding class across sibling files
  before resubmitting.
- **Convergence:** a round raises no new `Medium` or higher finding, and every
  prior `Medium` or higher finding is fixed or rebutted with concrete evidence.
  Filing a follow-up ticket does **not** resolve a `Medium+` finding.
- **3rd-recurrence stop rule:** if the same finding class recurs a **3rd time**
  on the same PR, stop the loop and present concrete **A/B options** with
  trade-offs to the owner.
- Reconcile automated/bot comments on merit: fix valid defects, rebut false
  positives with evidence, and never silence a real bug to satisfy a bot.
