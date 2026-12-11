# web-search: tasks

- [x] W-T1 `BraveContext` and `WebSearch`, with tests (fake transport: shaping, cleaning, cache, daily backstop, failures)
- [x] W-T2 ToolBox, loop and prompt, with tests (offered only when on, MAX_WEB, viewer-name refusal, records)
- [x] W-T3 v11 storage, prune, #ask-log and console, with tests
- [x] W-T4 config, secrets and wiring (console, CLI), config.example, (smarthomeserver `media.yaml` and `.env.orig` at deploy, W-T6)
- [x] W-T5 review, then a live check per the spec's acceptance (CLI from a WIP image on nuc8-2, read-only DB)
- [x] W-T6 deploy with 48c483d and 46de9cd: backup, build, pin, `web_search_enabled: true`, ops-log, owner smoke
  Deployed 2026-12-10 (console d36706f, smarthomeserver bf22aea). Owner Discord smoke pending.
