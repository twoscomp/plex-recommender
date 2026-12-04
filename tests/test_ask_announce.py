"""discord-ask T18: `recommender announce` posts stdin as the bot, with no mentions; optional pin. No network."""

import asyncio
import io
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest

from recommender import cli

ROOT = Path(__file__).parent.parent


class Msg:
    def __init__(self, fail_pin=False):
        self.pinned, self.fail_pin = False, fail_pin

    async def pin(self):
        if self.fail_pin:
            raise discord.Forbidden(SimpleNamespace(status=403, reason="x"), "no pin")
        self.pinned = True


def client_factory(log, *, channel_error=None, send_error=None, fail_pin=False):
    class C:
        async def login(self, token):
            log.append(("login", token))

        async def fetch_channel(self, cid):
            log.append(("fetch", cid))
            if channel_error:
                raise channel_error

            class Ch:
                async def send(self, text, allowed_mentions=None):
                    if send_error:
                        raise send_error
                    log.append(("send", text, allowed_mentions))
                    m = Msg(fail_pin)
                    log.append(("msg", m))
                    return m
            return Ch()

        async def close(self):
            log.append(("close",))
    return C


def test_posts_without_mentions_and_pins():
    log = []
    rc = asyncio.run(cli.announce("tok", "300000000000000001", "hello @everyone", pin=True,
                                  client_factory=client_factory(log)))
    assert rc == 0
    send = next(x for x in log if x[0] == "send")
    am = send[2]
    assert send[1] == "hello @everyone" and not am.everyone and not am.users and not am.roles
    assert next(x for x in log if x[0] == "msg")[1].pinned and ("close",) in log


def test_pin_refused_reports_but_posted():
    log = []
    rc = asyncio.run(cli.announce("tok", "1", "hi", pin=True, client_factory=client_factory(log, fail_pin=True)))
    assert rc == 1 and any(x[0] == "send" for x in log)


@pytest.mark.parametrize("err", [discord.Forbidden(SimpleNamespace(status=403, reason="x"), "no"),
                                 discord.NotFound(SimpleNamespace(status=404, reason="x"), "gone")])
def test_forbidden_or_missing_channel(err, capsys):
    log = []
    assert asyncio.run(cli.announce("tok", "1", "hi", client_factory=client_factory(log, channel_error=err))) == 1
    assert ("close",) in log and "tok" not in capsys.readouterr().err


def _run(argv, stdin, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    monkeypatch.setenv("TMDB_API_KEY", "t")
    monkeypatch.setenv("TAUTULLI_API_KEY", "t")
    monkeypatch.setenv("PLEX_TOKEN", "t")
    monkeypatch.setenv("SEERR_API_KEY", "t")
    rc = cli.main(argv)
    return rc, capsys.readouterr()


def test_dry_run_prints_and_posts_nothing(monkeypatch, capsys):
    text = (ROOT / "docs/team/discord-ask/announcement.md").read_text()
    rc, out = _run(["announce", "--dry-run"], text, monkeypatch, capsys)
    assert rc == 0 and "Meet twospicks" in out.out and "not posted" in out.out


def test_announcement_text_fits_and_names_no_one():
    text = (ROOT / "docs/team/discord-ask/announcement.md").read_text().strip()
    assert len(text) <= 2000 and "@" not in text and "server owner" in text


@pytest.mark.parametrize("stdin,code", [("", 2), ("x" * 2001, 2)])
def test_refuses_empty_or_too_long(stdin, code, monkeypatch, capsys):
    rc, _ = _run(["announce", "--channel", "1"], stdin, monkeypatch, capsys)
    assert rc == code


def test_needs_channel_and_token(monkeypatch, capsys):
    monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)
    rc, out = _run(["announce"], "hi", monkeypatch, capsys)
    assert rc == 2 and "--channel" in out.err


def test_thread_channel_is_posted_to_and_pinned():
    """A thread has the same send/pin surface as a channel: fetch_channel returns it and it works unchanged."""
    log = []
    rc = asyncio.run(cli.announce("tok", "300000000000000009", "hi", pin=True, client_factory=client_factory(log)))
    assert rc == 0 and ("fetch", 300000000000000009) in log


def test_boundary_2000_posts_and_2001_refused(monkeypatch, capsys):
    posted = []

    async def fake(token, channel, text, pin=False, client_factory=None):
        posted.append(len(text))
        return 0
    monkeypatch.setattr(cli, "announce", fake)
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "sekrit-token-value")
    rc, _ = _run(["announce", "--channel", "1"], "x" * 2000, monkeypatch, capsys)
    assert rc == 0 and posted == [2000]
    rc, out = _run(["announce", "--channel", "1"], "x" * 2001, monkeypatch, capsys)
    assert rc == 2 and posted == [2000] and "2001" in out.err and "sekrit-token-value" not in out.err + out.out


def test_whitespace_only_is_empty(monkeypatch, capsys):
    rc, _ = _run(["announce", "--channel", "1"], "  \n\t ", monkeypatch, capsys)
    assert rc == 2


def test_non_numeric_channel_refused(monkeypatch, capsys):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "sekrit-token-value")
    rc, out = _run(["announce", "--channel", "general"], "hi", monkeypatch, capsys)
    assert rc == 2 and "sekrit-token-value" not in out.err + out.out


@pytest.mark.parametrize("kw", [{"channel_error": discord.Forbidden(SimpleNamespace(status=403, reason="x"), "no")},
                                {"channel_error": discord.NotFound(SimpleNamespace(status=404, reason="x"), "gone")},
                                {"send_error": discord.Forbidden(SimpleNamespace(status=403, reason="x"), "no")},
                                {"fail_pin": True}])
def test_token_never_echoed_on_errors(kw, capsys):
    log = []
    tok = "sekrit-token-value"
    rc = asyncio.run(cli.announce(tok, "1", "hi", pin=True, client_factory=client_factory(log, **kw)))
    out = capsys.readouterr()
    assert rc == 1 and tok not in out.out + out.err and ("close",) in log


def test_dry_run_never_needs_or_prints_token(monkeypatch, capsys):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "sekrit-token-value")
    rc, out = _run(["announce", "--dry-run"], "hello", monkeypatch, capsys)
    assert rc == 0 and "sekrit-token-value" not in out.out + out.err


def test_send_forbidden_reports_403(capsys):
    log = []
    err = discord.Forbidden(SimpleNamespace(status=403, reason="x"), "no")
    assert asyncio.run(cli.announce("t", "1", "hi", client_factory=client_factory(log, send_error=err))) == 1
    assert "403" in capsys.readouterr().err


def _factory_raising_at_login(err):
    class C:
        async def login(self, token):
            raise err

        async def close(self):
            pass
    return C


@pytest.mark.parametrize("err,msg", [(discord.LoginFailure("Improper token has been passed."), "refused the bot token"),
                                     (discord.HTTPException(SimpleNamespace(status=400, reason="x"), "bad"), "Discord error 400")])
def test_login_or_http_errors_are_one_plain_line(err, msg, capsys):
    assert asyncio.run(cli.announce("SECRET-T0KEN", "1", "hi", client_factory=_factory_raising_at_login(err))) == 1
    e = capsys.readouterr().err
    assert msg in e and "Traceback" not in e and "SECRET-T0KEN" not in e


def test_category_channel_refused_plainly(capsys):
    class C:
        async def login(self, token):
            pass

        async def fetch_channel(self, cid):
            return object()                             # a category: no .send

        async def close(self):
            pass
    assert asyncio.run(cli.announce("tok", "1", "hi", client_factory=C)) == 1
    assert "text channel" in capsys.readouterr().err
