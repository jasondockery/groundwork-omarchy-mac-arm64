---
name: verification
description: Selects the cheapest reliable proof, assigns owning test layers, handles field failures, prepares acceptance evidence, and enforces repeatable agent execution. Use before editing, when adding or deleting tests, triaging CI or production failures, preparing QA/acceptance handoffs, or choosing final proof before a ready claim. Not for code review (use independent-code-review) or multi-lane coordination (use orchestration).
---

# Verification

Prove each claim once at its cheapest reliable boundary while every identity it
depends on stays unchanged. Never weaken, skip, or add a bypass flag to get green.

## 1. Readiness and execution order

1. Establish bootstrap readiness once via the repository's fast preflight
   entrypoint (`node scripts/preflight.mjs` in Compass) before editing.
2. Mutate coherently in one phase, using narrow focused checks for feedback.
   Finish all formatting, codegen, and lockfile updates before running retained
   proof.
3. Prove the frozen tree once with the smallest gate that covers the claim.
   Do not stack a full suite on top of sufficient focused proof, and do not
   repeat a heavy proof when its required identities have not changed.
4. Steady state for execution waste is zero: no ad-hoc PATH/env repair, no
   late bootstrap surprises, no post-proof formatting, no duplicate heavy runs.

## 2. Proof hierarchy and identity

Distinguish these levels; no lower level implies a higher one:

- **Working-tree proof** — current dirty bytes; does not prove a later commit.
- **Exact-commit proof** — clean immutable commit + declared inputs.
- **Hosted exact-SHA proof** — CI run bound to exact SHA, run ID, and attempt.
- **Deployed acceptance** — bounded checks against actual deployed bytes.

Separate **content identity** (tree, toolchain, command contract, inputs) from
**provenance identity** (commit/branch/tag), **platform identity** (OS/arch),
**artifact identity** (digest/bytes), and **deployment identity**. Committing
an unchanged tree changes provenance, not content: run a cheap provenance check
instead of rerunning tree verification.

## 3. Natural test boundaries and layer ownership

| Behavior | Owning boundary |
| --- | --- |
| Pure logic / domain rules | Unit tests |
| Browser component interaction | Real-browser component tests |
| Multi-step user journeys | End-to-end browser tests |
| CLI, shell, process groups | Executable tests with hostile fixtures |
| Config, schemas, workflows | Parser + schema + semantic checks |
| Generated files / projections | Generation + drift/parity checks |
| Database / SQL semantics | Real database integration + `EXPLAIN ANALYZE` |
| Distributed artifacts | Clean packed external-consumer proof |

- Each behavior has one owning layer. Add a test only when no existing layer
  proves that failure mode.
- Delete a test only with its code or with named replacement proof that catches
  the same regression. Generated or self-healed tests are proposals and must
  never weaken assertions.
- A test not discovered by canonical verification is not coverage. Every E2E
  test runs in a named hosted job or has an explicit local-only owner.
- Over CI wall-clock budget: shard by measured duration, select affected tests,
  then slim the suite—never just raise the budget.

## 4. Field-failure backpressure

A defect first caught in hosted CI, another OS, a consumer repo, or production
proves an earlier boundary was incomplete:

1. Reproduce cleanly at the failing boundary and retain red evidence.
2. Explain why local proof missed it.
3. Fix the root cause and add a regression check at the earliest reliable
   boundary so it fails locally next time.
4. Retain green evidence and propagate the guard to generated consumers if
   applicable.

## 5. Acceptance evidence and performance honesty

- **Merge is not acceptance.** A verifier records acceptance against an exact
  revision with numbered steps, account/fixture setup, expected results, and
  honest pass/fail/blocked attribution. Never claim human acceptance you did
  not observe.
- Measure before adding caches, queues, concurrency, or extra services. Keep
  lab performance evidence separate from real-user field evidence.
- Break-glass controls are owner-only, named as break-glass, fail closed toward
  the unsafe case, and emit an audit receipt.
