from __future__ import annotations

import argparse
import json
import logging
import sys

from .baseline import watch_rate
from .collect import Clients, collect
from .config import ConsoleSecrets, Secrets, load_config, load_dotenv
from .db import DB
from . import archive
from .lineage import record_baseline, record_lineage
from .rules import (all_rules, compute_effects, consume_pins, load_pick_rules, load_seed_exclusions,
                    owner_rules_text, pins_to_use_up, record_effects)
from .llm import LlmSource
from .pipeline import run_cycle
from .profile import build_profiles, render
from .report import render_cycle

log = logging.getLogger("recommender")


def _setup(args):
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    load_dotenv()
    cfg = load_config(args.config)
    db = DB(cfg.db_path)
    return cfg, db, Clients.build(cfg, Secrets.from_env(), db)


def cmd_collect(args) -> int:
    cfg, db, c = _setup(args)
    run_id = db.start_run("collect")
    try:
        snap = collect(cfg, c, db)
    except Exception:
        db.finish_run(run_id, "failed")
        raise
    db.save_snapshot(run_id, snap)
    summary = {"run_id": run_id, "plays": len(snap["plays"]), "resolution": snap["resolution"],
               "library": {k: len(v) for k, v in snap["library"].items()},
               "radarr": len(snap["radarr"]), "sonarr": len(snap["sonarr"]), "requests": len(snap["requests"])}
    db.finish_run(run_id, "ok", summary)
    print(json.dumps(summary, indent=2))
    return 0


def baseline_groups(movies: list[dict], rec_tags: list[str],
                    resurfaced_tags: tuple[str, ...] = ("resurfaced", "resurfaced-past")) -> dict[str, list[dict]]:
    """Each movie in one group. Resurfaced titles (resurface R6.3) get their own group and are taken out of the
    Kometa and requests groups, never counted as the engine's."""
    from .act import FAILED_TAG, PAST_TAG
    ours = {*rec_tags, PAST_TAG, FAILED_TAG}
    again = set(resurfaced_tags)
    tags = lambda m: set(m["tags"])
    return {
        "kometa (pmm tag)": [m for m in movies if "pmm" in tags(m) and not (ours | again) & tags(m)],
        "recommended (this engine)": [m for m in movies if ours & tags(m)],
        "resurfaced (already on Plex)": [m for m in movies if again & tags(m) and not ours & tags(m)],
        "other (requests)": [m for m in movies if not ({"pmm"} | ours | again) & tags(m)],
    }


def cmd_baseline(args) -> int:
    cfg, db, c = _setup(args)
    row = db.conn.execute("SELECT run_id FROM snapshot ORDER BY run_id DESC LIMIT 1").fetchone()
    if row is None:
        raise SystemExit("no snapshot yet: run `recommender collect` first")
    snap = db.load_snapshot(row["run_id"])
    movies = [m for m in snap["radarr"] if m["has_file"] or m["file_added"]]
    rz = getattr(cfg, "resurface", None)
    groups = baseline_groups(movies, cfg.output.tags, (rz.tag, rz.past_tag) if rz else ("resurfaced", "resurfaced-past"))
    out = {name: watch_rate(ms, snap["plays"], c.radarr, db, args.window) for name, ms in groups.items() if ms}
    out["snapshot_run"] = row["run_id"]
    print(json.dumps(out, indent=2))
    return 0


def _latest_snapshot(db: DB) -> tuple[int, dict]:
    row = db.conn.execute("SELECT run_id FROM snapshot ORDER BY run_id DESC LIMIT 1").fetchone()
    if row is None:
        raise SystemExit("no snapshot yet: run `recommender collect` first")
    return row["run_id"], db.load_snapshot(row["run_id"])


def cmd_profile(args) -> int:
    cfg, db, c = _setup(args)
    run_id, snap = _latest_snapshot(db)
    h = cfg.history
    excl = load_seed_exclusions(db.conn, snap)   # the same seeds left out as a run would
    ps = build_profiles(snap, c.tmdb, half_life_days=h.half_life_days, user_cap=h.user_cap,
                        seeds_per_lane=h.seeds_per_lane, exclusions=excl)
    text = "\n".join(render(p) for p in ps.values()) + _rule_notes_text(excl)
    out = cfg.data_dir / "reports" / f"profile-{snap['collected_at'][:10]}.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text(text)
    print(text)
    log.info("written to %s (snapshot run %s)", out, run_id)
    return 0


def cmd_dry_run(args) -> int:
    from . import resurface_run as rzr
    from .feedback.store import FeedbackStore
    cfg, db, c = _setup(args)
    secrets = Secrets.from_env()
    if args.snapshot:
        run_snap, snap = args.snapshot, db.load_snapshot(args.snapshot)
    elif args.fresh:
        run_snap = db.start_run("collect")
        snap = collect(cfg, c, db)
        db.save_snapshot(run_snap, snap)
        db.finish_run(run_snap, "ok", {"plays": len(snap["plays"])})
    else:
        run_snap, snap = _latest_snapshot(db)
    run_id = db.start_run("dry-run")
    rec = archive.Recorder()
    try:
        llm = None if args.no_llm else LlmSource(cfg, secrets.litellm_api_key, db, c.tmdb, recorder=rec)
        c.tmdb.recorder = rec
        excl = load_seed_exclusions(db.conn, snap)
        try:
            pick = load_pick_rules(db.conn)
        except Exception as e:  # noqa: BLE001 - a dry run shows the cycle without them, and says so
            pick = None
            excl.notes.append(f"owner rules NOT applied: blocks and pins couldn't be loaded ({type(e).__name__})")
        results = run_cycle(cfg, snap, c.tmdb, db, llm, exclusions=excl, pick_rules=pick)
        rz_res = None
        if rzr.active(cfg, None):             # inside the recorder window, like a live run
            started = db.conn.execute("SELECT started_at FROM run WHERE id = ?", (run_id,)).fetchone()[0]
            rz_res = rzr.select(cfg, db, snap, results, c.tmdb, pick, today=_today(results), run_ts=started)
    except Exception:
        db.finish_run(run_id, "failed")
        raise
    finally:
        c.tmdb.recorder = None
    if rz_res is not None:                    # local rows only: no Arr client is given
        rz_res = rzr.finish(cfg, db, FeedbackStore(db), run_id, rz_res, live=False)
    lineage_err = record_lineage(db, run_id, results, cfg=cfg, snapshot_run_id=run_snap, trigger=None)
    lineage_err = "; ".join(e for e in (lineage_err, archive.record_run(db, run_id, rec)) if e) or None
    rules_text, _, _, rules_err = _owner_rules_after(cfg, snap, db, run_id, results, excl, pick, use_up_pins=False)
    lineage_err = "; ".join(e for e in (lineage_err, rules_err) if e) or None
    when = snap["collected_at"][:10]
    text = render_cycle(cfg, results, when, dry_run=True) + rules_text
    if lineage_err:
        text += f"\n**{lineage_err}**\n"
    if rz_res is not None:
        text += "\n## Resurfaced\n\n" + "\n".join(rz_res.report) + "\n"
    out = cfg.data_dir / "reports" / f"dry-run-{when}-run{run_id}.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text(text)
    db.finish_run(run_id, "ok", {
        "snapshot_run": run_snap,
        "resurface": rz_res.summary() if rz_res is not None else None,
        "lanes": {r.lane: {"picks": [{"tmdb_id": p.c.tmdb_id, "title": p.c.title, "score": p.score,
                                       "sources": sorted(p.c.sources), "features": p.features, "reason": p.reason}
                                      for p in r.picks],
                           "drops": r.drops, "candidates": r.candidates, "llm": r.llm} for r in results}})
    print(text)
    log.info("written to %s", out)
    return 0


def _owner_rules_after(cfg, snap, db, run_id, results, excl, pick, *, use_up_pins: bool):
    """After the picks are added and the lineage saved: use up the run's pins (live schedule/manual runs,
    M3.2), record what each rule did (`run_rule`, M2.2) and build the report's "Owner rules" section.
    Best effort: returns (text, effects, pins used up, error note or None)."""
    from .feedback.store import FeedbackStore
    store, errs, used, effects = FeedbackStore(db), [], 0, {}
    ids_up = pins_to_use_up(pick, results) if use_up_pins else []
    if ids_up:
        try:
            used = store.write_now(lambda c: consume_pins(c, run_id, ids_up))
        except Exception as e:  # noqa: BLE001 - reported; the pins apply again next run
            errs.append(f"pins not used up ({type(e).__name__}): they'll apply again next run")
    ids = set(pick.blocks.values()) | {p[0] for p in pick.pins} if pick is not None else set()
    ids |= set(excl.rules or []) if excl is not None else set()
    try:
        rules_by_id = {r.id: r for r in all_rules(db.conn) if r.id in ids}
    except Exception:  # noqa: BLE001 - names only
        rules_by_id = {}
    try:
        effects = compute_effects(cfg, snap, db, results, exclusions=excl, pick=pick, bodies=archive.load(db, run_id))
        store.write_now(lambda c: record_effects(c, run_id, effects))
    except Exception as e:  # noqa: BLE001 - best effort: never costs the run
        errs.append(f"rule effects not recorded ({type(e).__name__})")
    titles = {c.key: c.title for r in results for c in r.all_candidates}
    text = owner_rules_text(excl, pick, rules_by_id, effects, titles, pins_used_up=used)
    return text, effects, used, "; ".join(errs) or None


def _rule_notes_text(excl) -> str:
    """The report's line about seed exclusions; failures to apply them are said loudly (G1)."""
    kids = f"{len(excl.kids)} labelled titles" if excl.kids is not None else "NOT applied"
    rules = f"{len(excl.rules)} seed rule(s)" if excl.rules is not None else "NOT applied"
    head = f"\n## Seeds left out\n\nKids rule: {kids}. Owner rules: {rules}.\n"
    return head + "".join(f"\n**{n}**\n" for n in excl.notes)


def _rules_suffix(s: dict) -> str:
    """For the Kuma message: owner rules or the kids rule NOT applied; resurfacing failed."""
    bad = list(dict.fromkeys(n.split(":")[0] for n in s.get("rule_notes", []) if "NOT applied" in n))
    o = (s.get("resurface") or {}).get("outcome")
    rz = o in ("failed", "mark_failed") or bool((s.get("resurface_withdrawn") or {}).get("error")) or bool(
        (s.get("lifecycle") or {}).get("resurfaced_rotation_error"))
    off = {"inputs_missing": "inputs missing", "kids_unknown": "kids labels unknown",
           "blocks_unknown": "owner blocks unknown"}.get(o)
    return (f"; {', '.join(bad)}" if bad else "") + ("; resurfacing failed" if rz else "") + (
        f"; resurface off ({off})" if off else "")


def _kuma(url: str, status: str, msg: str) -> None:
    if not url:
        return
    import httpx
    try:
        httpx.get(url, params={"status": status, "msg": msg[:250]}, timeout=20)
    except httpx.HTTPError as e:
        log.warning("could not reach Kuma: %s", e)


def _today(results):
    """The cycle's own date (what replay uses), else today."""
    import datetime as dt
    t = results[0].inputs.get("today") if results else None
    return t if isinstance(t, dt.date) else (dt.date.fromisoformat(t) if isinstance(t, str) else dt.date.today())


def run_once(cfg, db, c, secrets, dry_run: bool, no_llm: bool = False, trigger: str = "manual") -> dict:
    """One cycle. `trigger` (schedule | manual | topoff) is recorded for live runs; dry runs have none."""
    from . import act, lifecycle, swap
    from . import resurface_run as rzr
    from .feedback.store import FeedbackStore
    kind = "dry-run" if dry_run else "run"
    run_id = db.start_run(kind)
    resurfacing = rzr.active(cfg, trigger)
    rz_res = None
    rz_withdrawn: dict = {}
    swaps: dict | None = None
    try:
        pre = act.preflight(cfg, c.radarr, c.sonarr)
        snap = collect(cfg, c, db) if resurfacing else collect(cfg, c, db, resurface=False)   # top-off: no inputs
        db.save_snapshot(run_id, snap)
        life = lifecycle.update(cfg, db, snap, c.radarr, c.sonarr, dry_run)
        rec = archive.Recorder()              # exactly what the cycle reads, for replay (M2.3)
        llm = None if no_llm else LlmSource(cfg, secrets.litellm_api_key, db, c.tmdb, recorder=rec)
        c.tmdb.recorder = rec
        excl = load_seed_exclusions(db.conn, snap)   # fail-open per part: notes say what wasn't applied (G1)
        try:                                  # blocks fail closed: unknown blocks -> nothing is added
            pick = load_pick_rules(db.conn, with_pins=trigger != "topoff")   # topoff ignores pins
        except Exception as e:  # noqa: BLE001 - reported; the cycle still runs (report, lineage)
            pick = None
            excl.notes.append(f"owner rules NOT applied: blocks couldn't be loaded ({type(e).__name__}), "
                              f"so nothing was added")
        # withdraw kids/blocked/orphaned resurfaced titles on every run, whatever the switch says (R1.6, R7.3)
        if db.conn.execute("SELECT 1 FROM resurface_pick LIMIT 1").fetchone() or any(
                cfg.resurface.tag in e.get("tags", []) for e in snap.get("radarr", []) + snap.get("sonarr", [])):
            try:
                kids = {tuple(k) for k in snap["kids"]["keys"]} if snap.get("kids") else None
                krks = set(snap["kids"].get("rating_keys", [])) if snap.get("kids") else None
                rz_withdrawn = lifecycle.withdraw_resurfaced(cfg, db, snap, c.radarr, c.sonarr, kids=kids,
                                                             blocks=None if pick is None else set(pick.blocks),
                                                             dry_run=dry_run, kids_rating_keys=krks)
            except Exception as e:  # noqa: BLE001 - reported; never fails the run
                if db.conn.in_transaction:
                    db.conn.rollback()
                log.error("resurface: withdrawal failed (%s)", type(e).__name__)
                rz_withdrawn = {"error": type(e).__name__}
        try:
            results = run_cycle(cfg, snap, c.tmdb, db, llm, exclusions=excl, pick_rules=pick)
            if resurfacing:                   # while the recorder is set: replay sees the same TMDB answers
                started = db.conn.execute("SELECT started_at FROM run WHERE id = ?", (run_id,)).fetchone()[0]
                rz_res = rzr.select(cfg, db, snap, results, c.tmdb, pick, today=_today(results),
                                    run_ts=started)
        finally:
            c.tmdb.recorder = None
        added = [] if dry_run or pick is None else act.add_picks(cfg, results, c.radarr, c.sonarr, db, run_id, pre)
        owed_n = sum((life.get("failed_by_lane") or {}).values())
        if not dry_run and pick is None and owed_n:
            swaps = {"owed_not_made": owed_n, "lanes": {}}   # nothing is added without the owner's blocks
        elif not dry_run and pick is not None:   # usage tuning 2: swap picks that won't download (never fails the run)
            try:
                swaps = swap.run(cfg, results, added, c.radarr, c.sonarr, db, run_id, pre,
                                 owed=life.get("failed_by_lane"))
            except Exception as e:  # noqa: BLE001 - the picks are in; reported, and the backstop catches duds
                if db.conn.in_transaction:
                    db.conn.rollback()
                log.exception("swap: grab check failed")
                swaps = {"error": type(e).__name__}
        if rz_res is not None:
            rz_res = rzr.finish(cfg, db, FeedbackStore(db), run_id, rz_res, live=not dry_run, radarr=c.radarr,
                                sonarr=c.sonarr)
    except Exception as e:
        db.finish_run(run_id, "failed", {"error": str(e)})
        raise
    lineage_err = record_lineage(db, run_id, results, cfg=cfg, snapshot_run_id=run_id,
                                 trigger=None if dry_run else trigger)
    lineage_err = "; ".join(e for e in (lineage_err, archive.record_run(db, run_id, rec)) if e) or None
    if not dry_run:                           # the scoreboard's weekly baseline (best effort, M1.7), after the archive
        lineage_err = "; ".join(e for e in (lineage_err, record_baseline(
            db, snap, c.radarr, window_days=cfg.lifecycle.conversion_window_days,
            resurfaced_tags=(cfg.resurface.tag, cfg.resurface.past_tag))) if e) or None
        if rz_res is not None:
            from .lineage import record_resurface_baseline
            lineage_err = "; ".join(e for e in (lineage_err, record_resurface_baseline(
                db, snap, window_days=cfg.lifecycle.conversion_window_days)) if e) or None
    try:                                      # never leaves the run row "running" after titles were added
        rules_text, effects, used, rules_err = _owner_rules_after(
            cfg, snap, db, run_id, results, excl, pick, use_up_pins=not dry_run and trigger in ("schedule", "manual"))
    except Exception as e:  # noqa: BLE001 - best effort, reported
        rules_text, effects, used, rules_err = "", {}, 0, f"owner rules section not written ({type(e).__name__})"
    lineage_err = "; ".join(e for e in (lineage_err, rules_err) if e) or None
    when = snap["collected_at"][:10]
    text = render_cycle(cfg, results, when, dry_run=dry_run) + rules_text
    if lineage_err:
        text += f"\n**{lineage_err}**\n"
    if rz_res is not None or rz_withdrawn:
        text += "\n## Resurfaced\n\n" + ("\n".join(rz_res.report) + "\n" if rz_res is not None else "")
        if rz_withdrawn:
            text += f"\nResurfaced titles withdrawn or swept: {json.dumps(rz_withdrawn)}\n"
    text += "\n## This run\n\n" + f"Lifecycle: {json.dumps(life)}\n\n" + (
        "Added: " + "; ".join(f"{a['title']} ({a['year']}) -> {a['app']} [{a['profile']}]"
                              + (" (replacement)" if a.get("slot") else "") for a in added)
        if added else "Added: nothing") + "\n"
    if swaps and swaps.get("error") and "lanes" not in swaps:
        text += f"\n**Grab check failed ({swaps['error']}): nothing swapped this run.**\n"
    elif swap.report_lines(swaps):
        text += "\n## Swapped picks\n\n" + "\n".join(swap.report_lines(swaps)) + "\n"
    out = cfg.data_dir / "reports" / f"{kind}-{when}-run{run_id}.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text(text)
    summary = {"added": added, "lifecycle": life, "report": str(out), "lineage": lineage_err or "recorded",
               "rule_notes": list(excl.notes), "blocks_unknown": pick is None, "pins_used_up": used,
               "rule_effects": {str(k): v[0] for k, v in sorted(effects.items())},
               "resurface": rz_res.summary() if rz_res is not None else None,
               "resurface_withdrawn": rz_withdrawn or None,
               "swaps": swaps,
               "pins": [{"lane": r.lane, **{k: (list(v) if isinstance(v, tuple) else v) for k, v in p.items()}}
                        for r in results for p in r.pins],
               "lanes": {r.lane: {"picks": [{"tmdb_id": p.c.tmdb_id, "title": p.c.title, "score": p.score,
                                              "sources": sorted(p.c.sources), "features": p.features,
                                              "reason": p.reason} for p in r.picks],
                                  "replacements": [{"tmdb_id": p.c.tmdb_id, "title": p.c.title, "score": p.score}
                                                   for p in r.replacements],
                                  "drops": r.drops, "candidates": r.candidates, "llm": r.llm} for r in results}}
    db.finish_run(run_id, "ok", summary)
    log.info("run %s (%s) done: %d added; report %s", run_id, kind, len(added), out)
    return summary


def cmd_run(args) -> int:
    cfg, db, c = _setup(args)
    secrets = Secrets.from_env()
    dry = cfg.dry_run or args.dry_run
    try:
        s = run_once(cfg, db, c, secrets, dry, args.no_llm, trigger="manual")
    except Exception as e:
        _kuma(secrets.kuma_push_url, "down", f"failed: {e}")
        raise
    picks = sum(len(v["picks"]) for v in s["lanes"].values())
    _kuma(secrets.kuma_push_url, "down" if s.get("blocks_unknown") and not dry else "up",
          f"{'dry run, ' if dry else ''}{len(s['added'])} added, {picks} picked{_rules_suffix(s)}")
    return 0


def cmd_topoff(args) -> int:
    """One-time fill: raise each library's cap so its collection reaches the target size."""
    cfg, db, c = _setup(args)
    secrets = Secrets.from_env()
    targets = dict(t.split("=") for t in args.to)
    for lane, l in cfg.output.lanes.items():
        have = db.conn.execute("SELECT COUNT(*) FROM recommendation WHERE lane=? AND kind = 'new'", (lane,)).fetchone()[0]
        want = int(targets.get(lane, have))
        l.cap = max(0, want - have)
        log.info("topoff %s: have %d, target %d -> %d more", lane, have, want, l.cap)
    dry = cfg.dry_run or args.dry_run            # like `run`: config dry_run wins
    s = run_once(cfg, db, c, secrets, dry, trigger="topoff")
    _kuma(secrets.kuma_push_url, "down" if s.get("blocks_unknown") and not dry else "up",
          f"topoff{' (dry run)' if dry else ''}: {len(s['added'])} added{_rules_suffix(s)}")
    return 0


CATCH_UP_S = 12 * 3600      # D4 (a): a slot missed less than 12 h ago is run on start


def _now():
    import datetime as dt
    return dt.datetime.now().astimezone()


def _sleep(seconds: float) -> None:
    import time as _time
    _time.sleep(seconds)


def _next_run(cfg, now=None):
    """The next slot strictly after `now`, in local wall-clock time (TZ env), so 10:00 stays 10:00 across
    a DST change (computing in `now`'s fixed UTC offset fired an hour off in the week after a change)."""
    import datetime as dt
    now = now or _now()
    local = now.astimezone().replace(tzinfo=None)          # wall clock under the process's TZ rules
    hh, mm = map(int, cfg.schedule.time.split(":"))
    t = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    t += dt.timedelta(days=(cfg.schedule.weekday - t.weekday()) % 7)
    if t <= local:
        t += dt.timedelta(days=7)
    return t.astimezone()                                  # naive -> aware with that date's own offset


def _prev_slot(cfg, now=None):
    """The latest slot at or before `now` (wall clock, like `_next_run`)."""
    import datetime as dt
    nxt = _next_run(cfg, now).replace(tzinfo=None) - dt.timedelta(days=7)
    return nxt.astimezone()


def _missed_slot(cfg, db, now=None):
    """The latest slot, if it was less than 12 h ago and no run of the kind `serve` makes has started
    since (the service was down or restarting at the slot: D4 (a), same-day catch-up). Else None."""
    now = now or _now()
    prev = _prev_slot(cfg, now)
    if (now - prev).total_seconds() >= CATCH_UP_S:
        return None
    kind = "dry-run" if cfg.dry_run else "run"
    since = db.conn.execute("SELECT 1 FROM run WHERE kind = ? AND started_at >= ? LIMIT 1",
                            (kind, prev.timestamp())).fetchone()
    return None if since else prev


def cmd_serve(args) -> int:
    """Long-running: wait for the weekly slot, run, repeat. A failed run is logged and retried next week.

    On start, a slot missed less than 12 h ago with no run since is run at once (D4). Only on start:
    the guard below may skip it, and re-checking after a skip would retry every minute."""
    cfg, db, c = _setup(args)
    secrets = Secrets.from_env()
    missed = _missed_slot(cfg, db)
    while True:
        if missed is not None:
            log.info("catching up the missed slot of %s", missed.isoformat())
            slot, missed, note = missed, None, "catch-up, "
        else:
            slot, note = _next_run(cfg), ""
            log.info("next run %s", slot.isoformat())
            while (left := (slot - _now()).total_seconds()) > 0:
                _sleep(min(left, 300))
        # the guard asks whether *the slot* comes too soon after a live run: measured from the slot,
        # not from now, so a catch-up never runs a slot the guard would have skipped at slot time
        # (a skipped slot leaves no run row, so the catch-up can't tell it from a missed one)
        last = db.conn.execute("SELECT MAX(started_at) FROM run WHERE kind='run' AND status='ok'").fetchone()[0]
        if not cfg.dry_run and last and slot.timestamp() - last < 4 * 86400:
            log.info("skipping this slot: a live run finished %.1f days before it (manual run?)",
                     (slot.timestamp() - last) / 86400)
            _kuma(secrets.kuma_push_url, "up", f"{note}skipped: ran recently")
            _sleep(60)
            continue
        try:
            s = run_once(cfg, db, c, secrets, cfg.dry_run, trigger="schedule")
            picks = sum(len(v["picks"]) for v in s["lanes"].values())
            _kuma(secrets.kuma_push_url, "down" if s.get("blocks_unknown") and not cfg.dry_run else "up",
                  f"{note}{'dry run, ' if cfg.dry_run else ''}{len(s['added'])} added, {picks} picked{_rules_suffix(s)}")
        except Exception as e:  # noqa: BLE001 - keep the service alive; Kuma alerts
            log.exception("run failed")
            _kuma(secrets.kuma_push_url, "down", f"failed: {e}")


def cmd_console(args) -> int:
    """The console service: web pages, Discord bot and feedback loops. Needs no Radarr/Sonarr/LiteLLM keys."""
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    load_dotenv()
    cfg = load_config(args.config)
    secrets = ConsoleSecrets.from_env()
    from .console.main import run  # web and Discord deps load only for this command
    return run(cfg, secrets)


class _NoCache:
    """TMDB's cache for `recommender ask`: nothing read or written, so the command never touches engine.db's caches."""

    def cache_get(self, key, max_age_s):
        return None

    def cache_put(self, key, value):
        pass

    def get_id(self, key):
        return None

    def put_id(self, *a):
        pass


def open_readonly(path):
    """engine.db for `recommender ask`: opened read-only (SQLite refuses every write), never created, never
    migrated (review of ask-discuss: `DB()` would migrate prod before its backup). It reads identity, the latest
    snapshot and the TMDB details cache, which every schema since discord-ask has."""
    import sqlite3
    from pathlib import Path
    from types import SimpleNamespace
    p = Path(path)
    if not p.is_file():
        raise SystemExit(f"no engine.db at {p}")
    conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'identity'").fetchone():
        conn.close()
        raise SystemExit(f"{p} has no discord-ask tables: not the engine database, or older than discord-ask")
    return SimpleNamespace(conn=conn, path=str(p))


def ask_answer(cfg, secrets, db, question: str):
    """One question answered as the bot would answer an unlinked member (no viewing, no request controls): the
    `Answer` and its text as shown. Reads only: TMDB, Seerr statuses, LiteLLM; nothing is written or sent."""
    import time

    from .ask import render
    from .ask.answer import Deps, build_answer
    from .ask.model import AskModel
    from .ask.people import Asker
    from .ask.resolve import Resolver
    from .ask.router import route
    from .ask.service import chicago_today
    from .clients.seerr import SeerrAsk
    from .ask.web import web_from
    from .clients.tmdb import cached_details, interactive_tmdb
    from .explainer.client import LiteLlm

    from .lineage import display_names

    def names() -> list[str]:                          # as the console: answers naming a viewer aren't shown
        got = set(display_names(db).values())
        got |= {r[0] for r in db.conn.execute("SELECT plex_name FROM identity WHERE plex_name IS NOT NULL")}
        return sorted(n for n in got if n)
    model = AskModel(LiteLlm(cfg.urls.litellm, secrets.litellm_api_key, cfg.ask.model, label="ask"), names=names) \
        if (secrets.litellm_api_key or "").strip() and cfg.urls.litellm else None   # no Discord token needed here
    deps = Deps(resolver=Resolver(interactive_tmdb(secrets.tmdb_api_key, _NoCache()), new_title_days=cfg.ask.new_title_days,
                                  today=chicago_today),
                seerr=SeerrAsk(cfg.urls.seerr, secrets.seerr_api_key), model=model, db=db,
                details=lambda mt, tid: cached_details(db, mt, tid), today=chicago_today,
                max_titles=cfg.ask.max_titles, requests_enabled=False, discuss_enabled=cfg.ask.discuss_enabled,
                discuss_rounds=cfg.ask.discuss_rounds,
                web=web_from(cfg, secrets.brave_search_api_key, db))   # its count is read from the ro DB, never written
    ans = build_answer(question, route(question, names()), Asker("cli", "cli", None, "unlinked"), deps,
                       deadline=time.monotonic() + cfg.ask.timeout_s, model_state="ok" if model else "off")
    view = render.answer_view(ans, 0, chicago_today())
    shown = [c.content for c in view.walk_children() if hasattr(c, "content") and isinstance(c.content, str)]
    return ans, "\n\n".join(shown)


def cmd_ask(args) -> int:
    """`recommender ask "<question>"`: the bot's answer in the terminal, for checks and prompt tuning (ask-discuss)."""
    import time
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    load_dotenv()
    cfg = load_config(args.config)
    secrets = ConsoleSecrets.from_env()
    t = time.monotonic()
    ans, text = ask_answer(cfg, secrets, open_readonly(cfg.db_path), args.question)
    print(text)
    facts = [ans.kind, f"{ans.model_calls} model call{'s' if ans.model_calls != 1 else ''}",
             f"{time.monotonic() - t:.1f} s"]
    if ans.model_name:
        facts.append(f"answered by {ans.model_name}")
    if ans.rounds is not None:
        facts.append(f"{ans.rounds} rounds, {ans.lookups} lookups")
    if ans.dropped:
        facts.append(f"dropped {', '.join(ans.dropped)}")
    if ans.error:
        facts.append(f"error {ans.error}")
    print("\n-- " + " · ".join(facts))
    for w in ans.web:                                  # web-search: what was searched, for checks (never the key)
        from urllib.parse import urlparse
        sites = ", ".join((urlparse(u).hostname or "?").removeprefix("www.") for u in w.get("urls") or [])
        print(f"-- web: {w.get('query') or '(refused)'!r} {w.get('status')} {w.get('ms', 0)} ms" + (f" → {sites}" if sites else ""))
    return 0 if ans.outcome == "answered" else 1


def cmd_ask_commands(args) -> int:
    """discord-ask: list, register or remove the guild's `/ask` command (run once at deploy, never at start). Logs in
    over REST only (no gateway) and syncs exactly one guild, never globally."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    load_dotenv()
    cfg = load_config(args.config)
    secrets = ConsoleSecrets.from_env()
    if not secrets.discord_bot_token or not cfg.discord.guild_id:
        print("needs DISCORD_BOT_TOKEN and discord.guild_id", file=sys.stderr)
        return 2
    import asyncio
    return asyncio.run(ask_commands(secrets.discord_bot_token, cfg.discord.guild_id,
                                    "sync" if args.sync else "remove" if args.remove else "list"))


async def ask_commands(token: str, guild_id: str, action: str, client_factory=None) -> int:
    import discord
    from .console.bot import build_tree

    async def unused(interaction, question):          # the CLI never handles interactions
        return None
    client = (client_factory or (lambda: discord.Client(intents=discord.Intents.default())))()
    try:
        await client.login(token)
        tree = build_tree(client, guild_id, unused)
        guild = discord.Object(id=int(guild_id))
        if action == "remove":
            tree.clear_commands(guild=guild)
            await tree.sync(guild=guild)
            print("removed /ask from the guild")
        elif action == "sync":
            synced = await tree.sync(guild=guild)
            print("registered in the guild: " + ", ".join(f"/{c.name}" for c in synced))
        else:
            cmds = await tree.fetch_commands(guild=guild)
            print("guild commands: " + (", ".join(f"/{c.name}" for c in cmds) or "none"))
        return 0
    except discord.Forbidden:
        print("Discord refused (403): re-authorise the bot in the server with the scopes 'bot applications.commands'",
              file=sys.stderr)
        return 1
    finally:
        await client.close()


def cmd_announce(args) -> int:
    """discord-ask T18: post a one-off message (stdin) as the bot in a channel, optionally pinned. The channel id is
    given at run time and never stored. Nobody is mentioned (allowed_mentions none)."""
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    load_dotenv()
    secrets = ConsoleSecrets.from_env()
    text = sys.stdin.read().strip()
    if not text:
        print("nothing to post: give the message on stdin", file=sys.stderr)
        return 2
    if len(text) > 2000:
        print(f"the message is {len(text)} characters; Discord's limit is 2000", file=sys.stderr)
        return 2
    if args.dry_run:
        print(text)
        print(f"\n({len(text)} characters; not posted)")
        return 0
    if not secrets.discord_bot_token or not str(args.channel).strip().isdigit():
        print("needs DISCORD_BOT_TOKEN and --channel <id>", file=sys.stderr)
        return 2
    import asyncio
    return asyncio.run(announce(secrets.discord_bot_token, args.channel, text, pin=args.pin))


async def announce(token: str, channel_id: str, text: str, *, pin: bool = False, client_factory=None) -> int:
    import discord
    client = (client_factory or (lambda: discord.Client(intents=discord.Intents.default(),
                                                        allowed_mentions=discord.AllowedMentions.none())))()
    try:
        await client.login(token)
        channel = await client.fetch_channel(int(channel_id))
        if not hasattr(channel, "send"):
            print("that channel can't take messages (a category or forum?): pick a text channel", file=sys.stderr)
            return 1
        msg = await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
        print("posted")
        if pin:
            try:
                await msg.pin()
                print("pinned")
            except discord.Forbidden:
                print("posted but not pinned: the bot needs Manage Messages (or Pin Messages) there", file=sys.stderr)
                return 1
        return 0
    except discord.Forbidden:
        print("Discord refused (403): the bot needs View Channel and Send Messages in that channel", file=sys.stderr)
        return 1
    except discord.NotFound:
        print("no such channel (or the bot can't see it)", file=sys.stderr)
        return 1
    except discord.LoginFailure:
        print("Discord refused the bot token", file=sys.stderr)
        return 1
    except discord.HTTPException as e:
        print(f"Discord error {getattr(e, 'status', '?')}: nothing was posted", file=sys.stderr)
        return 1
    finally:
        await client.close()


def cmd_archive_prune(args) -> int:
    """Drop archived responses of runs older than N days (and bodies nothing references any more)."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    load_dotenv()
    cfg = load_config(args.config)
    raw = str(args.older_than).strip().lower().removesuffix("days").removesuffix("d")
    try:
        days = float(raw)
    except ValueError:
        raise SystemExit(f"--older-than: expected a number of days like 400d, got {args.older_than!r}")
    if days < 30 and not args.force:
        raise SystemExit("--older-than under 30 days would drop recent runs' archives; add --force to mean it")
    out = archive.prune(DB(cfg.db_path), days)
    print(json.dumps(out))
    return 0


def cmd_replay(args) -> int:
    """Re-run a recorded cycle from its snapshot, inputs and archive (no network); 0 = same picks, 1 = differ, 2 = can't."""
    from . import explain
    cfg = load_config(args.config)
    try:
        res = explain.replay(DB(cfg.db_path), args.run_id)
    except explain.ReplayUnavailable as e:
        print(f"replay unavailable: {e}", file=sys.stderr)
        return 2
    for lane, v in res.lanes.items():
        print(f"{lane}: {'same' if v['recorded'] == v['replayed'] else 'DIFFERENT'} {v['replayed']}")
    rz = res.resurface
    print("resurfaced: " + (rz if isinstance(rz, str) else
                            f"{'same' if rz['recorded'] == rz['replayed'] else 'DIFFERENT'} {rz['replayed']}"))
    for line in res.diff():
        print(line, file=sys.stderr)
    return 0 if res.identical else 1


def _retry_unknown_about(cfg, db) -> int:
    """D4: one web lookup per pick whose latest About text is `unknown_film` (console container: its keys)."""
    from .explainer.service import retry_unknown_cli
    return retry_unknown_cli(cfg, db)


def cmd_explain(args) -> int:
    """Why a title was picked (or not): --rec ID, or --run ID --title-id movie:123."""
    from . import explain
    cfg = load_config(args.config)
    db = DB(cfg.db_path)
    if getattr(args, "retry_unknown", False):
        return _retry_unknown_about(cfg, db)
    try:
        if args.rec is not None and (args.run is not None or args.title_id):
            print("explain: pass --rec ID, or --run ID --title-id movie:123, not both", file=sys.stderr)
            return 2
        if args.rec is not None:
            d = explain.explain(db, rec_id=args.rec)
        elif args.run is not None and args.title_id:
            mt, _, tid = args.title_id.partition(":")
            if mt not in ("movie", "tv") or not tid.isdigit():
                print(f"--title-id: expected movie:123 or tv:456, got {args.title_id!r}", file=sys.stderr)
                return 2
            d = explain.explain(db, run_id=args.run, media_type=mt, tmdb_id=int(tid))
        else:
            print("explain: pass --rec ID, or --run ID --title-id movie:123", file=sys.stderr)
            return 2
    except LookupError as e:
        print(str(e).strip("'\""), file=sys.stderr)
        return 2
    print(json.dumps(d, indent=2) if args.json else explain.render(d))   # KEYS order
    return 0


def _open_backfill_target(path, dry_run: bool, migrate: bool):
    """The target engine.db, opened so a dry run can't write and a real run never migrates by surprise."""
    import sqlite3
    from pathlib import Path
    from types import SimpleNamespace

    from .db import SCHEMA
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"no engine.db at {p} (the target must be the existing engine database)")
    probe = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        version = probe.execute("PRAGMA user_version").fetchone()[0]
    finally:
        probe.close()
    if dry_run:                                   # read-only: no migration, no writes, whatever the version
        conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return SimpleNamespace(conn=conn, path=str(p))
    if version < len(SCHEMA) and not migrate:
        raise ValueError(f"the target is at schema v{version}, not v{len(SCHEMA)}: deploy the engine first "
                         "(it migrates), or pass --migrate on a copy")
    return DB(p)


def cmd_backfill_lineage(args) -> int:
    """Lineage for runs recorded before lineage existed, replayed cache-only from a backup (M2.4)."""
    import sqlite3
    from pathlib import Path

    from . import backfill
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    cfg = load_config(args.config)
    try:
        runs = backfill.parse_runs(args.runs)
        if Path(args.from_db).resolve() == Path(cfg.db_path).resolve():
            raise ValueError("--from-db is the target database itself; pass a backup copy")
        src = backfill.SourceDB(args.from_db)
        target = _open_backfill_target(cfg.db_path, args.dry_run, args.migrate)
    except (ValueError, FileNotFoundError, sqlite3.Error) as e:
        print(f"backfill-lineage: {e}", file=sys.stderr)
        return 2
    failed = False
    for run_id, trigger in runs:
        try:
            report = backfill.backfill_run(src, target, run_id, trigger, cfg, dry_run=args.dry_run)
        except (backfill.BackfillError, sqlite3.OperationalError) as e:   # e.g. the console held the lock
            print(json.dumps({"run_id": run_id, "error": f"{type(e).__name__}: {e}"}))
            failed = True
            continue
        print(json.dumps(report))
        failed = failed or not report["matched_all"]
    return 1 if failed else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="recommender")
    ap.add_argument("-c", "--config", help="config.yaml (default $RECOMMENDER_CONFIG or /data/config.yaml)")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("collect", help="gather inputs into a snapshot and report ID resolution").set_defaults(fn=cmd_collect)
    b = sub.add_parser("baseline", help="watch rate of Kometa-added vs other movies from the latest snapshot")
    b.add_argument("--window", type=int, default=60)
    b.set_defaults(fn=cmd_baseline)
    sub.add_parser("profile", help="taste profiles (per lane) from the latest snapshot").set_defaults(fn=cmd_profile)
    d = sub.add_parser("dry-run", help="full cycle without adding anything; writes a report")
    d.add_argument("--fresh", action="store_true", help="collect a new snapshot first")
    d.add_argument("--snapshot", type=int, help="replay from this snapshot run id")
    d.add_argument("--no-llm", action="store_true")
    d.set_defaults(fn=cmd_dry_run)
    r = sub.add_parser("run", help="one full cycle now (adds titles unless dry_run is set)")
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--no-llm", action="store_true")
    r.set_defaults(fn=cmd_run)
    sub.add_parser("serve", help="run weekly on the configured schedule").set_defaults(fn=cmd_serve)
    ap_prune = sub.add_parser("archive-prune", help="drop archived TMDB/LLM responses of old runs, e.g. --older-than 400d")
    ap_prune.add_argument("--older-than", required=True, metavar="DAYS")
    ap_prune.add_argument("--force", action="store_true", help="allow less than 30 days")
    ap_prune.set_defaults(fn=cmd_archive_prune)
    bf = sub.add_parser("backfill-lineage", help="lineage for pre-lineage runs from a backup, e.g. --from-db B --runs 1:manual,3:topoff")
    bf.add_argument("--from-db", required=True, metavar="PATH", help="a backup engine.db (opened read-only, immutable)")
    bf.add_argument("--runs", required=True, metavar="RUN:TRIGGER,...", help="e.g. 1:manual,3:topoff")
    bf.add_argument("--dry-run", action="store_true", help="replay and compare; write nothing")
    bf.add_argument("--migrate", action="store_true", help="migrate an older target first (for a copy; prod migrates on deploy)")
    bf.set_defaults(fn=cmd_backfill_lineage)
    rp = sub.add_parser("replay", help="re-run a recorded run from its archive, offline; exit 1 if picks differ")
    rp.add_argument("run_id", type=int)
    rp.set_defaults(fn=cmd_replay)
    ex = sub.add_parser("explain", help="why a title was picked: --rec ID, or --run ID --title-id movie:123")
    ex.add_argument("--rec", type=int)
    ex.add_argument("--run", type=int)
    ex.add_argument("--title-id", metavar="TYPE:ID")
    ex.add_argument("--json", action="store_true", help="the dict the console's why page uses")
    ex.add_argument("--retry-unknown", action="store_true",
                    help="console container: web lookup for picks whose About text is unknown_film (usage tuning 5)")
    ex.set_defaults(fn=cmd_explain)
    sub.add_parser("console", help="console service: web pages on :8080, Discord bot, feedback loops").set_defaults(fn=cmd_console)
    ak = sub.add_parser("ask", help='ask the bot one question in the terminal, e.g. ask "is Dune worth it?"')
    ak.add_argument("question")
    ak.set_defaults(fn=cmd_ask)
    ac = sub.add_parser("ask-commands", help="discord-ask: --list, --sync or --remove the guild's /ask command")
    g = ac.add_mutually_exclusive_group()
    g.add_argument("--list", action="store_true", help="show the guild's commands (default)")
    g.add_argument("--sync", action="store_true", help="register /ask in the guild (once, at deploy)")
    g.add_argument("--remove", action="store_true", help="remove /ask from the guild")
    ac.set_defaults(fn=cmd_ask_commands)
    an = sub.add_parser("announce", help="discord-ask: post stdin as the bot in a channel, e.g. --channel ID --pin")
    an.add_argument("--channel", required=False, default="", help="the channel id (never stored)")
    an.add_argument("--pin", action="store_true", help="pin the message after posting")
    an.add_argument("--dry-run", action="store_true", help="print the message and its length, post nothing")
    an.set_defaults(fn=cmd_announce)
    t = sub.add_parser("topoff", help="one-time fill of each collection, e.g. --to movie=10 tv=10")
    t.add_argument("--to", nargs="+", required=True, metavar="LANE=N")
    t.add_argument("--dry-run", action="store_true")
    t.set_defaults(fn=cmd_topoff)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
