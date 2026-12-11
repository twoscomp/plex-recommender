"""The explainer's LiteLLM client (plan §2.4). One model name, `explain.model` (`home-ai`), on every request:
no model list, no fallback chain, no retry against another model. LiteLLM's routing picks the provider and
falls back to the cloud itself.

`LiteLlm.chat(messages, tools=..., timeout_s=...)` (ask-discuss) is one round of a tool loop: a `ChatTurn` with the
text and tool calls, or the same no-answer kinds.

`LiteLlm.ask(messages, timeout_s=...)` sends one non-streaming JSON-mode chat completion and returns an
`Answer`: the parsed JSON object and the answering model's label, or a "no answer" kind (timeout, unreachable,
auth, rate_limited, budget, server_error, bad_request, bad_json); it never raises. Errors are logged as status
and kind only: never the body, the prompt or the key.

`timeout_s` bounds the call: the connect gets at most 10 s, the wait for the response and each read at most
what's left, and the body is read in chunks and abandoned once the deadline passes. httpx can't enforce one
total, so a slow connect plus a slow first byte can stretch a call past `timeout_s` (at most about 2x); the
attempt sweep runs only when the single worker claims its next unit, so it never sweeps a unit still running.
The service (T8) passes each call the unit's remaining time.

A JSON answer wrapped in code fences or prose is unwrapped (the outermost {...}); bodies over 1 MB are refused.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from .labels import model_label

log = logging.getLogger(__name__)

NO_ANSWER_KINDS = ("timeout", "unreachable", "auth", "rate_limited", "budget", "server_error", "bad_request", "bad_json")
_BUDGET_WORDS = ("budget", "exceeded your", "max_budget", "spend")
MAX_BODY = 1_000_000
CONNECT_S = 10.0
CHAT_MAX_TOKENS = 1200                              # one tool-loop round: a few calls or a 120-word answer
_clock = time.monotonic                             # patched in tests


@dataclass
class Answer:
    kind: str                                       # "ok" or one of NO_ANSWER_KINDS
    data: dict[str, Any] | None = None              # the model's JSON object (ok only)
    model: str | None = None                        # the response's `model` field, as LiteLLM reports it
    label: str = ""                                 # model_label(...) for the page
    raw: str = ""                                   # the model's text (ok only; for the corrective retry)
    status: int | None = None

    @property
    def ok(self) -> bool:
        return self.kind == "ok"


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str                                  # the raw JSON string the model sent


@dataclass
class ChatTurn:
    kind: str                                       # "ok" or one of NO_ANSWER_KINDS
    content: str = ""
    calls: list[ToolCall] = field(default_factory=list)
    model: str | None = None
    label: str = ""
    status: int | None = None

    @property
    def ok(self) -> bool:
        return self.kind == "ok"


class _Deadline(Exception):
    pass


class _TooBig(Exception):
    pass


def parse_object(content: str) -> dict[str, Any]:
    """The model's JSON object; one wrapped in ```json fences or a sentence is unwrapped (the outermost {...}),
    as the cloud fallback sometimes answers (R5). Raises ValueError for anything else."""
    try:
        data = json.loads(content)
    except ValueError:
        start, end = content.find("{"), content.rfind("}")
        if start < 0 or end <= start:
            raise
        data = json.loads(content[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


class LiteLlm:
    def __init__(self, base_url: str, api_key: str, model: str = "home-ai", transport: httpx.BaseTransport | None = None,
                 label: str = "explainer"):
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.log_label = label                      # the log prefix only (discord-ask uses "ask")
        self._key = api_key.strip()
        self.model = model
        self._http = httpx.Client(transport=transport)

    def __repr__(self) -> str:                      # never the key
        return f"LiteLlm(url={self.url!r}, model={self.model!r})"

    def close(self) -> None:
        self._http.close()

    def body(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        return {"model": self.model, "messages": messages, "stream": False,
                "response_format": {"type": "json_object"}, "temperature": 0.2, "max_tokens": 4000,
                "chat_template_kwargs": {"enable_thinking": False}}

    def ask(self, messages: list[dict[str, str]], *, timeout_s: float) -> Answer:
        got = self._exchange(self.body(messages), timeout_s)
        if isinstance(got, Answer):
            return got
        resp, headers, status = got
        try:
            content = resp["choices"][0]["message"]["content"]
            data = parse_object(content)
        except (ValueError, KeyError, IndexError, TypeError):
            return self._no("bad_json", status)
        model = resp.get("model") if isinstance(resp.get("model"), str) else None
        return Answer("ok", data=data, model=model, label=model_label(model, headers.get("x-litellm-model-api-base")),
                      raw=content, status=status)

    def chat(self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]], tool_choice: str = "auto",
             timeout_s: float) -> ChatTurn:
        """One round of a tool loop (ask-discuss plan §2.1): `tools` in OpenAI's format, no JSON mode, thinking off.
        Returns the assistant's text and tool calls (arguments kept as the raw JSON string: the caller validates),
        or a no-answer kind like `ask()`. Never raises."""
        body = {"model": self.model, "messages": messages, "stream": False, "tools": tools, "tool_choice": tool_choice,
                "temperature": 0.3, "max_tokens": CHAT_MAX_TOKENS, "chat_template_kwargs": {"enable_thinking": False}}
        got = self._exchange(body, timeout_s)
        if isinstance(got, Answer):
            return ChatTurn(got.kind, status=got.status)
        resp, headers, status = got
        try:
            msg = resp["choices"][0]["message"]
            if not isinstance(msg, dict):
                raise TypeError
            content = msg.get("content")
            calls = []
            for c in msg.get("tool_calls") or []:
                fn = c.get("function") or {}
                name, args = fn.get("name"), fn.get("arguments")
                if not isinstance(name, str):
                    continue                        # a call with no name can't be run or answered: skipped
                if isinstance(args, dict):          # some providers send an object, not a string
                    args = json.dumps(args)
                calls.append(ToolCall(str(c.get("id") or f"call_{len(calls)}"), name,
                                      args if isinstance(args, str) else "{}"))
        except (KeyError, IndexError, TypeError, AttributeError):
            return ChatTurn("bad_json", status=status)
        model = resp.get("model") if isinstance(resp.get("model"), str) else None
        return ChatTurn("ok", content=content if isinstance(content, str) else "", calls=calls, model=model,
                        label=model_label(model, headers.get("x-litellm-model-api-base")), status=status)

    def _exchange(self, body: dict[str, Any], timeout_s: float) -> Answer | tuple[dict[str, Any], httpx.Headers, int]:
        """POST within the deadline: (the response JSON, headers, status), or a no-answer `Answer`."""
        deadline = _clock() + timeout_s
        try:
            status, text, headers = self._post(body, deadline)
        except (_Deadline, httpx.TimeoutException):
            return self._no("timeout")
        except _TooBig:
            return self._no("bad_json")
        except httpx.HTTPError:                     # connection refused, DNS, protocol errors
            return self._no("unreachable")
        if status in (401, 403):
            return self._no("auth", status)
        if status == 429:
            return self._no("rate_limited", status)
        if status >= 500:
            return self._no("server_error", status)
        if status >= 400:
            low = text.lower()
            return self._no("budget" if any(w in low for w in _BUDGET_WORDS) else "bad_request", status)
        try:
            resp = json.loads(text)
            if not isinstance(resp, dict):
                raise ValueError("not an object")
        except ValueError:
            return self._no("bad_json", status)
        return resp, headers, status

    def _post(self, body: dict[str, Any], deadline: float) -> tuple[int, str, httpx.Headers]:
        remaining = deadline - _clock()
        if remaining <= 0:
            raise _Deadline
        with self._http.stream("POST", self.url, json=body, headers={"Authorization": f"Bearer {self._key}"},
                               timeout=httpx.Timeout(remaining, connect=min(CONNECT_S, remaining))) as r:
            chunks, size = [], 0
            for chunk in r.iter_bytes():
                chunks.append(chunk)
                size += len(chunk)
                if size > MAX_BODY:
                    raise _TooBig
                if _clock() > deadline:
                    raise _Deadline
            return r.status_code, b"".join(chunks).decode("utf-8", "replace"), r.headers

    def _no(self, kind: str, status: int | None = None) -> Answer:
        log.warning("%s: no answer from LiteLLM (%s%s)", self.log_label, kind, f", HTTP {status}" if status else "")
        return Answer(kind, status=status)


def explainer_active(cfg: Any, api_key: str) -> bool:
    """The explainer runs only when `explain.enabled`, a LiteLLM URL and a (non-blank) key are present; otherwise
    the why page is exactly as before, with no written part and no queue."""
    return bool(cfg.explain.enabled and cfg.urls.litellm and (api_key or "").strip())
