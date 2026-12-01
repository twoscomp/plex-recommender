# Runbook T9: DMs go live, engine untouched

> **Build from the T8 commit `923d3f4`**, not `main`'s head: later commits add schema v4 (lineage, T10), which the console would apply to prod on start, freezing v4 before T11–T16 are done. A later commit is fine only if `SCHEMA` in `src/recommender/db.py` still has 3 entries. Check: `git show <sha>:src/recommender/db.py | grep -c '^    # v'` (or count the SCHEMA entries) before building.
> Check out the T8 commit for the pre-deploy tests and the rsync (`git worktree add ../plex-recommender-t8 923d3f4`, so `HEAD == <SHA>` holds). Before step 6, check the **built image** too, not only the source: `docker run --rm --network none --entrypoint python plex-recommender:$SHA -c 'from recommender.db import SCHEMA; print(len(SCHEMA))'` must print `3`. Any console hotfix before T17 is built from a branch off `923d3f4`, not from `main`.

Task: T9 in `tasks.md` ([OPS, owner]). Sources: plan §2.6, §2.10 and §5 (including O2–O4 and O8), `owner-answers.md`, `config.example.yaml`, `Dockerfile`, `src/recommender/{config.py,db.py,cli.py,console/main.py,console/health.py,console/web.py}`, smarthomeserver `AGENTS.md`, `media.yaml`, `monitoring.yaml`, `.env.orig`, `docs/{media,services,monitoring,operations,gotchas,backups}.md`, and `ops-log.md` (entries from 2026-11-29).

The main session runs these steps one at a time. A step marked **[OWNER OK]** changes something live and needs the owner's explicit OK first. Every other step is read-only or only touches scratch/backup files.

**What's live at the end:** a new Swarm service `media_plex-recommender-console` on nuc8-2 (image `plex-recommender:<SHA>`, 384 MB, overlay port 8080, nothing published), a Kuma push monitor for it, and feedback DMs to all linked viewers. `media_plex-recommender` (the engine) keeps the same spec, the same task and the same `:latest` image ID throughout.

**Conventions**
- `<SHA>` = the short git SHA of the commit the image is built from (the T8-complete commit). Set it in each shell block as `SHA=<sha>`.
- `<OWNER_PLEX_ID>` = the owner's plex.tv account ID (Tautulli → Users → the owner, `user_id`, or Seerr → Users → the owner → Plex ID). `<GUILD_ID>` and `<TEST_CHANNEL_ID>` come from Discord (User Settings → Advanced → Developer Mode, then right-click the twosclub server, or the private test channel, → Copy ID). These values are typed at run time only. They never go into a repo file, the ops log, a commit message or this runbook.
- nuc8-1's login shell is fish, so run multi-line blocks as `ssh nuc8-1 bash -s <<'EOF' … EOF`. nuc8-2 is bash.
- `docker ps -f name=media_plex-recommender` matches **both** containers once the console exists. Always select containers by the exact service label:
  - engine: `ECID=$(docker ps -q -f label=com.docker.swarm.service.name=media_plex-recommender)`
  - console: `CCID=$(docker ps -q -f label=com.docker.swarm.service.name=media_plex-recommender-console)`
- Read-only DB helper (nuc8-2). It runs inside an existing container (both run as 568, which owns the DB) and opens `engine.db` with `mode=ro`:
  ```bash
  rq() { docker exec "$1" python -c 'import sqlite3,sys; c=sqlite3.connect("file:/data/engine.db?mode=ro",uri=True); print(c.execute(sys.argv[1], sys.argv[2:]).fetchall())' "${@:2}"; }
  # usage: rq "$ECID" "PRAGMA user_version"      rq "$CCID" "SELECT COUNT(*) FROM prompt WHERE plex_user_id != ?" "$OWNER"
  ```
  Queries in this runbook print counts and states only, never IDs.

---

## 0. Timing

| Window (America/Chicago, CST = UTC−6) | What |
|---|---|
| As soon as T8 is PASS (Thu 3 Dec at the earliest), 09:00–15:00 | Steps 1–9 (backups, build, config, deploy, Kuma). Don't start the deploy (step 6) between 15:00 and 16:30: Kometa runs at 15:15, and a `stack deploy` that turns out to restart a drifted service shouldn't land mid-run (see R2). |
| 09:00–21:00 the same day (outside the DM quiet hours) | Steps 10–11 (owner-only DMs, staging test). A finish between 22:00 and 09:00 is held until 09:00. |
| By **Fri 4 Dec 18:00** | Step 12 (empty the allowlist). This is the last live change before the freeze. |
| Fri 4 Dec 18:00 to Mon 7 Dec 14:00 | No deploy, restart or config-flag change of either service (the freeze starts Sat 5 Dec 00:00 this week; plan §5 sets 18:00 Fri as T9's cutoff). Only the kill switch (scale to 0) is allowed, with owner OK (see §5). |
| If not done by Fri 18:00 | The remaining steps wait until **Mon 7 Dec 14:00** or later, after the 7 Dec run and the owner's O1b backup. |

---

## 1. Preconditions

Each check is read-only. If any check fails, stop.

| # | Must be true | Check (host) | Expected |
|---|---|---|---|
| P1 | T1–T8 ticked in `tasks.md`; T8's `test-results.md` and `review.md` both PASS | workstation: `grep -c '^- \[x\] T[1-8]:' docs/team/console-feedback/tasks.md`; read the verdict lines of `test-results.md` and `review.md` | `8`; both PASS for T8 |
| P2 | The tree is clean, pushed, and the tests are green at `<SHA>` | workstation: `git status --porcelain; git log origin/main..main --oneline; git rev-parse --short HEAD; uv run pytest -q` | nothing; nothing; `<SHA>`; all pass |
| P3 | Outside the freeze, inside §0's window | any: `TZ=America/Chicago date '+%a %d %b %H:%M'` | Tue–Fri before 18:00 (and not Mon before 14:00) |
| P4 | O2 done: the bot token is in nuc8-1 `.env` (value not printed), and the owner confirms it's in 1Password | nuc8-1: `grep -c '^RECOMMENDER_DISCORD_BOT_TOKEN=.' ~/smarthomeserver/.env` | `1` |
| P5 | O3 done: the bot was invited with scope `bot` only. View Channel, Send Messages and Read Message History are granted only through channel overrides on the private test channel and the Activity Feed channel. Public Bot is off, no privileged intents | Owner, in Discord: Server Settings → Integrations → twospick (role has no permissions of its own); each channel's Permissions tab | as described |
| P6 | O4 values are at hand: `<GUILD_ID>`, `<TEST_CHANNEL_ID>`, `<OWNER_PLEX_ID>` | owner | known |
| P7 | The owner's Discord ID is in Seerr (Profile → Notifications → Discord ID), so the identity sync links them. The owner allows DMs from twosclub members (Server → Privacy Settings → Direct Messages on) | owner | yes |
| P8 | O1 done: an off-node copy of `engine-backup-20261130-prelineage.db` exists | nuc8-1: `ls -l ~/backups/engine-backup-20261130-prelineage.db` (or wherever the owner put it) | file present, about the same size as the nuc8-2 copy |
| P9 | The engine isn't mid-run: the latest run row is finished and only `serve` runs in the container | nuc8-2: `ECID=…; docker top "$ECID"; rq "$ECID" "SELECT id, kind, status FROM run ORDER BY id DESC LIMIT 1"; docker logs --since 2h "$ECID" 2>&1 \| tail -3` | one `recommender serve` process; the last run isn't in a running state; the log shows `next run 2026-12-07T10:00:00-06:00` |
| P10 | The DB is at schema v2 and no stale `engine.db.pre-v3` exists (the migration never overwrites one, so an old copy would be kept and the fresh one never written) | nuc8-2: `rq "$ECID" "PRAGMA user_version"; ls -l /servarrData/plex-recommender/` | `[(2,)]`; no `engine.db.pre-v3`. If one exists, move it to `~/backups/engine.db.pre-v3.stale-<date>` (with owner OK) before step 6 |
| P11 | Memory and disk on nuc8-2 | nuc8-2: `free -m; df -h /servarrData` | `available` at least 700 MB (console limit 384 MB); at least 1 GB free (the copy is about 50 MB) |
| P12 | The engine's current image is known, and the running container actually uses what `:latest` points to now | nuc8-2: `docker image inspect plex-recommender:latest --format '{{.Id}}'; docker inspect --format '{{.Image}} {{.State.StartedAt}}' "$ECID"`; nuc8-1: `docker service inspect media_plex-recommender --format '{{.Spec.TaskTemplate.ContainerSpec.Image}}'` | the two IDs are equal; the spec image is `plex-recommender:latest` (no digest expected, since it's a local image; see To confirm). **If the IDs differ**, `:latest` was rebuilt after the engine started, so any engine restart would pick up unreviewed code. Stop and tell the owner |
| P13 | nuc8-1's smarthomeserver checkout matches origin, and `media.yaml` has nothing unapplied apart from what this task adds | nuc8-1: `cd ~/smarthomeserver && git fetch -q && git status -sb && git log --oneline -5 -- media.yaml` | up to date; the last `media.yaml` commit is the one deployed on 2026-11-29 (plex-recommender live). Anything newer: ask the owner whether it was deployed |
| P14 | The overlay network is attachable (used by the checks in step 7) | nuc8-1: `docker network inspect smarthomeserver --format '{{.Attachable}}'` | `true` |

---

## 2. Backups (before any change)

| What | Command (host) | Verify |
|---|---|---|
| B1 `engine.db`, consistent online copy | nuc8-2: `mkdir -p ~/backups && sqlite3 /servarrData/plex-recommender/engine.db ".backup $HOME/backups/engine-backup-$(date +%Y%m%d)-pre-console.db"` (the same mechanism as O1b; if dlin can't read the DB, see To confirm T6) | `sqlite3 ~/backups/engine-backup-<date>-pre-console.db 'PRAGMA integrity_check; PRAGMA user_version; SELECT COUNT(*) FROM recommendation;'` gives `ok`, `2`, and the same count as `rq "$ECID" "SELECT COUNT(*) FROM recommendation"` |
| B2 `config.yaml` | nuc8-2: `cp -p /servarrData/plex-recommender/config.yaml ~/backups/plex-recommender-config-$(date +%Y%m%d)-pre-console.yaml` | `cmp` against the live file: identical |
| B3 nuc8-1 `.env` (same pattern as 2026-11-29) | nuc8-1: `cp -p ~/smarthomeserver/.env ~/env-backup-$(date +%Y%m%d)-console && stat -c '%a %U' ~/env-backup-*-console` | mode `600`, owner dlin. Never `cat` it |
| B4 Media stack state (not a backup; the reference for "engine untouched") | nuc8-1, script S1 below → `~/t9-media-before.txt` | one line per media service, with task ID and template hash |
| B5 Engine container and image identity | nuc8-2: `docker image inspect plex-recommender:latest --format '{{.Id}}' > ~/t9-latest-before.txt; docker inspect --format '{{.Id}} {{.State.StartedAt}}' "$ECID" > ~/t9-engine-before.txt` | files written |
| B6 Kuma DB, **only if** the monitor is created by SQL instead of the UI | `flyctl ssh console --app dlin-uptime-kuma -C "sqlite3 /app/data/kuma.db '.backup /app/data/kuma.db.bak-$(date +%Y%m%d)-console'"` | `ls -l /app/data/kuma.db.bak-*-console` |

The migration also writes its own `engine.db.pre-v3` (a `VACUUM INTO` copy, about 50 MB) next to the DB on the console's first start (step 6). The nightly `sqlite-dump` + rsync chain covers the rest (backups.md). Keep B1 and `engine.db.pre-v3` until T17 has verified the backfill.

**S1: media stack snapshot** (nuc8-1). Prints no secrets: the task template, which includes env values, is only hashed.
```bash
ssh nuc8-1 bash -s <<'EOF'
OUT=~/t9-media-before.txt     # step 6: OUT=~/t9-media-after.txt
for s in $(docker stack services media --format '{{.Name}}' | sort); do
  task=$(docker service ps "$s" -q --filter desired-state=running | head -1)
  tmpl=$(docker service inspect "$s" --format '{{json .Spec.TaskTemplate}}' | sha256sum | cut -c1-12)
  echo "$s task=$task tmpl=$tmpl"
done | tee "$OUT"
EOF
```
Ignore `ForceUpdate`-only differences: a stack deploy updates every service, but tasks restart only when the template changes, so the `task=` column is the authoritative check.

---

## 3. Steps

### Step 1: Put the source on nuc8-2 (nuc8-2 files only; nothing live)

First see how nuc8-2 holds the repo (To confirm T7). README says `git pull`, media.md says rsync.

- **If it's a git clone with access to the remote** (nuc8-2):
  `cd ~/plex-recommender && git fetch -q && git checkout --detach <SHA> && git status --porcelain && git rev-parse --short HEAD`
- **Otherwise, rsync** (workstation, repo root). Excluding `.env` keeps the dev keys off nuc8-2. The Dockerfile copies only `pyproject.toml`, `uv.lock` and `src/`:
  `rsync -a --delete --exclude .env --exclude .venv --exclude data/ --exclude 'config.dev.yaml' ./ nuc8-2:plex-recommender/`, then on nuc8-2: `git -C ~/plex-recommender rev-parse --short HEAD; git -C ~/plex-recommender status --porcelain`

**Verify:** HEAD = `<SHA>`, no local changes.

### Step 2: Build the console image, tagged `<SHA>` only (nuc8-2; adds an image, no live change)

```bash
SHA=<sha>
cd ~/plex-recommender && docker build -t plex-recommender:$SHA .
```
This matches README's command (`<sha>` only). Don't follow `media.md`'s current "Update the code" line: it also tags `:latest`, which the engine uses (plan §5; nobody retags `:latest` before T17).

**Verify (nuc8-2):**
- `docker image inspect plex-recommender:latest --format '{{.Id}}' | diff - ~/t9-latest-before.txt`: no output (`:latest` unchanged).
- `docker image inspect plex-recommender:$SHA --format '{{json .Config.Healthcheck}} {{.Config.User}} {{json .Config.Entrypoint}}'`: `null 568:1001 ["recommender"]`. There's no image HEALTHCHECK.
- `docker run --rm --network none plex-recommender:$SHA --help | grep -c console`: at least `1`.

### Step 3: Check that the current config loads with the new image (nuc8-2; read-only mount, no network)

The new image validates config more strictly: `discord.dm_allowlist` must be a list of integers, and `discord.quiet_hours` must be two `"HH:MM"` times. Anything else fails the whole `Config`, so the console would crash-loop. This first check runs on the unedited file, as a baseline.

```bash
SHA=<sha>
cfgcheck() {  # $1 = image tag. Loads the config only: no DB, no network, read-only mount. Prints flags and counts, never IDs.
  docker run --rm --user 568:1001 --network none -v /servarrData/plex-recommender:/data:ro \
    --entrypoint python "plex-recommender:$1" -c '
from recommender.config import load_config
c = load_config("/data/config.yaml")
d = getattr(c, "discord", None)
print("OK dry_run=%s" % c.dry_run, end=" ")
if d is not None:
    print("dm_enabled=%s allowlist_n=%d allowlist_ints=%s quiet_hours=%s digest_enabled=%s summaries=%s guild_set=%s test_channel_set=%s hosts=%s"
          % (d.dm_enabled, len(d.dm_allowlist), all(isinstance(x, int) for x in d.dm_allowlist), d.quiet_hours,
             d.digest_enabled, c.summaries.enabled, bool(d.guild_id), bool(d.digest_channel_id), c.console.allowed_hosts))
else:
    print("(engine image: console keys ignored)")'
}
cfgcheck "$SHA"; echo "exit=$?"
cfgcheck latest; echo "exit=$?"
```
**Expected:** both `exit=0`. The new image prints the defaults (`dm_enabled=False allowlist_n=0 …`), and `dry_run=False` on both. If validation fails, pydantic's error can echo the offending value (possibly an ID). Read it on screen, but don't paste it into a log or file.

Also: `grep -nE '^(console|discord|summaries|feedback):' /servarrData/plex-recommender/config.yaml`. This settles To confirm T4: if a block already exists, step 4 edits it instead of adding a second one. Duplicate YAML keys silently keep only the last one.

### Step 4: Add the console keys to nuc8-2's `config.yaml` **[OWNER OK]**

Host: nuc8-2. The file is `/servarrData/plex-recommender/config.yaml` (owned by dlin, read by 568; check `ls -l`). The running engine reads its config only at startup and ignores these keys (pydantic default `extra='ignore'`), so this doesn't affect it.

Append (or merge into existing blocks) with an editor. Placeholders are filled at run time:
```yaml
# Console service (media_plex-recommender-console). The engine ignores these keys.
console:
  listen: "0.0.0.0:8080"
  allowed_hosts:                       # Host headers the console answers to; anything else gets 400
    - recommender.swarm.localdomain    # NPM proxy host (T27)
    - media_plex-recommender-console   # heartbeat-pusher's /healthz probe on the overlay
    - localhost
    - 127.0.0.1
discord:
  guild_id: "<GUILD_ID>"               # twosclub server
  digest_channel_id: "<TEST_CHANNEL_ID>"   # private test channel; the digest stays disabled
  dm_enabled: false                    # step 10 turns it on
  dm_allowlist: [<OWNER_PLEX_ID>]      # owner only, from the start: turning DMs on can never reach everyone by accident
  digest_enabled: false
  quiet_hours: ["22:00", "09:00"]
summaries:
  enabled: false
```
`feedback:` isn't needed (code defaults; used from T35).

**Verify (nuc8-2):**
- `diff ~/backups/plex-recommender-config-<date>-pre-console.yaml /servarrData/plex-recommender/config.yaml`: only added lines, and no engine key changed. Plan §2.3: no engine-relevant key may change before the T17 backfill. Don't paste the diff anywhere, since it contains IDs.
- `cfgcheck "$SHA"` (step 3's function): `exit=0`, `dm_enabled=False allowlist_n=1 allowlist_ints=True quiet_hours=['22:00', '09:00'] digest_enabled=False summaries=False guild_set=True test_channel_set=True hosts=[…4 names…]`.
- `cfgcheck latest`: `exit=0`. A YAML error here would break the engine the next time its task starts (a node reboot, for example), so this check matters even though the engine ignores the new keys.

(`cfgcheck` and `rq` are shell functions: define them again in each new nuc8-2 session.)

**Rule for every later config edit (steps 10 and 12, and the kill switch):** run `cfgcheck "$SHA"` and `cfgcheck latest` after editing and before any restart.

### Step 5: Add the service to `media.yaml` and the token name to `.env.orig` (workstation, then push; nothing live yet) **[OWNER OK]** (O5: the owner reviews the service definition)

In `../smarthomeserver/media.yaml`, after the `plex-recommender` service (the engine block stays byte-for-byte unchanged):
```yaml
  # Console for the twosclub picks: Discord feedback DMs (bot "twospick"), Tautulli watch poller and
  # Seerr identity sync; later the LAN-only web console (NPM, T27). Same repo as plex-recommender, but
  # pinned to a <sha> tag: the engine stays on :latest until T17, so never retag :latest.
  # Shares /data (engine.db, config.yaml) with the engine. No Radarr/Sonarr/LiteLLM keys, so it can't add titles.
  # Kill switch: docker service scale media_plex-recommender-console=0 (the weekly run is unaffected).
  # No container healthcheck: /healthz 503s report data conditions (Kuma alerts on them), not liveness.
  plex-recommender-console:
    image: plex-recommender:<SHA>
    user: 568:1001
    command: console
    environment:
      - TZ=America/Chicago
      - RECOMMENDER_CONFIG=/data/config.yaml
      - TMDB_API_KEY=${RECOMMENDER_TMDB_API_KEY}
      - TAUTULLI_API_KEY=${RECOMMENDER_TAUTULLI_API_KEY}
      - PLEX_TOKEN=${RECOMMENDER_PLEX_TOKEN}
      - SEERR_API_KEY=${RECOMMENDER_SEERR_API_KEY}
      - DISCORD_BOT_TOKEN=${RECOMMENDER_DISCORD_BOT_TOKEN}
    volumes:
      - ${LOCALDATA}/plex-recommender:/data
    healthcheck:
      disable: true
    # uvicorn's 5 s graceful stop plus the bounded feedback flush can exceed Swarm's 10 s default
    stop_grace_period: 20s
    deploy:
      placement:
        constraints:
          - node.hostname == nuc8-2
      # "any", not on-failure: see docs/gotchas.md (on-failure ignores exit 0)
      restart_policy:
        condition: any
        delay: 30s
      resources:
        limits:
          memory: 384m
```
There's no `ports:` (overlay only) and no `container_name` (Swarm ignores it). `deploy:` is written out in full (gotcha: an explicit `deploy:` overrides an anchor wholesale).

In `.env.orig`, in the plex-recommender section: add `RECOMMENDER_DISCORD_BOT_TOKEN` with the comment `# Discord application "twospick" bot token; console service only (media_plex-recommender-console)`. Extend the `KUMA_MONITORS` comment to say the console's pair (`http://media_plex-recommender-console:8080/healthz|<push url>`) lives there. No values.

**Verify (nuc8-1, after `git pull`; read-only):**
```bash
ssh nuc8-1 bash -s <<'EOF'
cd ~/smarthomeserver && git pull -q && git log -1 --oneline
docker-compose -f media.yaml config > /dev/null && echo "render ok"
docker-compose -f media.yaml config | sed -n '/^  plex-recommender-console:/,/^  [a-z]/p' | grep -E 'image:|command|memory|stop_grace|NONE|node.hostname|published' 
docker-compose -f media.yaml config | sed -n '/^  plex-recommender-console:/,/^  [a-z]/p' | grep -c 'DISCORD_BOT_TOKEN=.\+'
docker-compose -f media.yaml config | sed -n '/^  plex-recommender-console:/,/^  [a-z]/p' | grep -cE 'RADARR|SONARR|LITELLM|KUMA'
EOF
```
**Expected:** `render ok`; image `plex-recommender:<SHA>`, `command: console`, memory `384M` (or `402653184`), `stop_grace_period: 20s`, healthcheck test `NONE`, `node.hostname == nuc8-2`, no `published`; the token count is `1` (set but not shown); `0` Radarr/Sonarr/LiteLLM/Kuma vars. The `grep` lines print no secret values, because the env lines aren't in the first pattern. Don't run `docker-compose config` unfiltered: it prints every secret.

Commit message (smarthomeserver, `main`): `media: add plex-recommender-console (feedback DMs), engine unchanged`, with the *why* in the body. Docs and the ops log follow in the commit in §6.

### Step 6: Deploy the media stack: the console starts and migrates the DB to v3 **[OWNER OK]**

Re-check P9 (engine idle) immediately before. The console's first start writes `engine.db.pre-v3`, then runs the v3 migration under `BEGIN IMMEDIATE`. If the engine held a write lock (a run in progress), the console would give up after 30 s and restart every 30 s until the lock cleared.

```bash
ssh nuc8-1 bash -s <<'EOF'
cd ~/smarthomeserver
docker-compose -f media.yaml config | docker stack deploy --resolve-image changed -c - media
EOF
```
`--resolve-image changed` is deliberate. Plan §5 and operations.md show the command without it, but with the default (`always`), the stack deploy re-resolves every floating tag (Seerr, Maintainerr, Threadfin `:latest`, Kometa `:nightly`) and rolls any service whose upstream moved. The 2026-11-29 deploy used `changed`, and only the two services whose specs had drifted restarted. A warning that `plex-recommender:<SHA>` "could not be accessed on a registry" is expected (local image), as it was for the engine.

**Verify (in this order):**
1. nuc8-1: `docker service ps media_plex-recommender-console --no-trunc`: one task `Running` on nuc8-2, no `Rejected`/`Failed` rows. If it restarts every ~30 s, check the logs (a held lock or a config error).
2. nuc8-1: run S1 again into `~/t9-media-after.txt`, then `diff ~/t9-media-before.txt ~/t9-media-after.txt`. **Expected: one added line for `media_plex-recommender-console`, nothing else.** The `media_plex-recommender` line must show the same `task=` and `tmpl=`. If another service's line changed, it restarted because its running spec had drifted (as Komga and Recyclarr did on 11-29). Note it for the ops log and check it's back to 1/1. If the engine's line changed, go to Rollback R-E.
3. nuc8-2: `docker inspect --format '{{.Id}} {{.State.StartedAt}}' "$ECID" | diff - ~/t9-engine-before.txt` gives no output, and `docker image inspect plex-recommender:latest --format '{{.Id}}' | diff - ~/t9-latest-before.txt` gives no output.
4. nuc8-1: `docker service logs media_plex-recommender-console --since 10m 2>&1 | grep -viE 'GET /healthz' | head -40`. Expected: uvicorn listening on `0.0.0.0:8080`, the Discord client logging in, no traceback, and **no** `DISCORD_BOT_TOKEN not set`.
5. nuc8-2: `ls -l /servarrData/plex-recommender/engine.db.pre-v3`: owner 568, about 50 MB, mtime = now. Then `CCID=…; rq "$CCID" "PRAGMA user_version"` gives `[(3,)]`, and `rq "$CCID" "PRAGMA quick_check"` gives `[('ok',)]`.
6. Old engine code still works on the v3 DB. On nuc8-2, run the `:latest` code on a scratch copy; this never touches the live DB:
   ```bash
   mkdir -p ~/t9-scratch && sqlite3 /servarrData/plex-recommender/engine.db ".backup $HOME/t9-scratch/engine.db"
   docker run --rm --user "$(id -u):$(id -g)" --network none -v ~/t9-scratch:/w --entrypoint python plex-recommender:latest -c '
   from recommender.db import DB
   d = DB("/w/engine.db"); c = d.conn
   print(c.execute("PRAGMA user_version").fetchone()[0], c.execute("SELECT COUNT(*) FROM recommendation").fetchone()[0], c.execute("SELECT COUNT(*) FROM run").fetchone()[0])'
   rm -rf ~/t9-scratch
   ```
   Expected: `3 <same counts as B1>`, with no exception (the old `_migrate` slices nothing from its 2-entry list). See To confirm T8 for the `DB(path)` signature of the `:latest` code.
7. nuc8-1: `docker service inspect media_plex-recommender-console --format '{{json .Endpoint.Ports}} {{json .Spec.TaskTemplate.ContainerSpec.Healthcheck}} {{.Spec.TaskTemplate.ContainerSpec.StopGracePeriod}} {{.Spec.TaskTemplate.Resources.Limits.MemoryBytes}}'`: `null` (or `[]`) for the ports, `{"Test":["NONE"]}`, `20000000000`, `402653184`.

### Step 7: Check `/healthz` and the background loops (read-only)

Wait about 2 minutes after the start (identity sync at +60 s, Tautulli poll at +30 s).

1. nuc8-2, from inside the console. This prints the body even on a 503 (busybox `wget` hides it):
   ```bash
   docker exec "$CCID" python -c 'import urllib.request as u, urllib.error as e
   try: print(200, u.urlopen("http://127.0.0.1:8080/healthz", timeout=5).read().decode())
   except e.HTTPError as x: print(x.code, x.read().decode())'
   ```
   Expected: `200`, `"status": "ok"`, `"schema": 3`, `"discord": "connected"`, and loops `identity_sync` and `tautulli_poll` with a recent last-ok time. The loops `dm_send` (every 60 s, from +90 s) and `dm_expire` (hourly, from +300 s) are also listed: they exist because `DISCORD_BOT_TOKEN` is set, but they send nothing while `dm_enabled` is false. The body contains counts only.
2. nuc8-1, the path heartbeat-pusher will use (Swarm DNS, busybox wget, Host = service name; Starlette's host check ignores the port): `docker run --rm --network smarthomeserver busybox wget -qO- http://media_plex-recommender-console:8080/healthz`. Expected: the JSON body. "server returned error: HTTP/1.1 400" means `allowed_hosts` lacks the service name (fix the config first, then restart: step 4's rule).
3. The DNS-rebinding guard: `docker run --rm --network smarthomeserver busybox wget -qO- --header 'Host: evil.example' http://media_plex-recommender-console:8080/healthz`. Expected: `HTTP/1.1 400`.
4. Identity: `OWNER=<OWNER_PLEX_ID>; rq "$CCID" "SELECT COUNT(*) FROM identity WHERE discord_user_id IS NOT NULL"` (expected: about 12, owner answer 4) and `rq "$CCID" "SELECT COUNT(*), MAX(flagged IS NOT NULL AND flagged != '') FROM identity WHERE plex_user_id = ? AND discord_user_id IS NOT NULL" "$OWNER"`. Expected: `[(1, 0)]`, meaning the owner is linked and unflagged. If the owner isn't linked, fix it in Seerr (P7) and wait for the next hourly sync; don't continue to step 10.
5. No DM went out (DMs are still off): `rq "$CCID" "SELECT COUNT(*) FROM prompt"` gives `[(0,)]`.
6. Owner: the test channel and Activity Feed show no bot message, and the bot appears online in the member list.

### Step 8: Kuma push monitor (O8) **[OWNER OK]**

Do this only once step 7 shows 200, otherwise the monitor alerts immediately.

1. Owner (preferred: the UI, no DB edit): in https://dlin-uptime-kuma.fly.dev create a **Push** monitor named "Plex recommender console", group **Media**, heartbeat interval 60 s, retries 1, notification **twosclub Admins** only (not Pushover), resend interval 0. Don't add it to the public `twosclub` status page. Copy the push URL. It's a secret: paste it only into `.env`. If it's done by SQL instead, take B6 first and follow monitoring.md's rules (`user_id=1`, clone an existing push row, restart the app).
2. nuc8-1: append `,http://media_plex-recommender-console:8080/healthz|<PUSH_URL>` to the `KUMA_MONITORS=` line in `~/smarthomeserver/.env`, with an editor and without printing the line. Check without showing values: `grep '^KUMA_MONITORS=' ~/smarthomeserver/.env | tr ',' '\n' | grep -c 'media_plex-recommender-console:8080/healthz|https://'` gives `1`, and the pair count went up by exactly 1: `grep '^KUMA_MONITORS=' ~/smarthomeserver/.env | tr ',' '\n' | wc -l` (compare with B3's copy, measured the same way). `stat -c %a ~/smarthomeserver/.env` gives `600`. The owner updates the 1Password copy (backups.md).
3. nuc8-1: `cd ~/smarthomeserver && docker-compose -f monitoring.yaml config | docker stack deploy --resolve-image changed -c - monitoring`. Expected side effect: every push monitor is DOWN for about 15 s (monitoring.md, a known pattern).

**Verify:**
- `docker service logs monitoring_heartbeat-pusher --since 3m 2>&1 | grep -c 'UP: http://media_plex-recommender-console:8080/healthz'`: at least `1` (the log prints the check URL, not the push URL).
- `flyctl ssh console --app dlin-uptime-kuma -C "sqlite3 /app/data/kuma.db \"SELECT m.id, m.active, MAX(h.time), h.status FROM monitor m JOIN heartbeat h ON h.monitor_id=m.id WHERE m.name='Plex recommender console'\""`: a heartbeat in the last minute, status 1. Note the monitor id for the ops log.
- All other push monitors are green again within 2 minutes.

### Step 9: Pause for the owner's go/no-go on DMs (no change)

Summarise steps 6–8 for the owner: engine task unchanged, schema 3, health 200, bot connected, owner linked, Kuma green. Next, DMs get switched on for the owner only.

### Step 10: Turn DMs on, owner only **[OWNER OK]**

nuc8-2: in `config.yaml`, change `dm_enabled: false` to `dm_enabled: true`. Leave `dm_allowlist: [<OWNER_PLEX_ID>]` as it is. Run `cfgcheck "$SHA"` (expected `dm_enabled=True allowlist_n=1 allowlist_ints=True`) and `cfgcheck latest` (`exit=0`).

nuc8-1: `docker service update --force media_plex-recommender-console`

The migration is a no-op now (`user_version` 3). The engine isn't touched: `--force` applies to the console service only.

**Verify:**
- `docker service ps media_plex-recommender-console`: a new task Running, and the old one `Shutdown` (not `Failed`; with the 20 s grace period it shouldn't be killed).
- Step 7 checks 1 and 5: 200 and `discord: connected`. Prompts stay at 0 until the owner finishes something.
- From about 90 s after the restart, logger `recommender.feedback.dm` writes `dm: N decided, N sent, N undeliverable, N unknown, N reverted, N skipped` (and `dm: dropped {reason: n}` when there are drops): `docker service logs media_plex-recommender-console --since 5m 2>&1 | grep -c 'dm: '`. Zero decided is expected until the owner has an eligible finish.
- S1 diff: the engine line is still identical to `~/t9-media-before.txt`.

### Step 11: Staging test with the owner (owner action; read-only checks)

Between 09:00 and about 21:00 (finishes from 22:00 to 09:00 are held until 09:00):

1. The owner finishes, on their own Plex account, a title that isn't labelled `maintainerr_keep_kids`: a short movie, or a season's final (or last-aired) episode. It counts as finished at 85% (Tautulli `watched_status = 1`). Each (account, title or season) prompts only once, ever.
2. Within about 11 minutes at worst (Tautulli poll every 10 min, then `dm_send` every 60 s), the first DM arrives. Check:
   - **First-contact text:** it introduces the bot, names the linked Plex account, and shows the poster, the title, and the pick note if it's a twosclub pick. Buttons: Loved it, It was OK, Not for me, Stop these, Not me.
   - Press **It was OK**: a confirmation appears. Change it to **Loved it**: the change is accepted (7-day window).
   - Press **Stop these**: a one-line confirmation and a **Turn DMs back on** button. Press it: DMs are back on.
   - Press **Not me** last: the confirmation says the owner will check it. Not me only appears on the first DM. It writes `discord_optout` with reason `not_me`, a `dm_event` row with kind `not_me`, and adds `not_me` to `identity.flagged`. That opt-out is sticky: "Turn DMs back on" only undoes reason `stop`. There's no in-Discord undo, and until T26's identity page exists, undoing it is the manual step 11b, with owner OK.
3. Read-only checks (nuc8-2):
   - `rq "$CCID" "SELECT status, COUNT(*) FROM prompt GROUP BY status"`: one `sent` (plus any later ones).
   - `rq "$CCID" "SELECT COUNT(*) FROM prompt WHERE plex_user_id != ?" "$OWNER"`: `[(0,)]`.
   - `rq "$CCID" "SELECT answer, COUNT(*) FROM feedback WHERE source='dm' GROUP BY answer"`: `[('loved', 1)]`. The values are `loved | ok | not_for_me`; the change replaced `ok`, because there's one row per person per prompt (`ref_id` = prompt id).
   - `rq "$CCID" "SELECT kind, COUNT(*) FROM dm_event GROUP BY kind"`: `not_me` 1, `resume` 1, `stop` 1.
   - `rq "$CCID" "SELECT reason, COUNT(*) FROM discord_optout GROUP BY reason"`: `[('not_me', 1)]` (the Stop was undone by the resume; the Not me wasn't).
   - `rq "$CCID" "SELECT COUNT(*) FROM identity WHERE plex_user_id = ? AND flagged LIKE '%not_me%'" "$OWNER"`: `[(1,)]`.
   - Logs: `docker service logs media_plex-recommender-console --since 1h 2>&1 | grep 'dm: '` shows a cycle line with `1 sent`, and no `send of prompt … failed with unknown outcome` or `couldn't open the DM … claim reverted` lines. The lines carry prompt ids, not user IDs.
   - `/healthz`: 200 (feedback queue empty, no refused writes, `dm_send` passing).
4. **No other bot activity** (owner): no bot message in the test channel, the Activity Feed or any other channel, and no DM to anyone else (the prompt query above is the evidence). Plex: nothing changed. The console only reads Plex (`summaries.enabled: false`, and no route writes to Plex). `docker service logs media_plex-recommender-console --since 2h 2>&1 | grep -ciE 'traceback|error'` gives `0`, or every hit is understood.

If anything in 2–4 is wrong, use the kill switch (§5) and stop. The allowlist stays as it is.

### Step 11b: Undo the owner's test "Not me" **[OWNER OK]** (the owner may instead choose to stay opted out until T26)

This is a manual DB write on the live shared DB. It touches only the owner's own rows: one `discord_optout` row and the owner's `identity.flagged`. The `dm_event` history is append-only and stays as it is. `<OWNER_DISCORD_ID>` is the owner's Discord user ID (Developer Mode → right-click themself → Copy User ID), typed at run time only.

1. Backup (nuc8-2): `sqlite3 /servarrData/plex-recommender/engine.db ".backup $HOME/backups/engine-backup-$(date +%Y%m%d)-pre-notme-undo.db"`, then `sqlite3 ~/backups/engine-backup-*-pre-notme-undo.db 'PRAGMA integrity_check'` gives `ok`.
2. The write, in one short transaction, as uid 568, in a throwaway container of the console image (30 s busy timeout, so it waits politely if the console holds the lock):
   ```bash
   SHA=<sha>; OWNER=<OWNER_PLEX_ID>; ODID=<OWNER_DISCORD_ID>
   docker run --rm --user 568:1001 --network none -v /servarrData/plex-recommender:/data \
     --entrypoint python "plex-recommender:$SHA" -c '
   import sqlite3, sys
   owner, did = int(sys.argv[1]), sys.argv[2]
   c = sqlite3.connect("/data/engine.db", timeout=30, isolation_level=None)
   c.execute("BEGIN IMMEDIATE")
   linked = c.execute("SELECT flagged FROM identity WHERE plex_user_id = ? AND discord_user_id = ?", (owner, did)).fetchone()
   if linked is None:
       c.execute("ROLLBACK"); sys.exit("owner identity not linked to that Discord ID: nothing changed")
   n = c.execute("DELETE FROM discord_optout WHERE discord_user_id = ? AND reason = ?", (did, "not_me")).rowcount
   parts = [p for p in (linked[0] or "").split(" | ") if p and p != "not_me"]
   c.execute("UPDATE identity SET flagged = ? WHERE plex_user_id = ?", (" | ".join(parts) or None, owner))
   c.execute("COMMIT")
   print("optout rows removed:", n, "| other flags kept:", len(parts))' "$OWNER" "$ODID"
   ```
   Expected: `optout rows removed: 1 | other flags kept: 0`. If the identity isn't linked to that Discord ID, the script exits without changing anything; stop and look before going further.
3. Verify (nuc8-2): `rq "$CCID" "SELECT COUNT(*) FROM discord_optout WHERE discord_user_id = ?" "$ODID"` gives `[(0,)]`. `rq "$CCID" "SELECT COUNT(*) FROM identity WHERE plex_user_id = ? AND flagged LIKE '%not_me%'" "$OWNER"` gives `[(0,)]`. `/healthz` is 200. No restart is needed (the sender reads opt-outs from the DB at each decision). The owner's next eligible finish gets a normal DM, with no first-contact text and no "Not me".
4. Rollback of this step: restore isn't worth it for two rows. To opt the owner out again, the owner presses Stop on any later DM.

### Step 12: Empty the allowlist: DMs to all linked viewers **[OWNER OK]** (by Fri 4 Dec 18:00, else after Mon 7 Dec 14:00)

**Expect a burst.** The first decision after the restart sends a first-contact DM to every linked, not-opted-out viewer with an eligible finish in the previous 24 h: one DM per person per decision, still capped at 2 per rolling 7 days, held until 09:00 if it's quiet hours. That's within M5.4. Events older than 24 h are dropped, never sent. Estimate the burst first (nuc8-2; counts only):
```bash
rq "$CCID" "SELECT COUNT(DISTINCT w.plex_user_id) FROM watch_event w JOIN identity i ON i.plex_user_id = w.plex_user_id
 WHERE w.state = 'new' AND w.kids = 0 AND w.finished_at > CAST(strftime('%s','now') AS INTEGER) - 86400
   AND i.discord_user_id IS NOT NULL AND i.discord_user_id NOT IN (SELECT discord_user_id FROM discord_optout)"
```
The upper bound is the number of linked viewers (about 12). Tell the owner the number before the OK. Do this between 09:00 and 17:00, so the owner can watch the first hour before the cutoff.

nuc8-2: in `config.yaml`, set `dm_allowlist: []`. Run `cfgcheck "$SHA"` (`dm_enabled=True allowlist_n=0`) and `cfgcheck latest`.
nuc8-1: `docker service update --force media_plex-recommender-console`

**Verify (first hour):**
- `rq "$CCID" "SELECT status, COUNT(*) FROM prompt GROUP BY status"` every ~15 min. `sent` grows by at most the estimate. `undeliverable` = viewers with DMs closed (R7; no retry). Nothing stuck in `sending` for more than a few minutes.
- `rq "$CCID" "SELECT COUNT(*) FROM (SELECT discord_user_id FROM prompt WHERE sent_at > CAST(strftime('%s','now') AS INTEGER) - 7*86400 AND status IN ('queued','sending','sent','expired') GROUP BY discord_user_id HAVING COUNT(*) > 2)"`: `[(0,)]` (the cap holds).
- `/healthz` 200, Kuma green, no tracebacks in the logs. `/healthz` turns 503 if `dm_send` fails for 30 min.
- `docker service logs media_plex-recommender-console --since 1h 2>&1 | grep 'dm: '`: the first cycle after the restart (about 90 s in) shows `N decided, N sent, …` with N decided ≤ the estimate. `unknown` (outcome unknown: still counted toward the cap, never re-sent) and `reverted` (the DM channel couldn't be opened, so the claim was undone) should be 0 or explained.
- Owner: still no channel messages from the bot. Any "Not me" from a viewer shows as a flag (T26 lists them later; for now `rq "$CCID" "SELECT COUNT(*) FROM identity WHERE flagged LIKE '%not_me%'"`).
- Engine: the S1 line is still identical.

Then write the ops-log entry and docs (§6). After Fri 18:00, change nothing except the kill switch.

---

## 4. Verification summary (the T9 "done when")

| Criterion | Evidence |
|---|---|
| O2–O4 done | P4–P6, step 4 `cfgcheck` (`guild_set`, `test_channel_set`) |
| Image `plex-recommender:<SHA>` only, `:latest` not retagged | step 2 and step 6.3 image-ID diffs are empty |
| `stack deploy` added the service without changing the engine | step 6.2 S1 diff (engine `task=` and `tmpl=` identical), step 6.3 `StartedAt` unchanged |
| Outside the freeze | P3, timestamps in the ops log |
| No container HEALTHCHECK, `stop_grace_period: 20s`, 384 MB, no published port | step 2 (image), step 6.7 (service) |
| v3 migration with `engine.db.pre-v3`, engine not running | P9, step 6.5, step 6.6 |
| `console.allowed_hosts` set (NPM name and service name) | step 4 `cfgcheck`, step 7.2 (200) and 7.3 (400) |
| Kuma monitor (O8) | step 8 heartbeat query |
| Owner received and answered a real DM (first contact, Not me, Stop, turn back on); no other bot activity | step 11 (and 11b if the owner wants the test Not me undone) |
| Allowlist emptied with owner OK; burst noted | step 12 estimate and prompt counts, ops log |

---

## 5. Rollback

**Kill switch (any time, including the freeze, with owner OK; it can't affect the weekly run):**
- Stop all new behaviour at once: nuc8-1 `docker service scale media_plex-recommender-console=0`. Verify: `docker service ls --filter name=media_plex-recommender-console` shows `0/0`, and Kuma "Plex recommender console" goes DOWN (expected; pause the monitor in the UI to silence it). Bring it back with `=1` (outside the freeze).
- Turn DMs off but keep the poller and bot (outside the freeze only, since it's a restart): set `discord.dm_enabled: false` in nuc8-2 `config.yaml`, run `cfgcheck "$SHA"` and `cfgcheck latest`, then nuc8-1 `docker service update --force media_plex-recommender-console`. Events recorded while DMs are off are dropped after 24 h and never sent later.
- Back to owner-only: set `dm_allowlist: [<OWNER_PLEX_ID>]`, run the checks, then force-update.

Plan §5 forbids deploys and restarts in the freeze. Scaling the console to 0 is neither, and it can't touch the engine. The owner confirms this reading before relying on it during 5–7 Dec.

**R-C: remove the console entirely** (when staging fails in a way the kill switch doesn't settle, or the owner calls it off):
1. nuc8-1: `docker service rm media_plex-recommender-console`. Don't use `stack deploy --prune`: it would remove any other service missing from the file.
2. smarthomeserver: `git revert` the step-5 commit (`media.yaml`, `.env.orig`), push, `git pull` on nuc8-1. The token can stay in `.env` (unused), or the owner removes it and updates 1Password.
3. Kuma: delete the monitor in the UI. Remove the console pair from `KUMA_MONITORS` (with an editor), then `docker-compose -f monitoring.yaml config | docker stack deploy --resolve-image changed -c - monitoring`.
4. `config.yaml`: optionally restore B2 (`cp -p ~/backups/plex-recommender-config-<date>-pre-console.yaml /servarrData/plex-recommender/config.yaml`). The engine ignores the console keys either way.
5. DB: leave it at v3. The old engine ignores the extra tables (verified in step 6.6 and by `test_old_engine_schema_v2_code_runs_on_v3`), and T17 needs v3 anyway. Remove the image later if wanted: nuc8-2 `docker image rm plex-recommender:<SHA>`.
6. Verify: S1 shows the engine line unchanged and no console line; Kuma "Plex recommender (weekly)" is untouched.

**R-D: restore the DB to pre-migration.** Use this only if step 6.5 or 6.6 fails (`quick_check` not ok, or the old code errors on the DB), **and** before the Mon 7 Dec run. After that run, restoring `pre-v3` would lose the run's picks: restore from that night's `_dbdump` instead, with the owner deciding. This is the one rollback that touches the engine (scale 0 and back to 1 creates a new task), so it needs its own owner OK and is never done between Sun 18:00 and Mon 14:00. Restarting the engine before Monday's 10:00 slot is safe (`_next_run` computes the next slot), but a restart after the slot skips the week (R4).
1. nuc8-1: `docker service scale media_plex-recommender-console=0 media_plex-recommender=0`
2. nuc8-2, as uid 568, because the files belong to 568 (the same throwaway-container pattern as the Maintainerr DB edits on 11-29):
   ```bash
   D=$(date +%Y%m%d)
   docker run --rm --user 568:1001 -v /servarrData/plex-recommender:/data alpine:3.20 sh -c "
     mkdir -p /data/bad-$D && mv /data/engine.db /data/engine.db-wal /data/engine.db-shm /data/bad-$D/ 2>/dev/null;
     cp /data/engine.db.pre-v3 /data/engine.db && ls -l /data/engine.db"
   sqlite3 /servarrData/plex-recommender/engine.db 'PRAGMA integrity_check; PRAGMA user_version;'   # ok, 2
   ```
   If `pre-v3` is missing or damaged, use B1 (`~/backups/engine-backup-<date>-pre-console.db`) instead.
3. Move `engine.db.pre-v3` aside (to `~/backups/`) before any later retry: it's never overwritten, so a stale one would be kept.
4. nuc8-1: `docker service scale media_plex-recommender=1`. Verify: the log shows `next run 2026-12-07T10:00:00-06:00`. Then continue with R-C, or fix and retry from step 6.

**R-E: the engine task changed during step 6** (S1 shows a different `task=` for `media_plex-recommender`): don't touch it further. Check that it came back Running and logs `next run 2026-12-07T10:00:00-06:00`, and that `docker inspect --format '{{.Image}}'` of the new container equals `~/t9-latest-before.txt` (still today's engine code, since `:latest` wasn't retagged). Record it in the ops log and tell the owner. The 7 Dec run is safe as long as the task runs today's image and the restart happened before Monday 10:00.

---

## 6. Docs and log

One smarthomeserver commit after step 12 (or after the last step done before the cutoff), separate from step 5's `media.yaml`/`.env.orig` commit:

| File | Change |
|---|---|
| `docs/services.md` | New row `media_plex-recommender-console` (nuc8-2, `plex-recommender:<sha>` built locally, 384 MB, port 8080 overlay only, URL none until T27, Kuma push via heartbeat-pusher, role: feedback DMs, Tautulli poller, identity sync, later the console). Heading "16 services" → 17. Engine row: "stays on `:latest` until T17; don't retag `:latest`". Bump `last_verified`. |
| `docs/media.md` | The twosclub section: (a) the console service and what it does; feature flags in `config.yaml` (`dm_enabled`, `dm_allowlist`, `digest_enabled: false`, `summaries.enabled: false`, `console.allowed_hosts`); the bot "twospick" and its 3 channel-override permissions; the kill switch. (b) **Fix "Update the code"**: until T17, build only `plex-recommender:<sha>` and never retag `:latest`; to update the console, edit the tag in `media.yaml` and deploy with `--resolve-image changed`, or `docker service update --image plex-recommender:<sha> media_plex-recommender-console`. (c) **Fix the manual-run command**: `docker ps -q -f name=media_plex-recommender` now matches both containers; use `-f label=com.docker.swarm.service.name=media_plex-recommender`. (d) Config edits: validate with both images (`cfgcheck`) before any restart. Bump `last_verified`. |
| `docs/monitoring.md` | Monitors table: Media / "Plex recommender console" / push / `media_plex-recommender-console:8080/healthz`, twosclub Admins only, no resend; 503 means a data condition (gateway down 15 min or more, poller stale, identity sync stale, feedback writes stuck, DM sender failing for 30 min), not a crash. Bump `last_verified`. |
| `docs/gotchas.md` | Two new entries, if confirmed during the run: "`docker ps -f name=` is a prefix match: `media_plex-recommender` also matches `-console`" (symptom → cause → do); "`stack deploy` without `--resolve-image changed` re-resolves floating tags and restarts services whose upstream moved" (if not already covered under "Floating tags never refresh"). |
| `docs/open-items.md` | Add "plex-recommender console: NPM host and LAN check (T27)". If step 12 slipped: "T9: empty the DM allowlist after Mon 7 Dec 14:00". If the owner stayed opted out after the Not me test: note it. |
| `ops-log.md` | Entry below, at the top. |

**Draft ops-log entry** (fill the `<…>`; no IDs, tokens or push URLs):
```markdown
## 2026-12-04 — media: plex-recommender console live (feedback DMs); engine untouched

- New Swarm service `media_plex-recommender-console` on nuc8-2: image `plex-recommender:<sha>` (built locally; `:latest`, which the engine uses, not retagged; image ID unchanged), `command: console`, 384 MB, port 8080 on the overlay only (no published port, no NPM host yet, see T27), `stop_grace_period: 20s`, no container healthcheck (its `/healthz` 503s are data conditions, alerted by Kuma). Discord bot "twospick" (gateway, no privileged intents; View Channel / Send Messages / Read Message History via overrides on the private test channel and the Activity Feed only), Tautulli watch poller (10 min), Seerr identity sync (hourly), feedback DMs. No Radarr/Sonarr/LiteLLM keys.
- Engine `media_plex-recommender` unchanged: same task and container start time before and after the stack deploy. Deployed with `--resolve-image changed` (the default would re-resolve floating tags). Collateral restarts: <none | list + why (spec drift)>.
- DB: the console's first start migrated `engine.db` v2 → v3 (feedback tables only; old engine code verified on a copy). Copies: `engine.db.pre-v3` (<size>, written by the migration), `~/backups/engine-backup-<YYYYMMDD>-pre-console.db` (nuc8-2). Keep both until T17.
- Config: nuc8-2 `config.yaml` gained `console`/`discord`/`summaries` blocks (backup `~/backups/plex-recommender-config-<YYYYMMDD>-pre-console.yaml`); no engine key changed. Validated with both images before each restart.
- Secrets: nuc8-1 `.env` `RECOMMENDER_DISCORD_BOT_TOKEN` and a new `KUMA_MONITORS` pair (backup `~/env-backup-<YYYYMMDD>-console`; 1Password updated).
- Kuma: push monitor id <n> "Plex recommender console" (Media, twosclub Admins only, no resend), fed by heartbeat-pusher checking `/healthz`; monitoring stack redeployed (usual ~15 s all-push DOWN).
- Staging: owner-only DM at <HH:MM> CST: first-contact text, answer and change, Stop, turn back on, Not me all OK; no other bot activity in Discord or Plex. The owner's test Not me <was undone by hand (DB backup `~/backups/engine-backup-<YYYYMMDD>-pre-notme-undo.db`; owner's optout row and `not_me` flag removed) | stays until T26>. Allowlist emptied at <HH:MM> CST (owner OK): estimate <n>, first hour <n> sent, <n> undeliverable (DMs closed), cap held.
- Kill switch: `docker service scale media_plex-recommender-console=0`; or `discord.dm_enabled: false` + `docker service update --force media_plex-recommender-console` (not in the freeze).
- Open: NPM host + LAN/outside checks (T27); digest stays disabled until T22; the old engine can hold a write lock during Monday's lifecycle step (console writes wait or queue) until T17.
```

This repo: `README.md` already builds the `<sha>` tag only and warns not to tag `:latest` before T17, so it needs no change for T9. `media.md`'s "Update the code" line (above) still tags `:latest` and must be fixed in this commit.

---

## 7. Risks

| # | Risk on this homelab | Guard |
|---|---|---|
| R1 | **An engine restart or image change before the 7 Dec run** (P-2; a restart after Monday 10:00 skips the week, R4) | `:latest` never retagged (step 2, ID diffs); the engine block in `media.yaml` untouched; the console gets only `--force` updates on its own service; S1 before/after on task ID and template hash; container `StartedAt` check; P12 catches a `:latest` that already drifted from the running container |
| R2 | **`stack deploy media` restarts other services.** On 11-29 Komga and Recyclarr restarted on drifted specs, and the default `--resolve-image always` would roll every floating tag whose upstream moved (Seerr, Maintainerr, Threadfin, Kometa nightly) | `--resolve-image changed`; P13 (no unapplied `media.yaml` changes); S1 diff names any collateral restart; not deployed during Kometa's 15:15 run. Plex isn't in this stack (it's a TrueNAS app), so no stream is cut |
| R3 | **Migration lock contention**: the console's first start needs `BEGIN IMMEDIATE`; if the engine is mid-run, it gives up after 30 s and restart-loops | P9 right before step 6; the deploy is never on Monday morning; `restart_policy delay: 30s` keeps a loop slow; the old engine's 5 s busy timeout isn't at risk, since the migration is one short transaction |
| R4 | **DB damage during the migration** (shared local SQLite, two processes) | B1 online backup plus `engine.db.pre-v3`; `quick_check` and old-code-on-copy checks (step 6.5–6.6); R-D restore; local disk, not NFS (gotchas: SQLite on local disk) |
| R5 | **Strict config validation** (new image): a non-integer `dm_allowlist` entry or bad `quiet_hours` fails the whole `Config`, so the console crash-loops. Both services share the `Config` model, so **when the engine moves to the new image at T17, the same file must pass the same check, or the engine won't start and Monday's run is lost.** A YAML syntax error also breaks today's engine at its next task start (a node reboot) | `cfgcheck "$SHA"` **and** `cfgcheck latest` after every edit and before every restart (steps 3, 4, 10, 12, kill switch); T17's runbook must run `cfgcheck <engine sha>` against the live `config.yaml` before the engine deploy; the allowlist is written as bare integers |
| R6 | **A container HEALTHCHECK on `/healthz`**: Swarm would kill a working console whenever a data condition returns 503 | none in the Dockerfile (step 2 check); `healthcheck: disable: true` in `media.yaml`; `{"Test":["NONE"]}` verified (step 6.7) |
| R7 | **SIGKILL mid-flush** loses held answers (Swarm's default 10 s grace period is less than uvicorn's 5 s plus the flush) | `stop_grace_period: 20s`, verified; the old task should show `Shutdown`, not `Failed`, after each `--force` |
| R8 | **heartbeat-pusher gets 400** (Host not allowed), so Kuma is DOWN | `allowed_hosts` includes the service name; step 7.2 checks the pusher's exact path before the monitor exists |
| R9 | **Alpine curl can't resolve Swarm DNS** (gotcha) | the pusher already uses `wget` for checks; manual checks use busybox `wget` from an overlay container or Python inside the console, never curl to an overlay IP from a host shell |
| R10 | **The `docker ps -f name=` prefix match** now hits both containers (manual `recommender run` could exec into the wrong one or fail) | every command here uses the exact service label; the media.md fix in §6 |
| R11 | **The DM burst** when the allowlist is emptied; wrong recipients if identity data is off | owner-only first, from the start (the allowlist is set in step 4, before DMs are on); the burst estimated and shown to the owner; at most about 12 linked viewers, one DM each per decision, 2 per 7 days, quiet hours; first contact offers "Not me" and "Stop"; conflicts and held links are never DMed (T4, T8); a closed DM inbox becomes `undeliverable` with no retry |
| R12 | **The Mon 7 Dec run with the console live**: the old engine holds a write lock across the lifecycle loop; console writes wait 30 s and then queue; `/healthz` goes 503 if the queue is stuck for more than 10 min, which alerts the admins during the freeze | expected and self-clearing (one alert per outage); **don't restart anything** in the freeze; if it's still stuck after the run, scale the console to 0 (kill switch). The console never writes engine cache keys (T6), so O1b's post-run backup stays valid for the T17 backfill |
| R13 | **nuc8-2 memory** (2,140 MB available on 11-30; TeslaMate and the engine also live there) | P11; a 384 MB limit (an OOM kills only the console); the engine keeps its own 256 MB limit |
| R14 | **nuc8-1 memory stalls take down the Swarm** (gotcha) | only short stack deploys run on nuc8-1; the build happens on nuc8-2 |
| R15 | **Secret leakage**: `docker-compose config`, `docker service inspect` and `.env` all contain secrets; pydantic errors echo values | the runbook only hashes or greps with `-c`; never prints `.env`, the push URL or IDs; DB queries return counts; the ops log has no IDs |
| R16 | **The owner stays opted out after the Not me test**: Not me is sticky ("Turn DMs back on" undoes only Stop), and undoing it means a manual write on the live shared DB | Not me is tested last; step 11b backs up first, runs one `BEGIN IMMEDIATE` transaction with a 30 s busy timeout, touches only the owner's own optout row and flag, and refuses to change anything unless the identity is linked to the given Discord ID; the owner may skip it and wait for T26 |
| R19 | **The DM sender failing quietly** (Discord errors, unknown send outcomes) | `/healthz` 503 after 30 min of `dm_send` failures, so Kuma alerts; unknown outcomes stay counted toward the cap and are never re-sent (no double DM); the `dm:` cycle lines are checked in steps 11 and 12 |
| R17 | **Accidental exposure** of the console | no `ports:`; `Endpoint.Ports` is empty (step 6.7); no NPM host until T27, so the console is reachable only from the overlay |
| R18 | **The freeze**: a late fix tempts a restart on Sat–Mon | hard cutoff Fri 18:00; only the kill switch afterwards; the remaining steps move to Mon 7 Dec 14:00 or later |

---

## To confirm

| # | Fact | Read-only command (host) |
|---|---|---|
| T1 | `media.yaml` is the engine's compose file, and nuc8-1's checkout matches (found in the repo at `../smarthomeserver/media.yaml`, service `plex-recommender`) | nuc8-1: `cd ~/smarthomeserver && git status -sb && grep -n 'plex-recommender' media.yaml` |
| T2 | The engine's current spec image string (expected `plex-recommender:latest` with no digest, since it's a local image), and the image ID it runs vs what `:latest` points to now | nuc8-1: `docker service inspect media_plex-recommender --format '{{.Spec.TaskTemplate.ContainerSpec.Image}}'`; nuc8-2: `docker inspect --format '{{.Image}}' $(docker ps -q -f label=com.docker.swarm.service.name=media_plex-recommender)` vs `docker image inspect plex-recommender:latest --format '{{.Id}}'` |
| T3 | The heartbeat-pusher format is `check_url|push_url`, comma-separated, in `KUMA_MONITORS` (from `monitoring.yaml` and `.env.orig`); the live value has no stray whitespace or newline | nuc8-1: `grep '^KUMA_MONITORS=' ~/smarthomeserver/.env \| tr ',' '\n' \| awk -F'\|' '{print NF}' \| sort \| uniq -c` (every line should be `2`; prints no URLs) |
| T4 | Whether nuc8-2's `config.yaml` already has `console:`/`discord:`/`summaries:`/`feedback:` blocks | nuc8-2: `grep -nE '^(console\|discord\|summaries\|feedback):' /servarrData/plex-recommender/config.yaml` |
| T5 | `config.yaml` owner and mode (dlin edits, 568 reads) | nuc8-2: `ls -l /servarrData/plex-recommender/` |
| T6 | dlin can read `engine.db` for `sqlite3 .backup` (B1, O1b); if not, run the backup as 568 in a throwaway container | nuc8-2: `test -r /servarrData/plex-recommender/engine.db && echo readable; ls -l /servarrData/plex-recommender/engine.db*; which sqlite3` |
| T7 | How nuc8-2 holds the source (git clone with remote access, or rsync target; README and media.md disagree) | nuc8-2: `git -C ~/plex-recommender rev-parse --short HEAD; git -C ~/plex-recommender remote -v \| wc -l; git -C ~/plex-recommender status --porcelain \| wc -l` |
| T8 | The `:latest` image's `DB` class takes a path (`DB(path)`) and opens WAL, for step 6.6 | nuc8-2: `docker run --rm --network none --entrypoint python plex-recommender:latest -c 'import inspect, recommender.db as d; print(inspect.signature(d.DB))'` |
| T9 | `--resolve-image changed` keeps unchanged services' pinned digests (evidence: the 11-29 deploy restarted only drifted services) | after the fact: step 6.2's S1 diff; before: nuc8-1 `docker service inspect --format '{{.Spec.TaskTemplate.ContainerSpec.Image}}' media_overseerr media_maintainerr` (shows `@sha256:` pins that `changed` preserves) |
| T10 | `smarthomeserver` is attachable (for `docker run --network smarthomeserver`) | nuc8-1: `docker network inspect smarthomeserver --format '{{.Attachable}}'` |
| T11 | O3's bot permissions are exactly the 3 channel overrides, with no server-wide role permission | owner, in the Discord UI (Server Settings → Roles → the bot's role; each channel → Permissions) |
| T12 | The owner's reading of the freeze: scaling the console to 0 is allowed during 5–7 Dec | owner decision |

### Results of the read-only checks (2026-12-01, owner OK)
- T1: nuc8-1's checkout is on `main`; `media.yaml` has the `plex-recommender` service. After `git fetch` it's 13 commits behind origin, all docs plus `tools/plex_hub_layout.py` (nothing touches `media.yaml`), so the pull before step 5 is safe. The last `media.yaml` commit is `3b99cd0` (the 29 Nov deploy) (P13).
- T2/P12: the spec image is `plex-recommender:latest`, and the running container's image ID equals `:latest`'s (started 2026-11-29 19:50 UTC).
- T3: 14 `KUMA_MONITORS` entries, each with 2 fields.
- P4: `RECOMMENDER_DISCORD_BOT_TOKEN` is present and non-empty in nuc8-1 `.env` (counted with grep; the value was not printed).
- T4: no `console`/`discord`/`summaries`/`feedback` blocks yet. T5: `config.yaml` is `dlin:docker 664`.
- T6: `engine.db` is readable by dlin; `sqlite3` is installed. `engine.db-wal` is 6.1 MB from 29 Nov.
- T7: `~/plex-recommender` on nuc8-2 is **not a git clone**, so step 1 uses the rsync path (verify HEAD with `git rev-parse` locally, not on nuc8-2).
- T8: `DB(path: str | Path)`. T9: other services keep `@sha256:` pins. T10: the overlay is attachable.
- T11: the owner reports the channel overrides set; still worth confirming that the bot's role has no server-wide permissions.
- T12: moot; the freeze is only Sun 18:00–Mon 14:00 (2026-12-01 decision), and the console stays up through it.
