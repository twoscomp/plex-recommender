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
5. **Done gate** (lean, owner decision 2026-12-05: save tokens and time):
   - The main session writes the tests with the code and runs `uv run pytest -q` itself. No separate tester.
   - **One review per feature** (or per large batch), not per task: save the diff as `review-diff.patch` and run the `reviewer` once. The reviewer runs on **Sonnet** by default and on **Opus** only for risky changes: a database migration, anything that writes to Radarr/Sonarr/Plex/Seerr, DMs or other messages to viewers, and privacy.
   - **One round:** fix everything; only blocking findings go back to the same reviewer for a re-check. Minor findings are fixed with tests and noted, without another round.
   - Short records: `review.md` gets a paragraph per review; commit to `main`; add a checklist line when a new bug class got past the review.
6. **Docs**: the `tech-writer` refreshes `README.md` and the system docs about monthly or when they drift, not after every feature. Docs-only changes skip review.
7. **Ops tasks** (`[OPS]` in `tasks.md`): start-up style. Standing permission to deploy reviewed builds; a short checklist (backup before a migration, deploy, quick check, a three-line ops-log entry). No shadow weeks or waiting for the scheduled run: deploy features switched on and trigger a manual run when that's the quickest way to see them work (metrics can be re-baselined). Never restart the engine during a run. The `ops` agent writes a runbook only for new or risky infrastructure.

**Models:** product, technical, ops, designer and tech-writer inherit the session's model (Opus); the reviewer runs on Sonnet except for the risky changes above.

Handoffs go through those files (spec, plan, task list, test results, review), not free-form chat. Each agent's final message is a short pointer to its file. Agents debate only on real design decisions. Record the disagreement and the options in `plan.md` under "Decisions for the owner"; the owner decides. Small fixes, docs and ops tasks skip the spec/plan steps, but still go through the tester and reviewer if they change code.
