"""discord-ask: ask the twosclub bot for recommendations and title lists in Discord, and request titles
through Seerr as yourself (docs/team/discord-ask/spec.md, plan.md).

Rules every module here keeps:
- The model never decides anything that matters. Who the asker is, their Seerr user, the quota, the limits,
  the switches and the set of requestable titles come from code and data, never from the question or the
  model's output. Only `home-ai` is called, with no fallback model.
- Only real titles reach the asker: every title is resolved to exactly one TMDB entry, and only titles in an
  answer's stored resolved set (`ask_title`) can be selected. Nothing is requested before the asker clicks
  Confirm.
- Seerr requests always carry the admin key plus `X-Api-User: <the asker's Seerr id>`; never `userId` or
  `ignoreQuota`; never retried.
- Logs and exceptions carry kinds, ask ids and status codes only: never question text, response bodies,
  keys, or Discord/Plex/Seerr user ids.
"""
