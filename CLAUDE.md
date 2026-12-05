# plex-recommender: project instructions

Weekly picks for "The twosclub Collection" (Plex). Setup and deployment are in `README.md`; the design is in `../smarthomeserver/docs/recommendation-engine-design.md`. It runs on a live homelab, so the rules in `../smarthomeserver/AGENTS.md` apply (secrets only in nuc8-1's `.env`, ask before destructive actions, log infrastructure changes in that repo's `ops-log.md`).

## Current state

**Start here: `docs/team/HANDOFF.md`** says where feature work paused, what's done, what's next, and the open questions for the owner.

## Team workflow

Agents are defined in `.claude/agents/`. For a non-trivial feature:

1. **Spec**: the `product` agent owns `docs/team/<feature>/spec.md` (users, scope, acceptance criteria, customer questions). For web-console work, the `designer` agent first writes `docs/team/<feature>/design.md` (audit, information architecture, page requirements, design system, accessibility, front-end tooling recommendation), and the spec builds on it.
2. **Plan**: the `technical` agent writes `docs/team/<feature>/plan.md` and `tasks.md` from the spec.
3. **Approval**: the owner approves the plan. Nothing is implemented before that.
4. **Build**: the main session implements one task at a time, checks the diff against `docs/team/review-checklist.md` itself, and ticks the task off in `tasks.md`.
5. **Done gate** (a task counts as done only when both are PASS):
   - **First pass, in parallel:** save the diff as `review-diff.patch`, then run the `tester` (writes missing tests, runs the suite, writes `test-results.md`) and the `reviewer` (reviews the diff against the spec, plan and checklist) at the same time. Fix everything they find in one round.
   - **Re-checks:** after fixes, the main session re-runs `uv run pytest -q` itself and appends the result to `test-results.md`; the tester isn't re-run (its re-runs only repeat the suite). The reviewer re-checks the fixes (continue the same reviewer agent, so it keeps its context) until PASS. Minor findings on a PASS are fixed with tests and confirmed by the reviewer alone.
   - The main session saves the reviewer's verdicts as `review.md`, commits the task to `main`, and adds a line to the checklist when a new bug class got past the first review.
6. **Docs**: when a feature ships (or the docs drift), the `tech-writer` agent refreshes `README.md` and the system docs in `docs/` (architecture, data model, sequence diagrams) from the code. Docs-only changes skip the tester and reviewer.
7. **Ops tasks** (`[OPS]` in `tasks.md`): start-up style (owner decision 2026-12-01, plan.md): one go-ahead from the owner per deploy and a short checklist (backup before a migration, deploy, quick check, ops-log entry); no freeze window beyond not restarting the engine during a run. The `ops` agent writes a full runbook only for new or risky infrastructure.

**Models:** reviewer, product, technical, ops, designer and tech-writer inherit the session's model (Opus), because judgment errors there are the expensive ones; the tester runs on Sonnet (writing tests and running the suite).

Handoffs go through those files (spec, plan, task list, test results, review), not free-form chat. Each agent's final message is a short pointer to its file. Agents debate only on real design decisions. Record the disagreement and the options in `plan.md` under "Decisions for the owner"; the owner decides. Small fixes, docs and ops tasks skip the spec/plan steps, but still go through the tester and reviewer if they change code.
