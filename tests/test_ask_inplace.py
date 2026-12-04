"""discord-ask T21: clicks update the message in place (owner decision 2026-12-04). Fake Discord; real DB. No network.

`LayoutView.from_message` needs a real Discord message, so these tests give the interaction a stand-in message and
patch `from_message` to rebuild the answer the way Discord would hand it back: the same view the bot sent."""

import discord
import pytest
from test_ask_bot import ASKER, Interaction, asks, run, text_of
from test_ask_requests import capture_followups  # noqa: F401 - autouse: records follow-ups and in-place edits
from test_ask_requests import setup
from test_ask_share import Channel, slash_answer

from recommender.ask import render, texts


def buttons(view):
    return {c.custom_id: c for c in view.walk_children() if isinstance(c, discord.ui.Button)}


@pytest.fixture
def from_message(monkeypatch):
    """`from_message` returns the answer view the bot sent (or raises, when told to)."""
    state = {"view": None, "fail": False}

    def fake(msg, timeout=None):
        if state["fail"]:
            raise ValueError("unparseable")
        return state["view"]
    monkeypatch.setattr(discord.ui.LayoutView, "from_message", staticmethod(fake))
    return state


def click(svc, aid, action, channel=None, with_message=True):
    it = Interaction(ASKER)
    it.channel = channel
    it.user.display_name = "Viewer"
    if with_message:
        it.message = object()
    run(svc.on_component(it, f"{aid}:{action}"))
    return it


def test_restyle_disables_only_that_button(tmp_path):
    svc, db, s = setup(tmp_path)
    a, it0 = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    v = it0.edits[-1]
    target = f"ak:{a['id']}:share"
    assert target in buttons(v)
    assert render.restyle(v, target, "Done ✓")
    b = buttons(v)
    assert b[target].disabled and b[target].label == "Done ✓"
    assert all(not x.disabled for k, x in b.items() if k != target)
    assert not render.restyle(v, f"ak:{a['id']}:nothing", "x")


def test_share_marks_its_button_and_sends_no_message(tmp_path, from_message):
    svc, db, s = setup(tmp_path)
    a, it0 = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    from_message["view"] = it0.edits[-1]
    ch = Channel()
    it = click(svc, a["id"], "share", channel=ch)
    assert len(ch.sent) == 1                                         # the public copy was posted
    assert it.log[0] == ("defer", False)                             # a deferred update: no "thinking" message
    assert not [x for x in it.log if x[0] == "followup"]             # and no new private message
    b = buttons(it.edits[-1])[f"ak:{a['id']}:share"]
    assert b.disabled and b.label == texts.SHARED_LABEL


def test_share_again_just_marks_the_button(tmp_path, from_message):
    svc, db, s = setup(tmp_path)
    a, it0 = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    from_message["view"] = it0.edits[-1]
    ch = Channel()
    click(svc, a["id"], "share", channel=ch)
    it = click(svc, a["id"], "share", channel=ch)
    assert len(ch.sent) == 1 and not [x for x in it.log if x[0] == "followup"]


def test_share_failure_still_gets_its_own_message(tmp_path, from_message):
    svc, db, s = setup(tmp_path)
    a, it0 = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    from_message["view"] = it0.edits[-1]
    it = click(svc, a["id"], "share", channel=Channel(fail=True))
    assert it.followed[-1] == texts.SHARE_FORBIDDEN and not it.edits      # errors are never silent


@pytest.mark.parametrize("why", ["no message", "unparseable"])
def test_mark_falls_back_to_the_old_line(tmp_path, from_message, why):
    svc, db, s = setup(tmp_path)
    a, it0 = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    from_message["view"] = it0.edits[-1]
    from_message["fail"] = why == "unparseable"
    it = click(svc, a["id"], "share", channel=Channel(), with_message=why != "no message")
    assert it.followed[-1] == texts.SHARE_DONE


def test_wrong_marks_its_button(tmp_path, from_message):
    svc, db, s = setup(tmp_path)
    a, it0 = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    view = it0.edits[-1]
    assert f"ak:{a['id']}:wrong" in buttons(view)                  # never a silent skip
    from_message["view"] = view
    it = click(svc, a["id"], "wrong")
    assert asks(db)[-1]["wrong_at"] is not None and not [x for x in it.log if x[0] == "followup"]
    b = buttons(it.edits[-1])[f"ak:{a['id']}:wrong"]
    assert b.disabled and b.label == texts.FLAGGED_LABEL


def test_confirm_replaces_the_confirm_message(tmp_path):
    from test_ask_requests import answer, confirm, confirm_id_of, select
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    it = confirm(svc, a["id"], cid)
    assert it.log[0] == ("defer", False) and len(it.edits) == 1 and "Requested: on its way" in text_of(it.edits[-1])
    assert not [x for x in it.log if x[0] == "followup"]


def test_confirm_edit_failure_still_shows_results(tmp_path):
    """If replacing the confirm message fails, the results arrive as a message: a filed request is never unreported."""
    from test_ask_requests import answer, confirm_id_of, select
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    it = Interaction(ASKER)

    async def broken(view=None, **kw):
        raise discord.HTTPException(type("R", (), {"status": 404, "reason": "x"})(), "unknown message")
    it.edit_original_response = broken
    run(svc.on_component(it, f"{a['id']}:ok:{cid}"))
    assert "Requested: on its way" in text_of(it.followed[-1]) and ("followup", False) in it.log   # a DM: not private


def test_cancel_replaces_the_confirm_message(tmp_path):
    from test_ask_requests import answer, confirm_id_of, select
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    it = Interaction(ASKER)
    run(svc.on_component(it, f"{a['id']}:no:{cid}"))
    assert len(it.edits) == 1 and "nothing was requested" in text_of(it.edits[-1]).lower()
    assert not [x for x in it.log if x[0] == "followup"]


# --- extra edge cases (tester, T21) ---------------------------------------------------------------------------


def _busy(svc):
    import sqlite3

    def write_now(fn, busy_ms=None):
        raise sqlite3.OperationalError("database is locked")
    svc.store.write_now = write_now


def test_wrong_with_a_busy_db_gets_its_own_message_and_no_edit(tmp_path, from_message):
    svc, db, s = setup(tmp_path)
    a, it0 = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    view = it0.edits[-1]
    assert f"ak:{a['id']}:wrong" in buttons(view)                  # never a silent skip
    from_message["view"] = view
    _busy(svc)
    it = click(svc, a["id"], "wrong")
    assert it.edits == [] and ("followup", True) in it.log
    assert "try again" in it.followed[-1].lower() and "locked" not in it.followed[-1]
    assert asks(db)[-1]["wrong_at"] is None
    assert not buttons(view)[f"ak:{a['id']}:wrong"].disabled         # the button stays usable for a retry


def test_share_from_a_dm_answer_is_refused_with_its_own_message(tmp_path, from_message):
    from test_ask_bot import message
    svc, db, s = setup(tmp_path)
    run(svc.on_dm(message("is Paper Lanterns on Plex?")))
    a = asks(db)[-1]
    assert a["via"] == "dm"
    ch = Channel()
    it = click(svc, a["id"], "share", channel=ch)
    assert ch.sent == [] and it.edits == [] and it.response.sent[0][0] == texts.SHARE_NO_CHANNEL
    assert not [x for x in it.log if x[0] == "defer"]


def test_requests_off_at_confirm_is_a_private_message_not_an_edit(tmp_path):
    from test_ask_requests import answer, confirm_id_of, select
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    svc.cfg.ask.requests_enabled = False
    it = Interaction(ASKER)
    run(svc.on_component(it, f"{a['id']}:ok:{cid}"))
    assert it.response.sent[0] == (texts.REQUESTS_OFF, True) or it.response.sent[0][0] == texts.REQUESTS_OFF
    assert it.edits == [] and not [x for x in it.log if x[0] == "followup"]


def test_expired_click_is_answered_privately_without_edit(tmp_path, from_message):
    svc, db, s = setup(tmp_path)
    a, it0 = slash_answer(svc, db, "is Paper Lanterns on Plex?")
    from_message["view"] = it0.edits[-1]
    old = svc.clock
    svc.clock = lambda: old() + 3 * 3600
    ch = Channel()
    it = click(svc, a["id"], "share", channel=ch)
    assert it.response.sent[0][0] == texts.EXPIRED and it.edits == [] and ch.sent == []


def test_cancel_edit_failure_falls_back_to_a_followup(tmp_path):
    from test_ask_requests import answer, confirm_id_of, select
    svc, db, s = setup(tmp_path)
    a, _ = answer(svc, db)
    cid = confirm_id_of(select(svc, a["id"], ["m9001"]))
    it = Interaction(ASKER)

    async def broken(view=None, **kw):
        raise discord.HTTPException(type("R", (), {"status": 404, "reason": "x"})(), "unknown message")
    it.edit_original_response = broken
    run(svc.on_component(it, f"{a['id']}:no:{cid}"))
    assert "nothing was requested" in text_of(it.followed[-1]).lower() and ("followup", False) in it.log


def test_real_from_message_round_trip(tmp_path):
    """The real discord.py LayoutView.from_message on a rendered answer: only the clicked button changes; the
    text, the request select (with its options) and the other buttons come back exactly as sent."""
    from types import SimpleNamespace
    from discord.components import _component_factory
    from test_ask_requests import answer
    svc, db, s = setup(tmp_path)
    a, msg = answer(svc, db)                                       # a DM answer: has the request select
    sent = msg.channel.sent[0].views[-1]
    before = sent.to_components()
    fake_message = SimpleNamespace(components=[_component_factory(d) for d in before])
    rebuilt = discord.ui.LayoutView.from_message(fake_message, timeout=None)
    assert rebuilt.to_components() == before                       # a faithful rebuild
    target = f"ak:{a['id']}:wrong"
    assert render.restyle(rebuilt, target, texts.FLAGGED_LABEL)
    after = rebuilt.to_components()

    def flat(cs):
        out = []
        for c in cs:
            out.append(c)
            for k in ("components",):
                out += flat(c.get(k, []))
            if isinstance(c.get("accessory"), dict):
                out += flat([c["accessory"]])
        return out
    fb, fa = flat(before), flat(after)
    assert len(fb) == len(fa)
    changed = [(x, y) for x, y in zip(fb, fa) if x != y and x.get("custom_id") == target]
    assert len(changed) == 1 and changed[0][1]["disabled"] is True and changed[0][1]["label"] == texts.FLAGGED_LABEL
    others = [(x, y) for x, y in zip(fb, fa) if x.get("custom_id") != target and "components" not in x]
    assert all(x == y for x, y in others)                          # select options, text, other buttons untouched
    assert any(x.get("type") == 3 and x.get("options") for x in fa)   # the request select kept its options


def test_wrong_in_a_dm_marks_its_button(tmp_path, from_message):
    from test_ask_requests import answer
    svc, db, s = setup(tmp_path)
    a, msg = answer(svc, db)
    from_message["view"] = msg.channel.sent[0].views[-1]
    it = click(svc, a["id"], "wrong")
    assert asks(db)[-1]["wrong_at"] is not None and not [x for x in it.log if x[0] == "followup"]
    assert buttons(it.edits[-1])[f"ak:{a['id']}:wrong"].label == texts.FLAGGED_LABEL

