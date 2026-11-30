# plex-recommender: project instructions

Weekly picks for "The twosclub Collection" (Plex). Setup and deployment are in `README.md`; the design is in `../smarthomeserver/docs/recommendation-engine-design.md`. It runs on a live homelab, so the rules in `../smarthomeserver/AGENTS.md` apply (secrets only in nuc8-1's `.env`, ask before destructive actions, log infrastructure changes in that repo's `ops-log.md`).

## Current state

**Start here: `docs/team/HANDOFF.md`** says where feature work paused, what's done, what's next, and the open questions for the owner.

## Team workflow

Agents are defined in `.claude/agents/`. For a non-trivial feature:

1. **Spec**: the `product` agent owns `docs/team/<feature>/spec.md` (users, scope, acceptance criteria, customer questions).
2. **Plan**: the `technical` agent writes `docs/team/<feature>/plan.md` and `tasks.md` from the spec.
3. **Approval**: the owner approves the plan. Nothing is implemented before that.
4. **Build**: the main session implements one task at a time and ticks it off in `tasks.md`.
5. **Done gate**: after each task, the `tester` agent writes `test-results.md`, then the `reviewer` agent reviews the saved diff (`review-diff.patch`). The main session saves the reviewer's verdict as `review.md`. A task counts as done only when both are PASS.

Handoffs go through those files (spec, plan, task list, test results, review), not free-form chat. Each agent's final message is a short pointer to its file. Agents debate only on real design decisions. Record the disagreement and the options in `plan.md` under "Decisions for the owner"; the owner decides. Small fixes, docs and ops tasks skip the spec/plan steps, but still go through the tester and reviewer if they change code.
