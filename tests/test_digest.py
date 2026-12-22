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


def test_edits_give_up_after_30_days_of_continuous_failure(env):
    did, recs, rid = posted(env)
    svc = env.service()
    answer(env, svc, ALEX, did, recs[0], "want")
    env.world.edit_error = http_error(discord.Forbidden, 403)
    asyncio.run(svc.edit_pass())                                    # the first failure
    assert digest_rows(env.d)[0]["error"].startswith("edit failed")
    env.clock["t"] += 31 * 86400                                    # still failing a month later
    asyncio.run(svc.edit_pass())
    row = digest_rows(env.d)[0]
    assert row["dirty"] == 0 and "after 30 days of failing" in row["error"]
    assert env.d.conn.execute("SELECT status FROM run_followup WHERE run_id = ?", (rid,)).fetchone()[0] == "edits_stopped"


def test_an_old_digests_status_edit_survives_one_transient_failure(env):
    """Day 120: a removal edit hits one 503. It's retried and lands, not stopped (an old digest's
    status edits have no age limit)."""
    did, recs, _ = posted(env)
    svc = env.service()
    env.clock["t"] += 120 * 86400
    asyncio.run(svc.edit_pass())                                    # closes it
    env.d.conn.execute("UPDATE digest SET dirty = dirty + 1 WHERE id = ?", (did,))   # a status change
    env.d.conn.commit()
    env.world.edit_error = http_error(discord.DiscordServerError, 503)
    env.clock["t"] += 61
    asyncio.run(svc.edit_pass())
    row = digest_rows(env.d)[0]
    assert row["dirty"] > 0 and not row["error"].startswith("edits stopped")
    env.world.edit_error = None
    env.clock["t"] += 61
    assert asyncio.run(svc.edit_pass()) == 1 and digest_rows(env.d)[0]["error"] is None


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


# --- T21: playable status and Watch on Plex --------------------------------------------------------
MACHINE = "ab" * 20


class FakePlex:
    def __init__(self):
        self.library = {"1": [], "2": []}                          # section 1 movies, section 2 tv
        self.calls = []
        self.fail = None

    def identity(self):
        self.calls.append("identity")
        return MACHINE

    def _items(self, section):
        if self.fail:
            raise self.fail
        return [{"ratingKey": rk, "Guid": [{"id": f"tmdb://{tid}"}]} for tid, rk in self.library[section]]

    def recently_added(self, section, size=100):
        self.calls.append(("recent", section))
        return self._items(section)[-size:]

    def existing_keys(self, keys):
        self.calls.append(("keys", tuple(keys)))
        if self.fail:
            raise self.fail
        have = {rk for sec in self.library.values() for _, rk in sec}
        return {k for k in keys if k in have}

    def section_items(self, section):
        self.calls.append(("all", section))
        return self._items(section)


def status_env(env):
    plex = FakePlex()

    def service(**over):
        c = cfg(env.tmp, **over)
        c.plex_sections = {"1": "movies", "2": "tv"}
        return DigestService(db=env.d, store=FeedbackStore(env.d), cfg=c, holder=Holder(env.world),
                             clock=lambda: env.clock["t"], plex=plex)
    return plex, service


def pick_rows(env):
    return [tuple(r) for r in env.d.conn.execute("SELECT rec_id, status, rating_key FROM digest_pick ORDER BY position")]


def tmdb_of(env, rec_id):
    return env.d.conn.execute("SELECT media_type, tmdb_id FROM recommendation WHERE id = ?", (rec_id,)).fetchone()


def test_no_link_before_playable(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    svc = service()
    asyncio.run(svc.status_pass())
    assert [s for _, s, _ in pick_rows(env)] == ["coming"] * 3
    t = text_of(build_digest_view(svc, did))
    assert "Watch on Plex" not in t and t.count("On its way") == 3


def build_digest_view(svc, did):
    from recommender.feedback.digest_render import build_digest
    return build_digest(svc.content(did))


def test_playable_link_within_hour(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    svc = service()
    asyncio.run(svc.status_pass())                                  # the first check: not there yet
    mt, tid = tmdb_of(env, recs[0])
    plex.library["1" if mt == "movie" else "2"].append((tid, "4242"))
    env.clock["t"] += 900                                           # the next 15-minute check
    out = asyncio.run(svc.status_pass())
    assert out["playable"] == 1 and pick_rows(env)[0] == (recs[0], "playable", "4242")
    assert env.d.conn.execute("SELECT dirty FROM digest WHERE id = ?", (did,)).fetchone()[0] > 0
    asyncio.run(svc.edit_pass())                                    # within ~90 s: the edit lands
    t = text_of(env.world.edits[-1][2])
    assert f"[Watch on Plex](https://app.plex.tv/desktop/#!/server/{MACHINE}/details?key=%2Flibrary%2Fmetadata%2F4242)" in t
    assert plex.calls.count("identity") == 1                         # cached in kv after the first time
    asyncio.run(svc.status_pass())
    assert plex.calls.count("identity") == 1


def test_show_matched_in_its_tv_section(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    mt, tid = tmdb_of(env, recs[1])
    assert mt == "tv"
    plex.library["1"].append((tid, "999"))                          # same TMDB id in the movie section: not it
    asyncio.run(service().status_pass())
    assert pick_rows(env)[1][1] == "coming"
    plex.library["2"].append((tid, "777"))
    env.clock["t"] += 900
    asyncio.run(service().status_pass())
    assert pick_rows(env)[1] == (recs[1], "playable", "777")


def test_claim_leaves_out_picks_swapped_in_their_own_run(env):
    """Usage tuning 2b: a pick with no release when added was swapped at once; it was never coming."""
    from recommender.swap import NO_RELEASE_DETAIL
    rid = add_run(env.d, picks=3)
    ids = [r[0] for r in env.d.conn.execute("SELECT id FROM recommendation WHERE run_id = ? ORDER BY id", (rid,))]
    env.d.conn.execute("UPDATE recommendation SET status = 'failed_download' WHERE id IN (?, ?)", (ids[1], ids[2]))
    env.d.conn.execute("INSERT INTO recommendation_event (rec_id, at, status, detail) VALUES (?, 0, 'failed_download', ?)",
                       (ids[1], NO_RELEASE_DETAIL))
    env.d.conn.execute("INSERT INTO recommendation_event (rec_id, at, status, detail) VALUES (?, 0, 'failed_download',"
                       " 'no file after 7 days')", (ids[2],))
    env.d.conn.commit()
    run_pass(env.service())
    picks = env.d.conn.execute("SELECT rec_id, status FROM digest_pick ORDER BY position").fetchall()
    assert [tuple(p) for p in picks] == [(ids[0], "coming"), (ids[2], "not_coming")]


def test_failed_download_not_coming(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    env.d.conn.execute("UPDATE recommendation SET status = 'failed_download' WHERE id = ?", (recs[2],))
    env.d.conn.commit()
    out = asyncio.run(service().status_pass())
    assert out["not_coming"] == 1 and pick_rows(env)[2][1] == "not_coming"
    asyncio.run(service().edit_pass())
    assert "Not coming after all" in text_of(env.world.edits[-1][2])


def test_status_updates_after_close_counts_frozen(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    svc = service()
    answer(env, svc, ALEX, did, recs[0], "want")
    env.clock["t"] = digest_rows(env.d)[0]["closes_at"] + 1
    asyncio.run(svc.edit_pass())                                    # closed, counts frozen at want 1
    answer(env, svc, SAM, did, recs[0], "seen")                       # refused
    mt, tid = tmdb_of(env, recs[0])
    plex.library["1" if mt == "movie" else "2"].append((tid, "55"))
    env.clock["t"] += 900
    asyncio.run(svc.status_pass())
    env.clock["t"] += 61
    asyncio.run(svc.edit_pass())
    t = text_of(env.world.edits[-1][2])
    assert "Watch on Plex" in t and "want 1" in t and "seen" not in t and "Responses closed" in t
    assert digest_rows(env.d)[0]["state"] == "closed"


def test_removed_from_plex_after_two_misses_drops_the_link(env):
    """A playable title's key missing on two passes in a row (one glitch can't do it) → "No longer on
    Plex", and never a broken link."""
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    svc = service()
    mt, tid = tmdb_of(env, recs[0])
    sec = "1" if mt == "movie" else "2"
    plex.library[sec].append((tid, "4242"))
    asyncio.run(svc.status_pass())
    assert pick_rows(env)[0][1] == "playable"
    plex.library[sec] = []                                          # Maintainerr deleted it
    env.clock["t"] += 900
    asyncio.run(svc.status_pass())
    assert pick_rows(env)[0][1] == "playable"                       # first miss: not yet
    plex.library[sec] = [(tid, "4242")]                             # it was a glitch: back
    env.clock["t"] += 900
    asyncio.run(svc.status_pass())
    plex.library[sec] = []
    env.clock["t"] += 900
    asyncio.run(svc.status_pass())
    assert pick_rows(env)[0][1] == "playable"                       # the miss counter was reset
    env.clock["t"] += 900
    out = asyncio.run(svc.status_pass())
    assert out["removed"] == 1 and pick_rows(env)[0][1] == "removed"
    asyncio.run(svc.edit_pass())
    t = text_of(env.world.edits[-1][2])
    assert "No longer on Plex" in t and "Watch on Plex" not in t


def test_playable_links_checked_with_no_time_limit(env):
    """Unwatched picks are deleted around day 60: a link months old must not stay broken."""
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    mt, tid = tmdb_of(env, recs[0])
    sec = "1" if mt == "movie" else "2"
    plex.library[sec].append((tid, "4242"))
    asyncio.run(service().status_pass())
    env.clock["t"] += 120 * 86400                                   # four months later
    plex.library[sec] = []
    asyncio.run(service().status_pass())
    env.clock["t"] += 900
    asyncio.run(service().status_pass())
    assert pick_rows(env)[0][1] == "removed"


def test_failed_download_at_a_realistic_age_still_shows_not_coming(env):
    """lifecycle marks failed_download after the 30-day grace period, on a weekly run (day ~35)."""
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    env.clock["t"] += 35 * 86400
    env.d.conn.execute("UPDATE recommendation SET status = 'failed_download' WHERE id = ?", (recs[2],))
    env.d.conn.commit()
    asyncio.run(service().status_pass())
    assert pick_rows(env)[2][1] == "not_coming"


def test_not_coming_turns_playable_when_a_late_download_lands(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    env.d.conn.execute("UPDATE recommendation SET status = 'failed_download' WHERE id = ?", (recs[0],))
    env.d.conn.commit()
    asyncio.run(service().status_pass())
    assert pick_rows(env)[0][1] == "not_coming"
    mt, tid = tmdb_of(env, recs[0])
    plex.library["1" if mt == "movie" else "2"].append((tid, "77"))
    env.clock["t"] += 900
    asyncio.run(service().status_pass())
    assert pick_rows(env)[0] == (recs[0], "playable", "77")


def test_quiet_pass_writes_nothing(env, monkeypatch):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    svc = service()
    asyncio.run(svc.status_pass())                                  # the daily full pass (writes its stamp)
    calls = []
    monkeypatch.setattr(svc.store, "write_now", lambda fn, **k: calls.append(fn))
    env.clock["t"] += 900
    asyncio.run(svc.status_pass())
    assert calls == []


def test_listing_without_guids_removes_nothing(env):
    """Plex ignoring includeGuids (or a migration) must not mark playable titles removed: they're
    checked by ratingKey, which doesn't depend on Guids."""
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    mt, tid = tmdb_of(env, recs[0])
    sec = "1" if mt == "movie" else "2"
    plex.library[sec].append((tid, "4242"))
    asyncio.run(service().status_pass())
    real = plex._items
    plex._items = lambda section: [{"ratingKey": rk} for _, rk in plex.library[section]]   # no Guids
    for _ in range(3):
        env.clock["t"] += 86400
        asyncio.run(service().status_pass())
    plex._items = real
    assert pick_rows(env)[0] == (recs[0], "playable", "4242")


def test_changed_machine_id_updates_every_link(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    svc = service()
    mt, tid = tmdb_of(env, recs[0])
    plex.library["1" if mt == "movie" else "2"].append((tid, "4242"))
    asyncio.run(svc.status_pass())
    asyncio.run(svc.edit_pass())
    new = "cd" * 20
    plex.identity = lambda: new                                     # Plex reinstalled
    env.clock["t"] += 86400                                         # the daily refresh
    asyncio.run(svc.status_pass())
    env.clock["t"] += 61
    asyncio.run(svc.edit_pass())
    assert f"/server/{new}/" in text_of(env.world.edits[-1][2])


def test_duplicate_tmdb_ids_keep_the_newest_item(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    mt, tid = tmdb_of(env, recs[0])
    sec = "1" if mt == "movie" else "2"
    plex._items = lambda section: ([{"ratingKey": "old", "addedAt": 100, "Guid": [{"id": f"tmdb://{tid}"}]},
                                    {"ratingKey": "new", "addedAt": 200, "Guid": [{"id": f"tmdb://{tid}"}]}]
                                   if section == sec else [])
    plex.existing_keys = lambda keys: set(keys)
    asyncio.run(service().status_pass())
    assert pick_rows(env)[0] == (recs[0], "playable", "new")


def test_re_added_title_follows_its_new_rating_key(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    mt, tid = tmdb_of(env, recs[0])
    sec = "1" if mt == "movie" else "2"
    plex.library[sec].append((tid, "100"))
    asyncio.run(service().status_pass())
    plex.library[sec] = [(tid, "200")]
    env.clock["t"] += 900
    asyncio.run(service().status_pass())
    assert pick_rows(env)[0] == (recs[0], "playable", "200")


def test_unsettled_picks_followed_only_while_they_can_change(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    svc = service()
    env.clock["t"] += svc.follow_s() + 86400                        # past the grace period and closing
    mt, tid = tmdb_of(env, recs[0])
    plex.library["1" if mt == "movie" else "2"].append((tid, "1"))
    asyncio.run(svc.status_pass())
    assert pick_rows(env)[0][1] == "coming" and plex.calls == []     # not even asked
    assert svc.follow_s() >= (30 + 14) * 86400                       # covers the 30-day grace + a weekly run


def test_plex_down_raises_for_the_loop_and_changes_nothing(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    plex.fail = ConnectionError("plex down")
    with pytest.raises(ConnectionError):
        asyncio.run(service().status_pass())                       # the supervisor logs it; LOOP_MAX_AGE alerts
    assert [s for _, s, _ in pick_rows(env)] == ["coming"] * 3


def test_plex_client_listing_calls():
    import httpx

    from recommender.clients.plex import Plex
    seen = []

    def handler(req):
        seen.append((req.url.path, dict(req.url.params)))
        if req.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": MACHINE}})
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [{"ratingKey": "1"}]}})
    p = Plex("http://plex", "tok", transport=httpx.MockTransport(handler), retries=0)
    assert p.identity() == MACHINE
    assert p.recently_added("2") == [{"ratingKey": "1"}]
    path, params = seen[-1]
    assert path == "/library/sections/2/all" and params["sort"] == "addedAt:desc" and params["includeGuids"] == "1"
    assert params["X-Plex-Container-Size"] == "100" and params["X-Plex-Container-Start"] == "0"


def test_console_wires_the_status_loop(tmp_path):
    from recommender.config import ConsoleSecrets
    from recommender.console import main
    secrets = ConsoleSecrets.model_validate({"seerr_api_key": "x", "tautulli_api_key": "x", "plex_token": "x",
                                            "tmdb_api_key": "x", "discord_bot_token": "t"})
    app, supervisor, _ = main.build(cfg(tmp_path), secrets, DB(tmp_path / "engine.db"))
    assert "digest_status" in supervisor.states() and app.state.digests.plex is not None


def test_anime_show_matched_in_anime_section_and_other_roles_ignored(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    mt, tid = tmdb_of(env, recs[1])
    assert mt == "tv"
    plex.library["3"] = [(tid, "31")]
    plex.library["4"] = [(tid, "41")]
    svc = service()
    svc.cfg.plex_sections = {"1": "movies", "3": "anime", "4": "music"}
    asyncio.run(svc.status_pass())
    assert pick_rows(env)[1] == (recs[1], "playable", "31")
    assert ("all", "4") not in plex.calls and ("recent", "4") not in plex.calls     # not a movie or show library


def test_anime_movie_role_matches_movies(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    mt, tid = tmdb_of(env, recs[0])
    svc = service()
    svc.cfg.plex_sections = {"5": "anime_movies", "2": "tv"}
    plex.library["5"] = [(tid, "51")]
    asyncio.run(svc.status_pass())
    expect = "playable" if mt == "movie" else "coming"
    assert pick_rows(env)[0][1] == expect


def test_no_open_picks_no_plex_calls(env):
    plex, service = status_env(env)
    out = asyncio.run(service().status_pass())
    assert out == {"playable": 0, "not_coming": 0, "removed": 0} and plex.calls == []


def test_full_listing_timestamp_advances_only_after_a_good_full_pass(env):
    from recommender.feedback.digest import FULL_CHECK_KEY
    from recommender.feedback.store import kv_get
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    plex.fail = ConnectionError("down")
    with pytest.raises(ConnectionError):
        asyncio.run(service().status_pass())
    assert kv_get(env.d.conn, FULL_CHECK_KEY) is None               # a failed full pass is retried next time
    plex.fail = None
    asyncio.run(service().status_pass())
    first = kv_get(env.d.conn, FULL_CHECK_KEY)
    assert first is not None
    env.clock["t"] += 900
    asyncio.run(service().status_pass())                            # a recent-only pass leaves it alone
    assert kv_get(env.d.conn, FULL_CHECK_KEY) == first
    assert plex.calls.count(("all", "1")) == 2   # failed + good full; none after


def test_playable_stays_playable_when_rec_later_fails_download(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    mt, tid = tmdb_of(env, recs[0])
    plex.library["1" if mt == "movie" else "2"].append((tid, "9"))
    asyncio.run(service().status_pass())
    env.d.conn.execute("UPDATE recommendation SET status = 'failed_download' WHERE id = ?", (recs[0],))
    env.d.conn.commit()
    env.clock["t"] += 900
    asyncio.run(service().status_pass())
    assert pick_rows(env)[0] == (recs[0], "playable", "9")          # it is on Plex: the link stays


def test_removed_pick_turns_playable_when_it_returns(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    mt, tid = tmdb_of(env, recs[0])
    sec = "1" if mt == "movie" else "2"
    plex.library[sec].append((tid, "9"))
    asyncio.run(service().status_pass())
    plex.library[sec] = []
    for _ in range(2):
        env.clock["t"] += 900
        asyncio.run(service().status_pass())
    assert pick_rows(env)[0][1] == "removed"
    plex.library[sec] = [(tid, "10")]                               # re-requested and back
    env.clock["t"] += 900
    asyncio.run(service().status_pass())
    assert pick_rows(env)[0] == (recs[0], "playable", "10")


def test_malformed_machine_id_drops_the_link(env):
    from recommender.feedback.store import kv_set
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    mt, tid = tmdb_of(env, recs[0])
    plex.library["1" if mt == "movie" else "2"].append((tid, "9"))
    kv_set(env.d.conn, "plex_machine_id", "not a machine id\"](http://evil)")
    kv_set(env.d.conn, "digest_status_full_at", str(env.clock["t"]))   # no daily refresh due today
    env.d.conn.commit()
    svc = service()
    asyncio.run(svc.status_pass())
    t = text_of(build_digest_view(svc, did))
    assert "Watch on Plex" not in t and "evil" not in t


def test_two_digests_sharing_a_title_both_update(env):
    did, recs, _ = posted(env)
    first = pick_rows(env)
    rid2 = add_run(env.d, picks=0, finished=MON + 700)
    cols = [r[1] for r in env.d.conn.execute("PRAGMA table_info(digest)") if r[1] not in ("id", "run_id")]
    env.d.conn.execute(f"INSERT INTO digest (run_id, {', '.join(cols)}) SELECT ?, {', '.join(cols)} FROM digest WHERE id = ?", (rid2, did))
    new = env.d.conn.execute("SELECT MAX(id) FROM digest").fetchone()[0]
    env.d.conn.execute("INSERT INTO digest_pick (digest_id, rec_id, position, reason, status) "
                       "SELECT ?, rec_id, position, reason, 'coming' FROM digest_pick WHERE digest_id = ?", (new, did))
    env.d.conn.commit()
    plex, service = status_env(env)
    mt, tid = tmdb_of(env, recs[0])
    plex.library["1" if mt == "movie" else "2"].append((tid, "8"))
    asyncio.run(service().status_pass())
    n = env.d.conn.execute("SELECT COUNT(*) FROM digest_pick WHERE rec_id = ? AND status = 'playable'", (recs[0],)).fetchone()[0]
    assert n == 2 and first



def test_existing_keys_client_call():
    import httpx

    from recommender.clients.plex import Plex
    seen = []

    def handler(req):
        seen.append(req.url.path)
        if req.url.path.endswith("/404only"):
            return httpx.Response(404)
        keys = req.url.path.rsplit("/", 1)[-1].split(",")
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [{"ratingKey": k} for k in keys if k != "2"]}})
    p = Plex("http://plex", "tok", transport=httpx.MockTransport(handler), retries=0)
    assert p.existing_keys(["1", "2", "3", "x", "1"]) == {"1", "3"}  # non-digit keys dropped, deduplicated
    assert seen == ["/library/metadata/1,2,3"]
    assert p.existing_keys([str(i) for i in range(250)], chunk=100) == {str(i) for i in range(250)} - {"2"}



def test_whole_chunk_404_checks_keys_one_by_one():
    """If Plex 404s a whole batch because one key is gone, only that key is reported missing."""
    import httpx

    from recommender.clients.plex import Plex
    present = {"1", "3", "4"}
    calls = []

    def handler(req):
        keys = req.url.path.rsplit("/", 1)[-1].split(",")
        calls.append(keys)
        if not set(keys) <= present:
            return httpx.Response(404)
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [{"ratingKey": k} for k in keys]}})
    p = Plex("http://plex", "tok", transport=httpx.MockTransport(handler), retries=0)
    assert p.existing_keys(["1", "2", "3", "4"]) == {"1", "3", "4"}
    assert calls[0] == ["1", "2", "3", "4"] and calls[1:] == [["1"], ["2"], ["3"], ["4"]]


def _all_playable(env, plex, service, recs):
    for r in recs:
        mt, tid = tmdb_of(env, r)
        plex.library["1" if mt == "movie" else "2"].append((tid, f"k{r}"))
    asyncio.run(service().status_pass())
    assert [s for _, s, _ in pick_rows(env)] == ["playable"] * len(recs)


def test_mass_miss_shorter_than_a_day_removes_nothing(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    _all_playable(env, plex, service, recs)
    saved = {k: list(v) for k, v in plex.library.items()}
    plex.library = {"1": [], "2": []}                               # everything "vanishes" (a Plex failure)
    for _ in range(8):                                              # two hours of passes
        env.clock["t"] += 900
        asyncio.run(service().status_pass())
    assert [s for _, s, _ in pick_rows(env)] == ["playable"] * 3
    plex.library = saved                                            # back
    env.clock["t"] += 900
    asyncio.run(service().status_pass())
    assert all(r[0] is None for r in env.d.conn.execute("SELECT missing_since FROM digest_pick"))
    assert [s for _, s, _ in pick_rows(env)] == ["playable"] * 3


def test_mass_deletion_clears_within_a_day(env):
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    svc = service()
    _all_playable(env, plex, service, recs)
    asyncio.run(svc.edit_pass())
    plex.library = {"1": [], "2": []}                               # the owner deleted them all
    env.clock["t"] += 900
    asyncio.run(svc.status_pass())
    env.clock["t"] += 12 * 3600
    asyncio.run(svc.status_pass())
    assert [s for _, s, _ in pick_rows(env)] == ["playable"] * 3      # held: under a day
    env.clock["t"] += 12 * 3600 + 60
    out = asyncio.run(svc.status_pass())
    assert out["removed"] == 3 and [s for _, s, _ in pick_rows(env)] == ["removed"] * 3
    env.clock["t"] += 61
    asyncio.run(svc.edit_pass())
    t = text_of(env.world.edits[-1][2])
    assert t.count("No longer on Plex") == 3 and "Watch on Plex" not in t


def test_changed_machine_id_survives_a_failed_listing(env):
    """The new id and the re-edit marks are written together: a listing failing after the identity
    read leaves both for the next pass."""
    did, recs, _ = posted(env)
    plex, service = status_env(env)
    svc = service()
    mt, tid = tmdb_of(env, recs[0])
    plex.library["1" if mt == "movie" else "2"].append((tid, "4242"))
    asyncio.run(svc.status_pass())
    asyncio.run(svc.edit_pass())
    new = "cd" * 20
    plex.identity = lambda: new
    env.clock["t"] += 86400
    plex.fail = ConnectionError("rescanning")
    with pytest.raises(ConnectionError):
        asyncio.run(svc.status_pass())
    assert env.d.conn.execute("SELECT value FROM kv WHERE key = 'plex_machine_id'").fetchone()[0] == MACHINE
    plex.fail = None
    env.clock["t"] += 900
    asyncio.run(svc.status_pass())
    env.clock["t"] += 61
    asyncio.run(svc.edit_pass())
    assert f"/server/{new}/" in text_of(env.world.edits[-1][2])
