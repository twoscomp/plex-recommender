"""T19: idempotent digest posting (M6.1, M6.3, G1, G3). Discord is a fake that honours nonces."""

import asyncio
import datetime as dt
import json
from types import SimpleNamespace

import aiohttp
import discord
import pytest

from recommender.config import Config
from recommender.console.health import DIGEST_FAILED_KEY
from recommender.db import DB
from recommender.feedback import digest as dg
from recommender.feedback.digest import LAUNCH_KEY, NONCE_WINDOW_S, DigestService
from recommender.feedback.digest_render import escaped_len
from recommender.feedback.schedule import TZ
from recommender.feedback.store import FeedbackStore, kv_set

CHANNEL, BOT = "999000999000999000", 4242
MON = dt.datetime(2026, 12, 7, 10, 0, tzinfo=TZ).timestamp()


def http_error(cls, status, msg="error", code=0):
    return cls(SimpleNamespace(status=status, reason=msg), {"code": code, "message": msg})


def _ns(d):
    """A received message's components, as attribute objects (like discord.py's)."""
    if isinstance(d, list):
        return [_ns(x) for x in d]
    if isinstance(d, dict):
        return SimpleNamespace(**{k: _ns(v) for k, v in d.items()})
    return d


class World:
    """The digest channel. Nonces behave as Discord's enforce_nonce: the same nonce within the window
    returns the message already made; a deleted message's nonce raises NotFound."""

    def __init__(self, clock):
        self.clock = clock
        self.messages = []            # (id, nonce, created, components)
        self.sends = []               # every send call (nonce)
        self.ready = True
        self.fail_next = []           # exceptions for the next sends, in order
        self.create_then_fail = False  # the message is created, but the caller sees a timeout
        self.history_error = None
        self.deleted_nonces = set()
        self.edits = []
        self.edit_error = None

    async def send(self, view=None, nonce=None, allowed_mentions=None):
        assert allowed_mentions is not None and allowed_mentions.to_dict() == discord.AllowedMentions.none().to_dict()
        self.sends.append(nonce)
        if nonce in self.deleted_nonces:
            raise http_error(discord.NotFound, 404, "Unknown Message")
        if self.fail_next:
            raise self.fail_next.pop(0)
        existing = next((m for m in self.messages if m["nonce"] == nonce
                         and self.clock() - m["created"] < 300), None)
        msg = existing or {"id": 10_000 + len(self.messages), "nonce": nonce, "created": self.clock(),
                           "components": view.to_components()}
        if existing is None:
            self.messages.append(msg)
        if self.create_then_fail:
            self.create_then_fail -= 1                  # True or a count of sends that time out after creating
            raise asyncio.TimeoutError()
        return SimpleNamespace(id=msg["id"])

    async def history(self, limit=None, after=None):
        """As discord.py: with `after`, oldest first, at most `limit` messages (None = all)."""
        if self.history_error:
            raise self.history_error
        msgs = sorted((m for m in self.messages if after is None or m["created"] > after.timestamp()),
                      key=lambda m: m["created"])
        for m in msgs[:limit] if limit is not None else msgs:
            yield SimpleNamespace(id=m["id"], author=SimpleNamespace(id=m.get("author", BOT)), components=_ns(m["components"]))

    async def edit(self, cid, mid, view, allowed_mentions):
        assert allowed_mentions is not None and allowed_mentions.to_dict() == discord.AllowedMentions.none().to_dict()
        if self.edit_error:
            raise self.edit_error
        self.edits.append((cid, mid, view, self.clock()))

    def delete(self, nonce):
        """Someone deletes the digest: later sends with its nonce get NotFound (Unknown Message)."""
        self.messages = [m for m in self.messages if m["nonce"] != nonce]
        self.deleted_nonces.add(nonce)


class Holder:
    def __init__(self, world):
        self.world = world

    def ready_client(self):
        w = self.world
        if not w.ready:
            return None
        channel = SimpleNamespace(send=w.send, history=w.history)

        async def fetch_channel(cid):
            raise http_error(discord.NotFound, 404, "Unknown Channel", code=10003)
        def get_partial_messageable(cid):
            return SimpleNamespace(get_partial_message=lambda mid: SimpleNamespace(
                edit=lambda view=None, allowed_mentions=None: w.edit(cid, mid, view, allowed_mentions)))
        return SimpleNamespace(user=SimpleNamespace(id=BOT), fetch_channel=fetch_channel,
                               get_channel=lambda cid: channel if cid == int(CHANNEL) else None,
                               get_partial_messageable=get_partial_messageable)


def cfg(tmp_path, **discord_over):
    return Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                  "data_dir": str(tmp_path),
                                  "discord": {"digest_enabled": True, "digest_channel_id": CHANNEL, **discord_over}})


def add_run(d, *, kind="run", status="ok", trigger="schedule", finished=MON + 600, picks=3, report=None):
    rid = d.conn.execute("INSERT INTO run (started_at, finished_at, kind, status, run_trigger, summary)"
                         " VALUES (?, ?, ?, ?, ?, ?)", (finished - 300, finished, kind, status, trigger,
                                                         json.dumps({"report": str(report)} if report else {}))).lastrowid
    lanes = ["movie", "tv", "anime_tv", "anime_movie", "movie", "movie", "tv", "movie", "tv"]
    for i in range(picks):
        d.conn.execute("INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, year, score, sources,"
                       " reason, features, added_at, status) VALUES (?, ?, ?, ?, ?, 2024, ?, '[]', ?, '{}', ?, 'added')",
                       (rid, lanes[i], "tv" if "tv" in lanes[i] else "movie", rid * 1000 + i, f"Title {rid}-{i}",
                        0.9 - i / 20, f"Because Sam finished Seed {i}", finished))
    d.conn.commit()
    return rid


@pytest.fixture
def env(tmp_path):
    clock = {"t": MON + 900}
    d = DB(tmp_path / "engine.db")
    world = World(lambda: clock["t"])
    store = FeedbackStore(d)
    store.write_now(lambda c: kv_set(c, LAUNCH_KEY, str(MON - 86400)))    # launched before these runs

    def service(**over):
        return DigestService(db=d, store=store, cfg=cfg(tmp_path, **over), holder=Holder(world), clock=lambda: clock["t"])
    return SimpleNamespace(d=d, world=world, clock=clock, service=service, tmp=tmp_path)


def run_pass(svc):
    return asyncio.run(svc.post_pass())


def digest_rows(d):
    return [dict(r) for r in d.conn.execute("SELECT * FROM digest ORDER BY run_id")]


def test_qualifying_runs_only(env):
    d = env.d
    good = [add_run(d, trigger="schedule"), add_run(d, trigger="manual")]
    add_run(d, trigger="topoff")
    add_run(d, trigger=None)                                       # lineage failed twice: NULL trigger
    add_run(d, status="failed")
    add_run(d, kind="dry-run", trigger=None)
    add_run(d, picks=0)                                            # nothing added
    add_run(d, finished=MON - 2 * 86400)                           # before the digest launch
    rep = run_pass(env.service())
    assert rep.qualifying == 2 and rep.posted == 2
    assert [r["run_id"] for r in digest_rows(d)] == good and all(r["state"] == "posted" for r in digest_rows(d))
    assert env.world.sends == [f"dg{good[0]}", f"dg{good[1]}"]
    assert run_pass(env.service()).qualifying == 0                  # posted: never again


def test_launch_set_on_first_pass_no_retroactive(env):
    env.d.conn.execute("DELETE FROM kv WHERE key = ?", (LAUNCH_KEY,))
    env.d.conn.commit()
    add_run(env.d, finished=env.clock["t"] - 60)                   # finished before the first enabled pass
    run_pass(env.service())
    assert env.world.sends == [] and float(env.d.conn.execute("SELECT value FROM kv WHERE key = ?",
                                                              (LAUNCH_KEY,)).fetchone()[0]) == env.clock["t"]


def test_gated_by_digest_enabled_channel_and_bot(env):
    add_run(env.d)
    run_pass(env.service(digest_enabled=False))
    run_pass(env.service(digest_channel_id=""))
    env.world.ready = False
    run_pass(env.service())
    assert env.world.sends == [] and digest_rows(env.d) == []


def test_claim_stores_picks_and_fixed_reasons(env):
    rid = add_run(env.d, picks=3)
    env.d.conn.execute("UPDATE recommendation SET status = 'failed_download' WHERE run_id = ? AND title LIKE '%-2'", (rid,))
    env.d.conn.commit()
    run_pass(env.service())
    picks = env.d.conn.execute("SELECT position, status, reason FROM digest_pick ORDER BY position").fetchall()
    assert [p[0] for p in picks] == [0, 1, 2]
    assert [p[1] for p in picks] == ["coming", "coming", "not_coming"]
    assert all(p[2] and escaped_len(p[2]) <= 80 for p in picks)
    row = digest_rows(env.d)[0]
    assert row["nonce"] == f"dg{rid}" and row["channel_id"] == CHANNEL and row["message_id"] == "10000"
    assert row["closes_at"] == pytest.approx(env.clock["t"] + 14 * 86400)


def test_claim_is_one_poster_only(env):
    rid = add_run(env.d)
    svc = env.service()
    run = svc.qualifying_runs(0)[0]
    assert svc._claim(run, env.clock["t"]) is not None
    assert svc._claim(run, env.clock["t"]) is None                 # the UNIQUE run_id decides
    assert env.d.conn.execute("SELECT COUNT(*) FROM digest_pick").fetchone()[0] == 3
    assert [r["run_id"] for r in digest_rows(env.d)] == [rid]


def test_timeout_then_adopt_existing_no_duplicate(env):
    """The message was created but the call timed out. Within the nonce window the retry returns the
    same message; past it, the history finds and adopts it. Either way: one post."""
    add_run(env.d)
    env.world.create_then_fail = True
    rep = run_pass(env.service())
    assert rep.waiting == 1 and digest_rows(env.d)[0]["state"] == "posting" and len(env.world.messages) == 1
    env.clock["t"] += 30                                            # within the window: same nonce
    rep = run_pass(env.service())
    assert rep.retried == 1 and rep.posted == 1 and len(env.world.messages) == 1
    assert digest_rows(env.d)[0]["message_id"] == str(env.world.messages[0]["id"])


def test_timeout_past_window_adopts_from_history(env):
    add_run(env.d)
    env.world.create_then_fail = True
    run_pass(env.service())
    env.clock["t"] += NONCE_WINDOW_S + 1000                         # past Discord's nonce window too
    sends = len(env.world.sends)
    rep = run_pass(env.service())
    assert rep.adopted == 1 and len(env.world.sends) == sends       # adopted without sending again
    assert digest_rows(env.d)[0]["state"] == "posted" and len(env.world.messages) == 1


def test_timeout_past_window_nothing_posted_sends_again(env):
    add_run(env.d)
    env.world.fail_next = [asyncio.TimeoutError()]                  # nothing was created
    run_pass(env.service())
    env.clock["t"] += NONCE_WINDOW_S + 1000
    rep = run_pass(env.service())
    assert rep.retried == 1 and rep.posted == 1 and len(env.world.messages) == 1


def test_history_ignores_other_digests_and_bot_messages(env):
    add_run(env.d)
    env.world.messages.append({"id": 1, "nonce": "dg77", "created": 0, "components": [
        {"type": 1, "components": [{"type": 3, "custom_id": "dg:77:5"}]}]})      # another digest
    env.world.fail_next = [asyncio.TimeoutError()]
    run_pass(env.service())
    env.clock["t"] += NONCE_WINDOW_S + 1000
    rep = run_pass(env.service())
    assert rep.adopted == 0 and rep.posted == 1                     # dg:77 isn't this digest


def sticky(env):
    return env.d.conn.execute("SELECT value FROM kv WHERE key = ?", (DIGEST_FAILED_KEY,)).fetchone()


def test_history_unreadable_no_retry_alert(env):
    """Past the window with the history unreadable: nothing is sent (no blind retry), the sticky is
    set, and the history is read again hourly; once readable, the existing post is adopted."""
    env.world.create_then_fail = True                               # the post exists; the caller timed out
    rid = add_run(env.d)
    run_pass(env.service())
    env.clock["t"] += NONCE_WINDOW_S + 1000
    env.world.history_error = http_error(discord.Forbidden, 403, "Missing Access")
    rep = run_pass(env.service())
    row = digest_rows(env.d)[0]
    assert rep.waiting == 1 and row["state"] == "posting" and "history unreadable" in row["error"]
    assert row["retry_after"] == pytest.approx(env.clock["t"] + 3600) and sticky(env)
    sends = len(env.world.sends)
    for _ in range(3):                                              # within the hour: not even a re-read
        env.clock["t"] += 600
        run_pass(env.service())
    assert len(env.world.sends) == sends
    env.world.history_error = None                                  # the owner fixed Read Message History
    env.clock["t"] += 3600
    rep = run_pass(env.service())
    assert rep.adopted == 1 and len(env.world.sends) == sends and len(env.world.messages) == 1
    assert digest_rows(env.d)[0]["state"] == "posted" and sticky(env) is None
    assert env.d.conn.execute("SELECT status FROM run_followup WHERE run_id = ?", (rid,)).fetchone()[0] == "posted"


def test_deleted_not_reposted(env):
    """The real sequence: posted, but the caller timed out; someone deletes the post; the retry with
    the same nonce gets NotFound (Unknown Message): the digest is `deleted` and never reposted."""
    rid = add_run(env.d)
    env.world.create_then_fail = True
    run_pass(env.service())
    env.world.delete(f"dg{rid}")
    env.clock["t"] += 30
    rep = run_pass(env.service())
    assert rep.deleted == 1 and digest_rows(env.d)[0]["state"] == "deleted"
    sends = len(env.world.sends)
    for _ in range(3):
        env.clock["t"] += 3600
        run_pass(env.service())
    assert len(env.world.sends) == sends and env.world.messages == []


def test_not_found_on_a_first_send_is_a_refusal_not_a_deletion(env):
    """A first send can't hit a deleted message: NotFound there is the channel (or Unknown Channel on a
    retry). It's retried hourly and alerted, never marked deleted."""
    rid = add_run(env.d)
    env.world.fail_next = [http_error(discord.NotFound, 404, "Unknown Channel", code=10003)]
    rep = run_pass(env.service())
    row = digest_rows(env.d)[0]
    assert rep.waiting == 1 and row["state"] == "posting" and row["retry_after"] and sticky(env)
    env.clock["t"] += 3601
    rep = run_pass(env.service())                                   # history read, nothing there: sent again
    assert rep.posted == 1 and digest_rows(env.d)[0]["state"] == "posted" and sticky(env) is None
    assert digest_rows(env.d)[0]["run_id"] == rid


def test_wrong_channel_id_is_a_refusal_with_an_alert(env):
    """The channel can't be resolved (fetch_channel: Unknown Channel): never `deleted`, alerted."""
    rid = add_run(env.d)
    rep = run_pass(env.service(digest_channel_id="123123123123123123"))
    row = digest_rows(env.d)[0]
    assert rep.waiting == 1 and row["state"] == "posting" and "refused" in row["error"] and sticky(env)
    assert env.d.conn.execute("SELECT COUNT(*) FROM run_followup WHERE run_id = ?", (rid,)).fetchone()[0] == 0


@pytest.mark.parametrize("exc", [http_error(discord.DiscordServerError, 503), aiohttp.ClientConnectionError(),
                                 asyncio.TimeoutError(), RuntimeError("Session is closed")])
def test_unknown_outcomes_wait(env, exc):
    add_run(env.d)
    env.world.fail_next = [exc]
    rep = run_pass(env.service())
    row = digest_rows(env.d)[0]
    assert rep.waiting == 1 and row["state"] == "posting" and row["retry_after"] is None   # checked next pass


def test_failure_written_to_followup_and_report(env):
    report = env.tmp / "reports" / "run.md"
    report.parent.mkdir()
    report.write_text("# Run\n")
    rid = add_run(env.d, report=report)
    env.world.fail_next = [http_error(discord.HTTPException, 400, "Invalid Form Body")]   # malformed: terminal
    rep = run_pass(env.service())
    assert rep.failed == 1
    fu = env.d.conn.execute("SELECT status, detail FROM run_followup WHERE run_id = ? AND kind = 'digest'", (rid,)).fetchone()
    assert fu[0] == "failed" and "malformed" in fu[1]
    assert "Digest failed: post rejected as malformed (HTTPException 400)" in report.read_text()
    assert sticky(env)
    # the next successful digest clears the /healthz sticky
    rid2 = add_run(env.d, finished=MON + 3 * 86400)
    env.clock["t"] = MON + 3 * 86400 + 60
    run_pass(env.service())
    assert sticky(env) is None
    assert env.d.conn.execute("SELECT status FROM run_followup WHERE run_id = ?", (rid2,)).fetchone()[0] == "posted"


def test_report_outside_reports_dir_is_never_written(env, tmp_path):
    outside = tmp_path / "elsewhere.md"
    outside.write_text("x")
    add_run(env.d, report=outside)
    env.world.fail_next = [http_error(discord.HTTPException, 400)]
    run_pass(env.service())
    assert outside.read_text() == "x"


def test_bot_never_sends_other_channel_messages(env):
    """Across a mix of outcomes, every send is a digest post with its run's nonce, at most one post
    per run exists, and nothing else (no replies, no corrections) is ever sent."""
    runs = [add_run(env.d, finished=MON + 600 + i) for i in range(4)]
    env.world.create_then_fail = 2                                  # runs 0 and 1: created, then timeout
    run_pass(env.service())
    env.world.delete(f"dg{runs[1]}")                                # run 1: deleted before the retry
    for step in range(5):
        env.clock["t"] += 60 if step < 2 else NONCE_WINDOW_S + 500
        run_pass(env.service())
    assert set(env.world.sends) <= {f"dg{r}" for r in runs}
    per_run = {}
    for m in env.world.messages:
        per_run[m["nonce"]] = per_run.get(m["nonce"], 0) + 1
    assert all(n == 1 for n in per_run.values()) and f"dg{runs[1]}" not in per_run
    assert sorted(r["state"] for r in digest_rows(env.d)) == ["deleted", "posted", "posted", "posted"]


def test_content_header_uses_the_runs_chicago_date_and_trigger(env):
    rid = add_run(env.d, trigger="manual", finished=dt.datetime(2026, 12, 10, 23, 30, tzinfo=TZ).timestamp())
    env.clock["t"] = dt.datetime(2026, 12, 10, 23, 45, tzinfo=TZ).timestamp()
    run_pass(env.service())
    did = env.d.conn.execute("SELECT id FROM digest WHERE run_id = ?", (rid,)).fetchone()[0]
    c = env.service().content(did)
    assert c.run_date == dt.date(2026, 12, 10) and c.scheduled is False   # Chicago date, though UTC is the 11th
    assert [p.title for p in c.picks] == [f"Title {rid}-0", f"Title {rid}-1", f"Title {rid}-2"]


def test_v4_has_the_digest_columns(tmp_path):
    d = DB(tmp_path / "e.db")
    assert "attempted_at" in [r[1] for r in d.conn.execute("PRAGMA table_info(digest)")]
    assert "reason" in [r[1] for r in d.conn.execute("PRAGMA table_info(digest_pick)")]


def test_console_wires_the_digest_loop(tmp_path, monkeypatch):
    from recommender.config import ConsoleSecrets
    from recommender.console import main
    secrets = ConsoleSecrets.model_validate({"seerr_api_key": "x", "tautulli_api_key": "x", "plex_token": "x",
                                            "tmdb_api_key": "x", "discord_bot_token": "t"})
    app, supervisor, _ = main.build(cfg(tmp_path), secrets, DB(tmp_path / "engine.db"))
    assert "digest_post" in supervisor.states() and app.state.digests



def test_malformed_post_fails_without_retry(env):
    add_run(env.d)
    env.world.fail_next = [http_error(discord.HTTPException, 400, "Invalid Form Body")]
    rep = run_pass(env.service())
    assert rep.failed == 1 and digest_rows(env.d)[0]["state"] == "failed"
    env.clock["t"] += 3600
    run_pass(env.service())
    assert len(env.world.sends) == 1


@pytest.mark.parametrize("exc", [http_error(discord.Forbidden, 403, "Missing Permissions"),
                                 http_error(discord.HTTPException, 401, "Unauthorized"),
                                 http_error(discord.HTTPException, 429, "Cloudflare ban")])
def test_fixable_refusal_retried_hourly_until_fixed(env, exc):
    """No Send Messages permission (or a ban): retried hourly, not every minute, and posted once fixed."""
    add_run(env.d)
    env.world.fail_next = [exc]
    rep = run_pass(env.service())
    assert rep.waiting == 1 and digest_rows(env.d)[0]["state"] == "posting" and sticky(env)
    for _ in range(5):
        env.clock["t"] += 600
        run_pass(env.service())
    assert len(env.world.sends) == 1                                # not hammered every minute
    env.clock["t"] += 3600
    rep = run_pass(env.service())                                   # fixed: history empty, a new epoch posts
    assert rep.posted == 1 and len(env.world.messages) == 1 and sticky(env) is None


def test_refusal_gives_up_after_24h(env):
    rid = add_run(env.d)
    env.world.fail_next = [http_error(discord.Forbidden, 403)] * 30
    for _ in range(26):
        env.clock["t"] += 3601
        run_pass(env.service())
    row = digest_rows(env.d)[0]
    assert row["state"] == "failed" and "after 24 h" in row["error"] and sticky(env)
    assert env.d.conn.execute("SELECT status FROM run_followup WHERE run_id = ?", (rid,)).fetchone()[0] == "failed"


def test_crash_between_claim_and_send_resends(env):
    """The process died after the claim: a posting row, attempted long ago, no message in the channel."""
    rid = add_run(env.d)
    svc = env.service()
    assert svc._claim(svc.qualifying_runs(0)[0], env.clock["t"] - 3600) is not None
    assert env.world.messages == []
    rep = run_pass(env.service())
    assert rep.retried == 1 and rep.posted == 1 and env.world.sends == [f"dg{rid}"]
    assert digest_rows(env.d)[0]["state"] == "posted"


def test_two_runs_same_week_each_adopts_its_own_message(env):
    a, b = add_run(env.d, finished=MON + 600), add_run(env.d, trigger="manual", finished=MON + 700)
    env.world.create_then_fail = 2                                  # both posts are created, both time out
    run_pass(env.service())
    assert len(env.world.messages) == 2 and {r["state"] for r in digest_rows(env.d)} == {"posting"}
    env.clock["t"] += NONCE_WINDOW_S + 1000
    sends = len(env.world.sends)
    rep = run_pass(env.service())
    assert rep.adopted == 2 and len(env.world.sends) == sends
    rows = {r["run_id"]: r for r in digest_rows(env.d)}
    by_nonce = {m["nonce"]: str(m["id"]) for m in env.world.messages}
    assert rows[a]["message_id"] == by_nonce[f"dg{a}"] and rows[b]["message_id"] == by_nonce[f"dg{b}"]
    assert rows[a]["message_id"] != rows[b]["message_id"]


def test_history_message_from_a_non_bot_is_not_adopted(env):
    rid = add_run(env.d)
    env.world.fail_next = [asyncio.TimeoutError()]
    run_pass(env.service())
    did = digest_rows(env.d)[0]["id"]
    env.world.messages.append({"id": 5, "nonce": "x", "created": 0, "author": BOT + 1, "components": [
        {"type": 1, "components": [{"type": 3, "custom_id": f"dg:{did}:1"}]}]})   # someone else, same custom_id
    env.clock["t"] += NONCE_WINDOW_S + 1000
    rep = run_pass(env.service())
    assert rep.adopted == 0 and rep.posted == 1
    assert digest_rows(env.d)[0]["message_id"] != "5" and env.world.sends[-1] == f"dg{rid}"


def test_digest_id_prefix_is_not_a_substring_match(env):
    """dg:1: must not match a message for digest 11 (marker includes the trailing colon)."""
    add_run(env.d)
    env.world.fail_next = [asyncio.TimeoutError()]
    run_pass(env.service())
    did = digest_rows(env.d)[0]["id"]
    env.world.messages.append({"id": 6, "nonce": "y", "created": 0, "components": [
        {"type": 1, "components": [{"type": 3, "custom_id": f"dg:{did}0:1"}]}]})
    env.clock["t"] += NONCE_WINDOW_S + 1000
    assert run_pass(env.service()).adopted == 0


def test_content_counts_per_answer_from_digest_feedback(env):
    rid = add_run(env.d)
    run_pass(env.service())
    did = digest_rows(env.d)[0]["id"]
    recs = [r[0] for r in env.d.conn.execute("SELECT id FROM recommendation WHERE run_id = ? ORDER BY score DESC, id", (rid,))]

    def fb(source, ref, rec, user, ans):
        env.d.conn.execute("INSERT INTO feedback (source, ref_id, rec_id, discord_user_id, answer, created_at, updated_at)"
                           " VALUES (?, ?, ?, ?, ?, 0, 0)", (source, ref, rec, user, ans))
    fb("digest", did, recs[0], "u1", "want"); fb("digest", did, recs[0], "u2", "want"); fb("digest", did, recs[0], "u3", "skip")
    fb("dm", did, recs[0], "u4", "want")                           # a DM with the same ref id: not counted
    fb("digest", did + 1, recs[0], "u5", "want")                   # another digest: not counted
    env.d.conn.commit()
    picks = env.service().content(did).picks
    assert picks[0].counts == {"want": 2, "skip": 1} and picks[1].counts == {}


def test_digest_close_days_from_config(env):
    add_run(env.d)
    run_pass(env.service(digest_close_days=3))
    assert digest_rows(env.d)[0]["closes_at"] == pytest.approx(env.clock["t"] + 3 * 86400)


def test_failure_with_no_report_in_summary_is_fine(env):
    rid = add_run(env.d)                                            # summary has no report
    env.world.fail_next = [http_error(discord.HTTPException, 400)]
    assert run_pass(env.service()).failed == 1
    assert env.d.conn.execute("SELECT status FROM run_followup WHERE run_id = ?", (rid,)).fetchone()[0] == "failed"


def test_deleted_is_appended_to_the_report(env):
    report = env.tmp / "reports" / "run.md"
    report.parent.mkdir()
    report.write_text("# Run\n")
    rid = add_run(env.d, report=report)
    env.world.create_then_fail = True
    run_pass(env.service())
    env.world.delete(f"dg{rid}")
    env.clock["t"] += 30
    run_pass(env.service())
    assert "Digest deleted" in report.read_text()
    assert env.d.conn.execute("SELECT status FROM run_followup WHERE run_id = ?", (rid,)).fetchone()[0] == "deleted"


def test_posting_timeout_with_unreadable_history_does_not_touch_other_runs(env):
    """One digest's failed history read must not block the next run's digest."""
    a = add_run(env.d, finished=MON + 600)
    env.world.fail_next = [asyncio.TimeoutError()]
    run_pass(env.service())
    env.clock["t"] += NONCE_WINDOW_S + 1000
    env.world.history_error = http_error(discord.Forbidden, 403)
    b = add_run(env.d, finished=env.clock["t"] - 10)
    run_pass(env.service())
    states = {r["run_id"]: r["state"] for r in digest_rows(env.d)}
    assert states == {a: "posting", b: "posted"}                    # a waits for a readable history



# --- T19 review fixes -----------------------------------------------------------------------------
def test_nonce_window_doesnt_slide_during_an_outage(env):
    """The review's blocker: created, then minutes of unknown outcomes. The window is measured from the
    epoch's first send, so past it the history is read and the post adopted: one message, not two."""
    add_run(env.d)
    env.world.create_then_fail = True
    run_pass(env.service())
    env.world.fail_next = [asyncio.TimeoutError()] * 6
    for _ in range(8):                                              # 8 minutes, past the fake's 300 s window
        env.clock["t"] += 60
        run_pass(env.service())
    assert len(env.world.messages) == 1 and digest_rows(env.d)[0]["state"] == "posted"
    assert digest_rows(env.d)[0]["message_id"] == str(env.world.messages[0]["id"])


def test_busy_channel_history_still_finds_the_digest(env):
    """The Activity Feed is busy: 80 other messages after the run, then the digest. History is read
    from the epoch start, all of it (oldest first), so it's found, not posted again."""
    add_run(env.d)
    env.clock["t"] = MON + 4 * 3600                                 # the bot was down for hours
    for i in range(60):                                             # a burst of Tautulli posts just before the
        env.world.messages.append({"id": i, "nonce": None, "created": env.clock["t"] - 100 + i, "author": 1,
                                   "components": []})               # send, inside the history margin
    env.world.create_then_fail = True
    run_pass(env.service())
    env.clock["t"] += NONCE_WINDOW_S + 1000
    rep = run_pass(env.service())
    assert rep.adopted == 1 and sum(1 for m in env.world.messages if m["nonce"]) == 1


def test_overdue_posting_sets_the_sticky(env):
    add_run(env.d)
    env.world.fail_next = [asyncio.TimeoutError()]
    run_pass(env.service())
    assert sticky(env) is None                                      # inside the hour: just retrying
    env.world.history_error = None
    env.world.fail_next = [asyncio.TimeoutError()] * 100
    env.clock["t"] = MON + 600 + 3601                                # an hour after the run finished
    run_pass(env.service())
    assert sticky(env)


def test_unclaimed_qualifying_run_overdue_while_bot_is_down_sets_the_sticky(env):
    add_run(env.d)
    env.world.ready = False
    env.clock["t"] = MON + 600 + 3601
    run_pass(env.service())
    assert sticky(env) and digest_rows(env.d) == []


def test_failure_then_success_in_one_pass_keeps_the_alert_until_the_newer_posts(env):
    """A malformed manual digest (older run) and the scheduled one posting in the same pass: the
    latest outcome is a success, so the sticky clears; if the newer one had failed, it stays."""
    a = add_run(env.d, finished=MON + 600)
    b = add_run(env.d, finished=MON + 700)
    env.world.fail_next = [http_error(discord.HTTPException, 400)]   # a fails, b posts
    run_pass(env.service())
    states = {r["run_id"]: r["state"] for r in digest_rows(env.d)}
    assert states == {a: "failed", b: "posted"} and sticky(env) is None
    c = add_run(env.d, finished=MON + 800)
    env.world.fail_next = [http_error(discord.HTTPException, 400)]
    run_pass(env.service())
    assert {r["run_id"]: r["state"] for r in digest_rows(env.d)}[c] == "failed" and sticky(env)


def test_retries_use_the_stored_channel_not_todays_config(env):
    """Posting in the test channel when the owner switches the config (T22): the retry and the history
    scan stay on the channel the digest was claimed for."""
    add_run(env.d)
    env.world.create_then_fail = True
    run_pass(env.service())
    env.clock["t"] += NONCE_WINDOW_S + 1000
    rep = run_pass(env.service(digest_channel_id="555555555555555555"))
    assert rep.adopted == 1 and digest_rows(env.d)[0]["channel_id"] == CHANNEL


def test_finish_never_resurrects_a_finished_digest(env):
    add_run(env.d)
    run_pass(env.service())
    svc = env.service()
    did, rid = digest_rows(env.d)[0]["id"], digest_rows(env.d)[0]["run_id"]
    env.d.conn.execute("UPDATE digest SET state = 'deleted' WHERE id = ?", (did,))
    env.d.conn.commit()
    svc._finish(did, rid, "posted", env.clock["t"], message_id="1")
    assert digest_rows(env.d)[0]["state"] == "deleted"


def test_unreadable_lineage_falls_back_to_the_stored_reason(env, monkeypatch):
    add_run(env.d)
    monkeypatch.setattr(dg, "pick_reason", lambda *a, **k: (_ for _ in ()).throw(ValueError("bad row")))
    run_pass(env.service())
    reasons = [r[0] for r in env.d.conn.execute("SELECT reason FROM digest_pick ORDER BY position")]
    assert reasons[0] == "Because Sam finished Seed 0" and digest_rows(env.d)[0]["state"] == "posted"


def test_a_closed_session_mid_send_waits_not_fails(env):
    add_run(env.d)
    env.world.fail_next = [RuntimeError("Session is closed")]
    rep = run_pass(env.service())
    assert rep.waiting == 1 and digest_rows(env.d)[0]["state"] == "posting"


def test_custom_ids_found_on_real_discord_component_objects(env):
    """As discord.py builds a fetched message's components from the payload (message.py)."""
    from discord.components import _component_factory

    from recommender.feedback.digest import _custom_ids
    from recommender.feedback.digest_render import DigestContent, DigestPick, build_digest
    view = build_digest(DigestContent(digest_id=31, run_date=dt.date(2026, 12, 7), scheduled=True,
                                      picks=[DigestPick(rec_id=8, lane="movie", title="T", year=None, score=1, reason="")],
                                      closes_on=dt.date(2026, 12, 21)))
    comps = [c for c in (_component_factory(d) for d in view.to_components()) if c is not None]
    assert "dg:31:8" in _custom_ids(comps)



def test_disabling_the_digest_clears_the_alert(env):
    add_run(env.d)
    env.world.fail_next = [http_error(discord.Forbidden, 403)]
    run_pass(env.service())
    assert sticky(env)
    run_pass(env.service(digest_enabled=False))                     # the owner stops the test digest
    assert sticky(env) is None


def test_give_up_takes_a_last_look_and_adopts(env):
    """Unknown outcome (the post was made), then the bot is gone for over a day: the first pass after
    it's back adopts the post instead of failing it and orphaning its live selects."""
    add_run(env.d)
    env.world.create_then_fail = True
    run_pass(env.service())
    env.clock["t"] += 25 * 3600
    rep = run_pass(env.service())
    assert rep.adopted == 1 and digest_rows(env.d)[0]["state"] == "posted"


def test_give_up_with_nothing_posted_fails(env):
    add_run(env.d)
    env.world.fail_next = [asyncio.TimeoutError()]
    run_pass(env.service())
    env.clock["t"] += 25 * 3600
    rep = run_pass(env.service())
    assert rep.failed == 1 and digest_rows(env.d)[0]["state"] == "failed" and env.world.messages == []


def test_unchanged_health_writes_nothing(env, monkeypatch):
    add_run(env.d)
    run_pass(env.service())                                         # posted; sticky clear
    svc = env.service()
    calls = []
    monkeypatch.setattr(svc.store, "write_now", lambda fn, **k: calls.append(fn))
    svc.refresh_health(env.clock["t"])
    assert calls == []



# --- T20: answers, edits and closing ---------------------------------------------------------------
from recommender.feedback.digest_render import UNLINKED_NOTE  # noqa: E402

ALEX, SAM, KAI = 111111111111111111, 222222222222222222, 333333333333333333


class Interaction:
    def __init__(self, user, values=None):
        self.user = SimpleNamespace(id=user)
        self.data = {"values": values} if values is not None else {}
        self.deferred = None
        self.private = []                                           # followup sends: (text, view, ephemeral)
        self.edited = []
        outer = self

        class Response:
            async def defer(self, ephemeral=False, thinking=False):
                outer.deferred = (ephemeral, thinking)
        self.response = Response()

        class Followup:
            async def send(self, content=None, view=None, ephemeral=False):
                outer.private.append((content, view, ephemeral))
        self.followup = Followup()

    async def edit_original_response(self, view=None):
        self.edited.append(view)


def posted(env, picks=3):
    rid = add_run(env.d, picks=picks)
    run_pass(env.service())
    d = digest_rows(env.d)[0]
    recs = [r[0] for r in env.d.conn.execute("SELECT rec_id FROM digest_pick WHERE digest_id = ? ORDER BY position", (d["id"],))]
    return d["id"], recs, rid


def link(env, discord_id, plex_id, name, flagged=None):
    env.d.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source, flagged) VALUES (?, ?, ?, 'seerr', ?)",
                       (plex_id, name, str(discord_id), flagged))
    env.d.conn.commit()


def answer(env, svc, user, did, rec, value):
    i = Interaction(user, [value])
    asyncio.run(svc.handle_select(i, f"{did}:{rec}"))
    return i


def text_of(view):
    return "\n".join(x.content for x in view.walk_children() if isinstance(x, discord.ui.TextDisplay))


def feedback_rows(env):
    return [tuple(r) for r in env.d.conn.execute(
        "SELECT ref_id, rec_id, discord_user_id, plex_user_id, answer FROM feedback WHERE source = 'digest' ORDER BY id")]


def test_select_answer_stores_and_confirms(env):
    did, recs, _ = posted(env)
    link(env, ALEX, 7, "alex")
    i = answer(env, env.service(), ALEX, did, recs[0], "want")
    assert i.deferred == (True, True)                               # private, within 3 s
    assert feedback_rows(env) == [(did, recs[0], str(ALEX), 7, "want")]
    (content, view, ephemeral), = i.private
    assert ephemeral and content is None
    t = text_of(view)
    assert "your answer: **Want it**" in t and "Mon 21 Dec" in t and UNLINKED_NOTE not in t
    from recommender.console.bot import DigestChangeButton
    buttons = [x for x in view.walk_children() if isinstance(x, DigestChangeButton)]
    assert [b.item.custom_id for b in buttons] == [f"dgc:{did}:{recs[0]}:{k}" for k in ("seen", "want", "not_for_me")]
    assert [b.item.style for b in buttons][1] == discord.ButtonStyle.primary      # the current answer stands out
    assert env.d.conn.execute("SELECT dirty FROM digest WHERE id = ?", (did,)).fetchone()[0] >= 1
    assert env.world.sends == [f"dg{digest_rows(env.d)[0]['run_id']}"]   # no channel message from answering


def test_latest_answer_replaces(env):
    did, recs, _ = posted(env)
    svc = env.service()
    answer(env, svc, ALEX, did, recs[0], "want")
    env.clock["t"] += 10
    answer(env, svc, ALEX, did, recs[0], "seen")
    assert [r[4] for r in feedback_rows(env)] == ["seen"]
    c = svc.content(did)
    assert c.picks[0].counts == {"seen": 1}


def test_change_button_edits_the_private_confirmation(env):
    did, recs, _ = posted(env)
    svc = env.service()
    answer(env, svc, ALEX, did, recs[0], "want")
    i = Interaction(ALEX)
    asyncio.run(svc.handle_change(i, f"{did}:{recs[0]}:not_for_me"))
    assert i.deferred == (False, False) and i.private == [] and len(i.edited) == 1
    assert "**Not for me**" in text_of(i.edited[0]) and [r[4] for r in feedback_rows(env)] == ["not_for_me"]


def test_confirmation_ephemeral_no_other_answers(env):
    did, recs, _ = posted(env)
    link(env, SAM, 8, "sam")
    svc = env.service()
    answer(env, svc, SAM, did, recs[0], "seen")
    answer(env, svc, KAI, did, recs[0], "not_for_me")
    i = answer(env, svc, ALEX, did, recs[0], "want")
    t = text_of(i.private[0][1])
    for leak in ("sam", "Sam", str(SAM), "Seen", "seen 1", "Not for me", "not for me"):
        assert leak not in t
    assert all(e for _, _, e in i.private)


def test_unlinked_note(env):
    did, recs, _ = posted(env)
    i = answer(env, env.service(), KAI, did, recs[1], "seen")
    assert UNLINKED_NOTE in text_of(i.private[0][1])


def test_linked_vs_anonymous_storage(env):
    did, recs, _ = posted(env)
    link(env, ALEX, 7, "alex")
    link(env, SAM, 8, "sam", flagged="not_me")                      # flagged: counted, but anonymously
    svc = env.service()
    for user in (ALEX, SAM, KAI):
        answer(env, svc, user, did, recs[0], "want")
    assert {(r[2], r[3]) for r in feedback_rows(env)} == {(str(ALEX), 7), (str(SAM), None), (str(KAI), None)}
    assert svc.content(did).picks[0].counts == {"want": 3}          # counts include unlinked responders


def test_dirty_edit_within_60s(env):
    did, recs, _ = posted(env)
    svc = env.service()
    answer(env, svc, ALEX, did, recs[0], "want")
    assert asyncio.run(svc.edit_pass()) == 1
    (_, mid, view, _), = env.world.edits
    assert "want 1" in text_of(view)
    env.clock["t"] += 20
    answer(env, svc, SAM, did, recs[0], "seen")
    assert asyncio.run(svc.edit_pass()) == 0                         # at most one edit a minute
    env.clock["t"] += 41
    assert asyncio.run(svc.edit_pass()) == 1                         # within 61 s of the answer
    assert "seen 1 · want 1" in text_of(env.world.edits[-1][2])
    assert asyncio.run(svc.edit_pass()) == 0                         # nothing new: no edit


def test_edit_failure_retried_and_deleted_post_never_reposted(env):
    did, recs, rid = posted(env)
    svc = env.service()
    answer(env, svc, ALEX, did, recs[0], "want")
    env.world.edit_error = http_error(discord.DiscordServerError, 503)
    asyncio.run(svc.edit_pass())
    assert env.d.conn.execute("SELECT dirty FROM digest WHERE id = ?", (did,)).fetchone()[0] >= 1   # retried later
    env.world.edit_error = http_error(discord.NotFound, 404, "Unknown Message", code=10008)
    env.clock["t"] += 61
    asyncio.run(svc.edit_pass())
    assert digest_rows(env.d)[0]["state"] == "deleted"
    assert env.d.conn.execute("SELECT status FROM run_followup WHERE run_id = ?", (rid,)).fetchone()[0] == "deleted"
    env.clock["t"] += 3600
    run_pass(env.service())
    assert len(env.world.sends) == 1                                 # never reposted


def test_close_removes_controls_freezes_counts(env):
    did, recs, _ = posted(env)
    svc = env.service()
    answer(env, svc, ALEX, did, recs[0], "want")
    env.clock["t"] = digest_rows(env.d)[0]["closes_at"] + 1
    asyncio.run(svc.edit_pass())
    assert digest_rows(env.d)[0]["state"] == "closed"
    view = env.world.edits[-1][2]
    assert not [x for x in view.walk_children() if isinstance(x, discord.ui.Select)]
    assert "Responses closed Mon 21 Dec" in text_of(view) and "want 1" in text_of(view)
    answer(env, svc, SAM, did, recs[0], "seen")                       # too late: not stored
    assert svc.content(did).picks[0].counts == {"want": 1}


def test_answer_after_close_rejected(env):
    did, recs, _ = posted(env)
    svc = env.service()
    env.clock["t"] = digest_rows(env.d)[0]["closes_at"] + 5          # past closing, before the loop closed it
    i = answer(env, svc, ALEX, did, recs[0], "want")
    assert feedback_rows(env) == [] and "closed on Mon 21 Dec" in i.private[0][0] and i.private[0][2]
    i = Interaction(ALEX)
    asyncio.run(svc.handle_change(i, f"{did}:{recs[0]}:seen"))        # an old private picker
    assert feedback_rows(env) == [] and "closed" in text_of(i.edited[0])


@pytest.mark.parametrize("rest,value", [("x:y", "want"), ("99:1", "want"), ("{did}:999999", "want"), ("{did}:{rec}", "love")])
def test_bad_controls_get_a_private_note(env, rest, value):
    did, recs, _ = posted(env)
    i = Interaction(ALEX, [value])
    asyncio.run(env.service().handle_select(i, rest.format(did=did, rec=recs[0])))
    assert feedback_rows(env) == [] and i.private[0][2] and "isn't active" in i.private[0][0]


def test_unsaved_answer_is_never_confirmed(env, monkeypatch):
    did, recs, _ = posted(env)
    svc = env.service()
    monkeypatch.setattr(svc.store, "save_or_queue", lambda label, fn: SimpleNamespace(saved=False))
    i = answer(env, svc, ALEX, did, recs[0], "want")
    assert "didn't save" in i.private[0][0]


def test_console_wires_answers_and_the_edit_loop(tmp_path):
    from recommender.config import ConsoleSecrets
    from recommender.console import main
    secrets = ConsoleSecrets.model_validate({"seerr_api_key": "x", "tautulli_api_key": "x", "plex_token": "x",
                                            "tmdb_api_key": "x", "discord_bot_token": "t"})
    app, supervisor, _ = main.build(cfg(tmp_path), secrets, DB(tmp_path / "engine.db"))
    assert "digest_edit" in supervisor.states()
    assert set(app.state.bot.handlers) >= {"dm", "dg", "dgc"}



def test_answer_during_an_edit_keeps_it_dirty(env, monkeypatch):
    """`dirty` counts changes: an answer that lands while an edit is in flight gets its own edit."""
    did, recs, _ = posted(env)
    svc = env.service()
    answer(env, svc, ALEX, did, recs[0], "want")
    real = svc.content

    def content_then_answer(digest_id):
        out = real(digest_id)
        answer(env, svc, SAM, did, recs[0], "seen")                   # arrives mid-edit
        return out
    monkeypatch.setattr(svc, "content", content_then_answer)
    asyncio.run(svc.edit_pass())
    assert env.d.conn.execute("SELECT dirty FROM digest WHERE id = ?", (did,)).fetchone()[0] > 0
    monkeypatch.setattr(svc, "content", real)
    env.clock["t"] += 61
    asyncio.run(svc.edit_pass())
    assert "seen 1 · want 1" in text_of(env.world.edits[-1][2])


def test_crash_before_recording_the_edit_keeps_closing_owed(env, monkeypatch):
    """The process dies after closing is decided but before the edit is recorded: it's still owed."""
    did, recs, _ = posted(env)
    svc = env.service()
    env.clock["t"] = digest_rows(env.d)[0]["closes_at"] + 1
    monkeypatch.setattr(svc, "_edited", lambda *a: (_ for _ in ()).throw(SystemExit("crash")))
    with pytest.raises(SystemExit):
        asyncio.run(svc.edit_pass())
    row = digest_rows(env.d)[0]
    assert row["state"] == "closed" and row["dirty"] > 0               # the closing edit is retried


# --- T20 tester additions ---------------------------------------------------------------------------
def second_digest(env):
    """A second run's digest (a later Monday). Returns (digest_id, rec_ids)."""
    rid = add_run(env.d, finished=MON + 7 * 86400 + 600)
    env.clock["t"] = MON + 7 * 86400 + 900
    run_pass(env.service())
    d = [r for r in digest_rows(env.d) if r["run_id"] == rid][0]
    recs = [r[0] for r in env.d.conn.execute("SELECT rec_id FROM digest_pick WHERE digest_id = ? ORDER BY position", (d["id"],))]
    return d["id"], recs


def test_pick_from_another_digest_is_refused(env):
    did1, recs1, _ = posted(env)
    did2, recs2 = second_digest(env)
    i = answer(env, env.service(), ALEX, did1, recs2[0], "want")      # mixed ids: rec belongs to digest 2
    assert feedback_rows(env) == [] and "isn't active" in i.private[0][0]
    i = Interaction(ALEX)
    asyncio.run(env.service().handle_change(i, f"{did2}:{recs1[0]}:want"))
    assert feedback_rows(env) == [] and i.private == [] and "isn't active" in text_of(i.edited[0])   # edits the reply


def test_confirmation_for_a_late_answerer_shows_only_their_own(env):
    did, recs, _ = posted(env)
    link(env, ALEX, 7, "alex")
    svc = env.service()
    for user, v in ((SAM, "seen"), (KAI, "not_for_me")):
        answer(env, svc, user, did, recs[0], v)
    i = answer(env, svc, ALEX, did, recs[0], "want")
    t = text_of(i.private[0][1])
    assert "alex" not in t and str(ALEX) not in t and "2" not in t.replace("Mon 21 Dec", "").replace(str(recs[0]), "")


def test_closed_digest_view_has_no_action_row_and_status_edits_continue(env):
    did, recs, _ = posted(env)
    svc = env.service()
    env.clock["t"] = digest_rows(env.d)[0]["closes_at"] + 1
    asyncio.run(svc.edit_pass())
    assert digest_rows(env.d)[0]["state"] == "closed"
    assert not [x for x in env.world.edits[-1][2].walk_children() if isinstance(x, discord.ui.ActionRow)]
    env.d.conn.execute("UPDATE recommendation SET status = 'playable' WHERE id = ?", (recs[0],))
    env.d.conn.execute("UPDATE digest SET dirty = dirty + 1 WHERE id = ?", (did,))     # what T21 will do
    env.d.conn.commit()
    env.clock["t"] += 61
    assert asyncio.run(svc.edit_pass()) == 1                          # a closed digest is still editable
    assert not [x for x in env.world.edits[-1][2].walk_children() if isinstance(x, discord.ui.ActionRow)]


def test_two_digests_edit_in_the_same_pass(env):
    did1, recs1, _ = posted(env)
    did2, recs2 = second_digest(env)
    svc = env.service()
    answer(env, svc, ALEX, did1, recs1[0], "want")
    answer(env, svc, ALEX, did2, recs2[0], "seen")
    env.clock["t"] += 61
    assert asyncio.run(svc.edit_pass()) == 2
    assert {e[1] for e in env.world.edits[-2:]} == {r["message_id"] and int(r["message_id"]) for r in digest_rows(env.d)}
    assert [r["dirty"] for r in digest_rows(env.d)] == [0, 0]


def test_not_ready_bot_still_closes_in_the_db_and_edits_later(env):
    did, recs, _ = posted(env)
    svc = env.service()
    env.clock["t"] = digest_rows(env.d)[0]["closes_at"] + 1
    env.world.ready = False
    assert asyncio.run(svc.edit_pass()) == 0
    row = digest_rows(env.d)[0]
    assert row["state"] == "closed" and row["dirty"] > 0 and env.world.edits == []
    env.world.ready = True
    assert asyncio.run(svc.edit_pass()) == 1
    assert digest_rows(env.d)[0]["dirty"] == 0
    assert asyncio.run(svc.edit_pass()) == 0                          # closing isn't counted twice


def test_change_button_after_the_digest_was_deleted(env):
    did, recs, _ = posted(env)
    svc = env.service()
    answer(env, svc, ALEX, did, recs[0], "want")
    env.world.edit_error = http_error(discord.NotFound, 404, "Unknown Message", code=10008)
    asyncio.run(svc.edit_pass())
    assert digest_rows(env.d)[0]["state"] == "deleted"
    i = Interaction(ALEX)
    asyncio.run(svc.handle_change(i, f"{did}:{recs[0]}:seen"))
    assert [r[4] for r in feedback_rows(env)] == ["want"] and i.private == [] and "isn't active" in text_of(i.edited[0])


def test_not_found_other_than_unknown_message_is_a_plain_failure(env):
    did, recs, _ = posted(env)
    svc = env.service()
    answer(env, svc, ALEX, did, recs[0], "want")
    env.world.edit_error = http_error(discord.NotFound, 404, "Unknown Channel", code=10003)
    asyncio.run(svc.edit_pass())
    row = digest_rows(env.d)[0]
    assert row["state"] == "posted" and row["dirty"] > 0 and row["last_edit_at"] is not None


def test_answering_does_not_touch_a_deleted_digests_dirty(env):
    did, recs, _ = posted(env)
    env.d.conn.execute("UPDATE digest SET state = 'deleted' WHERE id = ?", (did,))
    env.d.conn.commit()
    i = answer(env, env.service(), ALEX, did, recs[0], "want")
    assert feedback_rows(env) == [] and "isn't active" in i.private[0][0]



# --- T20 review fixes -----------------------------------------------------------------------------
@pytest.mark.parametrize("exc,refused", [(http_error(discord.Forbidden, 403, "Missing Permissions"), True),
                                         (http_error(discord.NotFound, 404, "Unknown Channel", code=10003), True),
                                         (http_error(discord.DiscordServerError, 503), False)])
def test_lasting_edit_failure_is_visible_and_never_deleted(env, exc, refused):
    did, recs, _ = posted(env)
    svc = env.service()
    answer(env, svc, ALEX, did, recs[0], "want")
    env.world.edit_error = exc
    asyncio.run(svc.edit_pass())
    row = digest_rows(env.d)[0]
    assert row["state"] == "posted" and row["dirty"] > 0 and row["edit_failed_at"] == env.clock["t"]
    assert (row["retry_after"] is not None) == refused              # refusals hourly, others a minute later
    run_pass(svc)
    assert sticky(env) is None                                      # one failure isn't an outage yet
    env.clock["t"] += 16 * 60
    asyncio.run(svc.edit_pass())
    run_pass(svc)
    assert sticky(env)                                              # failing for 15+ min: on /healthz
    env.world.edit_error = None                                     # fixed
    env.clock["t"] += 3600
    asyncio.run(svc.edit_pass())
    run_pass(svc)
    row = digest_rows(env.d)[0]
    assert row["dirty"] == 0 and row["edit_failed_at"] is None and sticky(env) is None
    assert "want 1" in text_of(env.world.edits[-1][2])


def test_malformed_edit_stops_with_a_reason(env):
    did, recs, rid = posted(env)
    svc = env.service()
    answer(env, svc, ALEX, did, recs[0], "want")
    env.world.edit_error = http_error(discord.HTTPException, 400, "Invalid Form Body")
    asyncio.run(svc.edit_pass())
    row = digest_rows(env.d)[0]
    assert row["dirty"] == 0 and row["error"].startswith("edits stopped: edit rejected")
    assert env.d.conn.execute("SELECT status FROM run_followup WHERE run_id = ?", (rid,)).fetchone()[0] == "edits_stopped"
    env.clock["t"] += 3600
    asyncio.run(svc.edit_pass())
    run_pass(svc)
    assert len(env.world.edits) == 0 and sticky(env) is None        # stopped; no endless alert


def test_edits_give_up_30_days_after_closing(env):
    did, recs, rid = posted(env)
    svc = env.service()
    env.world.edit_error = http_error(discord.Forbidden, 403)
    env.clock["t"] = digest_rows(env.d)[0]["closes_at"] + 31 * 86400
    asyncio.run(svc.edit_pass())                                    # closes, then the closing edit fails
    row = digest_rows(env.d)[0]
    assert row["state"] == "closed" and row["dirty"] == 0 and "gave up" in row["error"]
    assert env.d.conn.execute("SELECT status FROM run_followup WHERE run_id = ?", (rid,)).fetchone()[0] == "edits_stopped"


def test_failed_closing_edit_lands_later(env):
    did, recs, _ = posted(env)
    svc = env.service()
    env.clock["t"] = digest_rows(env.d)[0]["closes_at"] + 1
    env.world.edit_error = http_error(discord.DiscordServerError, 502)
    asyncio.run(svc.edit_pass())
    assert env.world.edits == []
    env.world.edit_error = None
    env.clock["t"] += 61
    asyncio.run(svc.edit_pass())
    view = env.world.edits[-1][2]
    assert not [x for x in view.walk_children() if isinstance(x, discord.ui.Select)] and "Responses closed" in text_of(view)


def test_one_bad_digest_doesnt_stall_the_others(env, monkeypatch):
    did1, _, _ = posted(env)
    did2, recs2 = second_digest(env)
    svc = env.service()
    answer(env, svc, ALEX, did1, posted_recs(env, did1)[0], "want")
    answer(env, svc, ALEX, did2, recs2[0], "want")
    real = svc.content
    monkeypatch.setattr(svc, "content", lambda d: (_ for _ in ()).throw(TypeError("bad row")) if d == did1 else real(d))
    assert asyncio.run(svc.edit_pass()) == 1                         # digest 2 still edited
    assert [r for r in digest_rows(env.d) if r["id"] == did1][0]["edit_failed_at"] is not None


def test_answer_closing_between_check_and_write_isnt_stored(env, monkeypatch):
    did, recs, _ = posted(env)
    svc = env.service()
    real = svc._pick

    def pick_then_close(digest_id, rec_id):
        out = real(digest_id, rec_id)
        env.d.conn.execute("UPDATE digest SET state = 'closed' WHERE id = ?", (digest_id,))   # the loop closes it
        env.d.conn.commit()
        return out
    monkeypatch.setattr(svc, "_pick", pick_then_close)
    i = answer(env, svc, ALEX, did, recs[0], "want")
    assert feedback_rows(env) == [] and "closed on" in i.private[0][0]   # told the truth, counts stay frozen


def test_queued_answer_replays_once_and_respects_closing(env):
    """The DB is busy: the answer is queued (the viewer is confirmed) and lands on replay; a replay
    after closing is skipped, so frozen counts stay frozen."""
    import sqlite3

    did, recs, _ = posted(env)
    svc = env.service()
    holder = sqlite3.connect(env.tmp / "engine.db")
    holder.execute("BEGIN IMMEDIATE")
    from recommender import db as dbmod
    try:
        dbmod.BUSY_TIMEOUT_S, old = 0.1, dbmod.BUSY_TIMEOUT_S
        i = answer(env, svc, ALEX, did, recs[0], "want")
    finally:
        dbmod.BUSY_TIMEOUT_S = old
        holder.rollback()
        holder.close()
    assert i.private and i.private[0][1] is not None                 # confirmed (queued counts as saved)
    assert feedback_rows(env) == [] and svc.store.pending() == 1      # really queued, not written
    svc.store.flush()
    svc.store.flush()                                                # a second replay changes nothing
    assert [r[4] for r in feedback_rows(env)] == ["want"] and svc.content(did).picks[0].counts == {"want": 1}


def test_answer_on_a_posting_digest_is_kept_and_shown_once_adopted(env):
    add_run(env.d)
    env.world.create_then_fail = True                               # the post is live; the row says posting
    run_pass(env.service())
    did = digest_rows(env.d)[0]["id"]
    rec = env.d.conn.execute("SELECT rec_id FROM digest_pick WHERE digest_id = ? ORDER BY position", (did,)).fetchone()[0]
    svc = env.service()
    i = answer(env, svc, ALEX, did, rec, "want")
    assert feedback_rows(env) and i.private[0][1] is not None
    env.clock["t"] += 30
    run_pass(svc)                                                    # adopted
    env.clock["t"] += 61
    asyncio.run(svc.edit_pass())
    assert "want 1" in text_of(env.world.edits[-1][2])


@pytest.mark.parametrize("state", ["failed", "deleted"])
def test_answer_on_a_failed_or_deleted_digest_gets_a_note(env, state):
    did, recs, _ = posted(env)
    env.d.conn.execute("UPDATE digest SET state = ? WHERE id = ?", (state, did))
    env.d.conn.commit()
    i = answer(env, env.service(), ALEX, did, recs[0], "want")
    assert feedback_rows(env) == [] and "isn't active" in i.private[0][0]


def test_closing_check_takes_no_write_lock_when_nothing_is_due(env, monkeypatch):
    posted(env)
    svc = env.service()
    calls = []
    monkeypatch.setattr(svc.store, "write_now", lambda fn, **k: calls.append(fn))
    assert svc._close_due(env.clock["t"]) == 0 and calls == []


def posted_recs(env, did):
    return [r[0] for r in env.d.conn.execute("SELECT rec_id FROM digest_pick WHERE digest_id = ? ORDER BY position", (did,))]


def test_queued_answer_replayed_after_closing_is_skipped(env):
    import sqlite3

    from recommender import db as dbmod
    did, recs, _ = posted(env)
    svc = env.service()
    holder = sqlite3.connect(env.tmp / "engine.db")
    holder.execute("BEGIN IMMEDIATE")
    try:
        dbmod.BUSY_TIMEOUT_S, old = 0.1, dbmod.BUSY_TIMEOUT_S
        answer(env, svc, ALEX, did, recs[0], "want")
    finally:
        dbmod.BUSY_TIMEOUT_S = old
        holder.rollback()
        holder.close()
    assert svc.store.pending() == 1
    env.d.conn.execute("UPDATE digest SET state = 'closed' WHERE id = ?", (did,))     # it closed meanwhile
    env.d.conn.commit()
    svc.store.flush()
    assert feedback_rows(env) == [] and svc.store.pending() == 0      # skipped: the frozen counts hold
    assert svc.late_answers_skipped == 1                              # and counted



def test_stopped_edits_are_terminal_and_reported_once(env):
    report = env.tmp / "reports" / "run.md"
    report.parent.mkdir()
    report.write_text("# Run\n")
    rid = add_run(env.d, report=report)
    run_pass(env.service())
    did = digest_rows(env.d)[0]["id"]
    recs = posted_recs(env, did)
    svc = env.service()
    answer(env, svc, ALEX, did, recs[0], "want")
    env.world.edit_error = http_error(discord.HTTPException, 400, "Invalid Form Body")
    asyncio.run(svc.edit_pass())
    first = tuple(env.d.conn.execute("SELECT status, at FROM run_followup WHERE run_id = ?", (rid,)).fetchone())
    for user in (SAM, KAI):                                         # more answers, more passes
        env.clock["t"] += 120
        answer(env, svc, user, did, recs[0], "seen")
        asyncio.run(svc.edit_pass())
    text = report.read_text()
    assert text.count("Digest edits stopped") == 1 and "stopped: edits stopped" not in text
    assert first[0] == "edits_stopped"
    assert tuple(env.d.conn.execute("SELECT status, at FROM run_followup WHERE run_id = ?", (rid,)).fetchone()) == first
