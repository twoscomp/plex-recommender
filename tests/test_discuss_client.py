"""ask-discuss T3: `LiteLlm.chat`, one round of the tool loop. No network: a mock transport."""

import json

import httpx
import pytest
from test_explain_client import KEY, Recorder, chat, llm

TOOLS = [{"type": "function", "function": {"name": "search", "description": "d",
                                           "parameters": {"type": "object", "properties": {}}}}]
MSGS = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}]


def turn(content=None, calls=(), model="qwen4-35b-a3b"):
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = [{"id": i, "type": "function", "function": {"name": n, "arguments": a}}
                             for i, n, a in calls]
    return {"model": model, "choices": [{"message": msg, "finish_reason": "tool_calls" if calls else "stop"}]}


def test_chat_sends_tools_no_response_format():
    rec = Recorder((200, turn("hi")))
    t = llm(rec).chat(MSGS, tools=TOOLS, timeout_s=5)
    assert t.ok
    b = rec.bodies()[0]
    assert b["model"] == "home-ai" and b["tools"] == TOOLS and b["tool_choice"] == "auto" and b["stream"] is False
    assert "response_format" not in b
    assert b["chat_template_kwargs"] == {"enable_thinking": False} and b["max_tokens"] == 1200
    assert rec.requests[0].headers["authorization"] == f"Bearer {KEY}"


def test_chat_tool_choice_passed():
    rec = Recorder((200, turn("x")))
    llm(rec).chat(MSGS, tools=TOOLS, tool_choice="required", timeout_s=5)
    assert rec.bodies()[0]["tool_choice"] == "required"


def test_chat_parses_tool_calls():
    rec = Recorder((200, turn(None, [("c1", "search", '{"query": "broken eyes"}'), ("c2", "details", '{"id": 5}')])))
    t = llm(rec).chat(MSGS, tools=TOOLS, timeout_s=5)
    assert t.ok and t.content == ""
    assert [(c.id, c.name, json.loads(c.arguments)) for c in t.calls] == [
        ("c1", "search", {"query": "broken eyes"}), ("c2", "details", {"id": 5})]
    assert t.model == "qwen4-35b-a3b" and t.label


def test_chat_bad_arguments_json_kept_raw():
    rec = Recorder((200, turn(None, [("c1", "search", "{not json")])))
    t = llm(rec).chat(MSGS, tools=TOOLS, timeout_s=5)
    assert t.ok and t.calls[0].arguments == "{not json"       # the loop validates and answers with an error result


def test_chat_object_arguments_serialised():
    body = turn(None, [("c1", "search", "{}")])
    body["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = {"query": "x"}
    t = llm(Recorder((200, body))).chat(MSGS, tools=TOOLS, timeout_s=5)
    assert json.loads(t.calls[0].arguments) == {"query": "x"}


def test_chat_nameless_call_skipped_missing_id_numbered():
    body = turn(None, [("", "search", "{}")])
    body["choices"][0]["message"]["tool_calls"].append({"type": "function", "function": {"arguments": "{}"}})
    t = llm(Recorder((200, body))).chat(MSGS, tools=TOOLS, timeout_s=5)
    assert [(c.id, c.name) for c in t.calls] == [("call_0", "search")]


def test_chat_content_only():
    t = llm(Recorder((200, turn("Just text.")))).chat(MSGS, tools=TOOLS, timeout_s=5)
    assert t.ok and t.content == "Just text." and t.calls == []


@pytest.mark.parametrize("status,body,kind", [
    (401, "nope", "auth"), (429, "slow down", "rate_limited"), (500, "boom", "server_error"),
    (400, "Budget has been exceeded", "budget"), (400, "bad", "bad_request"), (200, "not json", "bad_json"),
    (200, {"choices": []}, "bad_json"), (200, {"choices": [{"message": "x"}]}, "bad_json"), (200, "[1]", "bad_json"),
])
def test_chat_error_mapping_same_as_ask(status, body, kind):
    t = llm(Recorder((status, body))).chat(MSGS, tools=TOOLS, timeout_s=5)
    assert not t.ok and t.kind == kind and t.calls == []


def test_chat_unreachable_and_timeout():
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)
    assert llm(Recorder((0, refuse))).chat(MSGS, tools=TOOLS, timeout_s=5).kind == "unreachable"
    assert llm(Recorder((0, slow))).chat(MSGS, tools=TOOLS, timeout_s=5).kind == "timeout"


def test_chat_body_cap(monkeypatch):
    import recommender.explainer.client as client_mod
    monkeypatch.setattr(client_mod, "MAX_BODY", 50)
    t = llm(Recorder((200, turn("x" * 200)))).chat(MSGS, tools=TOOLS, timeout_s=5)
    assert t.kind == "bad_json"


def test_ask_unchanged():
    rec = Recorder((200, chat({"a": 1})))
    a = llm(rec).ask(MSGS, timeout_s=5)
    assert a.ok and a.data == {"a": 1}
    assert rec.bodies()[0]["response_format"] == {"type": "json_object"} and "tools" not in rec.bodies()[0]
