---
name: data-and-web
description: Governs HTTP API contracts, forward-only database migrations, SQL query performance, and opt-in stack rules for Next.js App Router, pnpm/Turborepo monorepos, and AWS SST/OpenNext deploys. Use when changing REST/OpenAPI contracts, migrations, SQL queries, Next.js pages/URL state/wizards, monorepo configs, or SST deploys. Not for UI copy/accessibility/forms (use product-ux) or CLI/AI workloads (use runtime-and-cli).
---

# Data and web stacks

## 1. HTTP API contracts

- Classify every route's audience (public, partner, internal-contract,
  internal-private) before implementation.
- Maintain one schema source of truth; regenerate OpenAPI documents and API
  clients from it rather than editing generated outputs.
- Contract operations define a stable `operationId`, explicit security, typed
  parameters, request/response schemas with realistic examples, named reusable
  models, and standard error shapes.
- Change and sync feeds paginate by **keyset with a deterministic tie-breaker**
  (never timestamp alone); a cursor never advances past an unreturned record.

## 2. Database migrations

- Migrations applied to any shared environment are **immutable**—always fix
  forward.
- Follow **expand -> migrate -> contract**: add new columns/tables beside old,
  migrate code and data, and defer destructive removal to a later release.
- Mark destructive contract steps explicitly and name irreversible statements
  individually. Never run `TRUNCATE`, `DROP`, or destructive swaps in shared
  environments without owner approval of the exact statement.
- Add indexes alongside the queries that need them, run bulk backfills in
  bounded batches, and default imported rows' `updated_at` to import time so
  change feeds observe them.

## 3. SQL query performance

- Hot-path reads are indexed, select only rendered columns, and paginate by
  keyset.
- Run interactive reads under a **real database statement timeout**—an
  application timer race is not a database timeout.
- Never run broad unbounded aggregates (`COUNT(*)`, full-table scans) on
  request render.
- Escalate only with measured evidence: indexed query -> projection -> rollup
  -> materialized view or partition. Prove with `EXPLAIN ANALYZE` at realistic
  volume, not a unit test.

## 4. Next.js App Router (opt-in for Next.js repos)

- Fetch server data in Server Components; bound streaming with `Suspense` and
  explicit cache/revalidation policies; set accurate page metadata/titles.
- **URL state:** keep meaningful view state (filters, tabs, pagination,
  selected record, drilldown) in URL search/hash params so reload and Back/Forward
  work. Use `push` for navigation history and `replace` for transient typing or
  refinement.
- **Multi-step wizards:** primary action persists data and advances; support
  resumable drafts and clean create-to-edit handoffs.
- **Performance triage:** trace slow or 504 routes from browser timing through
  server logs to the exact SQL plan before touching timeouts or indexes.

## 5. Monorepos and AWS SST deploys (opt-in for matching stacks)

- **pnpm / Turborepo:** keep dependencies in the owning workspace package,
  declare explicit `exports`, keep Turbo `inputs`/`outputs`/`dependsOn` exact,
  and use affected-only runs where safe.
- **AWS SST / OpenNext:** keep one canonical OpenNext adapter version
  authority; enforce deploy mutation barriers and stale-commit guards; account
  for CDN eventual consistency in post-deploy checks; scope preview cleanup
  strictly to the preview stage.
