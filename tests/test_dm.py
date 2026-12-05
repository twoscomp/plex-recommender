"""Post-watch DMs (T8): sending, claims, answers, Stop/Not me, expiry. Discord and TMDB are fakes."""

import asyncio
import datetime as dt
import sqlite3
from types import SimpleNamespace

import discord
import pytest

from recommender import db as dbmod
from recommender.config import Config
from recommender.console.bot import BotState, DmButton
from recommender.db import DB
from recommender.feedback import dm as dmmod
from recommender.feedback import identity
from recommender.feedback.dm import Content, DmService, build_view, prompt_text
from recommender.feedback.schedule import TZ
from recommender.feedback.store import FeedbackStore

NOON = dt.datetime(2026, 12, 2, 12, 0, tzinfo=TZ).timestamp()     # Wednesday, outside quiet hours
ALEX, SAM = "111111111111111111", "222222222222222222"


# --- fakes --------------------------------------------------------------------------------------------
def http_error(cls, status, code=0, msg="error"):
    return cls(SimpleNamespace(status=status, reason=msg), {"code": code, "message": msg})


class FakeChannel:
    def __init__(self, world, cid):
        self.world, self.id = world, cid

    async def send(self, view=None, allowed_mentions=None):
        if self.world.send_error:
            raise self.world.send_error
        self.world.sent.append(SimpleNamespace(channel=self.id, view=view, allowed_mentions=allowed_mentions))
        return SimpleNamespace(id=1000 + len(self.world.sent), channel=self)


class FakeUser:
    def __init__(self, world, uid):
        self.world, self.id = world, uid

    async def create_dm(self):
        return FakeChannel(self.world, 500 + self.id % 100)


class FakeClient:
    def __init__(self, world):
        self.world = world

    async def fetch_user(self, uid):
        if self.world.fetch_error:
            raise self.world.fetch_error
        return FakeUser(self.world, uid)

    def get_partial_messageable(self, cid):
        world = self.world

        class PM:
            def get_partial_message(self, mid):
                class M:
                    async def edit(self, view=None):
                        world.edits.append((cid, mid, view))
                return M()
        return PM()


class FakeHolder:
    def __init__(self, world):
        self.world, self.handlers, self.state = world, {}, BotState(enabled=True)

    def ready_client(self):
        return FakeClient(self.world) if self.world.ready else None


class FakeTmdb:
    def __init__(self):
        self.calls, self.fail = [], False

    def details(self, media_type, tmdb_id):
        if self.fail:
            raise RuntimeError("tmdb down")
        self.calls.append((media_type, tmdb_id))
        return {"title" if media_type == "movie" else "name": f"Title {tmdb_id}", "poster_path": f"/p{tmdb_id}.jpg"}


class Interaction:
    def __init__(self, user_id):
        self.user = SimpleNamespace(id=int(user_id))
        self.deferred, self.messages, self.edits, self.followups = False, [], [], []
        outer = self

        class Resp:
            async def defer(self, ephemeral=False, thinking=False):
                outer.deferred = True

            async def send_message(self, content, ephemeral=False):
                outer.messages.append((content, ephemeral))

            def is_done(self):
                return outer.deferred

        class Follow:
            async def send(self, content, ephemeral=False):
                outer.followups.append((content, ephemeral))

        self.response, self.followup = Resp(), Follow()

    async def edit_original_response(self, view=None):
        self.edits.append(view)


class World:
    def __init__(self, tmp_path, enabled=True, allowlist=(), kids=frozenset()):
        self.db = DB(tmp_path / "engine.db")
        self.store = FeedbackStore(self.db)
        self.sent, self.edits = [], []
        self.ready, self.send_error, self.fetch_error = True, None, None
        self.now = NOON
        self.kids = kids
        self.cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                          "discord": {"dm_enabled": enabled, "dm_allowlist": list(allowlist)}})
        self.tmdb = FakeTmdb()
        self.holder = FakeHolder(self)
        self.svc = DmService(db=self.db, store=self.store, cfg=self.cfg, holder=self.holder, tmdb=self.tmdb,
                             kids=lambda: self.kids, clock=lambda: self.now)
        self.db.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES"
                             " (7, 'alex', ?, 'seerr'), (8, 'sam', ?, 'seerr')", (ALEX, SAM))
        self.db.conn.commit()

    def finish(self, user=7, tmdb=100, mt="movie", season=0, ago=3600, rec=None):
        self.db.conn.execute("INSERT INTO watch_event (plex_user_id, media_type, tmdb_id, season, finished_at, rec_id,"
                             " kids, state) VALUES (?, ?, ?, ?, ?, ?, 0, 'new')",
                             (user, mt, tmdb, season, self.now - ago, rec))
        self.db.conn.commit()

    def run(self, coro):
        return asyncio.run(coro)

    def prompts(self):
        return [dict(r) for r in self.db.conn.execute("SELECT * FROM prompt ORDER BY id")]

    def state(self, user=7, tmdb=100):
        return self.db.conn.execute("SELECT state FROM watch_event WHERE plex_user_id = ? AND tmdb_id = ?",
                                    (user, tmdb)).fetchone()[0]


def _labels(view):
    return [i.item.label for i in view.walk_children() if isinstance(i, DmButton)]


def _text(view):
    return "\n".join(i.content for i in view.walk_children() if isinstance(i, discord.ui.TextDisplay))


# --- layout -------------------------------------------------------------------------------------------
def test_layout_9_components_poster_and_pick_note():
    c = Content(prompt_id=5, title="The Capture", media_type="tv", season=1, is_pick=True, plex_name="alex",
                first_contact=True, poster_url="https://image.tmdb.org/t/p/w342/x.jpg")
    v = build_view(c)
    assert v.total_children_count == 9                       # section 3 + row with 5 buttons 6
    assert "You finished *The Capture* S1 on twosclub. How was it? (a twosclub Collection pick)" in _text(v)
    assert any(isinstance(i, discord.ui.Thumbnail) for i in v.walk_children())
    assert _labels(v) == ["Loved it", "It was OK", "Not for me", "Stop these", "Not me"]
    c2 = Content(prompt_id=5, title="Movie", media_type="movie", season=0, is_pick=False, plex_name="alex",
                 first_contact=False, poster_url=None)
    v2 = build_view(c2)
    assert v2.total_children_count == 6 and "S0" not in _text(v2) and "pick" not in _text(v2)
    assert all(len(i.item.custom_id) <= 100 for i in v.walk_children() if isinstance(i, DmButton))


def test_first_contact_names_account_and_not_me(tmp_path):
    w = World(tmp_path)
    w.finish()
    rep = w.run(w.svc.send_pass())
    assert rep.sent == 1
    view = w.sent[0].view
    assert "**alex**" in _text(view) and "twosclub server's recommender" in _text(view)
    assert "Not me" in _labels(view)
    assert w.prompts()[0]["status"] == "sent" and w.prompts()[0]["first_contact"] == 1
    assert w.state() == "prompted"
    w.now += 2 * 86400                                        # a later finish: not first contact any more
    w.finish(tmdb=101)
    w.run(w.svc.send_pass())
    assert "Not me" not in _labels(w.sent[1].view) and "**alex**" not in _text(w.sent[1].view)


def test_mentions_escaped_and_allowed_mentions_none(tmp_path):
    c = Content(prompt_id=1, title="@everyone *bold* <@1>", media_type="movie", season=0, is_pick=False,
                plex_name="_x_", first_contact=True)
    t = prompt_text(c)
    assert "@everyone" not in t.replace("@​everyone", "") and "\\*bold\\*" in t and "\\_x\\_" in t
    w = World(tmp_path)
    w.finish()
    w.run(w.svc.send_pass())
    m = w.sent[0].allowed_mentions
    assert (m.everyone, m.users, m.roles) == (False, False, False)


# --- gating -------------------------------------------------------------------------------------------
def test_dm_disabled_flag_sends_nothing(tmp_path):
    w = World(tmp_path, enabled=False)
    w.finish()
    rep = w.run(w.svc.send_pass())
    assert rep.decided == 0 and w.sent == [] and w.state() == "new" and w.prompts() == []


def test_allowlist_limits_recipients(tmp_path):
    w = World(tmp_path, allowlist=[8])
    w.finish(user=7, tmdb=100)
    w.finish(user=8, tmdb=200)
    w.run(w.svc.send_pass())
    assert [p["discord_user_id"] for p in w.prompts()] == [SAM]
    assert w.state(7, 100) == "new"                           # waits: not allowlisted


def test_not_ready_client_decides_nothing(tmp_path):
    w = World(tmp_path)
    w.ready = False
    w.finish()
    w.finish(user=7, tmdb=101, ago=7200)
    w.run(w.svc.send_pass())
    assert w.prompts() == [] and w.state(7, 100) == "new" and w.state(7, 101) == "new"   # nothing dropped either


def test_held_link_excluded(tmp_path):
    w = World(tmp_path)
    w.db.conn.execute("UPDATE identity SET flagged = ? WHERE plex_user_id = 7", (identity.HELD,))
    w.db.conn.commit()
    w.finish()
    w.run(w.svc.send_pass())
    assert w.sent == [] and w.state() == "new"


def test_kids_in_memory_check_skips(tmp_path):
    w = World(tmp_path, kids={("movie", 100)})
    w.finish()
    rep = w.run(w.svc.send_pass())
    assert w.sent == [] and rep.skipped == 1 and w.state() == "ineligible"


# --- claims and delivery --------------------------------------------------------------------------
def test_forbidden_marks_undeliverable_no_retry(tmp_path):
    w = World(tmp_path)
    w.send_error = http_error(discord.Forbidden, 403, 50007, "Cannot send messages to this user")
    w.finish()
    rep = w.run(w.svc.send_pass())
    assert rep.undeliverable == 1 and w.prompts()[0]["status"] == "undeliverable" and w.state() == "prompted"
    w.send_error = None
    w.run(w.svc.send_pass())
    assert w.sent == [] and len(w.prompts()) == 1                # never retried


def test_unknown_send_outcome_stays_counted(tmp_path):
    w = World(tmp_path)
    w.send_error = http_error(discord.HTTPException, 500, 0, "server error")
    w.finish()
    rep = w.run(w.svc.send_pass())
    assert rep.unknown == 1 and w.prompts()[0]["status"] == "sending"
    w.send_error = None
    w.now += 3600
    w.finish(tmdb=101, ago=600)
    w.db.conn.execute("INSERT INTO prompt (plex_user_id, discord_user_id, media_type, tmdb_id, season, status, sent_at)"
                      " VALUES (7, ?, 'movie', 999, 0, 'sent', ?)", (ALEX, w.now - 86400))
    w.db.conn.commit()
    w.run(w.svc.send_pass())                                      # sending + sent = 2 in 7 days: capped
    assert w.sent == [] and w.state(7, 101) == "dropped"


def test_reverted_claim_reclaimed_by_upsert(tmp_path):
    w = World(tmp_path)
    w.fetch_error = ConnectionError("gateway blip")
    w.finish()
    with pytest.raises(RuntimeError, match="failed to prepare or open"):   # the only send failed: visible
        w.run(w.svc.send_pass())
    assert w.prompts()[0]["status"] == "dropped" and w.state() == "new"
    first_id = w.prompts()[0]["id"]
    w.fetch_error = None
    w.run(w.svc.send_pass())
    assert len(w.prompts()) == 1 and w.prompts()[0]["id"] == first_id and w.prompts()[0]["status"] == "sent"


def test_unknown_user_is_undeliverable(tmp_path):
    w = World(tmp_path)
    w.fetch_error = http_error(discord.NotFound, 404, 10013, "Unknown User")
    w.finish()
    w.run(w.svc.send_pass())
    assert w.prompts()[0]["status"] == "undeliverable"


def test_claim_recounts_so_a_second_decider_cant_exceed_the_cap(tmp_path):
    w = World(tmp_path)
    w.finish()
    for tmdb in (900, 901):                                      # another decider sent 2 meanwhile
        w.db.conn.execute("INSERT INTO prompt (plex_user_id, discord_user_id, media_type, tmdb_id, season, status,"
                          " due_at) VALUES (7, ?, 'movie', ?, 0, 'sending', ?)", (ALEX, tmdb, w.now - 60))
    w.db.conn.commit()
    ev = dmmod.Event(7, "movie", 100, 0, w.now - 3600)
    assert w.store.write_now(lambda c: w.svc._claim(c, ev, ALEX, w.now)) is None
    assert w.state() == "dropped"


def test_claim_is_compare_and_set(tmp_path):
    w = World(tmp_path)
    w.finish()
    ev = dmmod.Event(7, "movie", 100, 0, w.now - 3600)
    assert w.store.write_now(lambda c: w.svc._claim(c, ev, ALEX, w.now)) is not None
    assert w.store.write_now(lambda c: w.svc._claim(c, ev, ALEX, w.now)) is None   # already claimed


def test_tmdb_failure_claims_nothing(tmp_path):
    w = World(tmp_path)
    w.tmdb.fail = True
    w.finish()
    with pytest.raises(RuntimeError, match="failed to prepare or open"):
        w.run(w.svc.send_pass())
    assert w.prompts() == [] and w.state() == "new"


def test_drops_are_written(tmp_path):
    w = World(tmp_path)
    w.finish(tmdb=100, ago=3600)
    w.finish(tmdb=101, ago=7200)                                  # loses to the more recent one
    w.finish(tmdb=102, ago=30 * 3600)                             # too old
    rep = w.run(w.svc.send_pass())
    assert rep.sent == 1 and w.state(7, 101) == "dropped" and w.state(7, 102) == "dropped"
    assert rep.drops == {"lower_priority": 1, "too_old": 1}


# --- answers ------------------------------------------------------------------------------------------
def _sent_prompt(w):
    w.finish()
    w.run(w.svc.send_pass())
    return w.prompts()[0]["id"]


def test_change_within_7_days_then_expired(tmp_path):
    w = World(tmp_path)
    pid = _sent_prompt(w)
    for answer in ("loved", "ok"):
        it = Interaction(ALEX)
        w.run(w.svc.handle(it, f"{pid}:{answer}"))
        assert it.deferred and "Your answer" in _text(it.edits[-1])
    rows = [tuple(r) for r in w.db.conn.execute("SELECT source, ref_id, answer FROM feedback")]
    assert rows == [("dm", pid, "ok")]                          # the latest replaced the first
    w.now += 7 * 86400 + 60
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, f"{pid}:not_for_me"))
    assert "Answers have closed" in _text(it.edits[-1]) and _labels(it.edits[-1]) == []
    assert [tuple(r) for r in w.db.conn.execute("SELECT answer FROM feedback")] == [("ok",)]
    assert w.run(w.svc.expire_pass()) == 1
    assert w.prompts()[0]["status"] == "expired" and len(w.edits) == 1 and _labels(w.edits[0][2]) == []


def test_answer_saved_while_db_busy_is_queued(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_S", 0.2)
    w = World(tmp_path)
    pid = _sent_prompt(w)
    other = sqlite3.connect(w.db.path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        it = Interaction(ALEX)
        w.run(w.svc.handle(it, f"{pid}:loved"))
        assert "Your answer" in _text(it.edits[-1]) and w.store.pending() == 1   # saved for the viewer
    finally:
        other.execute("COMMIT")
    w.store.flush()
    assert [tuple(r) for r in w.db.conn.execute("SELECT answer FROM feedback")] == [("loved",)]


def test_stop_immediate_and_reenable(tmp_path):
    w = World(tmp_path)
    pid = _sent_prompt(w)
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, f"{pid}:stop"))
    assert _labels(it.edits[-1]) == ["Turn DMs back on"] and "no more of these" in _text(it.edits[-1])
    assert w.db.conn.execute("SELECT reason FROM discord_optout WHERE discord_user_id = ?", (ALEX,)).fetchone()[0] == "stop"
    w.now += 3 * 86400
    w.finish(tmdb=101, ago=600)
    rep = w.run(w.svc.send_pass())
    assert rep.drops == {"opted_out": 1} and len(w.sent) == 1     # takes effect at once
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, f"{pid}:resume"))
    assert "back on" in _text(it.edits[-1])
    assert w.db.conn.execute("SELECT COUNT(*) FROM discord_optout").fetchone()[0] == 0
    kinds = [r[0] for r in w.db.conn.execute("SELECT kind FROM dm_event ORDER BY id")]
    assert kinds == ["stop", "resume"]


def test_not_me_optout_and_flag(tmp_path):
    w = World(tmp_path)
    w.db.conn.execute("UPDATE identity SET flagged = 'seerr: something' WHERE plex_user_id = 7")
    w.db.conn.commit()
    pid = _sent_prompt(w)
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, f"{pid}:not_me"))
    assert _labels(it.edits[-1]) == [] and "server owner" in _text(it.edits[-1])
    assert w.db.conn.execute("SELECT reason FROM discord_optout").fetchone()[0] == "not_me"
    flagged = w.db.conn.execute("SELECT flagged FROM identity WHERE plex_user_id = 7").fetchone()[0]
    assert identity.has_flag(flagged, "not_me") and identity.has_flag(flagged, "seerr: something")
    w.run(w.svc.handle(Interaction(ALEX), f"{pid}:resume"))          # can't undo a "Not me"
    w.run(w.svc.handle(Interaction(ALEX), f"{pid}:stop"))            # nor downgrade it to a stop
    assert w.db.conn.execute("SELECT reason FROM discord_optout").fetchone()[0] == "not_me"


def test_stop_under_held_lock_reported_unsaved_never_split(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_S", 0.2)
    w = World(tmp_path)
    pid = _sent_prompt(w)
    other = sqlite3.connect(w.db.path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        it = Interaction(ALEX)
        w.run(w.svc.handle(it, f"{pid}:stop"))
    finally:
        other.execute("COMMIT")
    assert it.followups == [(dmmod.UNSAVED, True)] and it.edits == []        # not confirmed
    assert w.db.conn.execute("SELECT COUNT(*) FROM discord_optout").fetchone()[0] == 0
    assert w.db.conn.execute("SELECT COUNT(*) FROM dm_event").fetchone()[0] == 0   # not split either


def test_handler_rejects_other_users_and_unknown_actions(tmp_path):
    w = World(tmp_path)
    pid = _sent_prompt(w)
    it = Interaction(SAM)
    w.run(w.svc.handle(it, f"{pid}:loved"))
    assert it.deferred and it.followups == [(dmmod.NOT_YOURS, True)] and it.edits == []
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, f"{pid}:explode"))
    assert it.followups and it.followups[0][1] is True
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, "999:loved"))
    assert it.followups == [(dmmod.NOT_YOURS, True)]


def test_console_wires_dm_handler_and_loops(tmp_path):
    from recommender.config import ConsoleSecrets
    from recommender.console.main import build
    cfg = Config.model_validate({"data_dir": str(tmp_path),
                                 "urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    app, sup, _h = build(cfg, ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="t", plex_token="t",
                                             seerr_api_key="t", discord_bot_token="tok"))
    assert app.state.bot.handlers["dm"] == app.state.dms.handle
    assert sup.states()["dm_send"].every == 60 and sup.states()["dm_expire"].every == 3600
    app2, sup2, _ = build(cfg, ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="t", plex_token="t",
                                              seerr_api_key="t"))
    assert "dm_send" not in sup2.states()                          # no bot token: no DMs at all


def test_answer_saved_even_when_tmdb_is_down(tmp_path):
    w = World(tmp_path)
    pid = _sent_prompt(w)
    w.tmdb.fail = True
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, f"{pid}:loved"))
    assert [tuple(r) for r in w.db.conn.execute("SELECT answer FROM feedback")] == [("loved",)]
    assert it.edits == [] and it.followups and "Your answer: Loved it" in it.followups[0][0]


def test_dm_sender_silence_alerts():
    from recommender.console.health import LOOP_MAX_AGE
    assert LOOP_MAX_AGE["dm_send"] == 30 * 60


# --- extra probes (tester pass on T8) ---------------------------------------------------------------
def test_quiet_hours_send_nothing_and_drop_nothing(tmp_path):
    w = World(tmp_path)
    w.now = dt.datetime(2026, 12, 2, 23, 0, tzinfo=TZ).timestamp()
    w.finish(ago=1800)
    rep = w.run(w.svc.send_pass())
    assert w.sent == [] and w.prompts() == [] and w.state() == "new" and not rep.drops
    w.now = dt.datetime(2026, 12, 3, 10, 0, tzinfo=TZ).timestamp()      # morning: goes out
    w.run(w.svc.send_pass())
    assert len(w.sent) == 1


def test_second_pass_after_success_sends_no_duplicate(tmp_path):
    w = World(tmp_path)
    w.finish()
    w.run(w.svc.send_pass())
    w.now += 60
    w.run(w.svc.send_pass())
    assert len(w.sent) == 1 and len(w.prompts()) == 1


def test_kids_flag_set_between_decide_and_claim(tmp_path):
    w = World(tmp_path)
    w.finish()
    w.db.conn.execute("UPDATE watch_event SET kids = 1")             # the poller re-flagged it
    w.db.conn.commit()
    ev = dmmod.Event(7, "movie", 100, 0, w.now - 3600)
    assert w.store.write_now(lambda c: w.svc._claim(c, ev, ALEX, w.now)) is None
    assert w.prompts() == []


def test_optout_written_between_decide_and_claim(tmp_path):
    w = World(tmp_path)
    w.finish()
    w.db.conn.execute("INSERT INTO discord_optout (discord_user_id, reason, at) VALUES (?, 'stop', ?)", (ALEX, w.now))
    w.db.conn.commit()
    ev = dmmod.Event(7, "movie", 100, 0, w.now - 3600)
    assert w.store.write_now(lambda c: w.svc._claim(c, ev, ALEX, w.now)) is None
    assert w.state() == "dropped" and w.prompts() == []


def test_not_me_after_relink_only_flags_identity_still_linked_to_that_user(tmp_path):
    w = World(tmp_path)
    pid = _sent_prompt(w)
    w.db.conn.execute("UPDATE identity SET discord_user_id = ? WHERE plex_user_id = 7", ("333333333333333333",))   # owner relinked
    w.db.conn.commit()
    w.run(w.svc.handle(Interaction(ALEX), f"{pid}:not_me"))
    flagged = w.db.conn.execute("SELECT flagged FROM identity WHERE plex_user_id = 7").fetchone()[0]
    assert not identity.has_flag(flagged, "not_me")                    # the new link isn't Alex's to veto


def test_expire_pass_without_client_still_marks_expired(tmp_path):
    w = World(tmp_path)
    _sent_prompt(w)
    w.now += 8 * 86400
    w.ready = False
    assert w.run(w.svc.expire_pass()) == 1
    assert w.prompts()[0]["status"] == "expired" and w.edits == []


def test_expire_pass_edit_failure_still_marks_expired(tmp_path):
    w = World(tmp_path)
    _sent_prompt(w)
    w.now += 8 * 86400
    w.tmdb.fail = True
    assert w.run(w.svc.expire_pass()) == 1 and w.prompts()[0]["status"] == "expired"


def _busy_after_each_send(w, monkeypatch):
    """The DB turns busy right after a DM goes out, for the store's next write (the mark-sent)."""
    state = {"busy": False}
    real_send, real_run = FakeChannel.send, w.store._run

    async def send(self, view=None, allowed_mentions=None):
        out = await real_send(self, view=view, allowed_mentions=allowed_mentions)
        state["busy"] = True
        return out

    def run(fn, busy_ms=None):
        if state["busy"]:
            state["busy"] = False
            raise sqlite3.OperationalError("database is locked")
        return real_run(fn, busy_ms)

    monkeypatch.setattr(FakeChannel, "send", send)
    monkeypatch.setattr(w.store, "_run", run)


def test_mark_sent_write_failing_after_send_is_queued_not_lost(tmp_path, monkeypatch):
    w = World(tmp_path)
    w.finish()
    _busy_after_each_send(w, monkeypatch)
    rep = w.run(w.svc.send_pass())
    assert rep.sent == 1 and len(w.sent) == 1
    p = w.prompts()[0]
    assert p["status"] == "sending" and w.store.pending() == 1     # counted meanwhile; recording queued
    w.store.flush()
    p = w.prompts()[0]
    assert p["status"] == "sent" and p["message_id"] and p["expires_at"]
    w.now += 60
    w.run(w.svc.send_pass())
    assert len(w.sent) == 1                                           # no duplicate


def test_mark_sent_failure_does_not_abort_later_sends(tmp_path, monkeypatch):
    w = World(tmp_path)
    w.finish(user=7, tmdb=100)
    w.finish(user=8, tmdb=200)
    _busy_after_each_send(w, monkeypatch)
    w.run(w.svc.send_pass())
    assert len(w.sent) == 2                                           # the second viewer still got theirs


def test_unrecorded_send_still_closes_after_the_window(tmp_path):
    w = World(tmp_path)
    w.send_error = http_error(discord.HTTPException, 500, 0, "server error")
    w.finish()
    w.run(w.svc.send_pass())                                          # unknown outcome: stays 'sending'
    pid = w.prompts()[0]["id"]
    w.now += 7 * 86400 + 120
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, f"{pid}:loved"))
    assert "Answers have closed" in _text(it.edits[-1])
    assert w.run(w.svc.expire_pass()) == 1 and w.prompts()[0]["status"] == "expired"


def test_answer_on_undeliverable_prompt_is_harmless(tmp_path):
    w = World(tmp_path)
    w.send_error = http_error(discord.Forbidden, 403, 50007, "no")
    w.finish()
    w.run(w.svc.send_pass())
    pid = w.prompts()[0]["id"]
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, f"{pid}:loved"))                           # can't happen in practice; must not crash
    assert it.deferred


def test_answer_window_boundary(tmp_path):
    w = World(tmp_path)
    pid = _sent_prompt(w)
    expires = w.prompts()[0]["expires_at"]
    assert expires == w.now + 7 * 86400
    w.now = expires                                                   # exactly at the edge: still open
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, f"{pid}:loved"))
    assert "Your answer" in _text(it.edits[-1])
    w.now = expires + 1
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, f"{pid}:ok"))
    assert "Answers have closed" in _text(it.edits[-1])


def test_first_contact_survives_an_undeliverable_earlier_prompt(tmp_path):
    w = World(tmp_path)
    w.send_error = http_error(discord.Forbidden, 403, 50007, "no")
    w.finish()
    w.run(w.svc.send_pass())
    w.send_error = None
    w.now += 2 * 86400
    w.finish(tmdb=101, ago=600)
    w.run(w.svc.send_pass())
    assert "Not me" in _labels(w.sent[0].view) and w.prompts()[1]["first_contact"] == 1


ODD_OK = ["", ":", "abc:loved", "-1:loved", "1:2:3", "1:", ":loved", "1:LOVED", "1: loved"]
ODD_CRASH = ["²:loved", "99999999999999999999:loved"]


@pytest.mark.parametrize("rest", ODD_OK + ODD_CRASH)
def test_odd_custom_ids_never_crash(tmp_path, rest):
    w = World(tmp_path)
    _sent_prompt(w)
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, rest))
    assert it.deferred and it.followups and it.followups[0][1] is True   # deferred, then a private refusal
    assert w.db.conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0] == 0


def test_resume_without_stop_writes_nothing(tmp_path):
    w = World(tmp_path)
    pid = _sent_prompt(w)
    w.run(w.svc.handle(Interaction(ALEX), f"{pid}:resume"))
    assert w.db.conn.execute("SELECT COUNT(*) FROM dm_event").fetchone()[0] == 0


def test_not_me_and_stop_write_dm_event_together(tmp_path):
    w = World(tmp_path)
    pid = _sent_prompt(w)
    w.run(w.svc.handle(Interaction(ALEX), f"{pid}:not_me"))
    assert [r[0] for r in w.db.conn.execute("SELECT kind FROM dm_event")] == ["not_me"]


def test_poster_thumbnail_url_in_sent_dm(tmp_path):
    w = World(tmp_path)
    w.finish()
    w.run(w.svc.send_pass())
    thumbs = [i for i in w.sent[0].view.walk_children() if isinstance(i, discord.ui.Thumbnail)]
    assert thumbs and thumbs[0].media.url == "https://image.tmdb.org/t/p/w342/p100.jpg"


# --- T8 review fixes ------------------------------------------------------------------------------------
@pytest.mark.parametrize("change", ["relinked", "unlinked", "held"])
def test_link_changed_between_decide_and_claim_sends_nothing(tmp_path, change):
    w = World(tmp_path)
    w.finish()
    if change == "relinked":
        w.db.conn.execute("UPDATE identity SET discord_user_id = '333333333333333333' WHERE plex_user_id = 7")
    elif change == "unlinked":
        w.db.conn.execute("UPDATE identity SET discord_user_id = NULL WHERE plex_user_id = 7")
    else:
        w.db.conn.execute("UPDATE identity SET flagged = ? WHERE plex_user_id = 7", (identity.HELD,))
    w.db.conn.commit()
    ev = dmmod.Event(7, "movie", 100, 0, w.now - 3600)
    assert w.store.write_now(lambda c: w.svc._claim(c, ev, ALEX, w.now)) is None    # decided for ALEX earlier
    assert w.state() == "new" and w.prompts() == []                                  # decided again next pass


def test_stopped_viewer_keeps_turn_back_on_after_closing(tmp_path):
    w = World(tmp_path)
    pid = _sent_prompt(w)
    w.run(w.svc.handle(Interaction(ALEX), f"{pid}:loved"))
    w.run(w.svc.handle(Interaction(ALEX), f"{pid}:stop"))
    w.now += 8 * 86400
    assert w.run(w.svc.expire_pass()) == 1
    closed = w.edits[-1][2]
    assert _labels(closed) == ["Turn DMs back on"]
    assert "Your answer: **Loved it**" in _text(closed) and "Answers have closed" in _text(closed)
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, f"{pid}:resume"))                      # still works after closing
    assert "back on" in _text(it.edits[-1]) and _labels(it.edits[-1]) == []
    assert w.db.conn.execute("SELECT COUNT(*) FROM discord_optout").fetchone()[0] == 0


def test_closing_note_keeps_the_answer_and_drops_buttons(tmp_path):
    w = World(tmp_path)
    pid = _sent_prompt(w)
    w.run(w.svc.handle(Interaction(ALEX), f"{pid}:not_for_me"))
    w.now += 8 * 86400
    w.run(w.svc.expire_pass())
    closed = w.edits[-1][2]
    assert _labels(closed) == [] and "Your answer: **Not for me**. Answers have closed." in _text(closed)


def test_first_contact_after_an_unconfirmed_first_dm_expired(tmp_path):
    w = World(tmp_path)
    w.send_error = http_error(discord.HTTPException, 500, 0, "server error")
    w.finish()
    w.run(w.svc.send_pass())                                      # unknown outcome: 'sending', no sent_at
    w.send_error = None
    w.now += 8 * 86400
    w.run(w.svc.expire_pass())
    assert w.prompts()[0]["status"] == "expired"
    w.finish(tmdb=101, ago=600)
    w.run(w.svc.send_pass())
    assert "Not me" in _labels(w.sent[0].view) and "**alex**" in _text(w.sent[0].view)


def test_quiet_hours_starting_mid_pass(tmp_path, monkeypatch):
    w = World(tmp_path)
    w.now = dt.datetime(2026, 12, 2, 21, 59, 30, tzinfo=TZ).timestamp()
    w.finish(user=7, tmdb=100, ago=600)
    w.finish(user=8, tmdb=200, ago=600)
    real_send = FakeChannel.send

    async def slow_send(self, view=None, allowed_mentions=None):
        out = await real_send(self, view=view, allowed_mentions=allowed_mentions)
        w.now += 60                                               # the first send runs past 22:00
        return out

    monkeypatch.setattr(FakeChannel, "send", slow_send)
    w.run(w.svc.send_pass())
    assert len(w.sent) == 1 and w.state(8, 200) == "new"          # the second waits for 09:00


def test_nothing_sent_until_the_kids_list_has_loaded(tmp_path):
    w = World(tmp_path, kids=None)
    w.finish()
    rep = w.run(w.svc.send_pass())
    assert rep.decided == 0 and w.sent == [] and w.state() == "new"


def test_resume_after_not_me_is_truthful(tmp_path):
    w = World(tmp_path)
    pid = _sent_prompt(w)
    w.run(w.svc.handle(Interaction(ALEX), f"{pid}:not_me"))
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, f"{pid}:resume"))
    assert "DMs stay off" in _text(it.edits[-1]) and _labels(it.edits[-1]) == []
    assert [r[0] for r in w.db.conn.execute("SELECT kind FROM dm_event")] == ["not_me"]


def test_repeated_stop_records_one_event(tmp_path):
    w = World(tmp_path)
    pid = _sent_prompt(w)
    for _ in range(3):
        w.run(w.svc.handle(Interaction(ALEX), f"{pid}:stop"))
    w.run(w.svc.handle(Interaction(ALEX), f"{pid}:not_me"))
    w.run(w.svc.handle(Interaction(ALEX), f"{pid}:stop"))        # can't downgrade not_me to stop
    assert [r[0] for r in w.db.conn.execute("SELECT kind FROM dm_event ORDER BY id")] == ["stop", "not_me"]
    assert w.db.conn.execute("SELECT reason FROM discord_optout").fetchone()[0] == "not_me"


def test_first_contact_without_an_account_name_is_not_sent(tmp_path):
    w = World(tmp_path)
    w.db.conn.execute("UPDATE identity SET plex_name = NULL WHERE plex_user_id = 7")
    w.db.conn.commit()
    w.finish()
    rep = w.run(w.svc.send_pass())
    assert w.sent == [] and rep.drops == {"no_name": 1}
    assert w.state() == "dropped" and w.prompts() == []          # decided in the claim: no slot used


def test_title_tmdb_doesnt_know_is_dropped_once(tmp_path):
    w = World(tmp_path)
    w.tmdb.details = lambda mt, tid: {}                           # a 404, cached as {}
    w.finish()
    rep = w.run(w.svc.send_pass())
    assert rep.drops == {"no_title": 1} and w.state() == "dropped" and w.prompts() == []


def test_answer_deadline_shown_on_chicago_time():
    ts = dt.datetime(2026, 12, 9, 23, 30, tzinfo=TZ).timestamp()   # 05:30 UTC on the 10th
    assert dmmod._until(ts) == "Wed 09 Dec"


# --- T8 re-check minors ---------------------------------------------------------------------------------
@pytest.mark.parametrize("status", [400, 422, 404])
def test_title_specific_tmdb_error_drops_without_failing_the_pass(tmp_path, status):
    from recommender.clients.base import ApiError
    w = World(tmp_path)

    def refuse(mt, tid):
        raise ApiError(f"tmdb: GET /movie/{tid}: HTTP {status}", status=status)

    w.tmdb.details = refuse
    w.finish()
    rep = w.run(w.svc.send_pass())                                # no RuntimeError
    assert rep.drops == {"no_title": 1} and w.state() == "dropped"


def test_parse_bugs_are_not_mistaken_for_missing_titles(tmp_path):
    w = World(tmp_path)
    w.tmdb.details = lambda mt, tid: (_ for _ in ()).throw(KeyError("title"))
    w.finish()
    with pytest.raises(RuntimeError):                            # service/code trouble: visible, retried
        w.run(w.svc.send_pass())
    assert w.state() == "new"


def test_no_name_decided_inside_the_claim_uses_no_slot(tmp_path):
    w = World(tmp_path)
    w.finish()
    ev = dmmod.Event(7, "movie", 100, 0, w.now - 3600)
    assert w.store.write_now(lambda c: w.svc._claim(c, ev, ALEX, w.now, has_name=False)) == "no_name"
    assert w.prompts() == [] and w.state() == "dropped"


def test_stop_after_not_me_doesnt_promise_turning_back_on(tmp_path):
    w = World(tmp_path)
    pid = _sent_prompt(w)
    w.run(w.svc.handle(Interaction(ALEX), f"{pid}:not_me"))
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, f"{pid}:stop"))
    assert "DMs stay off" in _text(it.edits[-1]) and _labels(it.edits[-1]) == []


def test_same_pair_relink_after_not_me_is_a_first_contact_again(tmp_path):
    """T26 review: the owner unlinks and relinks the same pair after a "Not me"; the next DM must
    re-introduce, with "Not me" on it, even though this pair already had a delivered DM."""
    from recommender.console.views_identity import link, unlink
    w = World(tmp_path)
    pid = _sent_prompt(w)
    w.run(w.svc.handle(Interaction(ALEX), f"{pid}:not_me"))
    w.now += 60
    w.store.write_now(lambda c: unlink(c, plex_user_id=7, account="alex", now=w.now))
    w.store.write_now(lambda c: link(c, plex_user_id=7, account="alex", discord_user_id=ALEX, now=w.now))
    assert w.db.conn.execute("SELECT 1 FROM discord_optout").fetchone() is None
    w.now += 2 * 86400
    w.sent.clear()
    w.finish(tmdb=101, ago=600)
    w.run(w.svc.send_pass())
    assert "Not me" in _labels(w.sent[0].view) and w.prompts()[-1]["first_contact"] == 1
    # and the one after that (past the 2-per-7-days cap) is an ordinary DM again
    w.now += 8 * 86400
    w.sent.clear()
    w.finish(tmdb=102, ago=600)
    w.run(w.svc.send_pass())
    assert "Not me" not in _labels(w.sent[0].view)


# --- tv-feedback T6: show-level prompts (tv, season 0) ------------------------------------------------
def _content(**kw):
    base = dict(prompt_id=5, title="The Capture", media_type="tv", season=0, is_pick=False, plex_name="alex",
                first_contact=False)
    return Content(**{**base, **kw})


def test_show_prompt_text():
    assert prompt_text(_content()) == "You've started *The Capture* on twosclub. How is it so far?"
    assert prompt_text(_content(is_pick=True)).endswith("How is it so far? (a twosclub Collection pick)")
    assert "S0" not in prompt_text(_content()) and "finished" not in prompt_text(_content())


def test_show_buttons_present_tense_same_ids():
    v = build_view(_content(first_contact=True))
    assert _labels(v) == ["Loving it", "It's OK", "Not for me", "Stop these", "Not me"]
    ids = [i.item.custom_id for i in v.walk_children() if isinstance(i, DmButton)]
    assert ids == ["dm:5:loved", "dm:5:ok", "dm:5:not_for_me", "dm:5:stop", "dm:5:not_me"]


def test_movie_and_old_season_text_unchanged():
    assert prompt_text(_content(media_type="tv", season=2)) == "You finished *The Capture* S2 on twosclub. How was it?"
    assert _labels(build_view(_content(season=2)))[:3] == ["Loved it", "It was OK", "Not for me"]
    assert prompt_text(_content(media_type="movie", title="M")) == "You finished *M* on twosclub. How was it?"
    assert dmmod.labels_for("movie", 0) is dmmod.ANSWERS and dmmod.labels_for("tv", 0) is dmmod.SHOW_ANSWERS


def test_first_contact_and_ask_hint_unchanged_on_show_prompt():
    t = prompt_text(_content(first_contact=True, ask_hint=True))
    assert "twosclub server's recommender" in t and "**alex**" in t and dmmod.ASK_HINT in t
    assert "You've started *The Capture*" in t


def test_show_prompt_sent_answered_and_closed_with_show_labels(tmp_path):
    w = World(tmp_path)
    w.finish(tmdb=200, mt="tv", season=0)
    w.run(w.svc.send_pass())
    assert "How is it so far?" in _text(w.sent[0].view) and "Loving it" in _labels(w.sent[0].view)
    pid = w.prompts()[0]["id"]
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, f"{pid}:loved"))
    assert "Your answer: **Loving it**" in _text(it.edits[-1])
    assert w.db.conn.execute("SELECT answer, season FROM feedback").fetchone()[:] == ("loved", 0)
    w.now += 7 * 86400 + 60
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, f"{pid}:ok"))
    assert "Answers have closed" in _text(it.edits[-1])
    note, _ = w.svc._closing_note(w.db.conn.execute("SELECT * FROM prompt WHERE id = ?", (pid,)).fetchone())
    assert note.startswith("Your answer: **Loving it**.")


@pytest.mark.parametrize("first_season", [1, 0])
def test_claim_guard_drops_second_show_prompt(tmp_path, first_season):
    """An old season event and the new show event both pending: whichever is sent first, the other drops."""
    w = World(tmp_path)
    other = 0 if first_season == 1 else 1
    w.finish(tmdb=200, mt="tv", season=first_season, ago=7200)
    w.run(w.svc.send_pass())
    assert len(w.sent) == 1
    w.finish(tmdb=200, mt="tv", season=other, ago=600)
    w.run(w.svc.send_pass())
    assert len(w.sent) == 1
    st = w.db.conn.execute("SELECT state FROM watch_event WHERE season = ?", (other,)).fetchone()[0]
    assert st == "dropped"
    assert w.prompts()[0]["season"] == first_season and len(w.prompts()) == 1   # no prompt row for the drop


def test_claim_guard_ignores_other_shows_and_movies(tmp_path):
    w = World(tmp_path)
    w.finish(tmdb=200, mt="tv", season=1, ago=7200)
    w.run(w.svc.send_pass())
    w.now += 4 * 86400                                       # past quiet spacing, inside the cap
    w.finish(tmdb=201, mt="tv", season=0, ago=600)
    w.run(w.svc.send_pass())
    assert len(w.sent) == 2


def test_claim_guard_old_season_after_show_prompt_answered(tmp_path):
    """The show prompt was sent and answered; a later old-season event for the same show is dropped, not sent."""
    w = World(tmp_path)
    w.finish(tmdb=200, mt="tv", season=0, ago=7200)
    w.run(w.svc.send_pass())
    pid = w.prompts()[0]["id"]
    w.run(w.svc.handle(Interaction(ALEX), f"{pid}:loved"))
    w.now += 4 * 86400
    w.finish(tmdb=200, mt="tv", season=2, ago=600)
    w.run(w.svc.send_pass())
    assert len(w.sent) == 1 and len(w.prompts()) == 1
    assert w.db.conn.execute("SELECT state FROM watch_event WHERE season = 2").fetchone()[0] == "dropped"


def test_once_per_show_drop_is_counted(tmp_path, caplog):
    import logging
    w = World(tmp_path)
    w.finish(tmdb=200, mt="tv", season=1, ago=7200)
    w.run(w.svc.send_pass())
    w.finish(tmdb=200, mt="tv", season=0, ago=600)
    with caplog.at_level(logging.INFO, logger="recommender.feedback.dm"):
        rep = w.run(w.svc.send_pass())
    assert rep.drops["once_per_show"] == 1 and rep.skipped == 0
    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "already had a prompt for this show" in msgs and "200" not in msgs
