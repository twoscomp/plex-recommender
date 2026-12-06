"""pick-explainer T7: prompts, the LiteLLM client, config and the key. No network: a mock transport."""

import inspect
import json
import logging
import time

import httpx
import pytest
from test_explain_check import NAMES, facts

from recommender.config import ConsoleSecrets, Explain
from recommender.explainer import client as client_mod
from recommender.explainer import generate, prompt
from recommender.explainer.client import LiteLlm, explainer_active
from recommender.explainer.labels import model_label

KEY = "sk-test-SECRET-KEY-1234"
GOOD_WHY = {"main": "{pick} came mostly from {top_factor}.", "lineage": "{pick} {seed1_link}, and it {seed1_shared}.",
            "selection": "It was {rank} and became {order}, in {slot}.", "gaps": None}
BAD_WHY = {"main": "{pick} is for Marisol, who loved {seed1}.", "lineage": None, "selection": None, "gaps": None}


class Recorder:
    """A mock transport: records each request and answers from a list of (status, body-or-callable)."""

    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status, body = self.answers.pop(0) if self.answers else (500, "no more answers")
        if callable(body):
            return body(request)
        if isinstance(body, dict):
            return httpx.Response(status, json=body)
        return httpx.Response(status, text=body)

    def bodies(self):
        return [json.loads(r.content) for r in self.requests]


def chat(data, model="qwen3.6-35b-a3b"):
    content = data if isinstance(data, str) else json.dumps(data)
    return {"model": model, "choices": [{"message": {"content": content}}]}


def llm(rec: Recorder) -> LiteLlm:
    return LiteLlm("http://litellm.test/v1/", KEY, "home-ai", transport=httpx.MockTransport(rec))


def test_request_model_home_ai_json_mode_not_streaming():
    rec = Recorder((200, chat(GOOD_WHY)))
    a = llm(rec).ask(prompt.why_messages(facts("lineage")), timeout_s=5)
    assert a.ok and a.data == GOOD_WHY
    r = rec.requests[0]
    assert str(r.url) == "http://litellm.test/v1/chat/completions" and r.headers["authorization"] == f"Bearer {KEY}"
    b = rec.bodies()[0]
    assert b["model"] == "home-ai" and b["stream"] is False and b["response_format"] == {"type": "json_object"}
    assert b["temperature"] == 0.2 and b["max_tokens"] == 4000 and b["chat_template_kwargs"] == {"enable_thinking": False}


def test_every_request_names_home_ai_only():
    """Why, the corrective retry and About: every body names home-ai; the client source holds no other model name."""
    rec = Recorder((200, chat(BAD_WHY)), (200, chat(GOOD_WHY)), (200, chat({"known": True, "about": "A quiet drama."})))
    c = llm(rec)
    w = generate.write_why(c, facts("lineage"), NAMES, timeout_s=5)
    generate.write_about(c, {"title": "T", "original_title": None, "year": 2021, "kind": "film"}, NAMES, timeout_s=5)
    assert w.status == "ok" and w.calls == 2
    assert [b["model"] for b in rec.bodies()] == ["home-ai"] * 3
    src = inspect.getsource(client_mod).lower()
    assert not any(m in src for m in ("qwen", "haiku", "gemini", "gpt", "claude", "sonnet", "llama"))


def test_request_body_has_no_feedback_or_ids():
    p = facts("lineage")
    p["pick"]["reason"] = "Because Marisol, Teodor and 3 others finished Paper Lanterns"
    rec = Recorder((200, chat(GOOD_WHY)))
    llm(rec).ask(prompt.why_messages(p), timeout_s=5)
    blob = rec.bodies()[0]["messages"][1]["content"]                 # the facts message (the rules name verbs to avoid)
    for banned in ("Marisol", "Teodor", "Linnea", "Ferdinand", "finished", "Because", "tmdb_id", "feedback", "plex",
                   "discord", "overview", "2021", "2026"):
        assert banned not in blob, banned
    assert "{seed1_link}" in blob and "is recommended from Paper Lanterns on TMDB" in blob   # tokens with their words


def test_about_prompt_has_no_overview_facts_or_names(tmp_path):
    from test_replay import recorded_run

    from recommender.clients.tmdb import Tmdb
    d, run, live = recorded_run(tmp_path)
    c = live[0].picks[0].c
    d.conn.execute("INSERT OR REPLACE INTO http_cache (key, body, fetched_at) VALUES (?, ?, 1)",
                   (Tmdb.details_key(c.media_type, c.tmdb_id),
                    json.dumps({"original_title": "Le Port Tranquille", "overview": "SECRET OVERVIEW"})))
    f = prompt.about_facts(d, c.media_type, c.tmdb_id, "The Quiet Harbour", 2021)
    assert f == {"title": "The Quiet Harbour", "original_title": "Le Port Tranquille", "year": 2021,
                 "kind": "film" if c.media_type == "movie" else "series", "overview": None, "genres": [],
                 "compare_with": []}
    blob = prompt.about_messages(f)[1]["content"]                    # the facts (the rules list words to avoid)
    for banned in ("SECRET OVERVIEW", "Marisol", "seed", "rank", "score", "trending"):
        assert banned not in blob, banned


def test_why_prompt_asks_for_tokens_not_knowledge():
    sys_prompt = prompt.why_messages(facts("lineage"))[0]["content"]
    for must in ("placeholders", "Write the placeholder itself", "No outside knowledge", "Never write about people",
                 "Never type a title", '"main"', '"lineage"', '"selection"', '"gaps"', "full stop"):
        assert must in sys_prompt, must
    view = prompt.why_view(facts("lineage"))
    assert "{seed1_finished}" not in view["placeholders"] and "{seed1_engaged}" not in view["placeholders"]
    assert view["placeholders"]["{slot}"] == "the regular slot" and "{gaps}" not in view["placeholders"]
    assert prompt.why_view(facts("partial_lineage"))["placeholders"]["{gaps}"].startswith("seed weights not recorded")


@pytest.mark.parametrize("model,base,label", [
    ("qwen3.6-35b-a3b", None, "the desktop model (Qwen 3.6)"), ("claude-haiku-5-5", None, "Claude Haiku 5.5 (cloud)"),
    ("gemini-3-flash", None, "Gemini (cloud)"), (None, None, "provider chosen by LiteLLM"),
    ("home-ai", None, "provider chosen by LiteLLM"), ("home-ai", "http://desktop:8080/qwen", "the desktop model (Qwen 3.6)")])
def test_model_label_mapping(model, base, label):
    assert model_label(model, base) == label


def test_label_from_response_and_header():
    rec = Recorder((200, lambda r: httpx.Response(200, json=chat(GOOD_WHY, model="home-ai"),
                                                  headers={"x-litellm-model-api-base": "https://api.anthropic.com/claude-haiku"})))
    a = llm(rec).ask([{"role": "user", "content": "x"}], timeout_s=5)
    assert a.label == "Claude Haiku 5.5 (cloud)" and a.model == "home-ai"


def test_timeout_is_no_answer():
    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)
    rec = Recorder((200, slow))
    a = llm(rec).ask([{"role": "user", "content": "x"}], timeout_s=1)
    assert a.kind == "timeout" and not a.ok and len(rec.requests) == 1


def test_total_deadline_enforced_on_a_trickling_body(monkeypatch):
    """httpx limits each read, not the total: a body that trickles past the deadline is abandoned."""
    clock = iter([0.0, 0.0, 0.5, 2.0, 3.0, 4.0, 5.0])
    monkeypatch.setattr(client_mod, "_clock", lambda: next(clock))

    class Trickle(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"model": "x", '
            yield b'"choices": []}'
    rec = Recorder((200, lambda r: httpx.Response(200, stream=Trickle())))
    assert llm(rec).ask([{"role": "user", "content": "x"}], timeout_s=1).kind == "timeout"


@pytest.mark.parametrize("answer,kind", [
    ((401, {"error": "bad key"}), "auth"), ((403, "forbidden"), "auth"), ((429, "slow down"), "rate_limited"),
    ((500, "boom"), "server_error"), ((503, "down"), "server_error"),
    ((400, {"error": {"message": "Budget has been exceeded! Current cost: 5.1, Max budget: 5.0"}}), "budget"),
    ((400, {"error": {"message": "invalid request"}}), "bad_request"),
    ((200, chat("not json at all")), "bad_json"), ((200, chat("[1, 2]")), "bad_json"), ((200, {"no": "choices"}), "bad_json"),
])
def test_errors_classified_no_answer(answer, kind):
    rec = Recorder(answer, (200, chat(GOOD_WHY)))
    w = generate.write_why(llm(rec), facts("lineage"), NAMES, timeout_s=5)
    assert (w.status, w.kind, w.calls) == ("no_answer", kind, 1)
    assert len(rec.requests) == 1                                   # no second request to anything


def test_unreachable_is_no_answer():
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)
    rec = Recorder((200, refuse))
    assert llm(rec).ask([{"role": "user", "content": "x"}], timeout_s=5).kind == "unreachable"


def test_key_never_logged_or_in_exceptions(caplog):
    caplog.set_level(logging.DEBUG)
    for answer in ((401, {"error": f"bad key {KEY}"}), (500, f"echo {KEY}"), (200, chat("nope"))):
        a = llm(Recorder(answer)).ask([{"role": "user", "content": "x"}], timeout_s=5)
        assert KEY not in repr(a) and KEY not in str(a.__dict__)
    def boom(request):
        raise httpx.ConnectError(f"refused with {request.headers['authorization']}", request=request)
    llm(Recorder((200, boom))).ask([{"role": "user", "content": "x"}], timeout_s=5)
    assert KEY not in caplog.text and "sk-test" not in caplog.text
    assert KEY not in repr(llm(Recorder()))


def test_corrective_retry_once_one_unit():
    rec = Recorder((200, chat(BAD_WHY)), (200, chat(BAD_WHY)), (200, chat(GOOD_WHY)))
    w = generate.write_why(llm(rec), facts("lineage"), NAMES, timeout_s=5)
    assert w.status == "withheld" and w.calls == 2 and len(rec.requests) == 2     # never a third call
    assert "viewer_free" in w.codes and "viewer_free" in w.retry_codes
    retry = rec.bodies()[1]["messages"]
    assert retry[-2]["role"] == "assistant" and "Marisol" in retry[-2]["content"]
    assert "withheld" in retry[-1]["content"] and "“Marisol”" in retry[-1]["content"]   # the offending word, quoted
    assert retry[:2] == rec.bodies()[0]["messages"]                                    # same facts, same rules


def test_retry_passes_and_no_answer_on_retry_keeps_the_codes():
    rec = Recorder((200, chat(BAD_WHY)), (200, chat(GOOD_WHY)))
    w = generate.write_why(llm(rec), facts("lineage"), NAMES, timeout_s=5)
    assert w.status == "ok" and w.codes and w.segments and w.label == "the desktop model (Qwen 3.6)"
    rec = Recorder((200, chat(BAD_WHY)), (500, "down"))
    w = generate.write_why(llm(rec), facts("lineage"), NAMES, timeout_s=5)
    assert (w.status, w.kind) == ("withheld", "server_error") and w.codes


def test_about_results():
    f = {"title": "The Quiet Harbour", "original_title": None, "year": 2021, "kind": "film"}
    for data, status in (({"known": True, "about": "A quiet harbour mystery."}, "ok"), ({"known": False}, "unknown"),
                         ({"known": True, "about": "Marisol picked it."}, "withheld")):
        r = generate.write_about(llm(Recorder((200, chat(data)))), f, NAMES, timeout_s=5)
        assert r.status == status, data
    assert generate.write_about(llm(Recorder((500, "x"))), f, NAMES, timeout_s=5).status == "no_answer"


def test_daily_limit_validated_le_100():
    assert Explain().daily_limit == 100
    for bad in (101, 0, -1):
        with pytest.raises(ValueError):
            Explain(daily_limit=bad)
    with pytest.raises(ValueError):
        Explain(batch_timeout_s=200)                 # 3 calls must fit inside the 600 s attempt sweep
    from recommender.explainer.store import STALE_S
    assert 3 * Explain.model_fields["batch_timeout_s"].metadata[1].le < STALE_S


def test_missing_key_explainer_off(monkeypatch):
    for k in ("TMDB_API_KEY", "TAUTULLI_API_KEY", "PLEX_TOKEN", "SEERR_API_KEY"):
        monkeypatch.setenv(k, "x")
    monkeypatch.delenv("LITELLM_API_KEY", raising=False)
    s = ConsoleSecrets.from_env()
    assert s.litellm_api_key == ""

    class Cfg:
        explain = Explain(enabled=True)
        urls = type("U", (), {"litellm": "http://litellm.test/v1"})
    assert not explainer_active(Cfg, s.litellm_api_key)
    monkeypatch.setenv("LITELLM_API_KEY", KEY)
    assert explainer_active(Cfg, ConsoleSecrets.from_env().litellm_api_key)
    Cfg.urls = type("U", (), {"litellm": ""})                        # no LiteLLM URL: off (T7 review)
    assert not explainer_active(Cfg, KEY)
    Cfg.urls = type("U", (), {"litellm": "http://litellm.test/v1"})
    Cfg.explain = Explain(enabled=False)
    assert not explainer_active(Cfg, KEY)
    assert Explain().enabled is False                               # the master switch is off by default (plan §2.8)


def test_engine_ignores_the_explain_section():
    import recommender.cli as cli
    import recommender.pipeline as pipeline
    for mod in (pipeline, cli):
        assert ".explain." not in inspect.getsource(mod) and "cfg.explain" not in inspect.getsource(mod)


def test_example_config_has_the_section():
    import yaml

    from recommender.config import Config
    from pathlib import Path
    c = Config.model_validate(yaml.safe_load((Path(__file__).parent.parent / "config.example.yaml").read_text()))
    assert c.explain.model == "home-ai" and c.explain.daily_limit == 100 and not c.explain.enabled
    assert c.explain.batch_window_h == 2                            # the plan's name (§2.5, §2.8)


def test_prompt_version_exists():
    assert isinstance(prompt.PROMPT_VERSION, int) and prompt.PROMPT_VERSION >= 1     # explanation.prompt_version INT


def test_about_timeout_uses_the_given_deadline():
    started = time.monotonic()
    def slow(request):
        raise httpx.ConnectTimeout("t", request=request)
    r = generate.write_about(llm(Recorder((200, slow))), {"title": "T", "year": 2021}, NAMES, timeout_s=0.5)
    assert r.status == "no_answer" and r.kind == "timeout" and time.monotonic() - started < 5


# ---- T7 tester probes ----------------------------------------------------------------------------------------

from test_explain_check import GOOD  # noqa: E402

VARIANTS = ["lineage", "new_release", "new_release_ahead", "diversity", "llm", "discover", "trending", "anticipated",
            "pin", "multi_source", "title_it", "lineage_skipped_pin", "partial_lineage"]
MSG = [{"role": "user", "content": "x"}]


def test_response_without_model_field_is_ok_with_unknown_label():
    a = llm(Recorder((200, {"choices": [{"message": {"content": json.dumps(GOOD_WHY)}}]}))).ask(MSG, timeout_s=5)
    assert a.ok and a.model is None and a.label == "provider chosen by LiteLLM"


def test_non_string_model_field_does_not_crash():
    body = {"model": 7, "choices": [{"message": {"content": json.dumps(GOOD_WHY)}}]}
    a = llm(Recorder((200, body))).ask(MSG, timeout_s=5)
    assert a.ok and a.model is None


def test_json_wrapped_in_code_fences_is_unwrapped():
    """Fenced or prose-wrapped JSON (the cloud fallback, R5) is unwrapped to its outermost object (T7 review)."""
    for content in ("```json\n" + json.dumps(GOOD_WHY) + "\n```", "Here you go: " + json.dumps(GOOD_WHY) + " Thanks"):
        a = llm(Recorder((200, chat(content)))).ask(MSG, timeout_s=5)
        assert a.ok and a.data == GOOD_WHY
    assert llm(Recorder((200, chat("``` no object ```")))).ask(MSG, timeout_s=5).kind == "bad_json"


def test_200_with_error_object_is_no_answer():
    a = llm(Recorder((200, {"error": {"message": "upstream failed", "code": 500}}))).ask(MSG, timeout_s=5)
    assert not a.ok and a.kind == "bad_json"


def test_content_null_or_non_string_is_bad_json():
    for content in (None, 5, ["x"]):
        body = {"model": "m", "choices": [{"message": {"content": content}}]}
        assert llm(Recorder((200, body))).ask(MSG, timeout_s=5).kind == "bad_json"
    assert llm(Recorder((200, {"model": "m", "choices": []}))).ask(MSG, timeout_s=5).kind == "bad_json"
    assert llm(Recorder((200, "<html>proxy</html>"))).ask(MSG, timeout_s=5).kind == "bad_json"


def test_400_with_non_json_body_is_bad_request():
    assert llm(Recorder((400, "<html>Bad Request</html>"))).ask(MSG, timeout_s=5).kind == "bad_request"
    assert llm(Recorder((400, ""))).ask(MSG, timeout_s=5).kind == "bad_request"


def test_unicode_in_answer_round_trips():
    about = {"known": True, "about": "Un drame côtier tranquille à Marseille — 港の物語, with naïve charm."}
    a = llm(Recorder((200, chat(about)))).ask(MSG, timeout_s=5)
    assert a.ok and a.data == about
    raw = json.dumps(about, ensure_ascii=False).encode()          # raw UTF-8 on the wire, not \u escapes
    rec = Recorder((200, lambda r: httpx.Response(200, content=json.dumps(
        {"model": "m", "choices": [{"message": {"content": json.dumps(about, ensure_ascii=False)}}]},
        ensure_ascii=False).encode(), headers={"content-type": "application/json"})))
    assert llm(rec).ask(MSG, timeout_s=5).data == about and raw
    f = {"title": "Amélie — 日本", "original_title": "Le Fabuleux", "year": 2001, "kind": "film"}
    assert "Amélie" in prompt.about_messages(f)[1]["content"] and "\\u" not in prompt.about_messages(f)[1]["content"]


def test_deadline_with_slow_connect(monkeypatch):
    """A connect that eats the whole budget is a timeout, and the timeout httpx is given is the remaining time."""
    seen = {}
    def slow_connect(request):
        seen["timeout"] = request.extensions["timeout"]
        raise httpx.ConnectTimeout("connect", request=request)
    rec = Recorder((200, slow_connect))
    assert llm(rec).ask(MSG, timeout_s=3).kind == "timeout"
    assert 0 < seen["timeout"]["connect"] <= 3 and seen["timeout"]["read"] <= 3
    seen.clear()
    llm(Recorder((200, slow_connect))).ask(MSG, timeout_s=60)
    assert seen["timeout"]["connect"] == 10 and 59 < seen["timeout"]["read"] <= 60   # connect bounded at 10 s
    # already past the deadline before the request: no request is made at all
    monkeypatch.setattr(client_mod, "_clock", iter([0.0, 5.0]).__next__)
    rec2 = Recorder((200, chat(GOOD_WHY)))
    assert llm(rec2).ask(MSG, timeout_s=1).kind == "timeout" and rec2.requests == []


def test_retry_message_has_no_key_and_no_viewer_names():
    p = facts("lineage")
    rec = Recorder((200, chat(BAD_WHY)), (200, chat(GOOD_WHY)))
    generate.write_why(llm(rec), p, NAMES, timeout_s=5)
    retry_instruction = rec.bodies()[1]["messages"][-1]["content"]
    assert KEY not in json.dumps(rec.bodies())
    for n in ("Teodor", "Juniper", "Okonkwo", "Bea", "Linnea", "Ferdinand", "Rosalind"):
        assert n not in retry_instruction and n not in rec.bodies()[1]["messages"][1]["content"], n
    # the first answer is echoed back as the assistant turn: only the offending word the model itself produced
    assert "Marisol" in retry_instruction                       # describe_findings quotes the offending word


@pytest.mark.parametrize("variant", VARIANTS)
def test_why_view_for_every_facts_variant(variant):
    p = facts(variant)
    view = prompt.why_view(p)
    json.dumps(view)                                            # serialisable
    assert "{pick}" in view["placeholders"] and view["placeholders"]["{pick}"]
    for name in ("Marisol", "Teodor", "Linnea", "Ferdinand"):
        assert name not in json.dumps(view)
    assert all(v for v in view["placeholders"].values())
    assert len(view["seeds"]) == len(p["seeds"])
    assert prompt.why_messages(p)[1]["content"]


@pytest.mark.parametrize("name", ["lineage", "new_release", "diversity", "llm", "discover", "trending", "anticipated",
                                  "pin", "multi_source", "partial_lineage"])
def test_good_fixture_answers_pass_end_to_end(name):
    c = GOOD[name]
    p = facts(c["facts"])
    rec = Recorder((200, chat(c["fields"], model="home-ai")), (200, chat(BAD_WHY)))
    w = generate.write_why(llm(rec), p, NAMES, timeout_s=5)
    assert w.status == "ok" and w.calls == 1 and len(rec.requests) == 1 and w.segments and not w.codes
    assert w.fields == c["fields"]


def test_why_view_missing_pieces_no_names_no_years_no_reason():
    p = facts("lineage")
    p["pick"]["year"] = None
    p["pick"].pop("reason", None)
    p["pick"]["overview"] = ""
    for s in p["seeds"]:
        s["year"], s["finished_by"], s["engaged_by"] = None, [], []
    view = prompt.why_view(p)
    assert "{pick}" in view["placeholders"]
    assert "None" not in json.dumps(view["placeholders"])


def test_placeholders_all_render_to_words():
    p = facts("multi_source")
    p["rules"] = [{"kind": "pin", "date": "2026-12-02", "effect": "pinned by the owner"}]
    ph = prompt.placeholders(p)
    assert ph and all(isinstance(v, str) and v and "{" not in v for v in ph.values())


def _about_db(tmp_path):
    from test_replay import recorded_run
    d, run, live = recorded_run(tmp_path)
    c = live[0].picks[0].c
    return d, c


def test_about_facts_no_cache_row(tmp_path):
    d, c = _about_db(tmp_path)
    d.conn.execute("DELETE FROM http_cache")
    f = prompt.about_facts(d, c.media_type, c.tmdb_id, "The Quiet Harbour", 2021)
    assert f["original_title"] is None and f["title"] == "The Quiet Harbour" and f["year"] == 2021


def test_about_facts_empty_cache_body(tmp_path):
    from recommender.clients.tmdb import Tmdb
    d, c = _about_db(tmp_path)
    d.conn.execute("DELETE FROM http_cache")
    d.conn.execute("INSERT INTO http_cache (key, body, fetched_at) VALUES (?, '{}', 1)",
                   (Tmdb.details_key(c.media_type, c.tmdb_id),))
    f = prompt.about_facts(d, c.media_type, c.tmdb_id, "The Quiet Harbour", None)
    assert f["original_title"] is None and f["year"] is None


def test_about_facts_series_uses_original_name(tmp_path):
    from recommender.clients.tmdb import Tmdb
    d, c = _about_db(tmp_path)
    d.conn.execute("DELETE FROM http_cache")
    d.conn.execute("INSERT INTO http_cache (key, body, fetched_at) VALUES (?, ?, 1)",
                   (Tmdb.details_key("tv", 5), json.dumps({"original_name": "Orig", "overview": "SECRET"})))
    f = prompt.about_facts(d, "tv", 5, "Title", 2020)
    assert f == {"title": "Title", "original_title": "Orig", "year": 2020, "kind": "series", "overview": None, "genres": [], "compare_with": []}


def test_litellm_key_whitespace(monkeypatch):
    """A blank key (whitespace only) means no key: the explainer stays off (T7 review)."""
    for k in ("TMDB_API_KEY", "TAUTULLI_API_KEY", "PLEX_TOKEN", "SEERR_API_KEY"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("LITELLM_API_KEY", "   ")
    s = ConsoleSecrets.from_env()
    assert s.litellm_api_key == "   "
    cfg = type("C", (), {"explain": Explain(enabled=True), "urls": type("U", (), {"litellm": "http://l.test"})})
    assert explainer_active(cfg, s.litellm_api_key) is False


def test_engine_secrets_and_llm_untouched():
    """The engine's Secrets and Llm have exactly their old fields; the explain key lives only on ConsoleSecrets."""
    from recommender.config import Llm, Secrets
    assert list(Secrets.model_fields) == ["tmdb_api_key", "tautulli_api_key", "plex_token", "seerr_api_key",
                                          "radarr_api_key", "sonarr_api_key", "litellm_api_key", "kuma_push_url"]
    assert not any("explain" in f for f in Llm.model_fields)
    assert Secrets.model_fields["litellm_api_key"].default == ""


@pytest.mark.parametrize("answers", [
    [BAD_WHY, BAD_WHY, GOOD_WHY, GOOD_WHY],
    [BAD_WHY, GOOD_WHY, GOOD_WHY],
    [GOOD_WHY, GOOD_WHY],
    ["```not json", GOOD_WHY],
    [{"main": None}, {"main": None}, GOOD_WHY],
    [{}, {}, {}],
    [[1], [1]],
])
def test_write_why_never_more_than_two_calls(answers):
    rec = Recorder(*[(200, chat(a)) for a in answers])
    w = generate.write_why(llm(rec), facts("lineage"), NAMES, timeout_s=5)
    assert w.calls <= 2 and len(rec.requests) <= 2


def test_write_why_wrong_shaped_fields_do_not_raise():
    for bad in ({"main": 5, "lineage": ["x"]}, {"main": {"a": 1}}, {"unexpected": "x"}):
        rec = Recorder((200, chat(bad)), (200, chat(bad)))
        w = generate.write_why(llm(rec), facts("lineage"), NAMES, timeout_s=5)
        assert w.status in ("withheld", "ok") and len(rec.requests) <= 2



# --- T7 review ------------------------------------------------------------------------------------------

def test_per_request_timeout_reaches_httpx():
    rec = Recorder((200, chat(GOOD_WHY)))
    llm(rec).ask(MSG, timeout_s=42)
    t = rec.requests[0].extensions["timeout"]
    assert 41 < t["read"] <= 42 and t["connect"] == 10            # never httpx's 5 s default


@pytest.mark.parametrize("base,label", [
    ("https://api.anthropic.com", "Claude Haiku 5.5 (cloud)"), ("https://generativelanguage.googleapis.com/v1", "Gemini (cloud)"),
    ("http://192.168.1.20:8080/v1", "the desktop model (Qwen 3.6)"), ("http://10.0.0.5/v1", "the desktop model (Qwen 3.6)"),
    ("http://desktop.lan:8080", "the desktop model (Qwen 3.6)"), ("http://gamingpc:8080", "the desktop model (Qwen 3.6)"),
    ("https://api.example.com", "provider chosen by LiteLLM"), ("8.8.8.8", "provider chosen by LiteLLM")])
def test_model_label_by_realistic_api_base(base, label):
    assert model_label("home-ai", base) == label


def test_prompt_examples_and_source_sentences_pass_the_checks():
    """The prompt and the checker stay in step: the examples, and each source's exact words, pass check_why."""
    from test_explain_check import facts as F

    from recommender.explain import SOURCE_WORDS
    from recommender.explainer import check
    assert check.check_why(json.loads(prompt.EXAMPLE_SEEDS), F("lineage"), NAMES) == []
    assert check.check_why(json.loads(prompt.EXAMPLE_NO_SEEDS), F("trending"), NAMES) == []
    assert check.check_why(json.loads(prompt.EXAMPLE_GAPS), F("partial_lineage"), NAMES) == []
    variant = {"seed_recs": "lineage", "discover": "discover", "new_release": "new_release", "trending": "trending",
               "llm": "llm", "anticipated": "anticipated", "pin": "pin"}
    for key, words in SOURCE_WORDS.items():
        if key == "resurface":                # the explainer never writes for resurfaced titles (resurface T14)
            continue
        p = F(variant[key])
        fields = {"main": f"It is {words}.", "lineage": "{pick} {seed1_link}." if p["seeds"] else None}
        assert check.check_why(fields, p, NAMES) == [], key


def test_never_use_words_are_all_withheld():
    """Every word the prompt tells the model never to use is withheld by check.py (or the prompt lies)."""
    from test_explain_check import facts as F

    from recommender.explainer import check
    assert check.check_why({"main": "{pick} {seed1_link}, it."}, F("lineage"), NAMES) == []   # the base passes
    words = [w.split(" (")[0].strip() for part in prompt.NEVER_USE.split(";") for w in part.split(",")]
    for w in filter(None, words):
        assert check.check_why({"main": f"{{pick}} {{seed1_link}}, {w} it.".replace(", , ", ", ")}, F("lineage"), NAMES), w


def test_view_has_no_misleading_flags():
    view = prompt.why_view(facts("new_release"))
    assert "no_seed_title_led_here" not in view and "seed_titles_recorded" not in view



def test_console_secrets_never_print_keys():
    s = ConsoleSecrets(tmdb_api_key="x-secret-1", tautulli_api_key="x-secret-2", plex_token="x-secret-3",
                       seerr_api_key="x-secret-4", discord_bot_token="x-secret-5", litellm_api_key="x-secret-6")
    assert "x-secret" not in repr(s) and "x-secret" not in str(s)
