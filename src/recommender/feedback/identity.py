"""Which Discord person each Plex account belongs to (M4), and how much of the audience that covers.

A wrong link DMs one friend about another friend's viewing, the worst failure in the spec. Every
unclear case therefore leaves the account unlinked and flagged for the owner:

- a Seerr user with several Discord IDs, or one that isn't a Discord ID;
- the same Discord ID on two or more Plex accounts in Seerr: none of them gets it from Seerr
  (a manual link the owner made keeps it);
- an ID removed in Seerr, or a user gone from Seerr, removes the Seerr link. A pass that would drop
  most Seerr links at once keeps those links (flagged) for 24 h and syncs everyone else; a Seerr
  list without Plex accounts is refused; a user whose settings can't be read keeps their link.
  Held links and unreadable users turn `/healthz` 503, so the owner hears about it.

Manual links and unlinks (`manual_lock`, set by the owner in T26), and any link not made by Seerr,
are never changed by the sync. Discord IDs must be canonical (ASCII digits, no leading zero).
Flags the sync sets start with "seerr:" and are cleared when the problem goes away; other flags
(such as "not_me" from a DM) are left alone. Discord IDs are never logged.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from ..clients.base import ApiError
from ..clients.seerr import Seerr
from ..db import DB
from .store import FeedbackStore, kv_get, kv_set

log = logging.getLogger(__name__)

# Discord snowflakes in canonical form: ASCII digits, no leading zero. Anything else is refused, so
# "0111..." or non-ASCII digits can't pass as a second, different-looking copy of someone's ID.
DISCORD_ID = re.compile(r"[1-9][0-9]{16,19}", re.ASCII)
# A pass that would drop more than this many Seerr links as "gone from Seerr", and over half of
# them, is refused: more likely a partial Seerr answer than people leaving.
MASS_UNLINK_MIN = 3
SEERR_FLAG = "seerr:"
ACTIVE_DAYS = 365


@dataclass
class SeerrUser:
    plex_user_id: int
    plex_name: str
    discord_ids: list[str] | None      # None: Seerr wouldn't give this user's notification settings


@dataclass
class SyncReport:
    seen: int = 0
    linked: int = 0
    unlinked: int = 0
    flagged: int = 0
    locked: int = 0
    held: int = 0          # links kept although the user is missing from Seerr (suspect pass)
    unreadable: int = 0    # users whose Seerr settings couldn't be read (links left as they were)
    changes: list[str] = field(default_factory=list)   # plex names and what happened, for the console

    def summary(self) -> str:
        out = (f"{self.seen} Seerr users with a Plex account: {self.linked} linked, {self.unlinked} unlinked, "
               f"{self.flagged} flagged, {self.locked} manual (untouched)")
        if self.held:
            out += f", {self.held} links kept for users missing from Seerr"
        if self.unreadable:
            out += f", {self.unreadable} users' Seerr settings unreadable"
        return out


def fetch_seerr_users(seerr: Seerr) -> list[SeerrUser]:
    """Network part, outside any DB transaction. Users without a Plex account are skipped."""
    users = seerr.users()
    if not users:
        raise RuntimeError("Seerr returned no users; not syncing (it would unlink everyone)")
    by_plex: dict[int, SeerrUser] = {}
    for u in users:
        plex_id = u.get("plexId")
        if not plex_id:
            continue
        name = u.get("plexUsername") or u.get("displayName") or u.get("username") or f"plex {plex_id}"
        try:
            ids: list[str] | None = seerr.discord_ids(u["id"])
        except ApiError as e:            # one bad user mustn't stop everyone else's sync
            log.warning("identity sync: %s", e)
            ids = None
        pid = int(plex_id)
        if pid in by_plex:               # two Seerr users on one Plex account: pool their IDs, so
            prev = by_plex[pid].discord_ids             # differing ones are flagged as "several"
            by_plex[pid].discord_ids = None if prev is None or ids is None else prev + ids
        else:
            by_plex[pid] = SeerrUser(pid, name, ids)
    if not by_plex:
        raise RuntimeError("Seerr returned users but none with a Plex account (plexId hidden?); not syncing")
    return list(by_plex.values())


def _n(name: str) -> str:
    """An account name as it appears inside flag text (the flag separator can't occur in it)."""
    return name.replace("|", "/")


def _wanted(user: SeerrUser) -> tuple[str | None, str | None]:
    """(discord id, problem) from what the user saved in Seerr."""
    ids = sorted(set(user.discord_ids or []))
    if not ids:
        return None, None
    bad = [i for i in ids if not DISCORD_ID.fullmatch(i)]
    if bad:
        return None, f"{SEERR_FLAG} the Discord ID saved in Seerr isn't a valid Discord user ID"
    if len(ids) > 1:
        return None, f"{SEERR_FLAG} several Discord IDs saved in Seerr ({len(ids)})"
    return ids[0], None


UNREADABLE = f"{SEERR_FLAG} couldn't read this user's Seerr notification settings; link left as it was"
HELD = f"{SEERR_FLAG} missing from Seerr; link kept until confirmed (removed after 24 h)"
HOLD_S = 86400
GONE = f"{SEERR_FLAG} no longer in Seerr"     # kept on the unlinked row until they're back or the owner acts


def apply_sync(conn: sqlite3.Connection, users: list[SeerrUser], now: float) -> SyncReport:
    """DB part, inside one `write_now` transaction."""
    rep = SyncReport(seen=len(users))
    rows = {r["plex_user_id"]: dict(r) for r in conn.execute("SELECT * FROM identity")}
    unreadable = {u.plex_user_id for u in users if u.discord_ids is None}
    wanted: dict[int, tuple[str | None, str | None]] = {u.plex_user_id: _wanted(u) for u in users}
    names = {u.plex_user_id: u.plex_name for u in users}

    def owned_by_owner(r: dict[str, Any]) -> bool:
        """Manual links/unlinks, and any link not made by Seerr: the sync never changes them."""
        return bool(r["manual_lock"]) or (r["discord_user_id"] is not None and r["source"] != "seerr")

    # Users missing from Seerr. If a pass would drop most Seerr links at once, it's more likely a
    # partial answer than people leaving: their links are kept, flagged, for up to 24 h, while
    # everyone present is still synced normally.
    present = set(wanted)
    gone = [pid for pid, r in rows.items()
            if pid not in present and not owned_by_owner(r) and r["source"] == "seerr" and r["discord_user_id"]]
    missing = {int(k): v for k, v in json.loads(kv_get(conn, "identity_missing") or "{}").items()}
    missing = {pid: missing.get(pid, now) for pid in gone}
    kv_set(conn, "identity_missing", json.dumps({str(k): v for k, v in missing.items()}))
    seerr_links = sum(1 for r in rows.values() if r["source"] == "seerr" and r["discord_user_id"])
    suspect = len(gone) > MASS_UNLINK_MIN and len(gone) * 2 > seerr_links
    held = {pid for pid in gone if suspect and now - missing[pid] < HOLD_S}
    if held:
        log.warning("identity sync: %d of %d Seerr links belong to users missing from Seerr; keeping them for now",
                    len(gone), seerr_links)

    # Links kept as they are this pass block anyone else from taking their IDs.
    blocker = {r["discord_user_id"]: pid for pid, r in rows.items() if r["discord_user_id"] and (
        owned_by_owner(r) or pid in held or (pid in unreadable and r["source"] == "seerr"))}

    # The same Discord ID claimed by several Plex accounts in Seerr: nobody gets it from Seerr.
    claims: dict[str, list[int]] = defaultdict(list)
    for pid, (did, _) in wanted.items():
        if did:
            claims[did].append(pid)
    for did, pids in claims.items():
        if len(pids) > 1:
            for pid in pids:
                others = ", ".join(sorted(_n(names[o]) for o in pids if o != pid))
                wanted[pid] = (None, f"{SEERR_FLAG} the same Discord ID is saved in Seerr for {others}")

    decisions: list[tuple[dict[str, Any], str | None, str | None]] = []
    flag_only: list[tuple[dict[str, Any], str | None]] = []
    for u in sorted(users, key=lambda u: u.plex_user_id):
        pid = u.plex_user_id
        row = rows.get(pid)
        did, problem = wanted[pid]
        if row is None:
            conn.execute("INSERT INTO identity (plex_user_id, plex_name, updated_at) VALUES (?, ?, ?)",
                         (pid, u.plex_name, now))
            row = {"plex_user_id": pid, "plex_name": u.plex_name, "discord_user_id": None, "source": None,
                   "manual_lock": 0, "flagged": None}
        elif row["plex_name"] != u.plex_name:
            conn.execute("UPDATE identity SET plex_name = ? WHERE plex_user_id = ?", (u.plex_name, pid))
        if owned_by_owner(row):
            rep.locked += 1
            if _strip_sync_flags(row["flagged"]) != row["flagged"]:   # the owner has decided
                conn.execute("UPDATE identity SET flagged = ? WHERE plex_user_id = ?",
                             (_strip_sync_flags(row["flagged"]), pid))
            continue
        if pid in unreadable:
            rep.unreadable += 1
            flag_only.append((row, UNREADABLE))
            continue
        if did and blocker.get(did, pid) != pid:
            holder = rows[blocker[did]]["plex_name"]
            how = "linked by hand to" if owned_by_owner(rows[blocker[did]]) else "still linked to"
            did, problem = None, f"{SEERR_FLAG} the Discord ID saved in Seerr is {how} {_n(holder)}"
        decisions.append((row, did, problem))

    for pid in gone:
        if pid in held:
            rep.held += 1
            flag_only.append((rows[pid], HELD))
        else:
            decisions.append((rows[pid], None, GONE))
    for pid, r in rows.items():          # stale sync flags on accounts gone from Seerr
        if pid in present:
            continue
        if owned_by_owner(r):            # the owner has decided: no sync flags at all
            if _strip_sync_flags(r["flagged"]) != r["flagged"]:
                conn.execute("UPDATE identity SET flagged = ? WHERE plex_user_id = ?",
                             (_strip_sync_flags(r["flagged"]), pid))
            continue
        if r["discord_user_id"]:
            continue
        keep = GONE if has_flag(r["flagged"], GONE) else None
        if _join_flags(_strip_sync_flags(r["flagged"]), keep) != r["flagged"]:
            decisions.append((r, None, keep))

    for row, problem in flag_only:
        flag = _join_flags(_strip_sync_flags(row["flagged"]), problem)
        rep.flagged += 1
        if flag != row["flagged"]:
            conn.execute("UPDATE identity SET flagged = ?, updated_at = ? WHERE plex_user_id = ?",
                         (flag, now, row["plex_user_id"]))

    # Two phases, so an ID moving from one account to another never trips UNIQUE mid-way:
    # first release every Seerr link that changes, then set the new state.
    for row, did, _ in decisions:
        if row["discord_user_id"] and row["source"] == "seerr" and row["discord_user_id"] != did:
            conn.execute("UPDATE identity SET discord_user_id = NULL WHERE plex_user_id = ?", (row["plex_user_id"],))
    for row, did, problem in decisions:
        _set_link(conn, rep, row, did, problem, now)
    return rep


def _set_link(conn: sqlite3.Connection, rep: SyncReport, row: dict[str, Any], did: str | None,
              problem: str | None, now: float) -> None:
    pid, name = row["plex_user_id"], row["plex_name"]
    old_flag = row["flagged"]
    flag = _join_flags(_strip_sync_flags(old_flag), problem)
    if did and row["discord_user_id"] != did:
        conn.execute("UPDATE identity SET discord_user_id = ?, source = 'seerr', flagged = ?, updated_at = ?"
                     " WHERE plex_user_id = ?", (did, flag, now, pid))
        rep.linked += 1
        rep.changes.append(f"{name}: linked from Seerr")
    elif not did and row["discord_user_id"] and row["source"] == "seerr":
        conn.execute("UPDATE identity SET discord_user_id = NULL, flagged = ?, updated_at = ?"
                     " WHERE plex_user_id = ?", (flag, now, pid))
        rep.unlinked += 1
        rep.changes.append(f"{name}: Seerr link removed" + (f" ({problem.removeprefix(SEERR_FLAG).strip()})"
                                                             if problem else ""))
    elif flag != old_flag:
        conn.execute("UPDATE identity SET flagged = ?, updated_at = ? WHERE plex_user_id = ?", (flag, now, pid))
    if problem:
        rep.flagged += 1


def has_flag(flagged: str | None, flag: str) -> bool:
    """Whether a flag is set (flags are joined with " | "; test membership, never equality)."""
    return flag in (flagged or "").split(" | ")


def add_flag(flagged: str | None, flag: str) -> str:
    """Add a flag (e.g. T8's "not_me") without dropping the others."""
    return flagged if has_flag(flagged, flag) else _join_flags(flagged, flag)  # type: ignore[return-value]


def _strip_sync_flags(flagged: str | None) -> str | None:
    """Keep flags set elsewhere (e.g. "not_me"); drop the ones this sync owns."""
    parts = [p for p in (flagged or "").split(" | ") if p and not p.startswith(SEERR_FLAG)]
    return " | ".join(parts) or None


def _join_flags(kept: str | None, problem: str | None) -> str | None:
    return " | ".join(p for p in (kept, problem) if p) or None


def sync_from_seerr(seerr: Seerr, store: FeedbackStore, now: float | None = None) -> SyncReport:
    """One sync pass: fetch from Seerr, then apply in one short transaction."""
    users = fetch_seerr_users(seerr)
    at = now if now is not None else time.time()

    def apply(c: sqlite3.Connection) -> SyncReport:
        rep = apply_sync(c, users, at)
        kv_set(c, "identity_sync_last", json.dumps({"at": at, "summary": rep.summary(), "changes": rep.changes,
                                                    "held": rep.held, "unreadable": rep.unreadable}))
        return rep

    rep = store.write_now(apply)
    log.info("identity sync: %s", rep.summary())
    record_weekly_coverage(store, at)
    return rep


COVERAGE_KEY = "identity_coverage_weekly"
COVERAGE_WEEKS = 26


def record_weekly_coverage(store: FeedbackStore, now: float) -> None:
    """S5 by week (M1.9): the week's latest linked / active / share, overwritten every hourly sync, so a
    week keeps its last value. Best effort: a failure costs a data point, never the sync."""
    from .schedule import week_start
    try:
        cov = coverage(store.db)
        if cov is None:
            return

        def put(c: sqlite3.Connection) -> None:
            try:
                weeks = json.loads(kv_get(c, COVERAGE_KEY) or "{}")
                weeks = weeks if isinstance(weeks, dict) else {}
            except ValueError:
                weeks = {}
            weeks[str(int(week_start(now)))] = {"linked": cov["linked"], "active": cov["active"], "share": cov["share"]}
            kv_set(c, COVERAGE_KEY, json.dumps(dict(sorted(weeks.items())[-COVERAGE_WEEKS:])))
        store.write_now(put)
    except Exception as e:  # noqa: BLE001 - best effort
        log.warning("weekly coverage not recorded: %s", type(e).__name__)


# --- coverage (M4.5, S5) ------------------------------------------------------------------------

def active_viewers(db: DB) -> tuple[int, dict[int, dict[str, Any]]] | None:
    """(snapshot run, {plex_user_id: {plex_user_id, account, plays}}) for viewers active in the 365 days up to
    the latest snapshot's newest play. Cached on the DB object per snapshot (parsing a prod snapshot is the
    expensive part, and the console reads this on every identity page). None when there's no snapshot."""
    row = db.conn.execute("SELECT run_id FROM snapshot ORDER BY run_id DESC LIMIT 1").fetchone()
    if row is None:
        return None
    rid = row["run_id"]
    per_user = db.__dict__.get("_active_viewers", {}).get(rid)
    if per_user is None:
        plays = db.load_snapshot(rid).get("plays", [])
        per_user = {}
        if plays:
            start = max(p["date"] for p in plays) - ACTIVE_DAYS * 86400
            for p in plays:
                if p["date"] < start:
                    continue
                u = per_user.setdefault(p["user_id"], {"plex_user_id": p["user_id"], "account": p["user"], "plays": 0})
                u["plays"] += 1
        db.__dict__["_active_viewers"] = {rid: per_user}   # replaced whole (atomic): threadpool readers never see it half-done
    return rid, per_user


def coverage(db: DB) -> dict[str, Any] | None:
    """Linked active viewers out of active viewers, and their share of plays, from the latest snapshot.

    Active = played something in the 365 days up to the snapshot's newest play. Plays are the snapshot's play rows
    (resolved titles). Names follow `lineage.display_names` (friendly name first). None when there's no snapshot yet.
    """
    from ..lineage import display_names
    got = active_viewers(db)
    if got is None:
        return None
    run_id, per_user = got
    names = display_names(db)
    linked_ids = {r[0] for r in db.conn.execute("SELECT plex_user_id FROM identity WHERE discord_user_id IS NOT NULL")}
    total = sum(u["plays"] for u in per_user.values())
    linked_plays = sum(u["plays"] for pid, u in per_user.items() if pid in linked_ids)
    unlinked = sorted(({**u, "name": names.get(pid, u["account"])} for pid, u in per_user.items() if pid not in linked_ids),
                      key=lambda u: -u["plays"])
    return {
        "snapshot_run": run_id,
        "active": len(per_user),
        "linked": sum(1 for pid in per_user if pid in linked_ids),
        "plays": total,
        "linked_plays": linked_plays,
        "share": round(linked_plays / total, 3) if total else None,
        "unlinked": unlinked,          # the owner's list to map by hand (M4.2), most plays first
    }
