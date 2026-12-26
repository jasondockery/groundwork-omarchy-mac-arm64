---
name: product-ux
description: Governs UI copy (middle-dot metadata separators), interaction stability, accessibility, internationalization, security and privacy by design, and React web UI/form layout. Use when building or reviewing user-facing interfaces, forms, copy, error messages, auth/trust boundaries, or personal-data flows. Not for backend APIs/SQL/Next.js routing (use data-and-web) or terminal UX (use runtime-and-cli).
---

# Product UX, security, and privacy

Apply only the sections relevant to the surface you are changing.

## 1. UI copy and interaction stability

- Use the **middle dot (`·`) with surrounding spaces** for inline metadata
  separators (e.g., `3 files · Updated 2m ago · Passing`), never pipes (`|`),
  slashes, or ad-hoc punctuation.
- Write plain, actionable copy and errors that explain what happened and how to
  recover without relying on color, spatial position, or jargon alone.
- **Interaction stability:** an interactive control keeps its position,
  dimensions, action label, and logical focus across loading, hover, focus,
  pending, success, error, and refresh states unless the user explicitly
  requested that reflow. Pointer-down and pointer-up must never resolve to
  different actions because content shifted.
- Reserve stable regions for async status, errors, empty states, and localized
  text instead of pushing active controls around.

## 2. Accessibility and internationalization

- **Accessibility (e.g., WCAG 2.2 AA):** semantic landmarks/controls, full
  keyboard operation, visible focus, sufficient contrast, reduced-motion
  support, and zoom/reflow without horizontal scroll traps. Automated gates
  catch regressions only; conformance requires manual keyboard, screen-reader,
  zoom/reflow, and motion verification.
- **Internationalization:** UTF-8 end to end; externalized messages from day
  one (no string concatenation of fragments); BCP 47 locale authority; `Intl`
  formatting for dates, numbers, and currencies; logical CSS properties for RTL
  readiness; culturally flexible names/addresses; test with pseudo-locales.

## 3. Security and privacy by design

- **Security:** threat-model every trust boundary before coding. Enforce
  authorization server-side on every action, minimize privilege, validate
  untrusted input contextually, fail closed when a control cannot be verified,
  and never expose secrets in logs, errors, URLs, or client bundles.
- **Privacy (independent of security):** collect the minimum personal data
  needed, record purpose and retention, choose private defaults, govern
  secondary use/processors explicitly, redact personal data from diagnostics,
  and preserve user export and deletion rights.

## 4. React web UI and forms (opt-in for React web repos)

Apply only in repositories with a React web UI:

- Keep reusable primitives in the shared UI package; visual palette, tokens,
  typography, and shell composition stay product-owned.
- **Page structure:** clear action hierarchy (one primary action), consistent
  page headers, explicit navigation ownership, predictable row actions, and
  accessible status badges with text labels.
- **Forms:** group related fields in logical sections, size inputs to expected
  content, always show visible labels (never placeholder-only), mark required
  or optional fields consistently, provide an accessible error summary linked to
  invalid fields, set standard `autocomplete` tokens, and ensure native
  controls (`select`, `date`, checkboxes) remain legible in dark mode.
- Prefer native select/radio/checkbox controls when simple; reserve custom
  comboboxes for searchable or multi-select collections with full ARIA keyboard
  support.
