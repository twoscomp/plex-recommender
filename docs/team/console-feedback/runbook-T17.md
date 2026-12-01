# Runbook T17: rehearse, deploy the engine (after 7 Dec), backfill prod

> **One image for everything.** The rehearsal, the engine deploy and the console move all use the same `plex-recommender:<SHA>`, built from `main` at the T16b commit `3b43034` or a later commit that passed the done gate. If anything is rebuilt after the rehearsal (a fix, a new commit), the rehearsal is repeated with the new image. The deploy checks that the image ID it deploys equals the image ID the rehearsal recorded (step 4.0).
> **Engine first, console second.** The engine's first start migrates prod from v3 to v4 and writes `engine.db.pre-v4` (plan R13). The console moves to `<SHA>` only after that has been verified. The T9 console (schema 3 code) keeps working on a v4 DB in between: its `_migrate` returns early, because `user_version` 4 is at least its 3 entries.

Task: T17 in `tasks.md` ([OPS, owner]), including every "From the Tn review" note on its line. Sources: plan §2.2, §2.3 (with "Decided in T16"), §4 (rehearsal), §5 (deploy, backups, freeze, O1/O1b, memory), §6 R10/R13/R18/R19, §7 D4; `runbook-T9.md` (format, helpers, rollback patterns); `README.md`; `Dockerfile`; `src/recommender/{cli.py,backfill.py,db.py,config.py,lineage.py,explain.py,collect.py,console/health.py}`; smarthomeserver `AGENTS.md`, `media.yaml`, `docs/{media,gotchas}.md`, `ops-log.md` (entries from 2026-11-29).

The main session runs these steps one at a time. A step marked **[OWNER OK]** changes something live (or, for the early dry run, was put under owner approval) and needs the owner's explicit OK first. Every other step is read-only or touches only scratch and backup files.

**What's live at the end:** `media_plex-recommender` (engine) and `media_plex-recommender-console` both run `plex-recommender:<SHA>`, pinned in `media.yaml`. Prod `engine.db` is at schema v4, with `engine.db.pre-v4` next to it. Runs 1 (`manual`), 3 (`topoff`) and the 7 Dec run (`schedule`) have `lineage='backfill'` with an archive, so `replay` reproduces them. From the 14 Dec run on, runs record native lineage. The engine now has T1's per-row lifecycle commits, T16b's promotion retry and T15's same-day catch-up (D4).

**Conventions**
- `<SHA>` = the short git SHA the image is built from. `<T9SHA>` = the console's current tag (expected `923d3f4`; To confirm C1). `<R7>` = the run id of the 7 Dec run, and `<N7>` its pick count (expected 7 = caps 3+2+1+1), both read from the 7 Dec backup in step 1.4. `<D>` = `$(date +%Y%m%d)`.
- nuc8-1's login shell is fish: run multi-line blocks as `ssh nuc8-1 bash -s <<'EOF' … EOF`. nuc8-2 is bash.
- **nuc8-2 shell setup.** Define these again in every new nuc8-2 shell. None of them prints a secret or an ID.
  ```bash
  SHA=<sha>
  T=~/t17                                   # scratch root (dlin's); never mounted into a live service
  B=~/backups
  B29=$B/engine-backup-20261130-prelineage.db
  B07=$B/engine-backup-20261207-postrun.db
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
- `explain` output contains viewer names (seed viewers). Read it on screen only; never paste it into the ops log, a commit or a file in a repo. Backfill reports contain titles and TMDB IDs, which are fine to keep. Counts go into the log.
- The early dry run and the rehearsal never touch the live DB: they read one `.backup` copy and work on copies in `$T`.

---

## 0. Timing

| Window (America/Chicago) | What |
|---|---|
| Now until **Fri 4 Dec 23:59** (outside the freeze), only with owner OK | Step 2: optional early read-only dry run against the 29 Nov backup |
| Sat 5 Dec 00:00 to Mon 7 Dec 14:00 | Freeze. No build, deploy, restart or config change. Only step 1 (O1b, a read-only backup) runs inside it |
| **Mon 7 Dec 10:00** | Step 1: the run on today's untouched engine, then O1b as soon as it finishes |
| Mon 7 Dec 14:00 or later (Tue 8 to Thu 10 Dec preferred) | Step 3: rehearsal on a prod copy (read-only on prod) |
| **Tue 8 to Fri 11 Dec, 09:00–15:00**, after the rehearsal PASSED | Steps 4–5: engine deploy, console move, prod backfill. **Never on a Monday** (the freeze until 14:00, and from 10:00 to 22:00 a restart can trigger the D4 catch-up; see R3). Not between 15:00 and 16:30 (Kometa 15:15; a stack deploy can restart drifted services, as on 11-29) |
| Sun 13 Dec 18:00 to Mon 14 Dec 14:00 | Freeze |
| Mon 14 Dec after the run (read-only) | Step 6: the first run with native lineage |

If T9 (DMs) hasn't been deployed yet when T17 starts, do T9 first (its runbook, console from `923d3f4`), or have the owner decide explicitly. This runbook assumes the console exists and the DB is at v3. The branches for "no console, DB at v2" are marked **(no T9)**.

---

## 1. Monday 7 Dec: the run on the untouched engine, then O1b

Nothing in this section changes the engine. The engine service is not touched before or during the run (P-2).

### 1.1 Before 10:00 (read-only, nuc8-2)

- `docker inspect --format '{{.Image}} {{.State.StartedAt}}' "$ECID" | tee $B/t17-engine-before-7dec.txt` and `docker image inspect plex-recommender:latest --format '{{.Id}}'`: the two image IDs are equal, and the container start predates the freeze.
- `docker logs --since 168h "$ECID" 2>&1 | grep 'next run' | tail -1`: `next run 2026-12-07T10:00:00-06:00`.

### 1.2 Watch the run (read-only)

From about 10:00, the run collects, runs lifecycle, asks the LLM (it may wake the desktop and retry after 3 min), picks and adds. Wait until all of these hold:
- `docker logs --since 3h "$ECID" 2>&1 | grep -E 'run [0-9]+ \(run\) done|run failed'` shows `run <R7> (run) done: <n> added`.
- `rq "$ECID" "SELECT id, kind, status FROM run ORDER BY id DESC LIMIT 1"` shows `(<R7>, 'run', 'ok')`.
- Kuma "Plex recommender (weekly)" got its push ("<n> added, <m> picked").
- Note the Sonarr count the run logged: `docker logs --since 3h "$ECID" 2>&1 | grep -E 'sonarr [0-9]+ series'` (used in 3.2).

**If the run fails** (Kuma DOWN, status `failed`): don't restart anything during the freeze (today's engine has no catch-up, so a restart after 10:00 skips the week either way). Still take O1b. The 7 Dec run then has nothing to backfill (the backfill refuses runs that didn't finish ok); T17 continues with runs 1 and 3 only, and the owner decides about a manual run after 14:00.

Optional data point for R10 (read-only, cgroup v2; see C8): the real peak memory of today's engine during a live run, collect and LLM included:
`cat /sys/fs/cgroup/system.slice/docker-$(docker inspect -f '{{.Id}}' "$ECID").scope/memory.peak` (bytes, since the container started; includes page cache).

### 1.3 O1b: the post-run backup (owner action, as soon as the run is done, before any other run, dry run or collect)

nuc8-2 (the plan §5 command, with an absolute path):
```bash
sqlite3 /servarrData/plex-recommender/engine.db ".backup $HOME/backups/engine-backup-20261207-postrun.db"
```
If dlin can't read the DB (T9's To confirm T6), run the same `.backup` as uid 568 in a throwaway container, writing to a directory 568 can write.

Then the off-node copy (workstation; the same place O1 put the 29 Nov copy, see C5):
```bash
scp -3 nuc8-2:backups/engine-backup-20261207-postrun.db nuc8-1:backups/
ssh nuc8-2 sha256sum backups/engine-backup-20261207-postrun.db; ssh nuc8-1 sha256sum backups/engine-backup-20261207-postrun.db
```

### 1.4 Verify O1b (read-only, nuc8-2)

```bash
ls -l $B/engine-backup-2026120*        # the file only: no -wal, no -shm
bq "$B07" 'PRAGMA integrity_check; PRAGMA user_version;'
bq "$B07" "SELECT id, kind, status, datetime(started_at,'unixepoch') FROM run WHERE kind='run' ORDER BY id"
bq "$B07" "SELECT run_id, COUNT(*) FROM recommendation GROUP BY run_id"
# R18 check: no engine cache key was rewritten after the run finished (the console writes only console: keys)
bq "$B07" "SELECT COUNT(*) FROM http_cache WHERE key NOT LIKE 'console:%' AND fetched_at > (SELECT finished_at FROM run WHERE id = <R7>) + 5"
```
**Expected:** `ok`; `3` ((no T9): `2`); live runs 1, 3 and `<R7>` with status `ok` (`<R7>` started about 16:00 UTC); recommendation counts `1|7`, `3|25`, `<R7>|<n>`; the last query `0`. Both sha256 sums equal. Write down `<R7>` and `<N7>` (the 7 Dec pick count: the summary's pick list, which can exceed `<n>` when a pick was already in Radarr/Sonarr; `bq "$B07" "SELECT summary FROM run WHERE id=<R7>" | python3 -c 'import json,sys; s=json.load(sys.stdin); print({l: len(v["picks"]) for l, v in s.get("lanes", {}).items()})'`).

Also confirm the 29 Nov backup is intact (it was taken on 30 Nov): `bq "$B29" 'PRAGMA integrity_check'` gives `ok`, and `ls -l $B29*` shows no `-wal`.

---

## 2. Optional: early read-only dry run against the 29 Nov backup **[OWNER OK]**

Purpose (T16 review): surface old-engine fidelity problems (cache-row shapes, the summary's pick list, the LLM prompt hash) a week early. It writes nothing anywhere: `--dry-run` opens the target `mode=ro`, never migrates it, and the source opens `?immutable=1`. It still runs on nuc8-2 against a copy of prod, so the owner OKs it. Window: before Fri 4 Dec 23:59, outside the freeze, and not while T9's deploy is in progress.

1. **Source and image** (nuc8-2; adds an image, no live change). Put `<SHA>` on nuc8-2 as in runbook-T9 step 1 (git checkout or rsync; C9), then:
   ```bash
   cd ~/plex-recommender && git rev-parse --short HEAD && git status --porcelain     # <SHA>, clean
   L0=$(docker image inspect plex-recommender:latest --format '{{.Id}}')
   docker build -t plex-recommender:$SHA .                                         # <SHA> only, never :latest
   [ "$(docker image inspect plex-recommender:latest --format '{{.Id}}')" = "$L0" ] && echo "latest unchanged"
   ```
   Image checks: `docker run --rm --network none --entrypoint python plex-recommender:$SHA -c 'from recommender.db import SCHEMA; from recommender import cli; print(len(SCHEMA), cli.CATCH_UP_S)'` prints `4 43200`.
2. **Scratch copy of prod** (nuc8-2):
   ```bash
   mkdir -p $T/early && chmod 700 $T
   sqlite3 /servarrData/plex-recommender/engine.db ".backup $T/early/engine.db"
   cp /servarrData/plex-recommender/config.yaml $T/early/config.yaml && chmod 600 $T/early/config.yaml
   grep -n '^data_dir' $T/early/config.yaml      # C3: absent, or /data
   ```
3. **The dry run:**
   ```bash
   rh $T/early $SHA backfill-lineage --dry-run --from-db /backups/engine-backup-20261130-prelineage.db --runs 1:manual,3:topoff | tee $T/early-backfill.json
   ```
   **Expected:** `exit=0`; two JSON lines (runs 1 and 3), each `"matched_all": true`, `"written": false`, every lane `"same_order": true` with empty `unmatched` and `extra`; lane `recorded` counts 3/2/1/1 (run 1) and 7/8/5/5 (run 3), 32 in total. `peak_rss_mb` well under 256 (T13 measured 94 MB for a cycle; the backfill also parses both snapshots in full for the identity check). Note `stale_rows`, `late_rows`, `missing_recommendation_lists` and `gaps`.
4. **If anything doesn't match:** nothing live is affected. Record the report, and the fix goes through the normal task gate (new commit, new `<SHA>`), before the rehearsal. Exit 2 means a usage or refusal error (path, schema, `-wal` file); the message says which.
5. Clean up: `rm -rf $T/early` (the config copy holds Discord IDs).

---

## 3. Rehearsal on a prod copy (after O1b; read-only on prod)

### 3.1 Preconditions (all read-only; if one fails, stop)

| # | Must be true | Check (host) | Expected |
|---|---|---|---|
| P1 | T1–T16b are ticked, and the last task's `test-results.md` and `review.md` are PASS | workstation: `grep -cE '^- \[x\] T(1[0-6]b?\|[1-8]):' docs/team/console-feedback/tasks.md` (in table cells, `\|` stands for a plain `\|`) | `16` (T1–T8, T10–T16, T16b); T9 may still be open (see §0) |
| P2 | `<SHA>` contains T16b, is pushed, and the suite is green there | workstation: `git merge-base --is-ancestor 3b43034 <SHA> && echo ok; git log origin/main..main --oneline; git checkout <SHA> && uv run pytest -q` | `ok`; nothing unpushed; all pass |
| P3 | O1b done and verified | §1.4 | as listed there |
| P4 | Both source backups exist on nuc8-2 and off-node, with no `-wal` beside them | nuc8-2: `ls -l $B/engine-backup-20261130-prelineage.db* $B/engine-backup-20261207-postrun.db*`; nuc8-1: `ls -l ~/backups/engine-backup-202611*-prelineage.db ~/backups/engine-backup-20261207-postrun.db` (C5) | 2 files on each node, no `-wal`/`-shm` |
| P5 | Disk and memory on nuc8-2 | `df -h /home /servarrData; free -m` | about 1 GB free in `$HOME` (4 scratch copies, each about the prod DB's size); `available` ≥ 600 MB (each rehearsal container is capped at 256 MB) |
| P6 | Not Monday 10:00–14:00, and the engine is idle | `TZ=America/Chicago date '+%a %H:%M'`; `rq "$ECID" "SELECT status FROM run ORDER BY id DESC LIMIT 1"` | outside that window; not `running` |

### 3.2 Sonarr's series list is complete (T16b review; read-only)

Lifecycle treats a show missing from the snapshot as gone, so an empty or truncated Sonarr list would mark that pass's converting shows "not promoted" (and, from T16b on, write that event). Check the snapshots and the live count:
```bash
bq "$B07" "SELECT run_id, json_array_length(json_extract(body,'\$.sonarr')), json_array_length(json_extract(body,'\$.radarr')) FROM snapshot ORDER BY run_id"
# TV picks present in the 7 Dec snapshot's Sonarr list (by TVDB id)
bq "$B07" "SELECT COUNT(*), SUM(EXISTS(SELECT 1 FROM json_each(json_extract(s.body,'\$.sonarr')) j WHERE json_extract(j.value,'\$.tvdb_id') = r.tvdb_id)) FROM recommendation r, snapshot s WHERE r.media_type='tv' AND s.run_id = <R7>"
# live count from Sonarr (GET only, inside the engine container, which has the key; prints a number)
docker exec "$ECID" python -c 'import os, httpx; from recommender.config import load_config; c = load_config(); r = httpx.get(c.urls.sonarr.rstrip("/") + "/api/v3/series", headers={"X-Api-Key": os.environ["SONARR_API_KEY"]}, timeout=60); r.raise_for_status(); print(len(r.json()))'
```
**Expected:** every snapshot has a non-empty Sonarr list of similar size; the `<R7>` count equals the `sonarr N series` line from §1.2 and is within a few of the live count (C11: the owner's expected number); the second query gives `(k, k)`, all TV picks present (a pick Maintainerr deleted would be absent; explain any difference). An empty or much smaller list: stop and find out why before deploying.

### 3.3 Build, or confirm, the image (nuc8-2; adds an image, no live change)

If step 2 already built `<SHA>`, confirm it; otherwise build it as in step 2.1. Then:
```bash
docker image inspect plex-recommender:$SHA --format '{{.Id}} {{json .Config.Healthcheck}} {{.Config.User}} {{json .Config.Entrypoint}}' | tee $T/image-rehearsed.txt
docker run --rm --network none --entrypoint python plex-recommender:$SHA -c 'from recommender.db import SCHEMA; from recommender import cli; print(len(SCHEMA), cli.CATCH_UP_S)'
docker image inspect plex-recommender:latest --format '{{.Id}}'; cut -d' ' -f1 $B/t17-engine-before-7dec.txt
```
**Expected:** `null 568:1001 ["recommender"]` (no image HEALTHCHECK); `4 43200`; the `:latest` ID equals the running engine's image ID recorded in §1.1 (nobody retagged it). `$T/image-rehearsed.txt` holds the image ID the deploy must match.

### 3.4 Make the copies (nuc8-2)

One consistent `.backup` of prod, then identical copies from that one file, so every comparison sees the same data:
```bash
mkdir -p $T && chmod 700 $T && cd $T
sqlite3 /servarrData/plex-recommender/engine.db ".backup $T/prod-copy.db"
sqlite3 $T/prod-copy.db 'PRAGMA integrity_check; PRAGMA user_version;'      # ok, 3 ((no T9): 2)
for d in main old new; do mkdir -p $T/$d; cp $T/prod-copy.db $T/$d/engine.db; cp /servarrData/plex-recommender/config.yaml $T/$d/config.yaml; chmod 600 $T/$d/config.yaml; done
grep -n '^data_dir' $T/main/config.yaml            # absent, or /data (C3)
```
`main` gets the migration and the backfill; `old` and `new` are for the old-vs-new dry-run comparison.

### 3.5 Config validation with the new image (T9 R5; read-only mount, no network)

The new image validates `discord.dm_allowlist` (integers) and `discord.quiet_hours` (two HH:MM times) strictly. Engine and console share the `Config` model, so if the live file fails, the engine won't start after the deploy and Monday's run is lost.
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
**Expected:** both `exit=0`; `dry_run=False`; `schedule=0/10:00`; the new image shows the T9 values (`ints=True`). A pydantic error can echo the offending value (possibly an ID): read it on screen only.

Also confirm no engine-relevant key changed since the runs being backfilled (plan §2.3): `diff $B/plex-recommender-config-*-pre-console.yaml /servarrData/plex-recommender/config.yaml` (T9's B2 copy, `cp -p`, so its mtime is still 29 Nov 19:22 UTC: `stat -c %y $B/plex-recommender-config-*-pre-console.yaml`). Only the console blocks were added. **(no T9):** `stat -c %y /servarrData/plex-recommender/config.yaml` still shows 2026-11-29 19:22 UTC. Don't paste the diff anywhere (IDs).

### 3.6 Migrate the copy and backfill runs 1 and 3 (T16 review: `--migrate` on the copy first)

```bash
rh $T/main $SHA backfill-lineage --migrate --from-db /backups/engine-backup-20261130-prelineage.db --runs 1:manual,3:topoff | tee $T/backfill-1-3.json
ls -l $T/main/                                    # engine.db.pre-v4 written by the migration
sqlite3 $T/main/engine.db 'PRAGMA user_version'   # 4
```
**Expected:** `exit=0`; two JSON lines, each `"matched_all": true`, `"written": true`, every lane `"same_order": true`, `unmatched: []`, `extra: []`; recorded 3/2/1/1 and 7/8/5/5 (**32 picks, all matched in order**); an `archive` object with non-zero counts. `peak_rss_mb` noted (backfill, runs 1+3). `engine.db.pre-v4` exists in `$T/main` ((no T9): `engine.db.pre-v3`, since the copy is named for the first version applied). Record `stale_rows`, `late_rows`, `missing_recommendation_lists` and the `gaps` list. Gaps are allowed (they're stored and shown by explain); unmatched or reordered picks are not: that's a FAIL (§3.12).

### 3.7 Backfill the 7 Dec run (trigger `schedule`)

```bash
rh $T/main $SHA backfill-lineage --from-db /backups/engine-backup-20261207-postrun.db --runs <R7>:schedule | tee $T/backfill-7dec.json
```
**Expected:** `exit=0`; `"matched_all": true`, `"written": true`, every lane `same_order: true`, no unmatched or extra; recorded counts sum to `<N7>` (**7 expected, so 32 + 7 in total**). For a schedule run the caps are the configured ones: a lane with fewer picks than its cap shows as a gap ("fewer than its cap"), which is fine if the run really picked fewer. `recommended` for this run is the 32 earlier picks (`run_id < <R7>` in the backup). `peak_rss_mb` noted. `--migrate` isn't needed (already v4).

Check what was written:
```bash
sqlite3 $T/main/engine.db "SELECT id, run_trigger, lineage, snapshot_run_id, json_array_length(lineage_gaps) FROM run WHERE id IN (1,3,<R7>)"
sqlite3 $T/main/engine.db "SELECT r.run_id, COUNT(*), SUM(EXISTS(SELECT 1 FROM candidate c WHERE c.run_id=r.run_id AND c.media_type=r.media_type AND c.tmdb_id=r.tmdb_id AND c.outcome='picked')) FROM recommendation r WHERE r.run_id IN (1,3,<R7>) GROUP BY r.run_id"
sqlite3 $T/main/engine.db "SELECT run_id, COUNT(*) FROM run_response WHERE run_id IN (1,3,<R7>) GROUP BY run_id; SELECT ROUND(SUM(LENGTH(body))/1048576.0,1) FROM response_blob"
```
**Expected:** `1|manual|backfill|1|…`, `3|topoff|backfill|3|…`, `<R7>|schedule|backfill|<R7>|…`; in the second query both numbers equal per run (every added pick has a `picked` candidate); `run_response` rows for all three runs; the archive size in MB (for the ops log; R10 expects about 10 MB for a first run).

### 3.8 `replay` exits 0 for each run (offline)

```bash
for r in 1 3 <R7>; do rh $T/main $SHA replay $r; done
```
**Expected:** for each run, every lane prints `same`, and `exit=0`. Exit 1 prints the diff on stderr (FAIL); exit 2 means "replay unavailable" (missing lineage, inputs or archive: FAIL). Note `peak_rss_mb`.

### 3.9 `explain` renders a backfilled pick

```bash
REC1=$(sqlite3 $T/main/engine.db "SELECT MIN(id) FROM recommendation WHERE run_id=1")
REC7=$(sqlite3 $T/main/engine.db "SELECT MIN(id) FROM recommendation WHERE run_id=<R7>")
rh $T/main $SHA explain --rec $REC1
rh $T/main $SHA explain --rec $REC7 --json | python3 -c 'import json,sys; d=json.load(sys.stdin); print(len(d), sorted(k for k, v in d.items() if v in (None, "", [], {})))'
```
**Expected:** both `exit=0`. The rendered text shows the run's trigger, lineage `backfill`, seeds and seed viewers (names: screen only), feature contributions and rank, and any gap as an explicit message, never a blank. The `--json` line prints the key count and `[]` (no empty values; `explain.KEYS` always has data or a message string).

### 3.10 Old vs new image: `dry-run --snapshot <R7> --no-llm` gives the same picks

T17's done-when lists this check. It's weaker than 3.7 (both images exclude the 7 Dec picks themselves, because they're already in `recommendation`, so neither reproduces the run), and it needs TMDB on the network, because cache rows older than their max age are re-fetched. Each image runs on its own identical copy, back to back, so both see the same cache and, for re-fetched rows, practically the same TMDB answers. The other keys are placeholders that can't authenticate, so even an unexpected code path can't reach Radarr or Sonarr. The TMDB key is read from the engine container's environment into the `docker run` through a pipe, never written to disk or shown.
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
rhnet $T/old latest dry-run --snapshot <R7> --no-llm
rhnet $T/new $SHA  dry-run --snapshot <R7> --no-llm
for d in old new; do sqlite3 $T/$d/engine.db "SELECT summary FROM run WHERE kind='dry-run' ORDER BY id DESC LIMIT 1" |
  python3 -c 'import json,sys; s=json.load(sys.stdin); print({l: [p["tmdb_id"] for p in v["picks"]] for l, v in sorted(s.get("lanes", {}).items())})' > $T/$d-picks.txt; done
diff $T/old-picks.txt $T/new-picks.txt && echo SAME
```
**Expected:** both `exit=0`; `SAME`, and neither file is `{}`. If the old image's summary has no `lanes` (C6), compare the pick lines of the two reports in `$T/old/reports/` and `$T/new/reports/` instead. The `new` peak RSS is the **"run" measurement**: a full cycle (profile, discovery, scoring, recording, lineage and archive save) on the 7 Dec snapshot, without collect or the LLM. A difference here, with 3.6–3.8 all matched, most likely comes from TMDB answers that changed between the two calls: rerun both once before calling it a FAIL. The owner may drop this check if 3.7 matched (pushback on the done-when: it adds a network dependency and proves less than the 7 Dec backfill).

### 3.11 Today's engine code on the v4 copy (the rollback path), `_next_run` and `_missed_slot` inside the image

1. Rollback check (R-A depends on it): the `:latest` code opens a v4 DB without error.
   ```bash
   cp $T/main/engine.db $T/old/engine-v4.db
   docker run --rm --user "$(id -u):$(id -g)" --network none -v $T/old:/w --entrypoint python plex-recommender:latest -c '
   from recommender.db import DB
   d = DB("/w/engine-v4.db"); c = d.conn
   print(c.execute("PRAGMA user_version").fetchone()[0], c.execute("SELECT COUNT(*) FROM recommendation").fetchone()[0], c.execute("SELECT COUNT(*) FROM run").fetchone()[0])'
   ```
   **Expected:** `4 <recommendation count> <run count>`, no exception (C7 for the `DB(path)` signature).
2. `_next_run(cfg)` inside the built image, with media.yaml's environment (T15 review). Without zoneinfo the slot would silently land at 04:00 CST:
   ```bash
   docker run --rm --network none -e TZ=America/Chicago -v $T/main:/data:ro --entrypoint python plex-recommender:$SHA -c '
   import time
   from recommender.config import load_config
   from recommender.cli import _next_run
   print(time.tzname, _next_run(load_config("/data/config.yaml")).isoformat())'
   ```
   **Expected:** `('CST', 'CDT') 2026-12-14T10:00:00-06:00` (run before Mon 14 Dec 10:00). Anything else, especially `+00:00` or `('UTC', 'UTC')`: stop, the image lacks tzdata (C10).
3. `_missed_slot` on the copy: proves a restart now won't catch up. It's repeated against a fresh copy just before the deploy (4.0).
   ```bash
   docker run --rm --user "$(id -u):$(id -g)" --network none -e TZ=America/Chicago -v $T/main:/data --entrypoint python plex-recommender:$SHA -c '
   from recommender.config import load_config
   from recommender.db import DB
   from recommender.cli import _missed_slot, _prev_slot
   c = load_config("/data/config.yaml"); print(_prev_slot(c).isoformat(), _missed_slot(c, DB(c.db_path)))'
   ```
   **Expected:** `2026-12-07T10:00:00-06:00 None` (the 7 Dec run started after the slot, and it's more than 12 h ago anyway).

### 3.12 Peak RSS summary and the rehearsal verdict

| Measured | Where | Pass |
|---|---|---|
| backfill runs 1+3 | 3.6 `peak_rss_mb` | under 256; flag to the owner above 200 (about 80%) |
| backfill 7 Dec | 3.7 | same |
| replay (largest of three) | 3.8 | same |
| cycle on the 7 Dec snapshot (new image) | 3.10 `new` | same; compare with T13's 94 MB and the old image's number |
| old engine's live 7 Dec run (optional) | 1.2 `memory.peak` | context only (includes collect, the LLM and page cache) |

No container may exit with 137 (OOM under `--memory 256m`).

**The rehearsal PASSES** when: 3.2 Sonarr complete; 3.5 both `exit=0`; 3.6 and 3.7 exit 0 with all 32 + `<N7>` picks matched in order; 3.8 `replay` exit 0 for 1, 3 and `<R7>`; 3.9 explain renders; 3.10 `SAME` (or waived by the owner); 3.11 all three as expected; 3.12 all under 256 MB. Write the result (counts, gaps, RSS, archive size) into the ops-log draft (§7). Any FAIL: no deploy. Fix through the task gate and repeat §3 with the new image.

Keep `$T/image-rehearsed.txt`; delete the rest of `$T` after the deploy (config copies hold Discord IDs): `rm -rf $T/main $T/old $T/new $T/prod-copy.db`.

---

## 4. Deploy: engine first, then the console (outside the freeze, with owner OK)

### 4.0 Pre-deploy checks (read-only; immediately before 4.2)

| # | Must be true | Check (host) | Expected |
|---|---|---|---|
| D1 | The rehearsal PASSED with this exact image | nuc8-2: `docker image inspect plex-recommender:$SHA --format '{{.Id}} {{json .Config.Healthcheck}} {{.Config.User}} {{json .Config.Entrypoint}}' \| diff - $T/image-rehearsed.txt` | no output |
| D2 | Inside §0's deploy window: Tue–Fri 09:00–15:00, not Monday, not in the freeze | `TZ=America/Chicago date '+%a %d %b %H:%M'` | yes |
| D3 | The engine is idle: only `serve` runs, no run in progress | nuc8-2: `docker top "$ECID"`; `rq "$ECID" "SELECT id, status FROM run ORDER BY id DESC LIMIT 1"` | one `recommender serve`; not `running` |
| D4 | Schema and pre-migration copies: the DB is at v3 and **no `engine.db.pre-v4` exists** (T1 review: `_premigration_copy` never overwrites one, so a stale copy would be kept and the fresh one never written) | nuc8-2: `rq "$ECID" "PRAGMA user_version"; ls -l /servarrData/plex-recommender/` | `[(3,)]`; no `engine.db.pre-v4`. **(no T9):** `[(2,)]`, and the copy will be named `engine.db.pre-v3`, so no `engine.db.pre-v3` may exist. A stale copy: move it aside with owner OK (as 568: `docker run --rm --user 568:1001 -v /servarrData/plex-recommender:/data alpine:3.20 mv /data/engine.db.pre-v4 /data/engine.db.pre-v4.stale-<D>`) |
| D5 | Disk for the migration copy | nuc8-2: `df -h /servarrData; ls -l /servarrData/plex-recommender/engine.db` | free space at least 3× the DB size |
| D6 | No catch-up will fire on the restart (D4 rule) | nuc8-2: a fresh copy, then 3.11 step 3 against it: `mkdir -p $T/pre && sqlite3 /servarrData/plex-recommender/engine.db ".backup $T/pre/engine.db" && cp /servarrData/plex-recommender/config.yaml $T/pre/ && chmod 600 $T/pre/config.yaml`, then the 3.11.3 command with `-v $T/pre:/data`; `rm -rf $T/pre` | `… None` |
| D7 | The config still validates with both images (nothing edited since 3.5) | nuc8-2: 3.5's loop | both `exit=0` |
| D8 | nuc8-1's smarthomeserver checkout is current, and nothing unapplied in `media.yaml` | nuc8-1: `cd ~/smarthomeserver && git fetch -q && git status -sb && git log --oneline -5 -- media.yaml` | up to date; the last `media.yaml` commit is the deployed T9 one |
| D9 | The console is healthy before the change (so its state after is comparable) | nuc8-2: T9 step 7.1 (`/healthz` from inside `$CCID`) | `200`, `"schema": 3`. **(no T9):** skip |
| D10 | Memory on nuc8-2 | `free -m` | `available` ≥ 600 MB |

### 4.1 Backups (before any change)

| What | Command (host) | Verify |
|---|---|---|
| B1 `engine.db`, online copy | nuc8-2: `sqlite3 /servarrData/plex-recommender/engine.db ".backup $B/engine-backup-<D>-pre-t17.db"` | `bq $B/engine-backup-<D>-pre-t17.db 'PRAGMA integrity_check; PRAGMA user_version; SELECT COUNT(*) FROM recommendation;'` gives `ok`, `3`, and the count `rq "$ECID" "SELECT COUNT(*) FROM recommendation"` gives |
| B2 `config.yaml` | nuc8-2: `cp -p /servarrData/plex-recommender/config.yaml $B/plex-recommender-config-<D>-pre-t17.yaml` | `cmp` with the live file: identical |
| B3 The pre-T17 engine image, under a durable tag (adds a tag; `:latest` itself doesn't move) | nuc8-2: `docker tag plex-recommender:latest plex-recommender:pre-t17` | `docker image inspect plex-recommender:pre-t17 plex-recommender:latest --format '{{.Id}}' \| uniq \| wc -l` gives `1`, and that ID equals §1.1's |
| B4 The console's current image stays (rollback target) | nuc8-2: `docker image inspect plex-recommender:<T9SHA> --format '{{.Id}}'` | exists. Don't prune images until T17 is closed |
| B5 Media stack state (the reference for "nothing else changed") | nuc8-1: runbook-T9's S1 script with `OUT=~/t17-media-before.txt` | one line per media service, with task ID and template hash |
| B6 Engine identity before | nuc8-2: `docker inspect --format '{{.Id}} {{.Image}} {{.State.StartedAt}}' "$ECID" > $B/t17-engine-before.txt; rq "$ECID" "SELECT MAX(id) FROM run" >> $B/t17-engine-before.txt` | file written |

The engine's first start also writes `engine.db.pre-v4` (a `VACUUM INTO` copy) next to the DB. Keep B1, `engine.db.pre-v4`, T9's `engine.db.pre-v3` and the two source backups (29 Nov, 7 Dec, both nodes) until the owner closes T17. The source backups are the only way to re-run the backfill.

### 4.2 Pin the engine to `<SHA>` in `media.yaml` **[OWNER OK]** (workstation, then push; nothing live yet)

In `../smarthomeserver/media.yaml`, the engine service: change only the image line and its comment. Everything else in the block stays byte-for-byte the same.
```yaml
  plex-recommender:
    # Pinned to a commit: both plex-recommender services run the same <sha>, rehearsed on a prod copy
    # first (console-feedback T17). The engine migrates engine.db on start (writes engine.db.pre-vN).
    # :latest / :pre-t17 = the pre-T17 engine image, kept for rollback only.
    image: plex-recommender:<SHA>
```
Commit message (smarthomeserver, `main`): `media: pin plex-recommender engine to <SHA> (lineage, catch-up, lifecycle fixes; rehearsed)`, with the why in the body (rehearsal result, `pre-t17` rollback tag).

**Verify (nuc8-1, read-only; never run `docker-compose config` unfiltered, it prints every secret):**
```bash
ssh nuc8-1 bash -s <<'EOF'
cd ~/smarthomeserver && git pull -q && git log -1 --oneline
docker-compose -f media.yaml config > /dev/null && echo "render ok"
docker-compose -f media.yaml config | sed -n '/^  plex-recommender:/,/^  [a-z]/p' | grep -E 'image:|command|memory|node.hostname'
docker-compose -f media.yaml config | sed -n '/^  plex-recommender-console:/,/^  [a-z]/p' | grep -E 'image:'
EOF
```
**Expected:** `render ok`; the engine `image: plex-recommender:<SHA>`, `command: serve`, memory 256M, `node.hostname == nuc8-2`; the console still `plex-recommender:<T9SHA>`.

### 4.3 Deploy: the engine restarts on `<SHA>` and migrates prod to v4 **[OWNER OK]**

Re-check D3 (idle) and D2 (time) right before.
```bash
ssh nuc8-1 bash -s <<'EOF'
cd ~/smarthomeserver
docker-compose -f media.yaml config | docker stack deploy --resolve-image changed -c - media
EOF
```
`--resolve-image changed`, as on 11-29 and in T9: the default re-resolves every floating tag and rolls services whose upstream moved. A warning that `plex-recommender:<SHA>` "could not be accessed on a registry" is expected (local image).

**Verify (in this order):**
1. nuc8-1: `docker service ps media_plex-recommender --no-trunc | head -4`: a new task `Running` on nuc8-2, the old one `Shutdown`, no `Rejected`/`Failed`. If it restarts every ~60 s, read the logs (config validation, or "database is locked"; see R5).
2. nuc8-1: S1 again into `~/t17-media-after-engine.txt`; `diff ~/t17-media-before.txt ~/t17-media-after-engine.txt`. **Expected: only the `media_plex-recommender` line changed.** The console line keeps the same `task=` and `tmpl=`. Any other changed line is a collateral restart from spec drift: note it for the log and check that it's back to 1/1.
3. nuc8-2 (new container): `ECID=$(docker ps -q -f label=com.docker.swarm.service.name=media_plex-recommender); docker inspect --format '{{.Image}}' "$ECID"` equals the ID in `$T/image-rehearsed.txt`.
4. nuc8-2: `docker logs "$ECID" 2>&1 | head -20`. **Expected:** `pre-migration copy written: /data/engine.db.pre-v4`, then `next run 2026-12-14T10:00:00-06:00`. **Not** `catching up the missed slot` and no traceback. ((no T9): `…pre-v3`.)
5. nuc8-2: `rq "$ECID" "PRAGMA user_version"` gives `[(4,)]`; `rq "$ECID" "PRAGMA quick_check"` gives `[('ok',)]`; `rq "$ECID" "SELECT MAX(id) FROM run"` equals B6's value (no run started: the catch-up didn't fire); `ls -l /servarrData/plex-recommender/engine.db.pre-v4`: owner 568, mtime now, about the size of B1; `docker run --rm --user 568:1001 --network none -v /servarrData/plex-recommender:/data:ro --entrypoint python plex-recommender:$SHA -c 'import sqlite3; print(sqlite3.connect("file:/data/engine.db.pre-v4?immutable=1", uri=True).execute("PRAGMA user_version").fetchone()[0])'` gives `3`.
6. nuc8-2: the console on the v4 DB (still `<T9SHA>`): T9 step 7.1 from inside `$CCID` gives `200` and `"schema": 4`; `docker service logs media_plex-recommender-console --since 10m 2>&1 | grep -ciE 'traceback|locked'` gives `0` (or a single waited-and-retried write that cleared). **(no T9):** skip.
7. nuc8-1: `docker service inspect media_plex-recommender --format '{{.Spec.TaskTemplate.ContainerSpec.Image}} {{.Spec.TaskTemplate.Resources.Limits.MemoryBytes}}'` gives `plex-recommender:<SHA> 268435456` (no digest expected for a local image; C13).

Stop here and use R-A if 1, 3, 4 or 5 fails.

### 4.4 Pin the console to the same `<SHA>` **[OWNER OK]**

**(no T9):** skip; T9's runbook must then be revised to build the console at `<SHA>` (its migration step no longer applies: the DB is already at v4).

In `media.yaml`, the console service: `image: plex-recommender:<SHA>`, and in its comment replace "pinned to a <sha> tag: the engine stays on :latest until T17, so never retag :latest" with "pinned to the same <sha> as the engine". Commit `media: pin plex-recommender-console to <SHA> (same image as the engine)`, push, then on nuc8-1 `git pull` and the same `stack deploy --resolve-image changed` as 4.3.

**Verify:**
1. nuc8-1: `docker service ps media_plex-recommender-console`: a new task Running, the old one `Shutdown` (not `Failed`; 20 s grace).
2. S1 into `~/t17-media-after-console.txt`; diff with `~/t17-media-after-engine.txt`: only the console line changed. **The engine line is unchanged** (the same task as after 4.3).
3. nuc8-2: `CCID=…`; `/healthz` (T9 step 7.1) gives `200`, `"schema": 4`, `"discord": "connected"`, loops recent. No migration line in its log (the DB is already v4): `docker service logs media_plex-recommender-console --since 5m 2>&1 | grep -c 'pre-migration'` gives `0`.
4. Both services pinned to the same image: nuc8-1 `docker service inspect --format '{{.Spec.Name}} {{.Spec.TaskTemplate.ContainerSpec.Image}}' media_plex-recommender media_plex-recommender-console` gives `<SHA>` twice; nuc8-2 `docker inspect --format '{{.Image}}' "$ECID" "$CCID" | uniq | wc -l` gives `1`.
5. Kuma: "Plex recommender console" stays green (a ~20 s restart is within one 60 s heartbeat); "Plex recommender (weekly)" unchanged.

---

## 5. Prod backfill **[OWNER OK]**

The same commands as the rehearsal, against prod, in a throwaway container: uid 568 (owner of the DB files), no network, no secrets, 256 MB. It runs beside the engine and console rather than inside them, so an OOM can't kill the engine's `serve` process. Lineage and archive are written in one short transaction per run (30 s busy timeout); a busy DB gives a per-run error line and the run can simply be repeated. Native lineage is never overwritten (re-checked inside the write).

Define on nuc8-2:
```bash
pb() { docker run --rm --user 568:1001 --network none --memory 256m -e TZ=America/Chicago \
  -v /servarrData/plex-recommender:/data -v "$B":/backups:ro --entrypoint python "plex-recommender:$SHA" -c '
import resource, subprocess, sys
r = subprocess.run(sys.argv[1:])
print("peak_rss_mb=%.0f exit=%d" % (resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024, r.returncode), file=sys.stderr)
sys.exit(r.returncode)' recommender "$@"; }
```
(uid 568 must be able to read `~/backups` and the two files; C4.)

1. **Backup** (nuc8-2, no live change): `sqlite3 /servarrData/plex-recommender/engine.db ".backup $B/engine-backup-<D>-pre-backfill.db"`; `bq $B/engine-backup-<D>-pre-backfill.db 'PRAGMA integrity_check; PRAGMA user_version'` gives `ok`, `4`.
2. **Dry run against prod** (read-only: the target opens `mode=ro`; a last identity check against prod itself):
   ```bash
   pb backfill-lineage --dry-run --from-db /backups/engine-backup-20261130-prelineage.db --runs 1:manual,3:topoff
   pb backfill-lineage --dry-run --from-db /backups/engine-backup-20261207-postrun.db --runs <R7>:schedule
   ```
   **Expected:** both `exit=0`, the same lane results as 3.6 and 3.7 (`"written": false`). Anything different from the rehearsal: stop.
3. **Write runs 1 and 3** **[OWNER OK]** (no `--migrate`: prod must already be at v4 from the deploy, and the command refuses otherwise):
   ```bash
   pb backfill-lineage --from-db /backups/engine-backup-20261130-prelineage.db --runs 1:manual,3:topoff | tee $B/t17-prod-backfill-1-3.json
   ```
   **Expected:** `exit=0`, `"matched_all": true` and `"written": true` for both, 32 picks matched in order, `archive` counts as in 3.6.
4. **Write the 7 Dec run** **[OWNER OK]**:
   ```bash
   pb backfill-lineage --from-db /backups/engine-backup-20261207-postrun.db --runs <R7>:schedule | tee $B/t17-prod-backfill-7dec.json
   ```
   **Expected:** `exit=0`, matched, written, `<N7>` picks.

**Verify (nuc8-2):**
- `rq "$ECID" "SELECT id, run_trigger, lineage, snapshot_run_id, json_array_length(lineage_gaps) FROM run WHERE id IN (1,3,<R7>)"`: `manual`/`topoff`/`schedule`, all `backfill`, gap counts as in the rehearsal.
- Every pick has lineage or a recorded gap: the 3.7 `recommendation`/`candidate` query via `rq "$ECID" "…"` gives equal numbers per run (7, 25, `<n>`). A pick without a `picked` candidate must be named in that run's `lineage_gaps` (`rq "$ECID" "SELECT lineage_gaps FROM run WHERE id=?" <id>`: titles only).
- `replay` against prod (read-only; it opens the DB, migration is a no-op at v4): `for r in 1 3 <R7>; do pb replay $r; done` gives `same` in every lane and `exit=0` each time.
- `explain`: `rq "$ECID" "SELECT MIN(id) FROM recommendation WHERE run_id=1"` gives `<REC1>`; `pb explain --rec <REC1>` renders (screen only), with lineage `backfill`.
- `/healthz` (console) still `200`; `docker logs --since 30m "$ECID" 2>&1 | grep -ci traceback` gives `0`; the engine log still shows `next run 2026-12-14T10:00:00-06:00` as its last scheduling line.

---

## 6. Mon 14 Dec: the first run with native lineage (read-only, after the run)

T17's done-when (4). Inside the freeze, read only; nothing is restarted.
- `rq "$ECID" "SELECT id, kind, status, run_trigger, lineage, json_array_length(lineage_gaps) FROM run ORDER BY id DESC LIMIT 1"`: `run`, `ok`, `schedule`, `native`, `0`.
- The run's report (`/servarrData/plex-recommender/reports/run-2026-12-14-run<id>.md`) has no "lineage not recorded" line; Kuma "Plex recommender (weekly)" got its push.
- `pb replay <id>` gives `exit=0` (after 14:00 if the owner prefers no extra container during the freeze).
- Lifecycle (T1/T16b): `rq "$ECID" "SELECT status, COUNT(*) FROM recommendation_event GROUP BY status"` shows the events this pass wrote; `promotion_failed` only with a reason. The run's log line `sonarr N series` is in the usual range (3.2).
- Memory: the engine container's `memory.peak` (1.2 command) under 256 MB, logged next to the rehearsal numbers.
- The console's feedback writes during the run: `/healthz` stayed 200 (T1's per-row commits: no long lock any more).

---

## 7. Verification summary (the T17 "done when")

| Criterion | Evidence |
|---|---|
| (0) 7 Dec run on the untouched engine; O1b taken, off-node copy | §1.1 image ID and start time unchanged; §1.4 |
| (1) prod copy migrated to v4 by a throwaway container | 3.6 (`--migrate`, `engine.db.pre-v4` in `$T/main`, `user_version` 4) |
| (1) all 32 picks of runs 1 and 3, every 7 Dec pick, matched | 3.6, 3.7 (exit 0, `matched_all`, same order) |
| (1) `replay` exits 0 for 1, 3, 7 Dec | 3.8 |
| (1) old and new images give identical dry-run picks | 3.10 (or the owner's waiver) |
| (1) peak RSS under 256 MB (run and backfill) | 3.12 |
| T15 review: `_next_run` 10:00-06:00 in the image | 3.11.2 |
| T16b review: Sonarr list complete | 3.2 |
| T9 R5: config validates with the new image | 3.5, D7 |
| (2) engine deployed outside the freeze with owner OK (T1, T16b, T15 included) | D2, 4.3; image ID = rehearsed |
| Engine migrates prod on start (pre-v4 copy); no unwanted catch-up | 4.3 checks 4–5, D6 |
| Both services pinned to the same `<SHA>` | 4.4 check 4 |
| T1 review: no stale `pre-vN` | D4, R-D step 3 |
| (3) prod backfill for 1, 3, 7 Dec; every pick has lineage or a recorded gap | §5 verification |
| (4) next Monday run has native lineage | §6 |

---

## 8. Rollback

**R-A: back to the pre-T17 engine image.** Use it when the engine fails to start on `<SHA>`, crash-loops, logs an unexpected catch-up, or misbehaves before its first live run; or after a bad live run, with the owner deciding. The DB stays at v4: today's engine code works on it (3.11.1, T10's `test_old_queries_still_work`).
1. smarthomeserver: set the engine's `image:` back to `plex-recommender:pre-t17` (the same image ID as the old `:latest`; using the explicit tag keeps it pinned even if `:latest` ever moves). Commit `media: roll plex-recommender engine back to pre-t17 (<why>)`, push, nuc8-1 `git pull`, then the 4.3 stack deploy.
2. Verify: the engine task Running; `docker inspect --format '{{.Image}}' "$ECID"` equals §1.1's ID; the log shows `next run …T10:00:00-06:00`; `rq "$ECID" "PRAGMA quick_check"` ok.
3. What's lost: T15's catch-up, T1's short lifecycle transactions (the old engine holds a write lock across Monday's lifecycle loop again; the console waits and queues, as before T17), T16b's promotion retry, native lineage. Backfilled lineage stays in the DB, unused by the old engine.
4. Never inside the freeze. On a Monday after 10:00, the old engine has no catch-up: a rollback restart before that day's run skips the week (the owner may then run `recommender run` by hand).

**R-B: console back to its T9 image.** When the console on `<SHA>` fails (healthz 503 for a code reason, crash loop, DM behaviour changed). The console's `image:` back to `plex-recommender:<T9SHA>`, commit, deploy as 4.4. The T9 code runs on v4 (its `_migrate` returns early; `"schema": 4` on its `/healthz`). Kill switch any time, including the freeze, with owner OK: `docker service scale media_plex-recommender-console=0` (doesn't touch the engine).

**R-C: undo or redo the prod backfill.** When a backfilled run turns out wrong (a bad gap, wrong trigger) after §5. Preferred: fix the code through the gate and re-run `backfill-lineage` for that run. Re-recording replaces its rows in `profile`, `seed`, `seed_user`, `candidate`, `candidate_seed`, upserts `run_input`, and replaces its `run_response` rows. That needs a redeploy only if the fix is engine code the deploy should carry; otherwise the throwaway container with the fixed image is enough. To remove backfilled lineage entirely **[OWNER OK]**: take a fresh `.backup`, then as 568 in a throwaway container of `<SHA>` (as T9 step 11b), in one `BEGIN IMMEDIATE` transaction with `timeout=30`, for run ids in `(1,3,<R7>)` only and only where `run.lineage = 'backfill'`:
```sql
DELETE FROM profile WHERE run_id IN (…);  DELETE FROM seed WHERE run_id IN (…);  DELETE FROM seed_user WHERE run_id IN (…);
DELETE FROM candidate WHERE run_id IN (…); DELETE FROM candidate_seed WHERE run_id IN (…);
DELETE FROM run_input WHERE run_id IN (…); DELETE FROM run_response WHERE run_id IN (…);
UPDATE run SET run_trigger = NULL, snapshot_run_id = NULL, lineage = NULL, lineage_gaps = NULL WHERE id IN (…) AND lineage = 'backfill';
DELETE FROM response_blob WHERE hash NOT IN (SELECT hash FROM run_response);
```
Verify: the 3.7 `run` query shows NULL lineage for those runs; `pb replay 1` gives exit 2 ("no lineage"); `/healthz` 200.

**R-D: restore the DB to before the migration.** Only if 4.3 check 5 fails (`quick_check` not ok) or the DB is otherwise damaged by the deploy, **and** before the next Monday run (restoring after a run loses its picks; use that night's `_dbdump` instead, with the owner deciding). It loses every console write since the migration (DM prompts, answers, identity sync), so do it at once or not at all. Its own owner OK; never in the freeze.
1. nuc8-1: `docker service scale media_plex-recommender-console=0 media_plex-recommender=0`.
2. nuc8-2, as 568 (the T9 R-D pattern):
   ```bash
   docker run --rm --user 568:1001 -v /servarrData/plex-recommender:/data alpine:3.20 sh -c "
     mkdir -p /data/bad-<D> && mv /data/engine.db /data/engine.db-wal /data/engine.db-shm /data/bad-<D>/ 2>/dev/null;
     cp /data/engine.db.pre-v4 /data/engine.db && ls -l /data/engine.db"
   ```
   Then `sqlite3 'file:/servarrData/plex-recommender/engine.db?immutable=1' 'PRAGMA integrity_check; PRAGMA user_version;'` gives `ok`, `3`. If `pre-v4` is damaged, use B1 (`$B/engine-backup-<D>-pre-t17.db`).
3. **Move `engine.db.pre-v4` aside** (to `/data/bad-<D>/`), as 568, before anything starts on `<SHA>` again: it's never overwritten, so a stale copy would survive the next migration and the fresh one would never be written (T1 review).
4. Engine back to `pre-t17` and console to `<T9SHA>` in `media.yaml` (R-A, R-B), then deploy; both come back at replicas 1. Verify: engine `next run …`, console `/healthz` `"schema": 3`.

**R-E: an unexpected catch-up run** (4.3 log shows `catching up the missed slot`): it's a normal scheduled run on the rehearsed code, so don't kill it mid-run (a kill during `add_picks` is worse than letting it finish). Let it finish, check its report and Kuma push, log it, and find out why D6 didn't predict it.

---

## 9. Docs and log

**smarthomeserver**, one commit after §5 (separate from the two `media.yaml` commits in 4.2 and 4.4):

| File | Change |
|---|---|
| `docs/media.md` | The twosclub section: (a) **"Update the code"** becomes: build `plex-recommender:<sha>` on nuc8-2 (never `:latest`), rehearse any engine change on a prod copy (this runbook's §3), set the **same** `<sha>` for both services in `media.yaml`, deploy the engine first (it migrates `engine.db` on start and writes `engine.db.pre-vN`; move a stale one aside first), then the console, with `--resolve-image changed`, outside the freeze. (b) Schedule: D4 catch-up: a `serve` start less than 12 h after the Monday slot with no run since runs the slot at once, so a deploy or restart on Monday 10:00–22:00 can start a run; otherwise a restart doesn't run anything. (c) Lineage tools: `recommender replay <run>` (offline, exit 0 = same picks), `explain --rec <id>` (prints viewer names), `backfill-lineage` (done for runs 1, 3 and 7 Dec; keeps the source backups), how to run them (throwaway container as 568, `--network none`, 256 MB, as §5). (d) Rollback: `plex-recommender:pre-t17` is the pre-T17 engine image; old code runs on v4. (e) Manual-run command with the service label filter, if T9 didn't already fix it. Bump `last_verified` |
| `docs/services.md` | Engine row: image `plex-recommender:<sha>` (pinned; same as the console); drop T9's "stays on `:latest` until T17" note. Bump `last_verified` |
| `docs/open-items.md` | Remove T17 items, if any. Add: "plex-recommender: retention of the backfill source backups (`engine-backup-20261130-prelineage.db`, `engine-backup-20261207-postrun.db`, both nodes) and of `engine.db.pre-v3`/`pre-v4`: owner decision" |
| `docs/gotchas.md` | Only if confirmed during the run: "`sqlite3 backup.db` on a WAL backup can leave a `-wal` file, which `backfill-lineage` refuses: read backups with `file:…?immutable=1`" |
| `ops-log.md` | The entry below, at the top |

**This repo** (a docs commit; no code): `README.md` "Deployment": both services pin the same `<sha>`; `:latest` is no longer used (the pre-T17 engine image, also tagged `pre-t17`); engine changes need a rehearsal (point to this runbook). Tick T17 in `tasks.md` after §6; update `docs/team/HANDOFF.md` (lineage live, digest work T18–T22 unblocked).

**Draft ops-log entry** (fill the `<…>`; no IDs, tokens or viewer names):
```markdown
## 2026-12-<dd> — media: plex-recommender engine on lineage code (v4); runs 1, 3 and 7 Dec backfilled

- 7 Dec run (<R7>) on the untouched pre-T17 engine: <n> added, status ok. Post-run backup `~/backups/engine-backup-20261207-postrun.db` on nuc8-2 (+ nuc8-1 copy, sha256 equal), taken <HH:MM> CST before anything else ran.
- Rehearsal on a prod copy (nuc8-2 scratch, throwaway containers, no network, 256 MB): image `plex-recommender:<SHA>`; copy migrated v3 → v4; `backfill-lineage` matched all picks in order: runs 1+3 32/32 (29 Nov backup), 7 Dec <N7>/<N7> (7 Dec backup); gaps: <n> (<kinds>); `replay` exit 0 for 1, 3, <R7>; `explain` OK; old-vs-new `dry-run --snapshot <R7> --no-llm` <same | waived>; `_next_run` in the image 2026-12-14T10:00:00-06:00 (TZ ok); Sonarr list complete (<n> series). Peak RSS: backfill <a>/<b> MB, replay <c> MB, cycle <d> MB (limit 256). Archive after backfill <x> MB.
- Deploy (<HH:MM> CST, owner OK): engine `media_plex-recommender` → `plex-recommender:<SHA>` (was `:latest`, kept as `plex-recommender:pre-t17` for rollback). First start migrated `engine.db` v3 → v4, copy `engine.db.pre-v4` (<size>); no catch-up run (next run 2026-12-14 10:00). Then `media_plex-recommender-console` → the same `<SHA>` (was `<T9SHA>`). Both via `stack deploy --resolve-image changed`; collateral restarts: <none | list + why>. Ships T1 (per-row lifecycle commits), T15 (same-day catch-up within 12 h of a missed slot, D4), T16b (Sonarr promotion retry, `recommendation_event`), lineage recording and the response archive.
- Prod backfill (<HH:MM> CST, owner OK; throwaway container as 568, no network): runs 1 (manual), 3 (topoff), <R7> (schedule) now `lineage=backfill` with archives; every pick has lineage or a named gap; `replay` exit 0 for all three.
- Backups: `~/backups/engine-backup-<D>-pre-t17.db`, `…-pre-backfill.db`, `plex-recommender-config-<D>-pre-t17.yaml` (nuc8-2). Keep with the two source backups until the owner closes T17.
- Rollback: engine `image: plex-recommender:pre-t17` (old code runs on v4); console `plex-recommender:<T9SHA>`; DB restore from `engine.db.pre-v4` only before the next run (move the copy aside afterwards: it's never overwritten).
- Open: 14 Dec run is the first with native lineage (check report + `replay`); digest (T18–T22) now unblocked.
```

---

## 10. Risks

| # | Risk on this homelab | Guard |
|---|---|---|
| R1 | **The engine changes before the 7 Dec run** (P-2) | nothing in §1–2 touches the engine; `:latest` never retagged (the build tags `<SHA>` only; 3.3 compares IDs with §1.1); the rehearsal runs on copies in throwaway containers |
| R2 | **The rehearsed image isn't the deployed one** (a rebuild in between) | `$T/image-rehearsed.txt` and D1; 4.3 check 3 compares the running container's image ID |
| R3 | **An unwanted run on restart** (D4 catch-up: a start less than 12 h after a slot with no run since) | deploy only Tue–Fri; D6 computes `_missed_slot` with the new code against a fresh copy right before; 4.3 checks for `catching up` and an unchanged `MAX(id)`; R-E if it happens anyway. The 4-day guard is unchanged |
| R4 | **The config fails the new image's strict validation**, so the engine can't start and Monday's run is lost | 3.5 and D7 with both images on the live file; 4.3 check 1 catches a crash loop at once, R-A restores the old image the same day |
| R5 | **Migration lock contention**: the engine migrates under `BEGIN IMMEDIATE` (30 s) while the console writes | console writes are millisecond transactions (feedback writes wait or queue); the deploy is never during a run (D3). If the engine's log shows `database is locked` and it restarts, scale the console to 0 (kill switch), let the engine come up, then redeploy the console in 4.4 (that restores replicas 1) |
| R6 | **A stale `engine.db.pre-v4`** survives a restore and hides the real pre-migration copy (T1 review) | D4 checks it's absent; R-D step 3 moves it aside before any re-migration |
| R7 | **DB damage during the migration** (shared local SQLite, two processes) | B1 online backup, `engine.db.pre-v4`, `quick_check` (4.3 check 5), R-D; local disk, not NFS (gotchas: SQLite on local disk) |
| R8 | **The backfill or the new cycle exceeds 256 MB** (the backfill parses both snapshots in full) | measured in the rehearsal under `--memory 256m` (3.12; OOM shows as exit 137); the prod backfill runs in its own capped container, so it can't OOM the engine's `serve` process |
| R9 | **The backfill writes to the wrong DB or alters a backup** | sources open `?immutable=1` + `query_only` and a `-wal` beside them is refused; backups are mounted read-only; the target must match run start time, snapshot and picks; `--dry-run` first against prod (§5.2); no `--migrate` in prod; native lineage never overwritten |
| R10 | **A `-wal` file appears beside a backup** (a plain `sqlite3 backup.db` on a WAL-mode file) and the backfill refuses it | every backup read here uses `bq` (`?immutable=1`); P4 checks for `-wal` |
| R11 | **An empty or truncated Sonarr list** makes lifecycle mark converting shows "not promoted" (T16b review) | 3.2 before the deploy; §6 checks the 14 Dec run's count; T16b's retry and events make a failed promotion visible rather than silent |
| R12 | **The slot lands at 04:00 CST** (no zoneinfo in the image) | 3.11.2 prints `time.tzname` and the slot; media.yaml keeps `TZ=America/Chicago` |
| R13 | **`stack deploy media` restarts other services** (11-29: Komga, Recyclarr on drifted specs; floating tags under the default resolve mode) | `--resolve-image changed`; D8 (nothing unapplied); S1 diffs after each deploy name any collateral restart; not between 15:00 and 16:30 (Kometa) |
| R14 | **The old console between 4.3 and 4.4** runs on a v4 DB | its `_migrate` returns early at version ≥ 3; T10's tests cover old code on v4; 4.3 check 6 confirms `/healthz` 200 with `"schema": 4` |
| R15 | **Secret leakage**: `docker-compose config`, `docker inspect`, env files, pydantic errors | compose output is only filtered with `grep`; the TMDB key for 3.10 goes through a pipe into `--env-file`, never to disk or screen; other keys are placeholders; config copies in `$T` are mode 600 and deleted; queries print counts; the ops log has no IDs |
| R16 | **Viewer names leak** from `explain` into logs | explain output stays on screen (Conventions); the ops log has counts only |
| R17 | **The freeze**: a late fix tempts a restart on Sat–Mon | §0 windows; deploy only Tue–Fri; inside the freeze only the console kill switch (owner OK) and read-only checks |
| R18 | **nuc8-1 memory stalls take down the Swarm** (gotchas) | builds and rehearsal containers run on nuc8-2; nuc8-1 only renders and deploys |
| R19 | **Losing the backfill's sources** | both backups kept on nuc8-2 and nuc8-1 until the owner closes T17 (open-items); B1 and the pre-backfill backup too |

---

## To confirm

| # | Fact | Read-only command (host) |
|---|---|---|
| C1 | T9 is done: the console service exists, its tag (expected `923d3f4`), and the DB is at v3 | nuc8-1: `docker service inspect media_plex-recommender-console --format '{{.Spec.TaskTemplate.ContainerSpec.Image}}'`; nuc8-2: `rq "$ECID" "PRAGMA user_version"` |
| C2 | The 7 Dec run id `<R7>`, its status, and `<N7>` (expected 7) | §1.4 queries on the 7 Dec backup |
| C3 | Prod `config.yaml` doesn't set `data_dir` to something other than `/data` (the scratch copies rely on `/data` being the mount) | nuc8-2: `grep -n '^data_dir' /servarrData/plex-recommender/config.yaml` |
| C4 | uid 568 can read `~/backups` and the two source files (the `pb` mount), and dlin can read `engine.db` for `.backup` | nuc8-2: `ls -ld ~/backups; ls -l ~/backups/engine-backup-2026*; test -r /servarrData/plex-recommender/engine.db && echo readable` |
| C5 | Where O1 put the off-node copy of the 29 Nov backup (assumed nuc8-1 `~/backups/`) | owner; nuc8-1: `ls -l ~/backups/engine-backup-*` |
| C6 | Today's engine image supports `dry-run --snapshot N --no-llm` and writes `lanes.picks` into the dry-run summary (prod image assumed to be `accc5a7`, per the db.py comment) | nuc8-2: `docker run --rm --network none plex-recommender:latest dry-run --help`; workstation: `git show accc5a7:src/recommender/cli.py \| sed -n '/def cmd_dry_run/,/^def /p' \| grep -n 'picks'` |
| C7 | The `:latest` image's `DB` takes a path (for 3.11.1) | nuc8-2: `docker run --rm --network none --entrypoint python plex-recommender:latest -c 'import inspect, recommender.db as d; print(inspect.signature(d.DB))'` |
| C8 | cgroup v2 with `memory.peak` on nuc8-2 (optional measurements in 1.2 and §6) | nuc8-2: `stat -fc %T /sys/fs/cgroup; ls /sys/fs/cgroup/system.slice/docker-$(docker inspect -f '{{.Id}}' "$ECID").scope/memory.peak` |
| C9 | How nuc8-2 holds the source (git clone with remote access, or rsync target), as in T9's To confirm T7 | nuc8-2: `git -C ~/plex-recommender remote -v \| wc -l; git -C ~/plex-recommender rev-parse --short HEAD` |
| C10 | The image has tzdata (`python:3.12-slim`) | 3.11.2 itself; or `docker run --rm --network none --entrypoint ls plex-recommender:$SHA /usr/share/zoneinfo/America/Chicago` |
| C11 | The expected Sonarr series count (owner's number, for 3.2) | owner; the `sonarr N series` line of the 7 Dec run's log |
| C12 | The engine container has `sh` and `TMDB_API_KEY` set (for 3.10's pipe), without printing it | nuc8-2: `docker exec "$ECID" sh -c 'test -n "$TMDB_API_KEY" && echo set'` |
| C13 | The engine's spec image after 4.3 is the plain local tag (no digest) | nuc8-1: 4.3 check 7 |
| C14 | The owner's reading of the freeze still allows the console kill switch (T9 To confirm T12) | owner decision |
| C15 | The old engine image's `Secrets` needs no more variables than the placeholders in 3.10 (else it exits naming the missing one, no harm) | 3.10's first command; the error names variables, never values |
