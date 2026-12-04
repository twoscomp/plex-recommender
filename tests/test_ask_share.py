"""discord-ask T16: "Not on Plex" and Share to channel (spec A2.2b, A4.3). Fake Discord; real DB. No network."""

from types import SimpleNamespace

import discord
import pytest
from test_ask_bot import ASKER, OTHER, Interaction, asks, message, run, service, text_of
from test_ask_requests import capture_followups  # noqa: F401 - autouse: records follow-up views
from test_ask_requests import SEERR_USER, Seerr, setup

from recommender.ask import render, texts


class Channel:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    async def send(self, view=None, **kw):
        if self.fail:
            raise discord.Forbidden(SimpleNamespace(status=403, reason="x"), "missing access")
        self.sent.append(view)


def slash_answer(svc, db, q):
    it = Interaction()
    run(svc.on_slash(it, q))
    return asks(db)[-1], it


def share(svc, aid, channel, user=ASKER):
    it = Interaction(user)
    it.channel = channel
    it.user.display_name = "Viewer @everyone One"
    run(svc.on_component(it, f"{aid}:share"))
    return it


def buttons(view):
    return [c.custom_id for c in view.walk_children() if isinstance(c, discord.ui.Button)]


def test_status_reads_not_on_plex():
    assert render.STATUS["not_here"] == "Not on Plex"


def test_slash_answer_offers_share_dm_answer_does_not(tmp_path):
    svc, db, s = setup(tmp_path)
    a, it = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    assert f"ak:{a['id']}:share" in buttons(it.edits[-1])
    msg = message("is Paper Lanterns on Plex?")
    run(svc.on_dm(msg))
    assert not any(b.endswith(":share") for b in buttons(msg.channel.sent[0].views[-1]))
    h, it2 = slash_answer(svc, db, "help")
    assert not any(b.endswith(":share") for b in buttons(it2.edits[-1]))          # nothing to share


def test_shared_copy_holds_only_public_parts(tmp_path):
    from test_ask_answer import LIST_PARSE, SUGGEST
    svc, db, rec, _ = service(tmp_path, answers=[LIST_PARSE, SUGGEST], users=[SEERR_USER])
    db.conn.execute("INSERT INTO identity (plex_user_id, plex_name, discord_user_id, source) VALUES (501, 'o', ?, 'seerr')",
                    (ASKER,))
    db.conn.commit()
    a, _ = slash_answer(svc, db, "what do I need to watch before Reckoning?")
    ch = Channel()
    it = share(svc, a["id"], ch)
    assert it.followed[-1] == "Shared." and len(ch.sent) == 1
    t = text_of(ch.sent[0])
    assert "shared an answer from `/ask`" in t and "what do I need to watch before Reckoning?" in t
    assert "Catching up for **Skyfall Guardians: Reckoning (2026)**" in t and texts.MODEL_LABEL in t
    assert "Not on Plex" in t and "TMDB collection" in t
    for private in ("Seerr quota", "Request as", "Viewer One", "season", "Watch on Plex", "@everyone"):
        assert private not in t.replace("@​everyone", "x"), private
    assert not [c for c in ch.sent[0].walk_children() if isinstance(c, (discord.ui.Button, discord.ui.Select))]


def test_history_rows_never_shared(tmp_path):
    rows = [{"media_type": "movie", "tmdb_id": 1, "title": "Mine", "year": 2001, "source": "history", "status": "available",
             "note": None, "shown": 1},
            {"media_type": "movie", "tmdb_id": 2, "title": "Pick", "year": 2002, "source": "model", "status": "not_here",
             "note": "quiet", "shown": 1},
            {"media_type": "movie", "tmdb_id": 3, "title": "Hidden", "year": 2003, "source": "model", "status": "not_here",
             "note": None, "shown": 0}]
    t = text_of(render.share_view("V", "something for me", rows))
    assert "Pick (2002)" in t and "Mine" not in t and "Hidden" not in t


def test_share_once_only_by_asker_and_not_after_expiry(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    ch = Channel()
    other = share(svc, a["id"], ch, user=OTHER)
    assert other.response.sent[0][0] == texts.NOT_YOURS and ch.sent == []
    share(svc, a["id"], ch)
    again = share(svc, a["id"], ch)
    assert len(ch.sent) == 1 and "already shared" in again.followed[-1]
    b, _ = slash_answer(svc, db, "is Quiet Orbit on Plex?")
    old = svc.clock
    svc.clock = lambda: old() + 31 * 60
    late = share(svc, b["id"], ch)
    assert late.response.sent[0][0] == texts.EXPIRED and len(ch.sent) == 1


def test_share_where_the_bot_cannot_post(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    it = share(svc, a["id"], Channel(fail=True))
    assert it.followed[-1] == "I can't post in this channel."
    ch = Channel()
    share(svc, a["id"], ch)                                             # the mark was undone: a retry works
    assert len(ch.sent) == 1


def test_share_with_feature_off_refused(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    svc.cfg.ask.enabled = False
    ch = Channel()
    it = share(svc, a["id"], ch)
    assert it.response.sent[0][0] == texts.OFF and ch.sent == []


def test_share_button_routes_through_the_dynamic_item():
    from recommender.console.bot import AskButton
    assert AskButton.__discord_ui_compiled_template__.match("ak:42:share")


# ---- first-pass additions (tester) ----------------------------------------------------------------------------

def stored(title, source="model", status="not_here", note=None, n=1, media_type="movie", year=2020, shown=1):
    return {"media_type": media_type, "tmdb_id": n, "title": title, "year": year, "source": source, "status": status,
            "note": note, "shown": shown}


def test_shared_copy_of_a_lookup_answer(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    ch = Channel()
    it = share(svc, a["id"], ch)
    assert it.followed[-1] == "Shared." and len(ch.sent) == 1
    t = text_of(ch.sent[0])
    assert "Paper Lanterns" in t and "is Paper Lanterns on Plex?" in t
    assert "Watch on Plex" not in t and "http" not in t and "Seerr quota" not in t
    assert ch.sent[0].timeout is None


@pytest.mark.parametrize("status,words", [("pending", "Requested: waiting for approval"), ("approved", "Requested: on its way"),
                                          ("blocked", "Not requestable"), ("partial", "On Plex: some seasons"),
                                          ("available", "On Plex"), ("not_here", "Not on Plex"),
                                          (None, "Status unknown"), ("brand_new_code", "Status unknown")])
def test_each_stored_status_reads_in_the_copy(status, words):
    t = text_of(render.share_view("V", "q", [stored("Pick", "collection", status), stored("Look", "lookup", status, n=2)]))
    assert t.count(words) >= 2 and "Not here" not in t
    assert "brand_new_code" not in t and "None" not in t


def test_target_line_status_in_copy():
    t = text_of(render.share_view("V", "q", [stored("Big One", "target", "pending")]))
    assert "Catching up for **Big One (2020)** · Requested: waiting for approval" in t


def test_markup_and_mentions_escaped_in_question_name_titles_notes():
    q = "<@123456789012345678> @everyone @here <#123456789012345678> **bold** [x](https://evil.example/p) `code` > quote\nline2"
    rows = [stored("**T** @everyone https://evil.example", "model", note="see <@123456789012345678> https://a.example/b _x_")]
    t = text_of(render.share_view("`Eve` **@here** <@&123456789012345678>", q, rows))
    assert "@everyone" not in t.replace("@​everyone", "") and "@here" not in t.replace("@​here", "")
    assert "<@1" not in t and "<@&1" not in t
    assert "://" not in t.replace(":​//", "")
    assert "\\[x](" in t and "\\*\\*bold\\*\\*" in t
    assert "line2" in t and "\n> " not in t.split("line2")[0].split("> ", 1)[1]    # one quoted line


def test_long_share_stays_within_discord_limits():
    long_title = "**" + "Ü_*~|`>" * 40
    rows = [stored(long_title, "collection", "available", n=i, note="n " * 300) for i in range(30)] + \
           [stored(long_title, "model", "not_here", n=100 + i, note="`" * 500) for i in range(30)] + \
           [stored(long_title, "lookup", "pending", n=200 + i) for i in range(30)]
    v = render.share_view("N" * 500 + "@everyone", "Q " * 2000 + "@everyone", rows)
    parts = [c.content for c in v.walk_children() if isinstance(c, discord.ui.TextDisplay)]
    assert parts and all(len(p) <= render.TEXT_MAX for p in parts)
    assert sum(map(len, parts)) <= 4000
    assert len(list(v.walk_children())) <= 40
    assert len(v) <= 40 if hasattr(v, "__len__") else True


def test_long_question_and_name_are_cut():
    t = text_of(render.share_view("N" * 500, "Q" * 5000, [stored("Pick")]))
    assert len(t) < 1000 and "…" in t


def test_empty_or_all_hidden_rows_do_not_crash():
    v = render.share_view("V", None, [stored("Hid", shown=0), stored("Mine", "history")])
    assert "shared an answer" in text_of(v)


def test_retried_slash_answer_offers_share_and_shares(tmp_path):
    svc, db, s = setup(tmp_path)
    svc.deps.model = None
    first, _ = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    it = Interaction()
    run(svc.on_component(it, f"{first['id']}:retry"))
    second = asks(db)[-1]
    assert second["retry_of"] == first["id"] and second["via"] == "slash"
    assert f"ak:{second['id']}:share" in buttons(it.edits[-1])
    ch = Channel()
    assert share(svc, second["id"], ch).followed[-1] == "Shared."
    assert len(ch.sent) == 1


def test_share_on_a_dm_row_is_refused(tmp_path):
    svc, db, s = setup(tmp_path)
    msg = message("is Paper Lanterns on Plex?")
    run(svc.on_dm(msg))
    a = asks(db)[-1]
    assert a["via"] == "dm"
    ch = Channel()                                                      # even with a channel on the interaction
    it = share(svc, a["id"], ch)
    assert ch.sent == [] and "no channel" in it.response.sent[0][0]
    assert not db.conn.execute("SELECT 1 FROM kv WHERE key LIKE 'ask_shared:%'").fetchone()


def test_share_without_a_channel_is_refused(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    it = share(svc, a["id"], None)
    assert "no channel" in it.response.sent[0][0]


def busy_store(svc, fail_on):
    import sqlite3
    real = svc.store.write_now
    state = {"n": 0}

    def write_now(fn, busy_ms=None):
        state["n"] += 1
        if fail_on(state["n"]):
            raise sqlite3.OperationalError("database is locked")
        return real(fn, busy_ms)
    svc.store.write_now = write_now
    return real


def test_share_when_the_db_is_busy_posts_nothing_and_a_retry_works(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    real = busy_store(svc, lambda n: True)
    ch = Channel()
    it = share(svc, a["id"], ch)
    assert ch.sent == [] and "Couldn't share" in it.followed[-1]
    assert "locked" not in it.followed[-1]
    svc.store.write_now = real
    assert share(svc, a["id"], ch).followed[-1] == "Shared." and len(ch.sent) == 1


def test_busy_db_while_undoing_the_mark_still_tells_the_asker(tmp_path):
    """The post failed and the mark can't be removed (DB busy): the deferred click still gets a reply."""
    svc, db, s = setup(tmp_path)
    a, _ = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    n0 = {"n": 0}
    busy_store(svc, lambda n: n >= 2)                                   # 1: the mark; 2: the undo
    it = share(svc, a["id"], Channel(fail=True))
    assert it.followed, "no reply: the deferred click was left hanging"


def test_two_concurrent_share_clicks_post_once(tmp_path):
    import asyncio
    svc, db, s = setup(tmp_path)
    a, _ = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    ch = Channel()

    async def click():
        it = Interaction(ASKER)
        it.channel = ch
        it.user.display_name = "V"
        await svc.on_component(it, f"{a['id']}:share")
        return it

    async def both():
        return await asyncio.gather(click(), click(), click())
    its = asyncio.run(both())
    assert len(ch.sent) == 1
    assert sorted(i.followed[-1] for i in its) == ["Shared.", "You've already shared this answer."] * 1 + \
        ["You've already shared this answer."]


# --- T16 review fixes ---------------------------------------------------------------------------------------


def test_history_only_answer_offers_no_share():
    from recommender.ask.answer import Answer, Row
    r = Row("movie", 1, "Mine", 2001, None, "history", shown=True)
    v = render.answer_view(Answer("recommend", rows=[r], groups=[("On Plex now", [r])]), 7, __import__("datetime").date(2026, 12, 9),
                           share=True)
    assert not any(b.endswith(":share") for b in buttons(v))


def test_forged_share_on_my_requests_refused(tmp_path):
    svc, db, s = setup(tmp_path)
    db.conn.execute("INSERT INTO ask (at, discord_user_id, via, question, kind, outcome, expires_at) VALUES (?, ?, 'slash',"
                    " 'my requests', 'my_requests', 'answered', ?)", (svc.clock(), ASKER, svc.clock() + 600))
    db.conn.commit()
    ch = Channel()
    it = share(svc, asks(db)[-1]["id"], ch)
    assert it.response.sent[0][0] == texts.SHARE_NOT_THIS and ch.sent == []


def test_question_markup_escaped_and_unlinked_in_copy():
    q = "@everyone <@123456789012345678> https://evil.example [x](https://evil.example) # big > quote"
    t = text_of(render.share_view("V", q, []))
    assert "://" not in t and "@everyone" not in t.replace("@​everyone", "") and "<@123" not in t.replace("<@​", "")


def test_server_error_says_try_again_and_keeps_retry_possible(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = slash_answer(svc, db, "is Paper Lanterns on Plex?")

    class Boom:
        sent = []

        async def send(self, view=None, **kw):
            raise discord.HTTPException(SimpleNamespace(status=500, reason="x"), "boom")
    it = share(svc, a["id"], Boom())
    assert it.followed[-1] == texts.SHARE_FAILED
    ch = Channel()
    share(svc, a["id"], ch)
    assert len(ch.sent) == 1


def test_missing_send_permission_checked_before_any_write(tmp_path):
    svc, db, s = setup(tmp_path)
    a, _ = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    it = Interaction()
    it.channel = Channel()
    it.user.display_name = "V"
    it.app_permissions = SimpleNamespace(send_messages=False, send_messages_in_threads=False)
    run(svc.on_component(it, f"{a['id']}:share"))
    assert it.response.sent[0][0] == texts.SHARE_FORBIDDEN
    assert db.conn.execute("SELECT COUNT(*) FROM kv WHERE key LIKE 'ask_shared:%'").fetchone()[0] == 0


def test_copy_has_as_of_footer_and_no_recommend_notes():
    rows = [{"media_type": "movie", "tmdb_id": 2, "title": "Pick", "year": 2002, "source": "model", "status": "not_here",
             "note": "since you finished Mine", "shown": 1}]
    t = text_of(render.share_view("V", "q", rows, kind="recommend", as_of="21:05"))
    assert "since you finished" not in t and "Statuses as of 21:05 (Chicago)" in t
    t2 = text_of(render.share_view("V", "q", rows, kind="list"))
    assert "since you finished" in t2


def test_shared_marks_pruned_with_their_question(tmp_path):
    from recommender.ask import store as st
    from recommender.db import DB
    from recommender.feedback.store import FeedbackStore
    db = DB(tmp_path / "e.db")
    fs = FeedbackStore(db)
    import time
    old = time.time() - 40 * 86400
    aid = db.conn.execute("INSERT INTO ask (at, discord_user_id, via, outcome) VALUES (?, ?, 'slash', 'answered')",
                          (old, ASKER)).lastrowid
    db.conn.execute("INSERT INTO kv (key, value) VALUES (?, '1')", (f"ask_shared:{aid}",))
    db.conn.commit()
    fs.write_now(lambda c: st.prune(c, time.time()))
    assert db.conn.execute("SELECT COUNT(*) FROM kv WHERE key LIKE 'ask_shared:%'").fetchone()[0] == 0
