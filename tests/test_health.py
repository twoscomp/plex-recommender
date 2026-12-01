"""/healthz conditions (T5, G3): each holds for the length of an outage and clears by itself."""

import json

import pytest
from fastapi.testclient import TestClient

from recommender.config import Config, ConsoleSecrets
from recommender.console import health as hm
from recommender.console.bot import BotState
from recommender.console.health import Health, clear_digest_failed, mark_digest_failed
from recommender.console.main import build
from recommender.console.supervisor import Supervisor
from recommender.db import DB
from recommender.feedback.store import FeedbackStore, kv_set


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


def _health(clock, bot=None, sup=None):
    db = DB(":memory:")
    return Health(db=db, supervisor=sup or Supervisor(), store=FeedbackStore(db, clock=clock),
                  discord_enabled=bot is not None, bot=bot, clock=clock, started_at=clock())


def _fresh_identity(h, clock):
    FeedbackStore(h.db).write_now(lambda c: kv_set(c, "identity_sync_last", json.dumps({"at": clock()})))


def test_gateway_down_15min_503_once(clock):
    st = BotState(enabled=True, clock=clock)
    h = _health(clock, bot=st)
    _fresh_identity(h, clock)
    states = []
    for minute in range(0, 31):                    # never connects for 30 minutes
        clock.t = 1_000_000.0 + minute * 60
        _fresh_identity(h, clock)
        states.append(h.check()[0])
    # healthy through the 15-minute grace, then unhealthy without flapping: one alert
    assert states[:16] == [True] * 16 and states[16:] == [False] * 15
    flips = sum(1 for a, b in zip(states, states[1:]) if a != b)
    assert flips == 1
    st.up()
    assert h.check()[0] is True                    # recovers by itself
    st.down()
    clock.t += 14 * 60
    assert h.check()[0] is True                    # a short blip doesn't alert
    clock.t += 2 * 60
    ok, body = h.check()
    assert not ok and body["problems"] == ["discord gateway down for 16 min"]


def test_bot_off_is_healthy(clock):
    h = _health(clock)
    _fresh_identity(h, clock)
    clock.t += 86400
    _fresh_identity(h, clock)
    ok, body = h.check()
    assert ok and body["discord"] == "off"


def test_digest_failure_sticky_until_success(clock):
    h = _health(clock)
    _fresh_identity(h, clock)
    s = FeedbackStore(h.db)
    s.write_now(lambda c: mark_digest_failed(c, "HTTP 403 Missing Access", clock()))
    for _ in range(3):
        clock.t += 3600
        _fresh_identity(h, clock)
        ok, body = h.check()
        assert not ok and body["problems"] == ["digest: not posted, failed, or edits failing (see the console)"]
    s.write_now(clear_digest_failed)
    assert h.check()[0] is True


def test_identity_sync_stale_after_3h(clock):
    h = _health(clock)
    assert h.check()[0] is True                    # just started: no sync yet is fine
    clock.t += hm.IDENTITY_STALE_S + 1
    ok, body = h.check()
    assert not ok and "identity sync: no successful pass" in body["problems"][0]
    _fresh_identity(h, clock)
    assert h.check()[0] is True


def test_poller_silence_over_30min_is_a_problem(clock):
    sup = Supervisor(clock=clock)
    sup.every("tautulli_poll", 600, lambda: None)
    h = _health(clock, sup=sup)
    _fresh_identity(h, clock)
    clock.t += 29 * 60
    _fresh_identity(h, clock)
    assert h.check()[0] is True
    clock.t += 2 * 60
    _fresh_identity(h, clock)
    ok, body = h.check()
    assert not ok and body["problems"] == ["tautulli_poll: no successful pass for 31 min"]
    sup.states()["tautulli_poll"].last_ok_at = clock()
    assert h.check()[0] is True


def test_corrupt_kv_values_dont_break_healthz(clock):
    h = _health(clock)
    _fresh_identity(h, clock)
    FeedbackStore(h.db).write_now(lambda c: kv_set(c, hm.DIGEST_FAILED_KEY, "[1, 2]"))
    assert h.check()[0] is True


def test_problem_texts_carry_no_ids(clock):
    st = BotState(enabled=True, clock=clock)
    h = _health(clock, bot=st)
    FeedbackStore(h.db).write_now(lambda c: mark_digest_failed(c, "channel 123456789012345678 gone", clock()))
    clock.t += hm.IDENTITY_STALE_S + 1
    _, body = h.check()
    assert "123456789012345678" not in json.dumps(body["problems"])


def test_console_with_token_reports_discord_state(tmp_path):
    cfg = Config.model_validate({"data_dir": str(tmp_path),
                                 "urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    secrets = ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="t", plex_token="t", seerr_api_key="t",
                             discord_bot_token="tok")
    app, _sup, health = build(cfg, secrets)
    assert app.state.bot is not None and health.bot is app.state.bot.state
    body = TestClient(app, base_url="http://localhost").get("/healthz").json()
    assert body["discord"] == "disconnected"
    health.bot.up()
    assert TestClient(app, base_url="http://localhost").get("/healthz").json()["discord"] == "connected"


def test_digest_failure_and_gateway_clear_independently(clock):
    st = BotState(enabled=True, clock=clock)
    h = _health(clock, bot=st)
    s = FeedbackStore(h.db)
    s.write_now(lambda c: mark_digest_failed(c, "x", clock()))
    clock.t += 20 * 60
    _fresh_identity(h, clock)
    ok, body = h.check()
    assert not ok and len(body["problems"]) == 2
    st.up()
    ok, body = h.check()
    assert not ok and body["problems"] == ["digest: not posted, failed, or edits failing (see the console)"]
    st.down()
    s.write_now(clear_digest_failed)
    ok, body = h.check()
    assert ok and body["discord"] == "disconnected"


def test_fatal_bot_is_503_even_when_connected_flag_set(clock):
    st = BotState(enabled=True, clock=clock)
    h = _health(clock, bot=st)
    _fresh_identity(h, clock)
    st.fatal = "login failed (check the bot token)"
    ok, body = h.check()
    assert not ok and body["problems"] == ["discord: login failed (check the bot token)"]


def test_identity_stale_boundary_and_recorded_at_wins(clock):
    h = _health(clock)
    _fresh_identity(h, clock)
    clock.t += hm.IDENTITY_STALE_S
    assert h.check()[0] is True                    # exactly 3 h: not yet
    clock.t += 1
    assert h.check()[0] is False


def test_poller_not_registered_is_not_a_problem(clock):
    h = _health(clock)
    _fresh_identity(h, clock)
    assert h.check()[0] is True


def test_healthz_http_503_for_gateway(tmp_path):
    cfg = Config.model_validate({"data_dir": str(tmp_path),
                                 "urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})
    secrets = ConsoleSecrets(tmdb_api_key="t", tautulli_api_key="t", plex_token="t", seerr_api_key="t",
                             discord_bot_token="tok")
    app, _sup, health = build(cfg, secrets)
    health.bot.fatal = "login failed (check the bot token)"
    r = TestClient(app, base_url="http://localhost").get("/healthz")
    assert r.status_code == 503 and "tok" not in r.text.replace("token", "")
