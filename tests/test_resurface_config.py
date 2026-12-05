"""resurface T2: the config section. No network."""

import pytest
from pydantic import ValidationError

from recommender.config import Config, Resurface
from recommender.lineage import ENGINE_SECTIONS, config_hash

URLS = {"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}}


def test_resurface_defaults_off():
    r = Config.model_validate(URLS).resurface
    assert (r.enabled, r.per_week, r.min_days_on_server, r.started_pct) == (False, 1, 30, 10)
    assert r.rotation == ["movie", "tv", "movie", "anime_tv", "movie", "tv", "anime_movie"]
    assert (r.tag, r.past_tag) == ("resurfaced", "resurfaced-past")


@pytest.mark.parametrize("n,ok", [(-1, False), (0, True), (2, True), (3, False)])
def test_per_week_bounds_0_2(n, ok):
    if ok:
        assert Resurface(per_week=n).per_week == n
    else:
        with pytest.raises(ValidationError):
            Resurface(per_week=n)


@pytest.mark.parametrize("rot", [["movie"] * 6, ["movie"] * 8, ["movie"] * 6 + ["documentary"]])
def test_rotation_must_be_7_known_lanes(rot):
    with pytest.raises(ValidationError):
        Resurface(rotation=rot)


@pytest.mark.parametrize("tag,past", [("recommended", "x"), ("a", "a"), ("", "x"), ("a", "recommended-past")])
def test_tags_never_the_new_picks_tags(tag, past):
    with pytest.raises(ValidationError):
        Resurface(tag=tag, past_tag=past)


def test_engine_sections_include_resurface():
    assert "resurface" in ENGINE_SECTIONS
    a = Config.model_validate(URLS)
    b = Config.model_validate({**URLS, "resurface": {"enabled": True}})
    assert config_hash(a) != config_hash(b)


def test_old_stored_config_loads_without_resurface():
    """A run recorded before v9 has no `resurface` key in run_input.config: replay still loads it (defaults)."""
    old = Config.model_validate(URLS).model_dump(mode="json")
    old.pop("resurface")
    assert Config.model_validate(old).resurface.enabled is False


def test_example_config_has_resurface_off():
    import pathlib
    import yaml
    ex = yaml.safe_load((pathlib.Path(__file__).resolve().parents[1] / "config.example.yaml").read_text())
    assert ex["resurface"]["enabled"] is False and Resurface(**ex["resurface"]).per_week == 1


def test_per_week_zero_with_enabled_true_is_valid_and_hash_changes():
    base = Config.model_validate(URLS)
    z = Config.model_validate({**URLS, "resurface": {"enabled": True, "per_week": 0}})
    assert (z.resurface.enabled, z.resurface.per_week) == (True, 0)
    assert config_hash(z) != config_hash(base)                  # a decision-changing section is hashed


@pytest.mark.parametrize("field", ["past_tag", "leaving_soon_match", "personal_prefix", "own_collection_match"])
def test_empty_strings_refused(field):
    with pytest.raises(ValidationError):
        Resurface(**{field: ""})


def test_tags_checked_against_configured_output_tags():
    with pytest.raises(ValidationError):
        Config.model_validate({**URLS, "output": {"tags": ["mypicks"]}, "resurface": {"tag": "mypicks"}})
