# Runbook T17: rehearse, deploy the engine before 7 Dec, backfill prod

> **Revised 2026-12-01** for the owner's decision "loosen the freeze; P-2 revised" (plan.md, "Decisions for the owner"; `docs/team/HANDOFF.md`). The freeze is only **Sun 18:00 – Mon 14:00** around each Monday run; the extra "Sat 5 Dec 00:00" start is dropped. The engine may deploy **before** 7 Dec if the rehearsal passes, so the 7 Dec run becomes the first live run on the new engine and records native lineage. If the rehearsal fails, the original order (deploy after 7 Dec, with the 7 Dec backfill) is the fallback (§8).
>
> **One image for everything.** The rehearsal, the engine deploy and the console move all use the same `plex-recommender:<SHA>`, built from `main` at the T24b commit `3cdcc4b` or a later commit that passed the done gate (T19–T24b grew v4: digest columns, `digest_pick.missing_since`, `seed_user.display_name`; an image without them would freeze an incomplete v4). If anything is rebuilt after the rehearsal (a fix, a new commit), the rehearsal is repeated with the new image. The deploy checks that the image ID it deploys equals the image ID the rehearsal recorded (D1).
>
> **Engine first, console second.** The engine's first start migrates prod to v4 and writes `engine.db.pre-v4` (plan R13). The console moves to `<SHA>` only after that's verified. The T9 console (schema 3 code) keeps working on a v4 DB in between: its `_migrate` returns early, because `user_version` 4 is at least its 3 entries.
>
> **v4 freezes at this deploy** (T21 review). From the moment prod is at v4, any later schema change needs a v5 entry, never an edit of v4. Deploying on 3–4 Dec moves that point a week earlier than planned (R20).

Task: T17 in `tasks.md` ([OPS, owner]), including every "From the Tn review" note on its line (T1, T15, T16, T16b, T19, T21, T24b). Sources: plan §2.2, §2.3, §4, §5, §6 R10/R13/R18/R19, §7 D4 and "Decisions for the owner" (2026-12-01); `HANDOFF.md`; `runbook-T9.md`; `README.md`; `Dockerfile`; `src/recommender/{cli.py,backfill.py,db.py,config.py,lineage.py,explain.py,collect.py}`; smarthomeserver `AGENTS.md`, `media.yaml`, `docs/{media,gotchas}.md`, `ops-log.md` (latest entries 2026-11-29; nothing for T9 yet).

The main session runs these steps one at a time. A step marked **[OWNER OK]** changes something live (or was put under owner approval because it runs on the live host against a prod copy) and needs the owner's explicit OK at the time it's executed. The owner's skim of an earlier version isn't that OK. Every other step is read-only or touches only scratch and backup files.

**What's live at the end (path A):** `media_plex-recommender` (engine) and `media_plex-recommender-console` both run `plex-recommender:<SHA>`, pinned in `media.yaml`. Prod `engine.db` is at schema v4, with `engine.db.pre-v4` next to it. Runs 1 (`manual`) and 3 (`topoff`) have `lineage='backfill'` with an archive, so `replay` reproduces them. The 7 Dec run is the first live run on the new engine and records native lineage. The engine now has T1's per-row lifecycle commits, T16b's promotion retry (and the Seerr paging fix), T15's same-day catch-up (D4), T24b's friendly names in the snapshot, and lineage recording with the response archive.

**Conventions**
- `<SHA>` = the short git SHA the image is built from. `<T9SHA>` = the console's tag if T9 is live (expected `923d3f4`; C1). `<S>` = the latest snapshot in prod (expected `3`, the topoff run; C16). `<R7>` = the run id of the 7 Dec run, read after it (§6). `<D>` = `$(date +%Y%m%d)`.
- The console's Discord app is **"twospick"** (plan O2's "twosclub" is superseded).
- nuc8-1's login shell is fish: run multi-line blocks as `ssh nuc8-1 bash -s <<'EOF' … EOF`. nuc8-2 is bash.
- **nuc8-2 shell setup.** Define these again in every new nuc8-2 shell. None of them prints a secret or an ID.
  ```bash
  SHA=<sha>
  T=~/t17                                   # scratch root (dlin's); never mounted into a live service
  B=~/backups
  B29=$B/engine-backup-20261130-prelineage.db
  B07=$B/engine-backup-20261207-postrun.db  # only exists if O1b is taken (§7, §8)
  ECID=$(docker ps -q -f label=com.docker.swarm.service.name=media_plex-recommender)
  CCID=$(docker ps -q -f label=com.docker.swarm.service.name=media_plex-recommender-console)
  # prod, read-only, through a running container (both run as 568, which owns the DB)
  rq() { docker exec "$1" python -c 'import sqlite3,sys; c=sqlite3.connect("file:/data/engine.db?mode=ro",uri=True); print(c.execute(sys.argv[1], sys.argv[2:]).fetchall())' "${@:2}"; }
  # a backup, opened immutable: never creates a -wal or -shm file, which backfill-lineage would refuse
  bq() { sqlite3 "file:$1?immutable=1" "$2"; }
  # rehearsal container: scratch dir $1 as /data, backups read-only, no network, no secrets, 256 MB like the
  # engine service, TZ as in media.yaml; prints the child's peak RSS and exit code on stderr
  rh() { local dir=$1 img=$2; shift 2
    docker run --rm --user "$(id -u):$(id -g)" --network none --memory 256m -e TZ=America/Chicago \
      -v "$dir":/data -v "$B":/backups:ro --entrypoint python "plex-recommender:$img" -c '
  import resource, subprocess, sys
  r = subprocess.run(sys.argv[1:])
  print("peak_rss_mb=%.0f exit=%d" % (resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024, r.returncode), file=sys.stderr)
  sys.exit(r.returncode)' recommender "$@"; }
  ```
- `docker ps -f name=media_plex-recommender` matches both containers. Always select by the exact service label, as above.
- In table cells, `\|` is Markdown escaping for a plain `|` (a shell pipe or a regex alternation). Type `|`.
- `explain` output and run reports contain viewer names (seed viewers, now Tautulli friendly names). Read them on screen only; never paste them into the ops log, a commit or a file in a repo. Backfill reports contain titles and TMDB IDs, which are fine to keep. Counts go into the log.
- The rehearsal never touches the live DB: it reads one `.backup` copy and the 29 Nov backup, and works on copies in `$T`.

---

## 0. Timing and the two paths

All times America/Chicago. Today is Tue 1 Dec.

**Path A (planned): rehearsal passes, deploy before 7 Dec.**

| When | What |
|---|---|
| Tue 1 – Thu 3 Dec, 09:00–22:00 | §1 preconditions, §2 rehearsal on a prod copy (read-only on prod), with owner OK to start |
| **Thu 3 Dec** (preferred) **or Fri 4 Dec, 09:00–15:00**, after §2 PASSED | §3 engine deploy, console move; §4 prod backfill of runs 1 and 3. Not 15:00–16:30 (Kometa 15:15; a stack deploy can restart drifted services, as on 11-29). Thursday leaves Friday and Saturday for a same-week rollback (R-A) before the freeze |
| Sat 5 Dec, or Sun 6 Dec before 18:00 | §5 read-only check before the freeze. **Last chance for R-A before the 7 Dec run** |
| Sun 6 Dec 18:00 – Mon 7 Dec 14:00 | Freeze. No build, deploy, restart or config change of either service. The console stays running (owner answer 2026-12-01) |
| **Mon 7 Dec 10:00** | The first live run on the new engine. §6 watch (read-only); §7.1 O1b optional, recommended |
| Mon 7 Dec 14:00 or later | §6 checks that start a container (`replay`); §7.3 only if the run has no lineage |

**Path B (fallback): the rehearsal fails, or the deploy can't happen by Fri 4 Dec 15:00.** Today's engine runs 7 Dec untouched, O1b is mandatory, and the rehearsal is repeated after 7 Dec (with a fixed image if needed) including the 7 Dec backfill; deploy Tue 8 – Fri 11 Dec; first native run 14 Dec. See §8.

**Never deploy the engine on a Monday** (the freeze until 14:00; and if the Monday run didn't start at all, a restart before 22:00 triggers the D4 catch-up, R3), nor between Sun 18:00 and Mon 14:00.

**T9 and T17 in the same week.** T9 (DMs) isn't live yet (no ops-log entry since 11-29; C1). Both orders work:
- **T9 first** (console from `923d3f4`, DB v2 → v3), then this runbook as written: two console deploys within days.
- **T17 first** (**(no T9)** branches below): the engine migrates prod v2 → v4 on start (copy named `engine.db.pre-v3`, for the first version applied), §3.4 is skipped, and T9's runbook is revised to build the console at `<SHA>` directly (its migration step no longer applies). One console deploy. Recommended if T9 isn't live by the time the rehearsal passes.

Never run T9's console deploy and §3.3 at the same time (two migrations racing for `BEGIN IMMEDIATE`; R5).

---

## 1. Preconditions (all read-only; if one fails, stop)

- **P1. Engine-side tasks are done.** T1–T8, T10–T16b, T18–T21, T23, T24, T24b are ticked, and the last task's `test-results.md` and `review.md` are PASS. Workstation: `grep -nE '^- \[ \] T([1-8]|1[0-6]b?|1[89]|2[013]|24b?):' docs/team/console-feedback/tasks.md` prints nothing (T9, T17, T22 and T25+ may be open).
- **P2. `<SHA>` is right.** Workstation: `git merge-base --is-ancestor 3cdcc4b <SHA> && echo ok; git log origin/main..main --oneline; git status --porcelain; git checkout <SHA> && uv run pytest -q`. Expected: `ok`; nothing unpushed; clean tree (T25 is either committed through the gate, and then part of `<SHA>`, or not in the image at all; no uncommitted work goes into the build); all tests pass.
- **P3. The 29 Nov backup exists on nuc8-2 and off-node, with no `-wal` beside it.** nuc8-2: `ls -l $B/engine-backup-20261130-prelineage.db*`; the off-node copy where O1 put it (C5), for example nuc8-1 `ls -l ~/backups/engine-backup-20261130-prelineage.db`; `sha256sum` on both equal. Expected: one file on each node, no `-wal`/`-shm`, sums equal. `bq "$B29" 'PRAGMA integrity_check; PRAGMA user_version'` gives `ok`, `2`.
- **P4. Disk and memory on nuc8-2.** `df -h /home /servarrData; free -m`. Expected: about 1 GB free in `$HOME` (4 scratch copies, each about the prod DB's size); `available` ≥ 600 MB (each rehearsal container is capped at 256 MB).
- **P5. Not in the freeze and not Monday, and the engine is idle.** `TZ=America/Chicago date '+%a %d %b %H:%M'`; `rq "$ECID" "SELECT id, kind, status FROM run ORDER BY id DESC LIMIT 1"`. Expected: outside Sun 18:00 – Mon 14:00; not `running`.
- **P6. T9 state known** (C1): console service exists or not; prod `PRAGMA user_version` `3` (T9 live) or `2` (no T9). This picks the branches below.
- **P7. No live run expected before the deploy.** Nobody runs `recommender run` or `topoff` by hand this week: a live run within 4 days of the 7 Dec slot would make the 4-day guard skip that slot.

---

## 2. Rehearsal on a prod copy (read-only on prod)

### 2.0 Start the rehearsal **[OWNER OK]**

It writes nothing live: all writes go to copies in `$T`, sources open `?immutable=1`, containers have no network (except 2.9 and 2.11, TMDB/LAN reads only) and no secrets except where stated. It runs on nuc8-2, the live host, against a copy of prod, so the owner OKs the start (this replaces the earlier "optional early dry run" OK). Window: Tue 1 – Thu 3 Dec, outside the freeze, not while T9's deploy is in progress.

### 2.1 Record the engine as it is (nuc8-2, read-only)

```bash
docker inspect --format '{{.Image}} {{.State.StartedAt}}' "$ECID" | tee $B/t17-engine-pre-rehearsal.txt
docker image inspect plex-recommender:latest --format '{{.Id}}'
docker logs --since 168h "$ECID" 2>&1 | grep 'next run' | tail -1
```
**Expected:** the two image IDs are equal (nobody retagged `:latest`); `next run 2026-12-07T10:00:00-06:00`.

### 2.2 Sonarr's series list is complete (T16b review; read-only)

Lifecycle treats a show missing from the snapshot as gone, so an empty or truncated Sonarr list at the 7 Dec run would mark that pass's converting shows "not promoted" (and, from T16b on, write that event). This is now about the **first live run on the new engine**, so the live list matters most.
```bash
# the 29 Nov snapshots (runs 1 and 3)
bq "$B29" "SELECT run_id, json_array_length(json_extract(body,'\$.sonarr')), json_array_length(json_extract(body,'\$.radarr')) FROM snapshot ORDER BY run_id"
# live, GET only, inside the engine container (it has the key): series count, TV picks, TV picks present
docker exec "$ECID" python -c '
import os, sqlite3, httpx
from recommender.config import load_config
c = load_config()
r = httpx.get(c.urls.sonarr.rstrip("/") + "/api/v3/series", headers={"X-Api-Key": os.environ["SONARR_API_KEY"]}, timeout=60); r.raise_for_status()
live = {s.get("tvdbId") for s in r.json()}
db = sqlite3.connect("file:/data/engine.db?mode=ro", uri=True)
tv = [t for (t,) in db.execute("SELECT tvdb_id FROM recommendation WHERE media_type = ?", ("tv",))]
print(len(live), len(tv), sum(t in live for t in tv))'
```
**Expected:** both snapshots have a non-empty Sonarr list of similar size; the live count is that size plus run 3's TV adds, within a few (C11: the owner's expected number); the last two numbers are equal (every TV pick is still in Sonarr; a pick Maintainerr deleted would be missing, so explain any difference). An empty or much smaller list: stop and find out why before deploying.

### 2.3 Build, or confirm, the image (nuc8-2; adds an image, no live change)

Put `<SHA>` on nuc8-2 as in runbook-T9 step 1 (git checkout or rsync; C9), then:
```bash
cd ~/plex-recommender && git rev-parse --short HEAD && git status --porcelain     # <SHA>, clean
L0=$(docker image inspect plex-recommender:latest --format '{{.Id}}')
docker build -t plex-recommender:$SHA .                                         # <SHA> only, never :latest
[ "$(docker image inspect plex-recommender:latest --format '{{.Id}}')" = "$L0" ] && echo "latest unchanged"
mkdir -p $T && chmod 700 $T
docker image inspect plex-recommender:$SHA --format '{{.Id}} {{json .Config.Healthcheck}} {{.Config.User}} {{json .Config.Entrypoint}}' | tee $T/image-rehearsed.txt
docker run --rm --network none --entrypoint python plex-recommender:$SHA -c 'from recommender.db import SCHEMA; from recommender import cli; print(len(SCHEMA), cli.CATCH_UP_S, "display_name" in SCHEMA[3], "missing_since" in SCHEMA[3])'
```
**Expected:** `latest unchanged`; `null 568:1001 ["recommender"]` (no image HEALTHCHECK); `4 43200 True True` (v4 includes T21's and T24b's columns). `$T/image-rehearsed.txt` holds the image ID the deploy must match.

### 2.4 Make the copies (nuc8-2)

One consistent `.backup` of prod, then identical copies from that one file, so every comparison sees the same data. Start from a clean `$T`: a scratch DB already at v4 from an earlier SHA never gets later v4 columns (T19/T21 reviews).
```bash
ls $T/main $T/old $T/new $T/prod-copy.db 2>/dev/null && echo "STALE: remove first"   # expect nothing
cd $T
sqlite3 /servarrData/plex-recommender/engine.db ".backup $T/prod-copy.db"
sqlite3 $T/prod-copy.db 'PRAGMA integrity_check; PRAGMA user_version; SELECT MAX(run_id) FROM snapshot;'   # ok, 3 ((no T9): 2), <S>
for d in main old new; do mkdir -p $T/$d; cp $T/prod-copy.db $T/$d/engine.db; cp /servarrData/plex-recommender/config.yaml $T/$d/config.yaml; chmod 600 $T/$d/config.yaml; done
grep -n '^data_dir' $T/main/config.yaml            # absent, or /data (C3)
```
`main` gets the migration and the backfill; `old` and `new` are for the old-vs-new dry-run comparison. Write down `<S>`.

### 2.5 Config validation with the new image (T9 R5; read-only mount, no network)

The new image validates `discord.dm_allowlist` (integers) and `discord.quiet_hours` (two HH:MM times) strictly. Engine and console share the `Config` model, so if the live file fails, the engine won't start after the deploy and the 7 Dec run is lost.
```bash
for img in $SHA latest; do
docker run --rm --user 568:1001 --network none -v /servarrData/plex-recommender:/data:ro --entrypoint python "plex-recommender:$img" -c '
from recommender.config import load_config
c = load_config("/data/config.yaml")
d = getattr(c, "discord", None)
print("OK dry_run=%s schedule=%s/%s" % (c.dry_run, c.schedule.weekday, c.schedule.time), end=" ")
print("allowlist_n=%d ints=%s quiet=%s dm=%s digest=%s" % (len(d.dm_allowlist), all(isinstance(x, int) for x in d.dm_allowlist), d.quiet_hours, d.dm_enabled, d.digest_enabled) if d else "(no console keys)")'
echo "exit=$?"; done
```
**Expected:** both `exit=0`; `dry_run=False`; `schedule=0/10:00`; the new image shows `digest=False` (T22 hasn't happened: the `<SHA>` console has the digest code, and with `digest_enabled` true it would post a digest for the 7 Dec run) and, if T9 is live, `ints=True`. **(no T9):** `(no console keys)` is fine for the engine. A pydantic error can echo the offending value (possibly an ID): read it on screen only.

Also confirm no engine-relevant key changed since runs 1 and 3 (plan §2.3): `diff $B/plex-recommender-config-*-pre-console.yaml /servarrData/plex-recommender/config.yaml` (T9's B2 copy, `cp -p`, mtime still 29 Nov 19:22 UTC: `stat -c %y $B/plex-recommender-config-*-pre-console.yaml`). Only the console blocks were added. **(no T9):** `stat -c %y /servarrData/plex-recommender/config.yaml` still shows 2026-11-29 19:22 UTC. Don't paste the diff anywhere (IDs).

### 2.6 Migrate the copy, then backfill runs 1 and 3 (T16 review: `--migrate` on the copy)

```bash
rh $T/main $SHA backfill-lineage --migrate --from-db /backups/engine-backup-20261130-prelineage.db --runs 1:manual,3:topoff | tee $T/backfill-1-3.json
ls -l $T/main/                                    # engine.db.pre-v4 written by the migration
sqlite3 $T/main/engine.db 'PRAGMA user_version'   # 4
```
**Expected:** `exit=0`; two JSON lines, each `"matched_all": true`, `"written": true`, every lane `"same_order": true`, `unmatched: []`, `extra: []`; recorded 3/2/1/1 (run 1) and 7/8/5/5 (run 3): **all 32 picks reproduced in order**; an `archive` object with non-zero counts. `peak_rss_mb` noted (the backfill parses both snapshots in full for the identity check). `engine.db.pre-v4` exists in `$T/main` ((no T9): `engine.db.pre-v3`). Record `stale_rows`, `late_rows`, `missing_recommendation_lists` and the `gaps` list. Gaps are allowed (stored, and shown by explain); unmatched or reordered picks are a FAIL (2.12).

Check what was written:
```bash
sqlite3 $T/main/engine.db "SELECT id, run_trigger, lineage, snapshot_run_id, json_array_length(lineage_gaps) FROM run WHERE id IN (1,3)"
sqlite3 $T/main/engine.db "SELECT r.run_id, COUNT(*), SUM(EXISTS(SELECT 1 FROM candidate c WHERE c.run_id=r.run_id AND c.media_type=r.media_type AND c.tmdb_id=r.tmdb_id AND c.outcome='picked')) FROM recommendation r WHERE r.run_id IN (1,3) GROUP BY r.run_id"
sqlite3 $T/main/engine.db "SELECT run_id, COUNT(*) FROM run_response WHERE run_id IN (1,3) GROUP BY run_id; SELECT ROUND(SUM(LENGTH(body))/1048576.0,1) FROM response_blob"
sqlite3 $T/main/engine.db "SELECT run_id, COUNT(*), SUM(display_name IS NULL) FROM seed_user WHERE run_id IN (1,3) GROUP BY run_id"
```
**Expected:** `1|manual|backfill|1|…`, `3|topoff|backfill|3|…`; `1|7|7` and `3|25|25`; `run_response` rows for both runs; the archive size in MB (R10 expects about 10 MB for a first run); `seed_user` rows for both runs, `display_name` NULL for all of them (the 29 Nov snapshots have no friendly names; T24b falls back to the username).

### 2.7 `replay` exits 0 for runs 1 and 3 (offline)

```bash
for r in 1 3; do rh $T/main $SHA replay $r; done
```
**Expected:** for each run, every lane prints `same`, and `exit=0`. Exit 1 prints the diff on stderr (FAIL); exit 2 means "replay unavailable" (missing lineage, inputs or archive: FAIL). Note `peak_rss_mb`.

### 2.8 `explain` renders a backfilled pick

```bash
REC1=$(sqlite3 $T/main/engine.db "SELECT MIN(id) FROM recommendation WHERE run_id=1")
REC3=$(sqlite3 $T/main/engine.db "SELECT MIN(id) FROM recommendation WHERE run_id=3")
rh $T/main $SHA explain --rec $REC1
rh $T/main $SHA explain --rec $REC3 --json | python3 -c 'import json,sys; d=json.load(sys.stdin); print(len(d), sorted(k for k, v in d.items() if v in (None, "", [], {})))'
```
**Expected:** both `exit=0`. The text shows the run's trigger, lineage `backfill`, seeds and seed viewers (names: screen only), feature contributions and rank, and any gap as an explicit message, never a blank. The `--json` line prints the key count and at most `['gaps', 'other_lanes']` (empty lists are valid there: no gaps, no other lanes; any other empty key is a FAIL).

### 2.9 The dry run: old vs new image on snapshot `<S>` give the same picks

T17's done-when lists an old-vs-new `dry-run --snapshot … --no-llm`; with no 7 Dec snapshot in path A it runs on `<S>`, the latest prod snapshot. Neither image reproduces a recorded run here (that snapshot's picks are already in `recommendation`); it proves the refactored cycle picks what the old one picks on the same data. It needs TMDB on the network (cache rows older than their max age are re-fetched). Each image runs on its own identical copy, back to back. The other keys are placeholders that can't authenticate. The TMDB key is read from the engine container's environment into the `docker run` through a pipe, never written to disk or shown.
```bash
rhnet() { local dir=$1 img=$2; shift 2
  docker run --rm --user "$(id -u):$(id -g)" --memory 256m -e TZ=America/Chicago -v "$dir":/data \
    --env-file <(docker exec "$ECID" sh -c 'printf "TMDB_API_KEY=%s\n" "$TMDB_API_KEY"') \
    -e TAUTULLI_API_KEY=unused -e PLEX_TOKEN=unused -e SEERR_API_KEY=unused -e RADARR_API_KEY=unused -e SONARR_API_KEY=unused \
    --entrypoint python "plex-recommender:$img" -c '
import resource, subprocess, sys
r = subprocess.run(sys.argv[1:], stdout=subprocess.DEVNULL)
print("peak_rss_mb=%.0f exit=%d" % (resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024, r.returncode), file=sys.stderr)
sys.exit(r.returncode)' recommender "$@"; }
rhnet $T/old latest dry-run --snapshot <S> --no-llm
rhnet $T/new $SHA  dry-run --snapshot <S> --no-llm
for d in old new; do sqlite3 $T/$d/engine.db "SELECT summary FROM run WHERE kind='dry-run' ORDER BY id DESC LIMIT 1" |
  python3 -c 'import json,sys; s=json.load(sys.stdin); print({l: [p["tmdb_id"] for p in v["picks"]] for l, v in sorted(s.get("lanes", {}).items())})' > $T/$d-picks.txt; done
diff $T/old-picks.txt $T/new-picks.txt && echo SAME
```
**Expected:** both `exit=0`; `SAME`, and neither file is `{}`. If the old image's summary has no `lanes` (C6), compare the pick lines of the two reports in `$T/old/reports/` and `$T/new/reports/`. The `new` peak RSS is the **"run" measurement**: a full cycle (profile, discovery, scoring, recording, lineage and archive save) without collect or the LLM. A difference, with 2.6–2.7 matched, most likely comes from TMDB answers that changed between the two calls: rerun both once before calling it a FAIL. The new image migrates `$T/new` to v4 on open; that's a copy.

### 2.10 The rollback path, `_next_run` and `_missed_slot` inside the image

1. Rollback check (R-A depends on it): the `:latest` code opens a v4 DB without error.
   ```bash
   cp $T/main/engine.db $T/old/engine-v4.db
   docker run --rm --user "$(id -u):$(id -g)" --network none -v $T/old:/w --entrypoint python plex-recommender:latest -c '
   from recommender.db import DB
   d = DB("/w/engine-v4.db"); c = d.conn
   print(c.execute("PRAGMA user_version").fetchone()[0], c.execute("SELECT COUNT(*) FROM recommendation").fetchone()[0], c.execute("SELECT COUNT(*) FROM run").fetchone()[0])'
   ```
   **Expected:** `4 32 <run count>`, no exception (C7).
2. `_next_run(cfg)` inside the built image, with media.yaml's environment (T15 review). Without zoneinfo the slot would silently land at 04:00 CST:
   ```bash
   docker run --rm --user "$(id -u):$(id -g)" --network none -e TZ=America/Chicago -v $T/main:/data:ro --entrypoint python plex-recommender:$SHA -c '
   import time
   from recommender.config import load_config
   from recommender.cli import _next_run
   print(time.tzname, _next_run(load_config("/data/config.yaml")).isoformat())'
   ```
   **Expected:** `('CST', 'CDT') 2026-12-07T10:00:00-06:00`. Anything else, especially `+00:00` or `('UTC', 'UTC')`: stop, the image lacks tzdata (C10).
3. `_missed_slot` on the copy: a restart now won't catch up. Repeated against a fresh copy just before the deploy (D6).
   ```bash
   docker run --rm --user "$(id -u):$(id -g)" --network none -e TZ=America/Chicago -v $T/main:/data --entrypoint python plex-recommender:$SHA -c '
   from recommender.config import load_config
   from recommender.db import DB
   from recommender.cli import _missed_slot, _prev_slot
   c = load_config("/data/config.yaml"); print(_prev_slot(c).isoformat(), _missed_slot(c, DB(c.db_path)))'
   ```
   **Expected:** `2026-11-30T10:00:00-06:00 None` (the 30 Nov slot is more than 12 h ago).
4. The 4-day guard won't skip 7 Dec: `sqlite3 $T/main/engine.db "SELECT datetime(MAX(started_at),'unixepoch') FROM run WHERE kind='run' AND status='ok'"` gives 29 Nov (more than 4 days before Mon 7 Dec 10:00).

### 2.11 Optional: live-read dry run with the new image **[OWNER OK]**

Why (pushback on the rehearsal's scope): everything above is offline or TMDB-only. On 7 Dec the new code also runs **collect** against live Tautulli, Plex, Seerr, Radarr and Sonarr for the first time: T24b reads Tautulli friendly names, and T16b's Seerr paging fix now **raises on a short page**, so a Seerr that caps its page size would fail collect, and with it the run, inside the freeze. `dry-run --fresh --no-llm` exercises collect and the cycle on a copy, and writes nothing to any service (dry runs never call `add_picks` or lifecycle; no Kuma push). The owner decides; skipping it leaves that risk to the 7 Dec run (R21).

It needs the read keys in a throwaway container. They're piped from the engine container's environment into `--env-file`, never written to disk or printed; LiteLLM and the Kuma URL aren't passed.
```bash
mkdir -p $T/live && cp $T/prod-copy.db $T/live/engine.db
cp /servarrData/plex-recommender/config.yaml $T/live/config.yaml && chmod 600 $T/live/config.yaml
docker run --rm --user "$(id -u):$(id -g)" --memory 256m --network smarthomeserver -e TZ=America/Chicago -v $T/live:/data \
  --env-file <(docker exec "$ECID" sh -c 'for v in TMDB_API_KEY TAUTULLI_API_KEY PLEX_TOKEN SEERR_API_KEY RADARR_API_KEY SONARR_API_KEY; do eval "printf \"%s=%s\n\" $v \"\$$v\""; done') \
  --entrypoint python "plex-recommender:$SHA" -c '
import resource, subprocess, sys
r = subprocess.run(sys.argv[1:], stdout=subprocess.DEVNULL)
print("peak_rss_mb=%.0f exit=%d" % (resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024, r.returncode), file=sys.stderr)
sys.exit(r.returncode)' recommender dry-run --fresh --no-llm 2>&1 | grep -viE 'api_?key|token' | tail -20
sqlite3 $T/live/engine.db "SELECT id, kind, status FROM run ORDER BY id DESC LIMIT 2"
sqlite3 $T/live/engine.db "SELECT json_array_length(json_extract(body,'\$.sonarr')), json_array_length(json_extract(body,'\$.radarr')), json_array_length(json_extract(body,'\$.plays')) FROM snapshot ORDER BY run_id DESC LIMIT 1"
```
**Expected:** `exit=0`; a `collect|ok` and a `dry-run|ok` row; the Sonarr count equals 2.2's live count; `peak_rss_mb` noted (the closest measurement to a live run: collect included, LLM excluded). Any traceback from a client (Seerr short page, Tautulli shape): FAIL, fix through the gate. Then `rm -rf $T/live` (the copy holds a fresh snapshot and the config).

### 2.12 Peak RSS summary, the verdict, and which path

| Measured | Where | Pass |
|---|---|---|
| backfill runs 1+3 | 2.6 `peak_rss_mb` | under 256; flag to the owner above 200 (about 80%) |
| replay (larger of two) | 2.7 | same |
| cycle on snapshot `<S>` (new image) | 2.9 `new` | same; compare with T13's 94 MB and the old image's number |
| collect + cycle (new image, optional) | 2.11 | same |

No container may exit with 137 (OOM under `--memory 256m`).

**The rehearsal PASSES** when: 2.2 Sonarr complete; 2.3 image checks; 2.5 both `exit=0` with `digest=False`; 2.6 exit 0 with all 32 picks matched in order; 2.7 `replay` exit 0 for 1 and 3; 2.8 explain renders; 2.9 `SAME` (or waived by the owner after 2.6–2.7 matched); 2.10 all four as expected; 2.11 exit 0 (if run); 2.12 all under 256 MB. Write the result (counts, gaps, RSS, archive size) into the ops-log draft (§11).

- **PASS and it's still before Fri 4 Dec 15:00:** path A, continue with §3.
- **FAIL, or no time left:** path B (§8). Today's engine runs 7 Dec. A fix goes through the task gate (new commit, new `<SHA>`), and §2 is repeated after 7 Dec with the 7 Dec additions. Don't squeeze a fix and a second rehearsal into Friday afternoon.

Keep `$T/image-rehearsed.txt`; delete the rest of `$T` after the deploy (config copies hold Discord IDs): `rm -rf $T/main $T/old $T/new $T/live $T/prod-copy.db`.

---

## 3. Deploy: engine first, then the console (path A: Thu 3 or Fri 4 Dec, 09:00–15:00, with owner OK)

### 3.0 Pre-deploy checks (read-only; immediately before 3.2)

| # | Must be true | Check (host) | Expected |
|---|---|---|---|
| D1 | The rehearsal PASSED with this exact image | nuc8-2: `docker image inspect plex-recommender:$SHA --format '{{.Id}} {{json .Config.Healthcheck}} {{.Config.User}} {{json .Config.Entrypoint}}' \| diff - $T/image-rehearsed.txt` | no output |
| D2 | Inside the deploy window: Thu 3 or Fri 4 Dec 09:00–15:00 (path B: Tue–Fri 8–11 Dec), not Monday, not in the freeze | `TZ=America/Chicago date '+%a %d %b %H:%M'` | yes |
| D3 | The engine is idle: only `serve` runs, no run in progress | nuc8-2: `docker top "$ECID"`; `rq "$ECID" "SELECT id, status FROM run ORDER BY id DESC LIMIT 1"` | one `recommender serve`; not `running` |
| D4 | Schema and pre-migration copies: **no stale `engine.db.pre-v4`** (T1 review: `_premigration_copy` never overwrites one, so a stale copy would be kept and the fresh one never written) | nuc8-2: `rq "$ECID" "PRAGMA user_version"; ls -l /servarrData/plex-recommender/` | `[(3,)]`; no `engine.db.pre-v4`. **(no T9):** `[(2,)]`, and no `engine.db.pre-v3` may exist (the copy is named for the first version applied). A stale copy: move it aside with owner OK (as 568: `docker run --rm --user 568:1001 -v /servarrData/plex-recommender:/data alpine:3.20 mv /data/engine.db.pre-v4 /data/engine.db.pre-v4.stale-<D>`) |
| D5 | Disk for the migration copy | nuc8-2: `df -h /servarrData; ls -l /servarrData/plex-recommender/engine.db` | free space at least 3× the DB size |
| D6 | No catch-up will fire on the restart (D4 rule) | nuc8-2: `mkdir -p $T/pre && sqlite3 /servarrData/plex-recommender/engine.db ".backup $T/pre/engine.db" && cp /servarrData/plex-recommender/config.yaml $T/pre/ && chmod 600 $T/pre/config.yaml`, then the 2.10.3 command with `-v $T/pre:/data`; `rm -rf $T/pre` | `2026-11-30T10:00:00-06:00 None` (path B: `2026-12-07T10:00:00-06:00 None`) |
| D7 | The config still validates with both images (nothing edited since 2.5) | nuc8-2: 2.5's loop | both `exit=0`, `digest=False` |
| D8 | nuc8-1's smarthomeserver checkout is current, nothing unapplied in `media.yaml` | nuc8-1: `cd ~/smarthomeserver && git fetch -q && git status -sb && git log --oneline -5 -- media.yaml` | up to date; the last `media.yaml` commit is the deployed one (T9's, or the 11-29 one if no T9) |
| D9 | The console is healthy before the change | nuc8-2: T9 step 7.1 (`/healthz` from inside `$CCID`) | `200`, `"schema": 3`. **(no T9):** skip |
| D10 | Memory on nuc8-2 | `free -m` | `available` ≥ 600 MB |
| D11 | T9's console deploy isn't in progress or planned for the same hour | owner / main session | confirmed |

### 3.1 Backups (before any change)

| What | Command (host) | Verify |
|---|---|---|
| B1 `engine.db`, online copy | nuc8-2: `sqlite3 /servarrData/plex-recommender/engine.db ".backup $B/engine-backup-<D>-pre-t17.db"` | `bq $B/engine-backup-<D>-pre-t17.db 'PRAGMA integrity_check; PRAGMA user_version; SELECT COUNT(*) FROM recommendation;'` gives `ok`, `3` ((no T9): `2`), `32` |
| B2 `config.yaml` | nuc8-2: `cp -p /servarrData/plex-recommender/config.yaml $B/plex-recommender-config-<D>-pre-t17.yaml` | `cmp` with the live file: identical |
| B3 The pre-T17 engine image, under a durable tag (adds a tag; `:latest` itself doesn't move) | nuc8-2: `docker tag plex-recommender:latest plex-recommender:pre-t17` | `docker image inspect plex-recommender:pre-t17 plex-recommender:latest --format '{{.Id}}' \| uniq \| wc -l` gives `1`, and that ID equals the one in `$B/t17-engine-pre-rehearsal.txt` |
| B4 The console's current image stays (rollback target) | nuc8-2: `docker image inspect plex-recommender:<T9SHA> --format '{{.Id}}'` | exists. Don't prune images until T17 is closed. **(no T9):** skip |
| B5 Media stack state (the reference for "nothing else changed") | nuc8-1: runbook-T9's S1 script with `OUT=~/t17-media-before.txt` | one line per media service, with task ID and template hash |
| B6 Engine identity before | nuc8-2: `docker inspect --format '{{.Id}} {{.Image}} {{.State.StartedAt}}' "$ECID" > $B/t17-engine-before.txt; rq "$ECID" "SELECT MAX(id) FROM run" >> $B/t17-engine-before.txt` | file written |

The engine's first start also writes `engine.db.pre-v4` (a `VACUUM INTO` copy) next to the DB. Keep B1, `engine.db.pre-v4`, T9's `engine.db.pre-v3` (if any) and the 29 Nov backup (both nodes) until the owner closes T17. The 29 Nov backup is the only way to re-run the backfill of runs 1 and 3.

### 3.2 Pin the engine to `<SHA>` in `media.yaml` **[OWNER OK]** (workstation, then push; nothing live yet)

In `../smarthomeserver/media.yaml`, the engine service: change only the image line and its comment. Everything else in the block stays byte-for-byte the same.
```yaml
  plex-recommender:
    # Pinned to a commit: both plex-recommender services run the same <sha>, rehearsed on a prod copy
    # first (console-feedback T17). The engine migrates engine.db on start (writes engine.db.pre-vN).
    # :latest / :pre-t17 = the pre-T17 engine image, kept for rollback only.
    image: plex-recommender:<SHA>
```
Commit message (smarthomeserver, `main`): `media: pin plex-recommender engine to <SHA> (lineage, catch-up, lifecycle fixes; rehearsed)`, with the why in the body (rehearsal result, `pre-t17` rollback tag, first live run 7 Dec).

**Verify (nuc8-1, read-only; never run `docker-compose config` unfiltered, it prints every secret):**
```bash
ssh nuc8-1 bash -s <<'EOF'
cd ~/smarthomeserver && git pull -q && git log -1 --oneline
docker-compose -f media.yaml config > /dev/null && echo "render ok"
docker-compose -f media.yaml config | sed -n '/^  plex-recommender:/,/^  [a-z]/p' | grep -E 'image:|command|memory|node.hostname'
docker-compose -f media.yaml config | sed -n '/^  plex-recommender-console:/,/^  [a-z]/p' | grep -E 'image:'
EOF
```
**Expected:** `render ok`; the engine `image: plex-recommender:<SHA>`, `command: serve`, memory 256M, `node.hostname == nuc8-2`; the console still `plex-recommender:<T9SHA>` ((no T9): no console block).

### 3.3 Deploy: the engine restarts on `<SHA>` and migrates prod to v4 **[OWNER OK]**

Re-check D2 (time), D3 (idle) and D11 right before.
```bash
ssh nuc8-1 bash -s <<'EOF'
cd ~/smarthomeserver
docker-compose -f media.yaml config | docker stack deploy --resolve-image changed -c - media
EOF
```
`--resolve-image changed`, as on 11-29 and in T9: the default re-resolves every floating tag and rolls services whose upstream moved. A warning that `plex-recommender:<SHA>` "could not be accessed on a registry" is expected (local image).

**Verify (in this order):**
1. nuc8-1: `docker service ps media_plex-recommender --no-trunc | head -4`: a new task `Running` on nuc8-2, the old one `Shutdown`, no `Rejected`/`Failed`. If it restarts every ~60 s, read the logs (config validation, or "database is locked"; R5).
2. nuc8-1: S1 again into `~/t17-media-after-engine.txt`; `diff ~/t17-media-before.txt ~/t17-media-after-engine.txt`. **Expected: only the `media_plex-recommender` line changed.** The console line keeps the same `task=` and `tmpl=`. Any other changed line is a collateral restart from spec drift: note it for the log and check that it's back to 1/1.
3. nuc8-2 (new container): `ECID=$(docker ps -q -f label=com.docker.swarm.service.name=media_plex-recommender); docker inspect --format '{{.Image}}' "$ECID"` equals the ID in `$T/image-rehearsed.txt`.
4. nuc8-2: `docker logs "$ECID" 2>&1 | head -20`. **Expected:** `pre-migration copy written: /data/engine.db.pre-v4`, then `next run 2026-12-07T10:00:00-06:00` (path B: `2026-12-14…`). **Not** `catching up the missed slot`, not `skipping this slot`, no traceback. ((no T9): `…pre-v3`.)
5. nuc8-2: `rq "$ECID" "PRAGMA user_version"` gives `[(4,)]`; `rq "$ECID" "PRAGMA quick_check"` gives `[('ok',)]`; `rq "$ECID" "SELECT MAX(id) FROM run"` equals B6's value (no run started); `ls -l /servarrData/plex-recommender/engine.db.pre-v4`: owner 568, mtime now, about the size of B1; `docker run --rm --user 568:1001 --network none -v /servarrData/plex-recommender:/data:ro --entrypoint python plex-recommender:$SHA -c 'import sqlite3; print(sqlite3.connect("file:/data/engine.db.pre-v4?immutable=1", uri=True).execute("PRAGMA user_version").fetchone()[0])'` gives `3` ((no T9): check `engine.db.pre-v3`, gives `2`).
6. nuc8-2: the console on the v4 DB (still `<T9SHA>`): T9 step 7.1 from inside `$CCID` gives `200` and `"schema": 4`; `docker service logs media_plex-recommender-console --since 10m 2>&1 | grep -ciE 'traceback|locked'` gives `0` (or a single waited-and-retried write that cleared). **(no T9):** skip.
7. nuc8-1: `docker service inspect media_plex-recommender --format '{{.Spec.TaskTemplate.ContainerSpec.Image}} {{.Spec.TaskTemplate.Resources.Limits.MemoryBytes}}'` gives `plex-recommender:<SHA> 268435456` (C13).

Stop here and use R-A if 1, 3, 4 or 5 fails.

### 3.4 Pin the console to the same `<SHA>` **[OWNER OK]**

**(no T9):** skip; T9's runbook must then be revised to build the console at `<SHA>` (its migration step no longer applies: the DB is already at v4).

Same day as 3.3 if 3.3 is clean and it's still before 15:00; otherwise any day before Sun 18:00, or after Mon 7 Dec 14:00 (the T9 console runs fine on v4 through the 7 Dec run). In `media.yaml`, the console service: `image: plex-recommender:<SHA>`, and in its comment replace "pinned to a <sha> tag: the engine stays on :latest until T17, so never retag :latest" with "pinned to the same <sha> as the engine". Commit `media: pin plex-recommender-console to <SHA> (same image as the engine)`, push, then on nuc8-1 `git pull` and the same `stack deploy --resolve-image changed` as 3.3.

**Verify:**
1. nuc8-1: `docker service ps media_plex-recommender-console`: a new task Running, the old one `Shutdown` (not `Failed`; 20 s grace).
2. S1 into `~/t17-media-after-console.txt`; diff with `~/t17-media-after-engine.txt`: only the console line changed. **The engine line is unchanged** (the same task as after 3.3).
3. nuc8-2: `CCID=…`; `/healthz` (T9 step 7.1) gives `200`, `"schema": 4`, `"discord": "connected"` (the "twospick" bot), loops recent. No migration line in its log: `docker service logs media_plex-recommender-console --since 5m 2>&1 | grep -c 'pre-migration'` gives `0`.
4. Both services pinned to the same image: nuc8-1 `docker service inspect --format '{{.Spec.Name}} {{.Spec.TaskTemplate.ContainerSpec.Image}}' media_plex-recommender media_plex-recommender-console` gives `<SHA>` twice; nuc8-2 `docker inspect --format '{{.Image}}' "$ECID" "$CCID" | uniq | wc -l` gives `1`.
5. The digest stays off: `docker service logs media_plex-recommender-console --since 5m 2>&1 | grep -ci digest` shows nothing posted (at most a "disabled" line); `rq "$CCID" "SELECT COUNT(*) FROM digest"` gives `[(0,)]`.
6. Kuma: "Plex recommender console" stays green (a ~20 s restart is within one 60 s heartbeat); "Plex recommender (weekly)" unchanged.

---

## 4. Prod backfill of runs 1 and 3 **[OWNER OK]**

Right after §3 (same day, or the next day), before Sun 18:00. The same command as the rehearsal, against prod, in a throwaway container: uid 568 (owner of the DB files), no network, no secrets, 256 MB. It runs beside the engine and console rather than inside them, so an OOM can't kill the engine's `serve` process. Lineage and archive are written in one short transaction per run (30 s busy timeout); a busy DB gives a per-run error line and the run can simply be repeated. Native lineage is never overwritten (re-checked inside the write).

Define on nuc8-2:
```bash
pb() { docker run --rm --user 568:1001 --network none --memory 256m -e TZ=America/Chicago \
  -v /servarrData/plex-recommender:/data -v "$B":/backups:ro --entrypoint python "plex-recommender:$SHA" -c '
import resource, subprocess, sys
r = subprocess.run(sys.argv[1:])
print("peak_rss_mb=%.0f exit=%d" % (resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024, r.returncode), file=sys.stderr)
sys.exit(r.returncode)' recommender "$@"; }
```
(uid 568 must be able to read `~/backups` and the source file; C4.)

1. **Backup** (nuc8-2, no live change): `sqlite3 /servarrData/plex-recommender/engine.db ".backup $B/engine-backup-<D>-pre-backfill.db"`; `bq $B/engine-backup-<D>-pre-backfill.db 'PRAGMA integrity_check; PRAGMA user_version'` gives `ok`, `4`.
2. **Dry run against prod** (read-only: the target opens `mode=ro`):
   ```bash
   pb backfill-lineage --dry-run --from-db /backups/engine-backup-20261130-prelineage.db --runs 1:manual,3:topoff
   ```
   **Expected:** `exit=0`, the same lane results as 2.6 (`"written": false`). Anything different from the rehearsal: stop.
3. **Write runs 1 and 3** **[OWNER OK]** (no `--migrate`: prod is already at v4 from the deploy, and the command refuses otherwise):
   ```bash
   pb backfill-lineage --from-db /backups/engine-backup-20261130-prelineage.db --runs 1:manual,3:topoff | tee $B/t17-prod-backfill-1-3.json
   ```
   **Expected:** `exit=0`, `"matched_all": true` and `"written": true` for both, 32 picks matched in order, `archive` counts as in 2.6.

**Verify (nuc8-2):**
- `rq "$ECID" "SELECT id, run_trigger, lineage, snapshot_run_id, json_array_length(lineage_gaps) FROM run WHERE id IN (1,3)"`: `manual`/`topoff`, both `backfill`, gap counts as in the rehearsal.
- Every pick has lineage or a recorded gap: the 2.6 `recommendation`/`candidate` query via `rq "$ECID" "…"` gives `(1, 7, 7)` and `(3, 25, 25)`. A pick without a `picked` candidate must be named in that run's `lineage_gaps` (`rq "$ECID" "SELECT lineage_gaps FROM run WHERE id=?" <id>`: titles only).
- `replay` against prod (read-only; migration is a no-op at v4): `for r in 1 3; do pb replay $r; done` gives `same` in every lane and `exit=0` each time.
- `explain`: `rq "$ECID" "SELECT MIN(id) FROM recommendation WHERE run_id=1"` gives `<REC1>`; `pb explain --rec <REC1>` renders (screen only), with lineage `backfill`.
- `/healthz` (console) still `200`; `docker logs --since 30m "$ECID" 2>&1 | grep -ci traceback` gives `0`; the engine log still shows `next run 2026-12-07T10:00:00-06:00` as its last scheduling line.

---

## 5. Before the freeze (Sat 5 Dec, or Sun 6 Dec before 18:00; read-only)

The last point where R-A can still put today's engine back for the 7 Dec run.
- nuc8-1: `docker service ps media_plex-recommender | head -3`: one Running task, the same one as after 3.3 (no restarts since).
- nuc8-2: `docker logs --since 72h "$ECID" 2>&1 | grep -E 'next run|catching up|skipping|Traceback' | tail -3`: only `next run 2026-12-07T10:00:00-06:00`.
- nuc8-2: `docker inspect --format '{{.Image}}' "$ECID"` equals `$T/image-rehearsed.txt`'s ID; `rq "$ECID" "SELECT id, kind, status FROM run ORDER BY id DESC LIMIT 1"` still the last pre-deploy run (nobody ran anything).
- Console `/healthz` 200; Kuma green for both monitors.
- Decision: all fine, nothing to do. Anything wrong: R-A now, with owner OK, before 18:00.

---

## 6. First live run on the new engine (Mon 7 Dec; watch, read-only)

Inside the freeze: nothing is restarted, redeployed or reconfigured. Container-starting checks (`replay`) wait until 14:00. In path B this section applies to Mon 14 Dec.

**Before 10:00:** `docker logs --since 24h "$ECID" 2>&1 | grep 'next run' | tail -1` gives `next run 2026-12-07T10:00:00-06:00`; the engine task is the one from 3.3 (§5). Optional R10 data point: note `memory.peak` (below) before the run.

**After the run (from about 10:00 it collects, runs lifecycle, asks the LLM (it may wake the desktop and retry after 3 min), picks and adds):**

| Check | Command (nuc8-2 unless stated) | Expected |
|---|---|---|
| Run status | `docker logs --since 4h "$ECID" 2>&1 \| grep -E 'run [0-9]+ \(run\) done\|run failed'`; `rq "$ECID" "SELECT id, kind, status, run_trigger, datetime(started_at,'unixepoch') FROM run WHERE started_at > strftime('%s','now','-1 day')"` | `run <R7> (run) done: <n> added`; exactly **one** row: `(<R7>, 'run', 'ok', 'schedule', …16:00…)` (started about 16:00 UTC). Write down `<R7>` |
| No catch-up surprises | `docker logs --since 72h "$ECID" 2>&1 \| grep -E 'catching up\|skipping this slot\|next run'` | no `catching up`, no `skipping`; after the run, `next run 2026-12-14T10:00:00-06:00`. The engine task is still the one from 3.3 (nuc8-1 `docker service ps media_plex-recommender \| head -3`: no restart). Kuma's message has no `catch-up, ` prefix |
| Lineage native | `rq "$ECID" "SELECT lineage, json_array_length(lineage_gaps), snapshot_run_id FROM run WHERE id=?" <R7>`; `grep -c 'lineage not recorded' /servarrData/plex-recommender/reports/run-2026-12-07-run<R7>.md` | `('native', 0, <R7>)` (or NULL gaps); `0` |
| Every pick has a `picked` candidate | the 2.6 `recommendation`/`candidate` query with `run_id = <R7>` via `rq` | the two numbers equal (`<n>`) |
| Archive saved | `rq "$ECID" "SELECT COUNT(*), MIN(archived_at) IS NOT NULL FROM run_response WHERE run_id=?" <R7>`; `rq "$ECID" "SELECT ROUND(SUM(LENGTH(body))/1048576.0,1) FROM response_blob"` | a non-zero count, `1`; archive size grew by roughly 3–10 MB since §4 (R10) |
| Friendly names recorded (T24b) | `rq "$ECID" "SELECT COUNT(*), SUM(display_name IS NOT NULL) FROM seed_user WHERE run_id=?" <R7>` | counts only; most rows have a display name (viewers without a Tautulli friendly name fall back) |
| Lifecycle (T1/T16b) | `rq "$ECID" "SELECT status, COUNT(*) FROM recommendation_event WHERE at > strftime('%s','now','-1 day') GROUP BY status"`; `docker logs --since 4h "$ECID" 2>&1 \| grep -E 'sonarr [0-9]+ series'` | the events this pass wrote; `promotion_failed` only with a reason; the Sonarr count in the 2.2 range (R11) |
| Digest not posted (unless T22 enabled it) | `rq "$CCID" "SELECT COUNT(*) FROM digest WHERE run_id=?" <R7>`; `rq "$CCID" "SELECT kind, status FROM run_followup WHERE run_id=?" <R7>`; Discord: no new "twospick" message in the Activity Feed or test channel | `[(0,)]`; no digest row (or a "disabled" status, if the loop records one); no message. **(no T9):** no console, skip |
| Console during the run | `docker service logs media_plex-recommender-console --since 4h 2>&1 \| grep -ciE 'locked\|traceback'`; Kuma "Plex recommender console" | `0` (T1's per-row commits: no long lock any more); stayed green |
| Kuma weekly | "Plex recommender (weekly)" | got its push, "`<n>` added, `<m>` picked" |
| Peak memory (R10) | `cat /sys/fs/cgroup/system.slice/docker-$(docker inspect -f '{{.Id}}' "$ECID").scope/memory.peak` (C8; bytes since the 3.3 start, page cache included) | under 256 MB; logged next to the rehearsal numbers |
| Scoreboard baseline (only if T25 is in `<SHA>`) | `rq "$ECID" "SELECT COUNT(*) FROM kv WHERE key='baseline_watch_rate'"` | `[(1,)]`; a missing one is best effort, noted in the report, not a failure |
| `replay` (after 14:00) | `pb replay <R7>` | `same` in every lane, `exit=0` |

**If the run failed** (Kuma DOWN, status `failed`, or no run row at all):
- Inside the freeze: don't restart anything. A failed run still has a run row started after the slot, so no restart will catch up; the week's picks are lost unless the owner runs one by hand.
- After 14:00, with owner OK: read the traceback and decide. Either R-A (back to `pre-t17`) and then a manual `recommender run` in the engine container (trigger `manual`; T9's corrected label filter), or a fix through the gate and a manual run on the fixed image. Log it either way.
- If there's **no run row at all** (engine down at 10:00): a restart before 22:00 runs the D4 catch-up by itself (that's the point of T15); after 22:00, a manual run.
- In both cases take O1b first (§7.1), so the failed state is preserved.

**If the run is ok but lineage is NULL** (persist failed: "lineage not recorded" in the report): the picks are fine; take O1b (§7.1) and backfill the run (§7.3). If lineage is native but the archive is missing (`run_response` count 0: an archive save failure), the backfill can't help (it never overwrites native lineage), so `replay <R7>` will say "no archive for this run": record it as a known gap in the ops log.

---

## 7. Optional: O1b and a 7 Dec backfill

In path A the 7 Dec run records native lineage, so the post-run backup and its backfill are optional (decision 2026-12-01). **Recommended anyway** (pushback): O1b is one command, changes nothing, and is the only exact freeze of the run's inputs if native recording or the archive turns out wrong later; the nightly dump is taken hours later. In path B, §7.1–7.2 are mandatory and §7.3 is a fixed step.

### 7.1 O1b: the post-run backup (owner action, as soon as the run is done)

nuc8-2:
```bash
sqlite3 /servarrData/plex-recommender/engine.db ".backup $HOME/backups/engine-backup-20261207-postrun.db"
```
If dlin can't read the DB (C4), run the same `.backup` as uid 568 in a throwaway container, writing to a directory 568 can write.

Then the off-node copy (workstation; the same place O1 put the 29 Nov copy, C5):
```bash
scp -3 nuc8-2:backups/engine-backup-20261207-postrun.db nuc8-1:backups/
ssh nuc8-2 sha256sum backups/engine-backup-20261207-postrun.db; ssh nuc8-1 sha256sum backups/engine-backup-20261207-postrun.db
```

### 7.2 Verify O1b (read-only, nuc8-2)

```bash
ls -l $B/engine-backup-2026120*        # the file only: no -wal, no -shm
bq "$B07" 'PRAGMA integrity_check; PRAGMA user_version;'
bq "$B07" "SELECT id, kind, status, run_trigger, lineage, datetime(started_at,'unixepoch') FROM run WHERE kind='run' ORDER BY id"
bq "$B07" "SELECT run_id, COUNT(*) FROM recommendation GROUP BY run_id"
```
**Expected:** `ok`; `4` (path A) or `3`/`2` (path B); runs 1, 3 and `<R7>` with status `ok`; in path A, `1|manual|backfill`, `3|topoff|backfill`, `<R7>|schedule|native`; recommendation counts `1|7`, `3|25`, `<R7>|<n>`. Both sha256 sums equal. Path B only: the R18 check that no engine cache key was rewritten after the run, `bq "$B07" "SELECT COUNT(*) FROM http_cache WHERE key NOT LIKE 'console:%' AND fetched_at > (SELECT finished_at FROM run WHERE id = <R7>) + 5"` gives `0`; and `<N7>`, the 7 Dec pick count from the summary (can exceed `<n>` when a pick was already in Radarr/Sonarr): `bq "$B07" "SELECT summary FROM run WHERE id=<R7>" | python3 -c 'import json,sys; s=json.load(sys.stdin); print({l: len(v["picks"]) for l, v in s.get("lanes", {}).items()})'` (expected 3+2+1+1 = 7).

### 7.3 Backfill the 7 Dec run (path A: only if its lineage is NULL; path B: always) **[OWNER OK]**

Rehearse on a copy first (nuc8-2):
```bash
mkdir -p $T/r7 && sqlite3 /servarrData/plex-recommender/engine.db ".backup $T/r7/engine.db" && cp /servarrData/plex-recommender/config.yaml $T/r7/ && chmod 600 $T/r7/config.yaml
rh $T/r7 $SHA backfill-lineage --from-db /backups/engine-backup-20261207-postrun.db --runs <R7>:schedule | tee $T/backfill-7dec.json
rh $T/r7 $SHA replay <R7>
```
**Expected:** `exit=0`; `"matched_all": true`, `"written": true`, every lane `same_order: true`, no unmatched or extra; recorded counts sum to `<N7>`. A lane with fewer picks than its cap shows as a gap ("fewer than its cap"), fine if the run really picked fewer. `recommended` for this run = the 32 earlier picks. `replay` `exit=0`. `peak_rss_mb` noted. A native-lineage run is refused (exit 2, "native lineage"): then nothing to do.

Then prod (the `pb` helper from §4), after a fresh backup (`.backup $B/engine-backup-<D>-pre-backfill-7dec.db`):
```bash
pb backfill-lineage --dry-run --from-db /backups/engine-backup-20261207-postrun.db --runs <R7>:schedule
pb backfill-lineage --from-db /backups/engine-backup-20261207-postrun.db --runs <R7>:schedule | tee $B/t17-prod-backfill-7dec.json
pb replay <R7>
rm -rf $T/r7
```
**Expected:** as on the copy; `rq "$ECID" "SELECT run_trigger, lineage FROM run WHERE id=?" <R7>` gives `('schedule', 'backfill')`.

---

## 8. Fallback (path B): the rehearsal failed, or no deploy by Fri 4 Dec 15:00

Today's engine runs 7 Dec, untouched; the original order applies.

1. **Before 7 Dec:** nothing touches the engine. `:latest` isn't retagged. If a fix is needed, it goes through the task gate; nothing is built for prod before Mon 14:00 except into a new `<SHA>` tag.
2. **Mon 7 Dec, before 10:00 (read-only):** `docker inspect --format '{{.Image}} {{.State.StartedAt}}' "$ECID" | tee $B/t17-engine-before-7dec.txt` equals the 2.1 record; `next run 2026-12-07T10:00:00-06:00`.
3. **Watch the run (read-only):** `run <R7> (run) done: <n> added`; `rq "$ECID" "SELECT id, kind, status FROM run ORDER BY id DESC LIMIT 1"` gives `(<R7>, 'run', 'ok')`; Kuma pushed; note the `sonarr N series` line. Optional: `memory.peak` (C8) of today's engine. If the run fails: no restart inside the freeze (today's engine has no catch-up); still take O1b; the 7 Dec run then has nothing to backfill, and T17 continues with runs 1 and 3; the owner decides about a manual run after 14:00.
4. **O1b, mandatory:** §7.1 and §7.2 (path B expectations), as soon as the run is done, before any other run, dry run or collect.
5. **Rehearsal again** (Mon 7 Dec 14:00 or later; Tue 8 – Thu 10 Dec preferred), with the fixed `<SHA>` if there was a fix, from a fresh `$T`: §1 (P3 also for the 7 Dec backup, both nodes), §2 with these changes:
   - 2.2: also `bq "$B07" "SELECT run_id, json_array_length(json_extract(body,'\$.sonarr')) FROM snapshot ORDER BY run_id"`; the `<R7>` count equals the run's `sonarr N series` line.
   - After 2.6: the 7 Dec backfill on `$T/main`: `rh $T/main $SHA backfill-lineage --from-db /backups/engine-backup-20261207-postrun.db --runs <R7>:schedule`, expected as in §7.3 (**32 + `<N7>` picks matched**); run 2.6's check queries with `IN (1,3,<R7>)` (`<R7>|schedule|backfill|<R7>|…`).
   - 2.7 and 2.8: also for `<R7>`.
   - 2.9: `--snapshot <R7>` instead of `<S>` (the done-when's original form).
   - 2.10: `_next_run` expected `2026-12-14T10:00:00-06:00`; `_missed_slot` expected `2026-12-07T10:00:00-06:00 None` (run it after 22:00 Monday or on a later day); the rollback check's recommendation count is `32 + <n>`.
6. **Deploy:** §3, Tue 8 – Fri 11 Dec 09:00–15:00, never Monday. 3.3 check 4 expects `next run 2026-12-14T10:00:00-06:00`.
7. **Prod backfill:** §4 for runs 1 and 3, then §7.3's prod part for `<R7>` (both **[OWNER OK]**); verify with `IN (1,3,<R7>)`.
8. **Mon 14 Dec:** §6 for the 14 Dec run (the first with native lineage), with `next run 2026-12-21…` afterwards.

---

## 9. Verification summary (the T17 "done when", as revised 2026-12-01)

| Criterion | Evidence (path A) | Path B |
|---|---|---|
| (0) P-2 revised: the engine may deploy before 7 Dec after a passed rehearsal | decision 2026-12-01; §2.12 verdict | original (0): 7 Dec on the untouched engine, O1b, off-node copy (§8.2–8.4) |
| (1) prod copy migrated to v4 by a throwaway container | 2.6 (`--migrate`, `engine.db.pre-v4` in `$T/main`, `user_version` 4) | same |
| (1) all 32 picks of runs 1 and 3 matched in order | 2.6 | plus every 7 Dec pick (§8.5) |
| (1) `replay` exits 0 | 2.7 (runs 1, 3) | plus `<R7>` |
| (1) old and new images give identical dry-run picks | 2.9 on `<S>` (or the owner's waiver) | on `<R7>` |
| (1) peak RSS under 256 MB (run and backfill) | 2.12; §6 `memory.peak` for the live run | same |
| T15 review: `_next_run` 10:00-06:00 in the image | 2.10.2 | same (14 Dec) |
| T16b review: Sonarr list complete | 2.2 | plus the 7 Dec snapshot |
| T19/T21/T24b reviews: `<SHA>` has the full v4 | P2, 2.3 (`True True`), 2.4 (fresh copies) | same |
| T9 R5: config validates with the new image | 2.5, D7 | same |
| (2) engine deployed outside the freeze with owner OK | D2, 3.3; image ID = rehearsed | same, after 7 Dec |
| Engine migrates prod on start (pre-v4 copy); no unwanted catch-up | 3.3 checks 4–5, D6 | same |
| Both services pinned to the same `<SHA>` | 3.4 check 4 | same |
| T1 review: no stale `pre-vN` | D4, R-D step 3 | same |
| (3) prod backfill; every pick has lineage or a recorded gap | §4 (runs 1, 3) | plus `<R7>` (§7.3) |
| (4) the next Monday run has native lineage | §6 on 7 Dec | §6 on 14 Dec |

---

## 10. Rollback

**R-A: back to the pre-T17 engine image.** Use it when the engine fails to start on `<SHA>`, crash-loops, logs an unexpected catch-up, or misbehaves before its first live run; or after a bad live run, with the owner deciding. The DB stays at v4: today's engine code works on it (2.10.1, T10's `test_old_queries_still_work`).
1. smarthomeserver: set the engine's `image:` back to `plex-recommender:pre-t17` (the same image ID as the old `:latest`; the explicit tag keeps it pinned even if `:latest` ever moves). Commit `media: roll plex-recommender engine back to pre-t17 (<why>)`, push, nuc8-1 `git pull`, then the 3.3 stack deploy. **[OWNER OK]**
2. Verify: the engine task Running; `docker inspect --format '{{.Image}}' "$ECID"` equals the 2.1 record; the log shows `next run …T10:00:00-06:00`; `rq "$ECID" "PRAGMA quick_check"` ok.
3. What's lost: T15's catch-up, T1's short lifecycle transactions (the old engine holds a write lock across Monday's lifecycle loop again; the console waits and queues, as before T17), T16b's promotion retry, T24b's friendly names, native lineage. Backfilled lineage stays in the DB, unused by the old engine.
4. **Timing.** Never inside the freeze (Sun 18:00 – Mon 14:00). In path A, the last rollback before the 7 Dec run is Sun 6 Dec 17:59 (§5). On a Monday after 10:00 the old engine has no catch-up: a rollback restart before that day's run skips the week (the owner may then run `recommender run` by hand). A rollback doesn't create a run row, so the 4-day guard is unaffected.

**R-B: console back to its T9 image.** When the console on `<SHA>` fails (healthz 503 for a code reason, crash loop, DM behaviour changed, a digest posted unexpectedly). The console's `image:` back to `plex-recommender:<T9SHA>`, commit, deploy as 3.4 **[OWNER OK]**. The T9 code runs on v4 (its `_migrate` returns early; `"schema": 4` on its `/healthz`). Kill switch, with owner OK: `docker service scale media_plex-recommender-console=0` (doesn't touch the engine). The owner's 2026-12-01 answer keeps the console running through the Monday window; the kill switch is for a real problem, and inside the window only with an explicit OK. **(no T9, console first deployed at `<SHA>`):** there's no older console image; the kill switch is the rollback.

**R-C: undo or redo the prod backfill.** When a backfilled run turns out wrong (a bad gap, wrong trigger) after §4 or §7.3. Preferred: fix the code through the gate and re-run `backfill-lineage` for that run. Re-recording replaces its rows in `profile`, `seed`, `seed_user`, `candidate`, `candidate_seed`, upserts `run_input`, and replaces its `run_response` rows. That needs a redeploy only if the fix is engine code the deploy should carry; otherwise the throwaway container with the fixed image is enough. To remove backfilled lineage entirely **[OWNER OK]**: take a fresh `.backup`, then as 568 in a throwaway container of `<SHA>` (as T9 step 11b), in one `BEGIN IMMEDIATE` transaction with `timeout=30`, for run ids in `(1,3)` (plus `<R7>` only if it was backfilled) and only where `run.lineage = 'backfill'`:
```sql
DELETE FROM profile WHERE run_id IN (…);  DELETE FROM seed WHERE run_id IN (…);  DELETE FROM seed_user WHERE run_id IN (…);
DELETE FROM candidate WHERE run_id IN (…); DELETE FROM candidate_seed WHERE run_id IN (…);
DELETE FROM run_input WHERE run_id IN (…); DELETE FROM run_response WHERE run_id IN (…);
UPDATE run SET run_trigger = NULL, snapshot_run_id = NULL, lineage = NULL, lineage_gaps = NULL WHERE id IN (…) AND lineage = 'backfill';
DELETE FROM response_blob WHERE hash NOT IN (SELECT hash FROM run_response);
```
Never include a native run (the 7 Dec run in path A). Verify: the 2.6 `run` query shows NULL lineage for those runs; `pb replay 1` gives exit 2 ("no lineage"); `/healthz` 200.

**R-D: restore the DB to before the migration.** Only if 3.3 check 5 fails (`quick_check` not ok) or the DB is otherwise damaged by the deploy, **and** before the next Monday run (restoring after a run loses its picks; use that night's `_dbdump` instead, with the owner deciding). It loses every console write since the migration (DM prompts, answers, identity sync), so do it at once or not at all. Its own **[OWNER OK]**; never in the freeze.
1. nuc8-1: `docker service scale media_plex-recommender-console=0 media_plex-recommender=0`.
2. nuc8-2, as 568 (the T9 R-D pattern):
   ```bash
   docker run --rm --user 568:1001 -v /servarrData/plex-recommender:/data alpine:3.20 sh -c "
     mkdir -p /data/bad-<D> && mv /data/engine.db /data/engine.db-wal /data/engine.db-shm /data/bad-<D>/ 2>/dev/null;
     cp /data/engine.db.pre-v4 /data/engine.db && ls -l /data/engine.db"
   ```
   Then `sqlite3 'file:/servarrData/plex-recommender/engine.db?immutable=1' 'PRAGMA integrity_check; PRAGMA user_version;'` gives `ok`, `3`. If `pre-v4` is damaged, use B1 (`$B/engine-backup-<D>-pre-t17.db`). **(no T9):** `engine.db.pre-v3`, giving `2`.
3. **Move `engine.db.pre-v4` (or `pre-v3`) aside** (to `/data/bad-<D>/`), as 568, before anything starts on `<SHA>` again: it's never overwritten, so a stale copy would survive the next migration and the fresh one would never be written (T1 review).
4. Engine back to `pre-t17` and console to `<T9SHA>` in `media.yaml` (R-A, R-B), then deploy; both come back at replicas 1. Verify: engine `next run …`, console `/healthz` `"schema": 3`. In path A this puts the 7 Dec run back on today's engine: switch to path B (§8), including O1b.

**R-E: an unexpected catch-up run** (3.3 log shows `catching up the missed slot`): it's a normal scheduled run on the rehearsed code, so don't kill it mid-run (a kill during `add_picks` is worse than letting it finish). Let it finish, check its report and Kuma push, log it, and find out why D6 didn't predict it. In path A it would also make the 4-day guard **skip the 7 Dec slot** (a live run within 4 days): tell the owner, who decides whether that's acceptable.

---

## 11. Docs and log

**smarthomeserver**, one commit after §4 (separate from the `media.yaml` commits in 3.2 and 3.4):

| File | Change |
|---|---|
| `docs/media.md` | The twosclub section: (a) **"Update the code"** becomes: build `plex-recommender:<sha>` on nuc8-2 (never `:latest`), rehearse any engine change on a prod copy (this runbook's §2), set the **same** `<sha>` for both services in `media.yaml`, deploy the engine first (it migrates `engine.db` on start and writes `engine.db.pre-vN`; move a stale one aside first), then the console, with `--resolve-image changed`, outside the freeze (Sun 18:00 – Mon 14:00). (b) Schedule: D4 catch-up: a `serve` start less than 12 h after the Monday slot with no run since runs the slot at once, so a deploy or restart on Monday 10:00–22:00 can start a run if none happened; otherwise a restart doesn't run anything. (c) Lineage tools: `recommender replay <run>` (offline, exit 0 = same picks), `explain --rec <id>` (prints viewer names), `backfill-lineage` (done for runs 1 and 3; keep the 29 Nov backup), how to run them (throwaway container as 568, `--network none`, 256 MB, as §4). (d) Rollback: `plex-recommender:pre-t17` is the pre-T17 engine image; old code runs on v4. (e) Manual-run command with the service label filter, if T9 didn't already fix it. Bump `last_verified` |
| `docs/services.md` | Engine row: image `plex-recommender:<sha>` (pinned; same as the console); drop T9's "stays on `:latest` until T17" note. Bump `last_verified` |
| `docs/open-items.md` | Remove T17 items, if any. Add: "plex-recommender: retention of the backfill source backups (`engine-backup-20261130-prelineage.db`, and `engine-backup-20261207-postrun.db` if taken; both nodes) and of `engine.db.pre-v3`/`pre-v4`: owner decision" |
| `docs/gotchas.md` | Only if confirmed during the run: "`sqlite3 backup.db` on a WAL backup can leave a `-wal` file, which `backfill-lineage` refuses: read backups with `file:…?immutable=1`" |
| `ops-log.md` | The entry below, at the top. A second, short entry after the 7 Dec run (§6 results, RSS, O1b if taken) |

**This repo** (a docs commit; no code): `README.md` "Deployment": both services pin the same `<sha>`; `:latest` is no longer used (the pre-T17 engine image, also tagged `pre-t17`); engine changes need a rehearsal (point to this runbook). Tick T17 in `tasks.md` after §6; update `docs/team/HANDOFF.md` (lineage live, T22 unblocked once T9 is live). The main session also aligns T17's line and the deploy rules at the top of `tasks.md`, and plan §5 (Freeze, Timeline, O1b), with the 2026-12-01 decision; they still describe the old order.

**Draft ops-log entry** (path A; fill the `<…>`; no IDs, tokens or viewer names):
```markdown
## 2026-12-0<3|4> — media: plex-recommender engine on lineage code (v4); runs 1 and 3 backfilled

- Order per the owner's 2026-12-01 decision (freeze only Sun 18:00–Mon 14:00; P-2 revised): engine deployed before the 7 Dec run, after a passed rehearsal.
- Rehearsal on a prod copy (nuc8-2 scratch, throwaway containers, no network, 256 MB): image `plex-recommender:<SHA>`; copy migrated v<2|3> → v4; `backfill-lineage` matched all 32 picks of runs 1+3 in order (29 Nov backup); gaps: <n> (<kinds>); `replay` exit 0 for 1 and 3; `explain` OK; old-vs-new `dry-run --snapshot <S> --no-llm` <same | waived>; live-read `dry-run --fresh --no-llm` <ok | skipped>; `_next_run` in the image 2026-12-07T10:00:00-06:00 (TZ ok); Sonarr list complete (<n> series). Peak RSS: backfill <a> MB, replay <b> MB, cycle <c> MB, collect+cycle <d> MB (limit 256). Archive after backfill <x> MB.
- Deploy (<HH:MM> CST, owner OK): engine `media_plex-recommender` → `plex-recommender:<SHA>` (was `:latest`, kept as `plex-recommender:pre-t17` for rollback). First start migrated `engine.db` v<2|3> → v4, copy `engine.db.pre-v<3|4>` (<size>); no catch-up run (next run 2026-12-07 10:00). Then `media_plex-recommender-console` → the same `<SHA>` (was `<T9SHA>` | first deployed by T9 at `<SHA>`). Both via `stack deploy --resolve-image changed`; collateral restarts: <none | list + why>. Ships T1 (per-row lifecycle commits), T15 (same-day catch-up, D4), T16b (Sonarr promotion retry, `recommendation_event`, Seerr paging), T24b (friendly names), lineage recording and the response archive. Schema v4 is now frozen; later schema changes are v5.
- Prod backfill (<HH:MM> CST, owner OK; throwaway container as 568, no network): runs 1 (manual) and 3 (topoff) now `lineage=backfill` with archives; every pick has lineage or a named gap; `replay` exit 0 for both.
- Backups: `~/backups/engine-backup-<D>-pre-t17.db`, `…-pre-backfill.db`, `plex-recommender-config-<D>-pre-t17.yaml` (nuc8-2). Keep with the 29 Nov source backup (both nodes) until the owner closes T17.
- Rollback: engine `image: plex-recommender:pre-t17` (old code runs on v4), never in the freeze; console `plex-recommender:<T9SHA>`; DB restore from `engine.db.pre-v4` only before the next run (move the copy aside afterwards: it's never overwritten).
- Open: the 7 Dec run is the first live run on the new engine (native lineage; check per runbook-T17 §6); digest (T22) after T9.
```
Path B: use the earlier entry's shape: "7 Dec run on the untouched engine + O1b; rehearsal with runs 1, 3 and 7 Dec (32 + `<N7>`); deploy `<date>`; prod backfill of 1, 3, `<R7>`; first native run 14 Dec".

**Follow-up entry after 7 Dec** (path A): `## 2026-12-07 — media: first plex-recommender run on the lineage engine` with run status, `<n>` added, lineage native, archive saved (+<x> MB), no catch-up, digest not posted, peak memory <m> MB, O1b taken (sha256 equal on both nodes) or not.

---

## 12. Risks

| # | Risk on this homelab | Guard |
|---|---|---|
| R1 | **The first live run of the new engine is the 7 Dec run, and a problem found then can't be fixed by a deploy until Mon 14:00** (the price of the revised P-2) | 2.6–2.10 offline rehearsal; 2.11 live-read dry run exercises collect against the real services; §5 last check before the freeze with R-A still possible; §6 failure paths (manual run after 14:00; D4 catch-up if the engine was simply down) |
| R2 | **The rehearsed image isn't the deployed one** (a rebuild in between) | `$T/image-rehearsed.txt` and D1; 3.3 check 3 compares the running container's image ID |
| R3 | **An unwanted run on restart** (D4 catch-up: a start less than 12 h after a slot with no run since) | deploy only Thu/Fri (path A) or Tue–Fri (path B); D6 computes `_missed_slot` with the new code against a fresh copy right before; 3.3 checks for `catching up` and an unchanged `MAX(id)`; R-E if it happens anyway (and it would make the guard skip 7 Dec) |
| R4 | **The config fails the new image's strict validation**, so the engine can't start and the 7 Dec run is lost | 2.5 and D7 with both images on the live file; 3.3 check 1 catches a crash loop at once; R-A the same day; §5 before the freeze |
| R5 | **Migration lock contention**: the engine migrates under `BEGIN IMMEDIATE` (30 s) while the console writes, or T9's console migrates at the same time | console writes are millisecond transactions; never during a run (D3); never together with T9's deploy (D11, §0). If the engine logs `database is locked` and restarts, scale the console to 0 (kill switch), let the engine come up, then redeploy the console in 3.4 |
| R6 | **A stale `engine.db.pre-v4`** survives a restore and hides the real pre-migration copy (T1 review) | D4 checks it's absent; R-D step 3 moves it aside before any re-migration |
| R7 | **DB damage during the migration** (shared local SQLite, two processes) | B1 online backup, `engine.db.pre-v4`, `quick_check` (3.3 check 5), R-D; local disk, not NFS (gotchas: SQLite on local disk) |
| R8 | **The backfill or the new cycle exceeds 256 MB** | measured under `--memory 256m` (2.12; OOM shows as exit 137); the prod backfill runs in its own capped container; §6 reads the live run's `memory.peak` |
| R9 | **The backfill writes to the wrong DB or alters a backup** | sources open `?immutable=1` + `query_only` and a `-wal` beside them is refused; backups are mounted read-only; the target must match run start time, snapshot and picks; `--dry-run` first against prod (§4.2); no `--migrate` in prod; native lineage never overwritten (R-C never touches a native run) |
| R10 | **A `-wal` file appears beside a backup** and the backfill refuses it | every backup read here uses `bq` (`?immutable=1`); P3 and §7.2 check for `-wal` |
| R11 | **An empty or truncated Sonarr list** makes lifecycle mark converting shows "not promoted" at the first live run (T16b review) | 2.2 live count and pick presence before the deploy; 2.11's fresh snapshot; §6 checks the 7 Dec run's count; T16b's events make a failed promotion visible |
| R12 | **The slot lands at 04:00 CST** (no zoneinfo in the image) | 2.10.2 prints `time.tzname` and the slot; 3.3 check 4 reads the real `next run` line; media.yaml keeps `TZ=America/Chicago` |
| R13 | **`stack deploy media` restarts other services** (11-29: Komga, Recyclarr on drifted specs) | `--resolve-image changed`; D8; S1 diffs after each deploy; not 15:00–16:30 (Kometa) |
| R14 | **The old console between 3.3 and 3.4** runs on a v4 DB, possibly through the 7 Dec run | its `_migrate` returns early at version ≥ 3; T10's tests cover old code on v4; 3.3 check 6; §6 console checks |
| R15 | **Secret leakage**: `docker-compose config`, `docker inspect`, env files, pydantic errors, client tracebacks | compose output only through `grep`; keys go through a pipe into `--env-file`, never to disk or screen; 2.11 filters key/token words from its output; config copies in `$T` are mode 600 and deleted; queries print counts; the ops log has no IDs |
| R16 | **Viewer names leak** from `explain` or reports into logs | screen only (Conventions); `dry-run` stdout to `/dev/null`; the ops log has counts only |
| R17 | **The freeze**: a late fix tempts a restart on Sun evening or Monday morning | §0; deploy only Thu/Fri this week; §5 is the last action before Sun 18:00; inside the freeze only read-only checks and, with an explicit OK, the console kill switch |
| R18 | **nuc8-1 memory stalls take down the Swarm** (gotchas) | builds and rehearsal containers run on nuc8-2; nuc8-1 only renders and deploys |
| R19 | **Losing the backfill's source** | the 29 Nov backup on nuc8-2 and off-node (P3, C5) until the owner closes T17; B1 and the pre-backfill backup too; O1b if taken, on both nodes |
| R20 | **v4 freezes three to four days after the decision** (T21 review): a later fix that needs a v4 change can't edit v4 any more | P2 and 2.3 confirm v4 has every column through T24b; T25 (in progress) doesn't touch `db.py`; after the deploy, any schema change is a new v5 entry (worth a line in `review-checklist.md`) |
| R21 | **New collect code meets live services for the first time on 7 Dec** (T16b's Seerr paging now raises on a short page; T24b's Tautulli friendly names) | 2.11 live-read dry run with owner OK; if skipped, §6's failure path |
| R22 | **The 7 Dec digest posts by surprise** (the `<SHA>` console has the digest code) | 2.5/D7 require `digest=False`; 3.4 check 5; §6 digest check; R-B or `digest_enabled: false` + console restart (outside the freeze) |

---

## Rehearsal result on nuc8-2 (2026-12-01 09:25–09:31 Chicago, owner OK): **PASS → path A**

`<SHA>` = `3418a24`, copied to nuc8-2 by `git archive` + rsync into `~/plex-recommender-3418a24` (nuc8-2 has no git clone; the old `~/plex-recommender` is kept for a rollback rebuild); image `sha256:626d45c61a7b…` (full ID in `~/t17/image-rehearsed.txt`), no healthcheck, `568:1001`, `["recommender"]`; `:latest` unchanged (`sha256:10767a3096da…`, the running engine). Suite at `3418a24`: 976 passed.
- P1–P7: OK (prod `user_version` 2, no T9, latest snapshot 3, engine idle, 45 GB free, 2.2 GB available).
- 2.2: snapshots 222/225/225 series; live 239; all 16 TV picks present.
- 2.5: both images load the live config, `dry_run=False`, `schedule=0/10:00`; new image `digest=False dm=False`. Config mtime 2026-11-29 19:22 UTC (unchanged).
- 2.6: exit 0, runs 1 and 3 `matched_all`, every lane `same_order`, 3/2/1/1 and 7/8/5/5, gaps none, stale/late/missing 0, archive 2533/2518 keys, 7.5 MB; rows `1|manual|backfill|1|0`, `3|topoff|backfill|3|0`, `1|7|7`, `3|25|25`; seed_user 243 per run; peak 99 MB.
- 2.7: replay 1 and 3, every lane same, exit 0, peak 143 MB. 2.8: explain exit 0; `--json` 29 keys, empty only `gaps`/`other_lanes`; peak 41 MB.
- 2.9: old vs new on snapshot 3: **SAME** (peak 91 / 99 MB).
- 2.10: `:latest` opens the v4 copy (`4 32 3`); `('CST', 'CDT') 2026-12-07T10:00:00-06:00`; `2026-11-30T10:00:00-06:00 None`; last ok run 29 Nov 19:54 UTC. (Runbook fixes: 2.10.2 needs `--user`, since the config copy is mode 600.)
- 2.11 (owner OK): `dry-run --fresh --no-llm`, exit 0, peak 112 MB; Plex 319/114/77/74 items, Radarr 465, Sonarr 239, Seerr 465 requests (no short-page error), Tautulli 1939/5556/1533/61 plays, resolution 98.7 % of watch time; every play has a friendly name. (Runbook fix: needs `--network smarthomeserver`, since the config reaches services by Swarm names.) `$T/live` removed.
- 2.12: all peaks under 256 MB (max 143), no OOM.

## Local pre-rehearsal (2026-12-01, workstation; done)

Offline (`unshare -rn`, no secrets) on a copy of the off-node backup, with prod's `config.yaml` (`data_dir` pointed at the copy; not in the config hash), at `main` after T25: §2.6 `exit=0`, both runs `matched_all: true`, `written: true`, every lane `same_order`, recorded 3/2/1/1 and 7/8/5/5, `gaps: []`, stale/late/missing 0, archive 2533/2518 keys (7.5 MB); the rows check gives `1|manual|backfill|1|0`, `3|topoff|backfill|3|0`, `1|7|7`, `3|25|25`, `seed_user` 243 per run, all `display_name` NULL. §2.7 replay 1 and 3: every lane `same`, exit 0. §2.8 explain: exit 0, 29 keys, only `gaps`/`other_lanes` empty. §2.10.2–4: `('CST', 'CDT') 2026-12-07T10:00:00-06:00`, `2026-11-30T10:00:00-06:00 None`, last ok run 2026-11-29 19:54 UTC. Peak RSS 100 MB (backfill), 145 MB (replay). Not covered locally (nuc8-2 only): the image itself (tzdata, user), 2.10.1 (`:latest` on v4), 2.9 (old vs new image), and the prod copy (it may have rows after the backup). C5: answered, see HANDOFF.

## To confirm

| # | Fact | Read-only command (host) |
|---|---|---|
| C1 | T9's state at rehearsal time: does the console service exist, its tag (expected `923d3f4`), and the DB version (3 with T9, 2 without). Picks the (no T9) branches and the T9/T17 order in §0 | nuc8-1: `docker service inspect media_plex-recommender-console --format '{{.Spec.TaskTemplate.ContainerSpec.Image}}'`; nuc8-2: `rq "$ECID" "PRAGMA user_version"` |
| C3 | Prod `config.yaml` doesn't set `data_dir` to something other than `/data` | nuc8-2: `grep -n '^data_dir' /servarrData/plex-recommender/config.yaml` |
| C4 | uid 568 can read `~/backups` and the 29 Nov file (the `pb` mount), and dlin can read `engine.db` for `.backup` | nuc8-2: `ls -ld ~/backups; ls -l ~/backups/engine-backup-2026*; test -r /servarrData/plex-recommender/engine.db && echo readable` |
| C5 | Where O1 put the off-node copy of the 29 Nov backup (the owner reported it done on 2026-12-01; assumed nuc8-1 `~/backups/`). §7.1 puts the optional 7 Dec copy in the same place | owner; then nuc8-1: `ls -l ~/backups/engine-backup-*; sha256sum ~/backups/engine-backup-20261130-prelineage.db` against nuc8-2's |
| C6 | Today's engine image supports `dry-run --snapshot N --no-llm` and writes `lanes.picks` into the dry-run summary (prod image assumed to be `accc5a7`, per the db.py comment) | nuc8-2: `docker run --rm --network none plex-recommender:latest dry-run --help`; workstation: `git show accc5a7:src/recommender/cli.py \| sed -n '/def cmd_dry_run/,/^def /p' \| grep -n 'picks'` |
| C7 | The `:latest` image's `DB` takes a path (for 2.10.1) | nuc8-2: `docker run --rm --network none --entrypoint python plex-recommender:latest -c 'import inspect, recommender.db as d; print(inspect.signature(d.DB))'` |
| C8 | cgroup v2 with `memory.peak` on nuc8-2 (§6 and §8 measurements) | nuc8-2: `stat -fc %T /sys/fs/cgroup; ls /sys/fs/cgroup/system.slice/docker-$(docker inspect -f '{{.Id}}' "$ECID").scope/memory.peak` |
| C9 | How nuc8-2 holds the source (git clone with remote access, or rsync target), as in T9's To confirm T7 | nuc8-2: `git -C ~/plex-recommender remote -v \| wc -l; git -C ~/plex-recommender rev-parse --short HEAD` |
| C10 | The image has tzdata (`python:3.12-slim`) | 2.10.2 itself; or `docker run --rm --network none --entrypoint ls plex-recommender:$SHA /usr/share/zoneinfo/America/Chicago` |
| C11 | The expected Sonarr series count (owner's number, for 2.2) | owner; the `sonarr N series` line of run 3's log, if still in `docker logs` |
| C12 | The engine container has `sh` and the read keys set (for the pipes in 2.9 and 2.11), without printing them | nuc8-2: `docker exec "$ECID" sh -c 'for v in TMDB_API_KEY TAUTULLI_API_KEY PLEX_TOKEN SEERR_API_KEY RADARR_API_KEY SONARR_API_KEY; do eval "test -n \"\$$v\"" && echo "$v set"; done'` |
| C13 | The engine's spec image after 3.3 is the plain local tag (no digest) | nuc8-1: 3.3 check 7 |
| C15 | The old engine image's `Secrets` needs no more variables than the placeholders in 2.9 (else it exits naming the missing one, no harm) | 2.9's first command; the error names variables, never values |
| C16 | `<S>`: the latest snapshot in prod (expected `3`; a later `collect` or dry run would add one) and whether any run rows exist after run 3 | nuc8-2: `rq "$ECID" "SELECT MAX(run_id) FROM snapshot"; rq "$ECID" "SELECT id, kind, status FROM run WHERE id > 3"` |
| C17 | Whether the console's digest loop writes a `run_followup` row when `digest_enabled` is false (changes §6's expected digest check from "no row" to a "disabled" row) | workstation: `grep -n 'digest_enabled' src/recommender/feedback/digest.py src/recommender/console/main.py` |
| C18 | The Seerr page size the live server returns for `requests()` (T16b's fix raises on a short page) | 2.11 itself; or nuc8-2, inside the engine container, a single GET of `/api/v1/request?take=100&skip=0` printing only `pageInfo` |

Dropped since the earlier version: C2 (`<R7>`/`<N7>` from the 7 Dec backup: now read in §6, or in §7.2 for path B) and C14 (the freeze reading: answered 2026-12-01, the console stays running through the Monday window; the kill switch only with an explicit OK, R-B).
