<!--
Thanks for contributing to KubeIntellect! 💙
Please fill this out so reviewers can move fast. See CONTRIBUTING.md for the full guide.
-->

## What & why

<!-- What does this PR change, and why? Link the issue it addresses. -->

Refs #<!-- Use Closes only if merging satisfies every acceptance criterion of the linked issue. -->

## Type of change

- [ ] 🐛 Bug fix
- [ ] ✨ New feature
- [ ] 📖 Docs
- [ ] 🧹 Refactor / chore
- [ ] ⚡ Performance
- [ ] 🧪 Tests

## Scope

- Version directory touched: <!-- e.g. v4/ -->
- [ ] This change is scoped to a version whose contributions are open (`v4/`, or docs/typos in older versions).

## Checklist

- [ ] New behavior has both a **happy-path** and an **error-path** test
- [ ] **Adding a playbook?** `triggers:` and `detect:` are two independent features — a test proves
      the compiled `detect:` predicate **fires** on a realistic event and does **not** fire on a
      neighbouring one. The counts and the schema check prove neither. (`kind:` is the observation
      channel — `Pod` / `Event` / `Node` — never the Kubernetes object; use `involved_kind:` to
      narrow the subject.)
- [ ] **Every mutating/write operation keeps its dry-run + diff + human-approval (HITL) gate** (safety invariant)
- [ ] Secret values are never logged or returned (key names only)
- [ ] Scope-appropriate local gates from AGENTS.md / CONTRIBUTING.md pass (`make setup` at the repo root for the full local gate set); list exceptions below
- [ ] Docs updated if behavior/CLI/flags changed

## Verification and delivery status

<!-- Record the exact revision and checks run, relevant results, and what was not run. Docs-only contributors may mark code-only checks not applicable with a reason. Do not claim CI, live validation, or independent evidence from mock tests. -->

- Verification commands / CI links:
- Evidence and known limitations:
- Remaining issue scope, dependencies or release gates (if any):
- Human approval or external action still required (if any):

<!-- Preserve existing contributor ownership. A draft PR or green head check is not release approval. See TRIAGE.md for the AI handoff and completion rules. -->

## Notes for reviewers

<!-- Anything reviewers should focus on, known trade-offs, follow-ups, screenshots/asciinema, etc. -->
