---
name: skill-authoring
description: Creates, consolidates, or revises reusable agent skills and their discovery adapters. Use when adding, renaming, splitting, merging, or rewriting a skill or its trigger description, or deciding whether repeated guidance belongs in a skill. Not for repository AGENTS.md routing pointers or domain rules taught by another skill.
---

# Skill authoring

## 1. Earn the skill

Add or keep a skill only when the guidance is:
1. Enduring and useful across repositories (or a declared opt-in stack).
2. Non-obvious—skip generic software-engineering textbook prose.
3. Non-overlapping with existing skills (consolidate instead of spawning
   micro-skills).
4. Cheaper in context than the errors it prevents.

## 2. Layout and frontmatter

Each canonical Compass skill consists of:
- `skills/<name>/SKILL.md` — the sole normative procedure.
- `skills/<name>/agents/openai.yaml` — short UI metadata (`display_name`,
  `short_description`, `default_prompt`).
- `.agents/skills/<name>/SKILL.md` and `.claude/skills/<name>/SKILL.md` —
  generated policy-free pointers that mirror frontmatter `name` and
  `description` and load `../../../skills/<name>/SKILL.md`.

Frontmatter rules:
- `name`: lowercase `a-z0-9-`, matching the directory name. Consumer-owned
  skills use a `<repo>-<topic>` prefix and never collide with a canonical
  Compass skill name.
- `description`: trigger-style—state what the skill does, concrete "Use when"
  triggers, and "Not for" disambiguators pointing to sibling skills.

## 3. Writing discipline

- Keep prose tight, imperative, and vendor-neutral. No product names, internal
  URLs, issue links, or duplicated rules across skills.
- Put universal invariants in `COMPASS.md` once; skills supply focused
  procedures, not restatements of `COMPASS.md`.
- Keep total canonical skill body lines across `skills/*/SKILL.md` under 1,200
  and total projected Compass lines under 1,800.
- Run `node scripts/check-source.mjs` and `scripts/validate-compass` after any
  skill or adapter change so frontmatter, adapters, and line budgets stay exact.
