"""discord-ask T2: the `ask:` config section and the console's secrets. No network."""

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from recommender.config import Ask, Config, ConsoleSecrets, ask_model_on, ask_wired, load_config

ROOT = Path(__file__).parent.parent
SECRETS = dict(tmdb_api_key="t", tautulli_api_key="a", plex_token="p", seerr_api_key="s")


def _example() -> dict:
    return yaml.safe_load((ROOT / "config.example.yaml").read_text())


def test_ask_defaults_off():
    a = Ask()
    assert not a.enabled and not a.requests_enabled
    assert (a.per_10min, a.per_day, a.owner_per_day, a.model_calls_per_day) == (5, 20, 50, 1000)
    assert (a.model, a.timeout_s, a.max_titles, a.question_days, a.answer_minutes) == ("home-ai", 175, 10, 30, 30)
    assert a.allow_discord_ids == [] and a.owner_plex_ids == []


def test_example_config_shows_every_ask_key_and_loads():
    ex = _example()
    assert set(ex["ask"]) == set(Ask.model_fields)
    cfg = Config.model_validate(ex)
    assert cfg.ask == Ask()                                  # the example documents the defaults


@pytest.mark.parametrize("field,value", [("max_titles", 11), ("question_days", 31), ("timeout_s", 181),
                                         ("timeout_s", 0), ("per_10min", 0), ("per_day", 0), ("owner_per_day", 0),
                                         ("model_calls_per_day", 1), ("concurrency", 0), ("answer_minutes", 0)])
def test_limits_validated(field, value):
    with pytest.raises(ValidationError):
        Ask(**{field: value})


def test_allow_list_takes_discord_ids_only():
    assert Ask(allow_discord_ids=[100000000000000001]).allow_discord_ids == ["100000000000000001"]
    for bad in (["someone"], ["12"], ["<@100000000000000001>"]):
        with pytest.raises(ValidationError):
            Ask(allow_discord_ids=bad)


def test_engine_loads_config_with_ask_section(tmp_path):
    ex = _example()
    ex["data_dir"] = str(tmp_path / "data")
    ex["ask"] = {"enabled": True, "requests_enabled": True, "owner_plex_ids": [1]}
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump(ex))
    cfg = load_config(p)
    assert cfg.ask.enabled and cfg.ask.requests_enabled and cfg.ask.owner_plex_ids == [1]
    ex.pop("ask")
    p.write_text(yaml.safe_dump(ex))
    assert load_config(p).ask == Ask()                       # a config without the section still loads


def test_secrets_repr_hides_keys():
    s = ConsoleSecrets(**SECRETS, discord_bot_token="bot-secret", litellm_api_key="llm-secret")
    shown = repr(s) + str(s)
    assert "bot-secret" not in shown and "llm-secret" not in shown and "seerr_api_key" not in shown
    assert "X-Api-User" in ConsoleSecrets.__doc__ and "asking user" in ConsoleSecrets.__doc__


def _cfg(enabled=True, guild="200000000000000001", litellm="http://litellm:4000"):
    ex = _example()
    ex["ask"] = {"enabled": enabled}
    ex["discord"]["guild_id"] = guild
    ex["urls"]["litellm"] = litellm
    return Config.model_validate(ex)


def test_ask_wired_needs_token_and_guild_not_enabled():
    full = ConsoleSecrets(**SECRETS, discord_bot_token="b", litellm_api_key="k")
    assert ask_wired(_cfg(), full) and ask_model_on(_cfg(), full)
    assert ask_wired(_cfg(enabled=False), full)        # switched off: the handlers still exist to say so (A9.4)
    assert not ask_wired(_cfg(guild=""), full)
    assert not ask_wired(_cfg(), ConsoleSecrets(**SECRETS, litellm_api_key="k"))         # no bot token
    no_key = ConsoleSecrets(**SECRETS, discord_bot_token="b")
    assert ask_wired(_cfg(), no_key) and not ask_model_on(_cfg(), no_key)                # no-model kinds only
    assert ask_wired(_cfg(litellm=""), full) and not ask_model_on(_cfg(litellm=""), full)


def test_timeout_bound_stays_under_the_stale_sweep():
    from recommender.ask.store import STALE_S
    import annotated_types
    le = next(m.le for m in Ask.model_fields["timeout_s"].metadata if isinstance(m, annotated_types.Le))
    assert le + 2 * 30 < STALE_S                       # plus a 30 s DB wait on each side


def test_limit_bounds_are_accepted_at_the_edge():
    a = Ask(max_titles=10, question_days=30, timeout_s=180, model_calls_per_day=2, per_10min=1)
    assert (a.max_titles, a.question_days, a.timeout_s, a.model_calls_per_day) == (10, 30, 180, 2)


def test_requests_switch_is_independent_of_the_master_switch():
    a = Ask(requests_enabled=True)
    assert a.requests_enabled and not a.enabled


@pytest.mark.parametrize("bad", ["100000000000000001", 100000000000000001, True, None, [True], [None], [1.5],
                                 ["100000000000000001 x"], [""]])
def test_allow_list_rejects_non_lists_and_odd_entries(bad):
    with pytest.raises(ValidationError):
        Ask(allow_discord_ids=bad)


def test_allow_list_strips_spaces_and_accepts_text_ids():
    assert Ask(allow_discord_ids=[" 100000000000000001 "]).allow_discord_ids == ["100000000000000001"]
    assert Ask(allow_discord_ids=[]).allow_discord_ids == []


def test_owner_plex_ids_must_be_ints():
    with pytest.raises(ValidationError):
        Ask(owner_plex_ids=["abc"])


def test_ask_model_on_is_capability_only_enabled_checked_per_question():
    full = ConsoleSecrets(**SECRETS, discord_bot_token="b", litellm_api_key="k")
    assert ask_model_on(_cfg(enabled=False), full)     # `enabled` is the handler's check, not the wiring's


def test_console_secrets_from_env_litellm_and_bot_optional(monkeypatch):
    for k, v in dict(TMDB_API_KEY="t", TAUTULLI_API_KEY="a", PLEX_TOKEN="p", SEERR_API_KEY="s").items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("LITELLM_API_KEY", raising=False)
    monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)
    s = ConsoleSecrets.from_env()
    assert s.litellm_api_key == "" and s.discord_bot_token == ""
    monkeypatch.setenv("LITELLM_API_KEY", "shared")
    assert ConsoleSecrets.from_env().litellm_api_key == "shared"
    assert "shared" not in repr(ConsoleSecrets.from_env())


def test_no_new_secret_for_ask():
    assert set(ConsoleSecrets.model_fields) == {"tmdb_api_key", "tautulli_api_key", "plex_token", "seerr_api_key",
                                                "discord_bot_token", "litellm_api_key",   # decision 1 = B
                                                "brave_search_api_key"}   # web-search W9 (owner, 2026-12-10)


@pytest.mark.parametrize("field,value", [("per_10min", 101), ("per_day", 1001), ("owner_per_day", 1001),
                                         ("model_calls_per_day", 2001), ("concurrency", 5), ("answer_minutes", 121),
                                         ("new_title_days", 3651), ("new_title_days", -1), ("model", "")])
def test_upper_bounds_and_empty_model_refused(field, value):
    with pytest.raises(ValidationError):
        Ask(**{field: value})


@pytest.mark.parametrize("bad", [None, [True], [None], "100000000000000001"])
def test_allow_list_odd_yaml_refused(bad):
    with pytest.raises(ValidationError):
        Ask(allow_discord_ids=bad)


def test_allow_list_strips_and_numbers_from_a_file(tmp_path):
    assert Ask(allow_discord_ids=[" 100000000000000001 "]).allow_discord_ids == ["100000000000000001"]
    ex = _example()
    ex["data_dir"] = str(tmp_path / "data")
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump(ex).replace("allow_discord_ids: []", "allow_discord_ids: [100000000000000001]"))
    assert load_config(p).ask.allow_discord_ids == ["100000000000000001"]


# --- ask-discuss T2 ----------------------------------------------------------------------------------------
def test_discuss_defaults_off():
    a = Ask()
    assert (a.discuss_enabled, a.discuss_rounds) == (False, 6)


@pytest.mark.parametrize("value", [0, 11])
def test_discuss_rounds_bounds(value):
    with pytest.raises(ValidationError):
        Ask(discuss_rounds=value)


def test_cap_default_1000():
    assert Ask().model_calls_per_day == 1000


def test_old_config_without_discuss_keys_loads():
    ex = _example()
    for k in ("discuss_enabled", "discuss_rounds"):
        ex["ask"].pop(k)
    ex["ask"]["model_calls_per_day"] = 200          # a pre-discuss prod value still validates and is kept
    a = Config.model_validate(ex).ask
    assert (a.discuss_enabled, a.discuss_rounds, a.model_calls_per_day) == (False, 6, 200)
