"""discord-ask T19: a one-line pointer to the ask bot on a linked viewer's next post-watch DM, once per person, only
while the bot is open to everyone. No network."""

import discord
import pytest
from test_dm import ALEX, SAM, World, _text

from recommender.feedback.dm import ASK_HINT, ASK_HINT_KEY

GUILD = "200000000000000001"


def world(tmp_path, *, ask=True, allow=(), guild=GUILD, hint=True):
    w = World(tmp_path)
    w.cfg.ask.enabled = ask
    w.cfg.ask.dm_hint = hint
    w.cfg.ask.allow_discord_ids = list(allow)
    w.cfg.discord.guild_id = guild
    return w


def test_hint_once_per_person(tmp_path):
    w = world(tmp_path)
    w.finish()
    w.run(w.svc.send_pass())
    assert ASK_HINT in _text(w.sent[0].view)
    assert w.db.conn.execute("SELECT COUNT(*) FROM kv WHERE key = ?", (ASK_HINT_KEY + ALEX,)).fetchone()[0] == 1
    w.now += 3 * 86400
    w.finish(tmdb=101)
    w.run(w.svc.send_pass())
    assert len(w.sent) == 2 and ASK_HINT not in _text(w.sent[1].view)      # never again for Alex
    w.finish(user=8, tmdb=102)
    w.run(w.svc.send_pass())
    assert ASK_HINT in _text(w.sent[-1].view)                             # Sam gets it once too


@pytest.mark.parametrize("kw", [{"ask": False}, {"allow": ["100000000000000001"]}, {"guild": ""}, {"hint": False}])
def test_no_hint_unless_the_bot_is_open_to_everyone(tmp_path, kw):
    w = world(tmp_path, **kw)
    w.finish()
    w.run(w.svc.send_pass())
    assert len(w.sent) == 1 and ASK_HINT not in _text(w.sent[0].view)
    assert w.db.conn.execute("SELECT COUNT(*) FROM kv WHERE key LIKE ?", (ASK_HINT_KEY + "%",)).fetchone()[0] == 0


def test_failed_dm_doesnt_use_up_the_hint(tmp_path):
    w = world(tmp_path)
    w.send_error = discord.Forbidden(type("R", (), {"status": 403, "reason": "x"})(), "blocked")
    w.finish()
    w.run(w.svc.send_pass())
    assert w.db.conn.execute("SELECT COUNT(*) FROM kv WHERE key = ?", (ASK_HINT_KEY + ALEX,)).fetchone()[0] == 0


def test_no_extra_dm_and_hint_is_small_print(tmp_path):
    w = world(tmp_path)
    w.finish()
    w.run(w.svc.send_pass())
    assert len(w.sent) == 1                                               # the hint rides on the post-watch DM
    t = _text(w.sent[0].view)
    assert t.index("How was it?") < t.index(ASK_HINT) and ASK_HINT.startswith("-# ")


def test_db_error_in_the_check_means_no_hint(tmp_path):
    w = world(tmp_path)

    class Broken:
        def execute(self, *a):
            raise RuntimeError("db gone")
    real = w.svc.db
    w.svc.db = type("D", (), {"conn": Broken()})()
    assert w.svc._ask_hint_due(ALEX) is False
    w.svc.db = real


def test_first_contact_has_intro_then_prompt_then_hint(tmp_path):
    w = world(tmp_path)
    w.finish()
    w.run(w.svc.send_pass())
    t = _text(w.sent[0].view)
    assert "twosclub server's recommender" in t and ASK_HINT in t
    assert t.index("twosclub server's recommender") < t.index("How was it?") < t.index(ASK_HINT)
    assert t.endswith(ASK_HINT) and t.count(ASK_HINT) == 1


def test_rerender_after_an_answer_does_not_duplicate_or_crash(tmp_path):
    from test_dm import Interaction
    w = world(tmp_path)
    w.finish()
    w.run(w.svc.send_pass())
    pid = w.prompts()[0]["id"]
    it = Interaction(ALEX)
    w.run(w.svc.handle(it, f"{pid}:loved"))
    t = _text(it.edits[-1])
    assert "Your answer" in t and t.count(ASK_HINT) == 0
    # the mark is per person and survives the re-render
    assert w.db.conn.execute("SELECT COUNT(*) FROM kv WHERE key = ?", (ASK_HINT_KEY + ALEX,)).fetchone()[0] == 1


def test_mark_not_queued_when_db_busy_after_delivered_dm(tmp_path, monkeypatch, caplog):
    """The mark is written now (it's read back on the next DM) and never queued: busy -> logged, no mark, the pass
    and the DM's own 'sent' record (queued) are unaffected; the hint may show once more (the safe direction)."""
    import sqlite3

    from test_dm import FakeChannel
    w = world(tmp_path)
    w.finish()
    state = {"busy": False}
    real_send, real_run = FakeChannel.send, w.store._run

    async def send(self, view=None, allowed_mentions=None):
        out = await real_send(self, view=view, allowed_mentions=allowed_mentions)
        state["busy"] = True
        return out

    def run(fn, busy_ms=None):
        if state["busy"]:
            raise sqlite3.OperationalError("database is locked")
        return real_run(fn, busy_ms)

    monkeypatch.setattr(FakeChannel, "send", send)
    monkeypatch.setattr(w.store, "_run", run)
    rep = w.run(w.svc.send_pass())
    assert rep.sent == 1 and len(w.sent) == 1 and ASK_HINT in _text(w.sent[0].view)
    key = ASK_HINT_KEY + ALEX
    assert "ask hint not recorded" in caplog.text and ALEX not in caplog.text
    pending = w.store.pending()
    state["busy"] = False
    w.store.flush()
    assert w.prompts()[0]["status"] == "sent" and pending == 1         # only the DM's own record was queued
    assert w.db.conn.execute("SELECT COUNT(*) FROM kv WHERE key = ?", (key,)).fetchone()[0] == 0

def test_two_dms_to_one_person_in_one_pass_hint_once_at_most(tmp_path):
    """Both DMs are decided before either mark is written; at most one extra hint, and the mark stays single."""
    w = world(tmp_path)
    w.finish(tmdb=100)
    w.finish(tmdb=101)
    w.run(w.svc.send_pass())
    hinted = [m for m in w.sent if ASK_HINT in _text(m.view)]
    assert len(w.sent) >= 1 and len(hinted) == 1
    assert w.db.conn.execute("SELECT COUNT(*) FROM kv WHERE key = ?", (ASK_HINT_KEY + ALEX,)).fetchone()[0] == 1


def test_opted_out_person_gets_no_dm_and_no_mark(tmp_path):
    w = world(tmp_path)
    w.db.conn.execute("INSERT INTO discord_optout (discord_user_id, reason, at) VALUES (?, 'stop', ?)", (ALEX, w.now))
    w.db.conn.commit()
    w.finish()
    w.run(w.svc.send_pass())
    assert w.sent == []
    assert w.db.conn.execute("SELECT COUNT(*) FROM kv WHERE key LIKE ?", (ASK_HINT_KEY + "%",)).fetchone()[0] == 0
