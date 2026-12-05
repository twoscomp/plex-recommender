# Docs index

| Doc | Read it when |
|---|---|
| [architecture.md](architecture.md) | You need the big picture: external services, the engine and console processes, every console loop, the module map, where data lives, and why it's built this way. |
| [sequences.md](sequences.md) | You need to know what happens step by step: the weekly run, lifecycle, DMs (movie finishes and TV episode counting), abandoned shows, the digest, the ask bot and requests, explanations, the #ask-log, identity sync. |
| [data-model.md](data-model.md) | You touch `engine.db`: each table's writer, readers and retention, the schema versions, and the migration rule (deployed versions are frozen). |
| [operations.md](operations.md) | You change config, run a command, read an alarm, or deploy and roll back. |
| [team/HANDOFF.md](team/HANDOFF.md) | You're picking up work: what's live, what's open, what's next. Its top note is current; the rest is history. |
| [team/review-checklist.md](team/review-checklist.md) | You implement or review a task (bug classes that got past a review before). |
| `team/<feature>/` | You need a feature's intent or a decision: `spec.md` (what and why), `plan.md` (design, owner decisions), `tasks.md` (what's done), `review.md`, `test-results.md`, runbooks. Features: `console-feedback` (console, DMs, digest, lineage, owner rules), `pick-explainer`, `discord-ask`, `tv-feedback` (show prompts and quiet signals), `resurface` (draft spec only). |
| [product-brief.md](product-brief.md), [tech-options.md](tech-options.md) | History only: the 2026-11-30 research that led to the console-feedback spec and plan. |

Wider context lives in `../smarthomeserver/docs/`: `recommendation-engine-requirements.md` and `recommendation-engine-design.md` (the engine's original design and reasoning), and `media.md` (how the collection, Kometa and Maintainerr fit together on the server).
