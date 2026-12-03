"""pick-explainer T12: the engine's LLM nominations go through LiteLLM's `home-ai` group. No network."""

import json

import httpx
import pytest

from recommender import llm as llmmod
from recommender.clients.tmdb import Tmdb
from recommender.config import Config, Llm
from recommender.db import DB
from recommender.llm import LlmSource
from recommender.profile import Seed, TasteProfile


def cfg():
    c = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": "",
                                        "litellm": "http://litellm.test/v1"}})
    c.llm.retry_after_s = 0
    return c


def profile():
    return TasteProfile("movie", "2026-11-29", 1, {"Drama": 1.0}, {"en": 1.0}, {}, 0.0, {}, [1.0],
                        seeds=[Seed(1, "movie", "A", 2000, 1.0, 1, 1, 1.0, ["Drama"], "en")])


def tmdb(d):
    def answer(r):                                   # "B" (2001) resolves to id 77
        if r.url.path.endswith("/search/movie"):
            return httpx.Response(200, json={"results": [{"id": 77, "title": "B", "release_date": "2001-05-01"}]})
        return httpx.Response(200, json={})
    return Tmdb("k", d, transport=httpx.MockTransport(answer))


ANSWER = {"suggestions": [{"title": "B", "year": 2001, "why": "a quiet drama"}]}


class Post:
    """Stands in for httpx.post: records each body and answers from a list."""

    def __init__(self, *answers):
        self.answers, self.bodies = list(answers), []

    def __call__(self, url, json=None, headers=None, timeout=None):
        self.bodies.append(json)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return httpx.Response(200, json=a, request=httpx.Request("POST", url))


def chat(model):
    return {"model": model, "choices": [{"message": {"content": json.dumps(ANSWER)}}]}


def test_default_model_home_ai():
    assert Llm().model == "home-ai"
    import yaml
    from pathlib import Path
    ex = yaml.safe_load((Path(__file__).parent.parent / "config.example.yaml").read_text())
    assert ex["llm"]["model"] == "home-ai"


def test_every_engine_request_names_home_ai_only(tmp_path, monkeypatch):
    """Both attempts of the existing retry name home-ai; no other model, no fallback chain in our code."""
    d = DB(tmp_path / "e.db")
    post = Post(httpx.ConnectError("down"), chat("qwen3.6-35b-a3b"))
    monkeypatch.setattr(llmmod.httpx, "post", post)
    out, stats = LlmSource(cfg(), "key", d, tmdb(d)).suggestions("movie", profile())
    assert [b["model"] for b in post.bodies] == ["home-ai", "home-ai"] and out
    src = open(llmmod.__file__).read().lower()
    assert not any(m in src for m in ("qwen", "haiku", "gemini", "gpt-", "claude"))


def test_answering_model_recorded_in_stats(tmp_path, monkeypatch):
    d = DB(tmp_path / "e.db")
    monkeypatch.setattr(llmmod.httpx, "post", Post(chat("qwen3.6-35b-a3b")))
    _, stats = LlmSource(cfg(), "key", d, tmdb(d)).suggestions("movie", profile())
    assert stats["model"] == "qwen3.6-35b-a3b"
    monkeypatch.setattr(llmmod.httpx, "post", Post())                # a second ask the same week: the cache
    _, stats = LlmSource(cfg(), "key", d, tmdb(d)).suggestions("movie", profile())
    assert stats["model"] == "cached"


def test_model_not_reported(tmp_path, monkeypatch):
    d = DB(tmp_path / "e.db")
    monkeypatch.setattr(llmmod.httpx, "post", Post({"choices": [{"message": {"content": json.dumps(ANSWER)}}]}))
    _, stats = LlmSource(cfg(), "key", d, tmdb(d)).suggestions("movie", profile())
    assert stats["model"] == "not reported"


def test_home_ai_fallback_answer_used_like_local(tmp_path, monkeypatch):
    """A cloud fallback (Haiku-labelled) answer resolves suggestions exactly like the desktop's."""
    results = {}
    for model in ("qwen3.6-35b-a3b", "claude-haiku-5-5"):
        d = DB(tmp_path / f"{model}.db")
        monkeypatch.setattr(llmmod.httpx, "post", Post(chat(model)))
        out, stats = LlmSource(cfg(), "key", d, tmdb(d)).suggestions("movie", profile())
        results[model] = ([o["result"]["id"] for o in out], stats["resolved"])
    assert results["qwen3.6-35b-a3b"] == results["claude-haiku-5-5"] == ([77], 1)


def test_config_hash_changes_with_model():
    """Documented: switching llm.model changes the config hash (a replay of an older run says so)."""
    from recommender.lineage import config_hash
    a, b = cfg(), cfg()
    b.llm.model = "qwen3.6-35b-a3b"
    assert config_hash(a) != config_hash(b)


def test_report_says_who_answered(tmp_path):
    from recommender.report import _answered
    assert _answered("qwen3.6-35b-a3b") == "answered by the desktop model (Qwen 3.6)"
    assert _answered("claude-haiku-5-5") == "answered by Claude Haiku 5.5 (cloud)"
    assert _answered("cached") == "cached answer"
    assert _answered("not reported") == "answered by provider chosen by LiteLLM"


def test_unavailable_after_both_attempts(tmp_path, monkeypatch):
    d = DB(tmp_path / "e.db")
    post = Post(httpx.ConnectError("down"), httpx.ConnectError("still down"))
    monkeypatch.setattr(llmmod.httpx, "post", post)
    out, stats = LlmSource(cfg(), "key", d, tmdb(d)).suggestions("movie", profile())
    assert out == [] and stats["error"] == "unavailable" and len(post.bodies) == 2   # no third try, no other model


@pytest.mark.parametrize("model", ["home-ai", "qwen3.6-35b-a3b"])
def test_request_names_the_configured_model(tmp_path, monkeypatch, model):
    """Each request body names llm.model (the cache-key behaviour is test_cached_answer_from_the_old_model_name_is_not_reused)."""
    d = DB(tmp_path / "e.db")
    c = cfg()
    c.llm.model = model
    post = Post(chat("x"))
    monkeypatch.setattr(llmmod.httpx, "post", post)
    LlmSource(c, "key", d, tmdb(d)).suggestions("movie", profile())
    assert post.bodies[0]["model"] == model


def test_chat_override_keeps_its_shape(tmp_path, monkeypatch):
    """Overrides of `_chat` (backfill's cache-only source, tests) return the answer dict, as before T12: no
    unpacking error, so no retry and no `retry_after_s` sleep."""
    d = DB(tmp_path / "e.db")
    c = cfg()
    c.llm.retry_after_s = 999
    monkeypatch.setattr(llmmod.time, "sleep", lambda s: (_ for _ in ()).throw(AssertionError("retried")))
    src = LlmSource(c, "key", d, tmdb(d))
    src._chat = lambda prompt: ANSWER
    out, stats = src.suggestions("movie", profile())
    assert [o["result"]["id"] for o in out] == [77] and stats["model"] == "not reported"


# ---- T12 first-pass additions: lineage, report, replay/backfill/preview, cache key, explain page, llm off ----

def _world_cycle(tmp_path, monkeypatch, model_reported="qwen3.6-35b-a3b"):
    """A real LlmSource (httpx.post patched) through run_cycle on the synthetic world, then persist_cycle."""
    from cycle_fixture import TODAY, fixture_transport, recommended, snapshot
    from test_backfill import _llm_answer
    from recommender import lineage
    from recommender.pipeline import run_cycle

    c = cfg()
    d = DB(tmp_path / "engine.db")
    run = d.start_run("run")
    t = Tmdb("k", d, transport=fixture_transport([]), retries=0)

    def post(url, json=None, headers=None, timeout=None):
        body = {"choices": [{"message": {"content": __import__("json").dumps(_llm_answer(json["messages"][1]["content"]))}}]}
        if model_reported:
            body["model"] = model_reported
        return httpx.Response(200, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(llmmod.httpx, "post", post)
    res = run_cycle(c, snapshot(), t, d, LlmSource(c, "key", d, t), today=TODAY, recommended=recommended())
    lineage.persist_cycle(d, run, res, cfg=c, snapshot_run_id=run, trigger="manual")
    inputs = json.loads(d.conn.execute("SELECT inputs FROM run_input WHERE run_id = ?", (run,)).fetchone()[0])
    return c, d, run, res, inputs


def test_run_input_records_model_per_lane(tmp_path, monkeypatch):
    c, d, run, res, inputs = _world_cycle(tmp_path, monkeypatch)
    assert {r.lane for r in res} == set(inputs["llm"]) and res
    assert all(v["stats"]["model"] == "qwen3.6-35b-a3b" for v in inputs["llm"].values())
    assert all(v["suggestions"] for v in inputs["llm"].values())               # non-vacuous: the answer was used
    # a second run the same week uses the cache: every lane says so
    monkeypatch.setattr(llmmod.httpx, "post", Post())
    from cycle_fixture import TODAY, fixture_transport, recommended, snapshot
    from recommender.pipeline import run_cycle
    t = Tmdb("k", d, transport=fixture_transport([]), retries=0)
    res2 = run_cycle(c, snapshot(), t, d, LlmSource(c, "key", d, t), today=TODAY, recommended=recommended())
    assert all(r.llm["model"] == "cached" for r in res2)


def test_run_input_not_reported_when_the_response_has_no_model(tmp_path, monkeypatch):
    *_, inputs = _world_cycle(tmp_path, monkeypatch, model_reported=None)
    assert all(v["stats"]["model"] == "not reported" for v in inputs["llm"].values())


def test_non_string_model_field_is_not_reported(tmp_path, monkeypatch):
    d = DB(tmp_path / "e.db")
    monkeypatch.setattr(llmmod.httpx, "post", Post({"model": 7, "choices": [{"message": {"content": json.dumps(ANSWER)}}]}))
    _, stats = LlmSource(cfg(), "key", d, tmdb(d)).suggestions("movie", profile())
    assert stats["model"] == "not reported"


def test_failed_lane_has_no_stale_model(tmp_path, monkeypatch):
    """A failed lane never reports a model (no 'answered by' next to 'failed'), and last_model from an
    earlier answer doesn't leak into it."""
    d = DB(tmp_path / "e.db")
    src = LlmSource(cfg(), "key", d, tmdb(d))
    monkeypatch.setattr(llmmod.httpx, "post", Post(chat("qwen3.6-35b-a3b")))
    src.suggestions("movie", profile())
    assert src.last_model == "qwen3.6-35b-a3b"
    d2 = DB(tmp_path / "e2.db")
    src.db = d2
    monkeypatch.setattr(llmmod.httpx, "post", Post(httpx.ConnectError("x"), httpx.ConnectError("y")))
    out, stats = src.suggestions("movie", profile())
    assert stats["error"] == "unavailable" and stats["model"] is None and src.last_model is None


def _report_row(llm_stats):
    import dataclasses
    from cycle_fixture import TODAY, FakeTmdb, recommended, snapshot
    from recommender.pipeline import run_cycle
    from recommender.report import LANE_TITLES, render_cycle
    r = run_cycle(cfg(), snapshot(), FakeTmdb(), None, None, today=TODAY, recommended=recommended())[0]
    text = render_cycle(cfg(), [dataclasses.replace(r, llm=llm_stats)], "2026-12-07", False)
    return next(l for l in text.splitlines() if l.startswith(f"| {LANE_TITLES[r.lane]} |"))


def test_report_cell_with_and_without_model():
    base = {"asked": 30, "resolved": 20, "survived_filters": 9, "picked": 2, "error": None}
    assert _report_row({**base, "model": "claude-haiku-5-5"}).endswith(
        "30 / 20 / 9 / 2 (answered by Claude Haiku 5.5 (cloud)) |")
    assert _report_row({**base, "model": "cached"}).endswith("30 / 20 / 9 / 2 (cached answer) |")
    assert _report_row(base).endswith("| 30 / 20 / 9 / 2 |")                  # old run, "given" stats: unchanged
    assert _report_row({**base, "model": None}).endswith("| 30 / 20 / 9 / 2 |")
    assert _report_row({"error": "disabled"}).endswith("| off |")
    assert "answered" not in _report_row({**base, "error": "unavailable", "model": None})
    assert _report_row({**base, "error": "unavailable"}).endswith("| failed (unavailable) |")


def test_llm_disabled_has_no_model_key_and_report_says_off(tmp_path):
    from cycle_fixture import TODAY, FakeTmdb, recommended, snapshot
    from recommender.pipeline import run_cycle
    res = run_cycle(cfg(), snapshot(), FakeTmdb(), None, None, today=TODAY, recommended=recommended())
    assert res and all("model" not in r.llm and r.llm["error"] == "disabled" for r in res)
    from recommender.report import LANE_TITLES, render_cycle
    text = render_cycle(cfg(), res, "2026-12-07", False)
    rows = [l for l in text.splitlines() if any(l.startswith(f"| {LANE_TITLES[r.lane]} |") for r in res)]
    assert len(rows) == len(res) and all(l.endswith("| off |") for l in rows)
    assert "answered" not in text and "cached answer" not in text


def test_replay_and_preview_make_no_llm_call(tmp_path, monkeypatch):
    """Recorded suggestions are used as given: no httpx.post at all (home-ai or otherwise)."""
    from test_replay import recorded_run
    from cycle_fixture import fixture_transport
    from recommender.explain import replay
    from recommender.preview import preview

    d, run, live = recorded_run(tmp_path)
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("httpx.post called"))
    monkeypatch.setattr(llmmod.httpx, "post", boom)
    monkeypatch.setattr(httpx, "post", boom)
    assert replay(d, run).identical
    t = Tmdb("k", d, transport=fixture_transport([]), retries=0)
    out = preview(d, cfg(), t, add={"kind": "seed_genre", "genre_id": 18})
    assert out["lanes"]


def test_backfill_makes_no_llm_call_and_uses_the_cache(tmp_path, monkeypatch):
    import test_backfill as tb
    from recommender.backfill import SourceDB, backfill_run
    target, b29, b7, picks, c = tb.world(tmp_path, llm=tb._llm_answer)
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("httpx.post called"))
    monkeypatch.setattr(llmmod.httpx, "post", boom)
    monkeypatch.setattr(httpx, "post", boom)
    rep = backfill_run(SourceDB(b29), target, 1, "manual", c)
    assert rep["matched_all"], rep
    inputs = json.loads(target.conn.execute("SELECT inputs FROM run_input WHERE run_id = 1").fetchone()[0])
    assert all(v["stats"]["model"] == "cached" for v in inputs["llm"].values())     # recorded as the cached answer


def test_cached_answer_from_the_old_model_name_is_not_reused(tmp_path, monkeypatch):
    """The cache key includes llm.model: after the switch to home-ai, last week's qwen-keyed answer is not
    served; the engine asks home-ai afresh (and the new answer is then cached under the new key)."""
    d = DB(tmp_path / "e.db")
    old = cfg()
    old.llm.model = "qwen3.6-35b-a3b"
    p1 = Post(chat("qwen3.6-35b-a3b"))
    monkeypatch.setattr(llmmod.httpx, "post", p1)
    LlmSource(old, "key", d, tmdb(d)).suggestions("movie", profile())
    assert [b["model"] for b in p1.bodies] == ["qwen3.6-35b-a3b"]
    p2 = Post(chat("claude-haiku-5-5"))
    monkeypatch.setattr(llmmod.httpx, "post", p2)
    new = cfg()
    new.llm.model = "home-ai"
    _, stats = LlmSource(new, "key", d, tmdb(d)).suggestions("movie", profile())
    assert [b["model"] for b in p2.bodies] == ["home-ai"] and stats["model"] == "claude-haiku-5-5"
    p3 = Post()
    monkeypatch.setattr(llmmod.httpx, "post", p3)
    _, stats = LlmSource(new, "key", d, tmdb(d)).suggestions("movie", profile())
    assert p3.bodies == [] and stats["model"] == "cached"


def test_backfill_of_a_run_made_under_the_old_model_name(tmp_path, monkeypatch):
    """A backup from before T12 holds its LLM answers under the old model name: the cache-only source finds them."""
    import test_backfill as tb
    from recommender.backfill import SourceDB, backfill_run
    real = tb.cfg

    def old_cfg(**over):
        c = real(**over)
        c.llm.model = "qwen3.6-35b-a3b"
        return c
    monkeypatch.setattr(tb, "cfg", old_cfg)
    target, b29, b7, picks, c = tb.world(tmp_path, llm=tb._llm_answer)
    now = real()
    now.urls.litellm = c.urls.litellm
    assert now.llm.model == "home-ai"
    rep = backfill_run(SourceDB(b29), target, 1, "manual", now)
    assert rep["matched_all"], rep


def test_why_page_llm_note_with_a_home_ai_era_run_input(tmp_path):
    """facts._llm_note reads suggestions only: stats carrying `model` (or an older run without it) change nothing."""
    from recommender.explainer.facts import _llm_note
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    for stats in ({"resolved": 1, "model": "claude-haiku-5-5"}, {"resolved": 1, "model": "cached"}, {"resolved": 1}):
        d.conn.execute("DELETE FROM run_input")
        d.conn.execute("INSERT INTO run_input (run_id, config_hash, config, inputs) VALUES (?, 'h', '{}', ?)",
                       (run, json.dumps({"llm": {"movie": {"suggestions": [{"result": {"id": 77}, "why": "a quiet drama"}],
                                                           "stats": stats}}})))
        assert _llm_note(d, run, "movie", 77) == "a quiet drama"
        assert _llm_note(d, run, "movie", 78) == "not recorded"



# --- T12 review ----------------------------------------------------------------------------------------

class PostWithHeader(Post):
    def __init__(self, answer, header):
        super().__init__(answer)
        self.header = header

    def __call__(self, url, json=None, headers=None, timeout=None):
        self.bodies.append(json)
        h = {"x-litellm-model-api-base": self.header} if self.header else {}
        return httpx.Response(200, json=self.answers.pop(0), headers=h, request=httpx.Request("POST", url))


@pytest.mark.parametrize("header,label", [
    ("http://192.168.1.20:8080/v1", "the desktop model (Qwen 3.6)"),
    ("https://api.anthropic.com", "Claude Haiku 5.5 (cloud)"),
    (None, "provider chosen by LiteLLM")])
def test_provider_label_from_the_api_base_header(tmp_path, monkeypatch, header, label):
    """LiteLLM may report the alias home-ai as the model (R4): the label comes from the api base, as in the
    explainer; only the label is kept, never the (LAN) address."""
    d = DB(tmp_path / "e.db")
    monkeypatch.setattr(llmmod.httpx, "post", PostWithHeader(chat("home-ai"), header))
    _, stats = LlmSource(cfg(), "key", d, tmdb(d)).suggestions("movie", profile())
    assert stats["model"] == "home-ai" and stats["provider"] == label
    assert "192.168" not in json.dumps(stats)
    from recommender.report import _answered
    assert _answered(stats["model"], stats["provider"]) == f"answered by {label}"


def test_nomination_prompt_has_no_usernames_or_ids():
    """The prompt may now reach a cloud model (spec §5 change): titles, years, genres and counts only."""
    from recommender.profile import SeedViewer
    seed = Seed(987654, "movie", "A", 2000, 1.0, 1, 1, 1.0, ["Drama"], "en")
    seed.viewers = [SeedViewer(user_name="alice_private", plex_user_id=123456789, finished=True, engagement=1.0)]
    assert seed.viewers[0].user_name == "alice_private"           # the name really is on the seed
    p = TasteProfile("movie", "2026-11-29", 1, {"Drama": 1.0}, {"en": 1.0}, {}, 0.0, {}, [1.0], seeds=[seed])
    text = llmmod.build_prompt("movie", p, 30) + llmmod.SYSTEM
    for banned in ("alice_private", "123456789", "987654"):
        assert banned not in text, banned
