"""One unit's model work (plan §2.4): the About call, the why call and at most one corrective retry, all to
`home-ai`, each checked. No storage here: the service (T8) claims the unit before and writes the result after.

- `write_why`: the why call (the model's exact copies of placeholder words taken back as placeholders first); if the checks withhold it, one retry with the reasons and offending words; if that
  is withheld too, the why part is withheld with both sets of codes. No answer (timeout, error, budget...) on
  the first call means no text at all; on the retry, the first answer's codes stand (withheld).
- `write_about`: one call; `{"known": false}` renders the fixed sentence; a failing check withholds the part.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import check, prompt, render
from .client import Answer, LiteLlm


@dataclass
class WhyResult:
    status: str                                     # ok | withheld | no_answer
    fields: dict[str, Any] | None = None            # the shown answer (ok)
    segments: list[render.Segment] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)  # the first answer's failures
    retry_codes: list[str] = field(default_factory=list)
    kind: str | None = None                         # the no-answer kind
    model: str | None = None
    label: str = ""
    calls: int = 0


@dataclass
class AboutResult:
    status: str                                     # ok | unknown | withheld | no_answer
    text: str | None = None
    codes: list[str] = field(default_factory=list)
    kind: str | None = None
    model: str | None = None
    label: str = ""


Timeout = float | Callable[[], float]               # a fixed per-call timeout, or the unit's remaining time (T8)
MIN_RETRY_S = 10.0                                  # the corrective retry runs only with at least this much time left


def _t(timeout_s: Timeout) -> float:
    return max(0.0, timeout_s() if callable(timeout_s) else timeout_s)


def _fields(a: Answer, payload: dict[str, Any]) -> dict[str, Any]:
    """The answer's fields with exact copies of placeholder words taken back as placeholders (`prompt.adopt_tokens`)."""
    return prompt.adopt_tokens(a.data, payload) if isinstance(a.data, dict) else {}


def write_why(llm: LiteLlm, payload: dict[str, Any], names: set[str], *, timeout_s: Timeout) -> WhyResult:
    msgs = prompt.why_messages(payload)
    first = llm.ask(msgs, timeout_s=_t(timeout_s))
    if not first.ok:
        return WhyResult("no_answer", kind=first.kind, calls=1)
    f1 = _fields(first, payload)
    found = check.findings_why(f1, payload, names)
    if not found:
        return WhyResult("ok", fields=f1, segments=render.render_why(f1, payload),
                         model=first.model, label=first.label, calls=1)
    codes = sorted({c for c, _ in found})
    if callable(timeout_s) and _t(timeout_s) < MIN_RETRY_S:   # a unit's deadline with no time left for a retry
        return WhyResult("withheld", codes=codes, kind="timeout", model=first.model, label=first.label, calls=1)
    second = llm.ask(prompt.retry_messages(msgs, first.raw, check.describe_findings(found)), timeout_s=_t(timeout_s))
    if not second.ok:
        return WhyResult("withheld", codes=codes, kind=second.kind, model=first.model, label=first.label, calls=2)
    f2 = _fields(second, payload)
    again = check.check_why(f2, payload, names)
    if again:
        return WhyResult("withheld", codes=codes, retry_codes=again, model=second.model, label=second.label, calls=2)
    return WhyResult("ok", fields=f2, segments=render.render_why(f2, payload),
                     codes=codes, model=second.model, label=second.label, calls=2)


def write_about(llm: LiteLlm, facts: dict[str, Any], names: set[str], *, timeout_s: Timeout,
                sources: list[dict[str, Any]] | None = None) -> AboutResult:
    """`sources` (web snippets that name this title and year): the web variant of the prompt (usage tuning 5)."""
    msgs = prompt.about_web_messages(facts, sources) if sources else prompt.about_messages(facts)
    a = llm.ask(msgs, timeout_s=_t(timeout_s))
    if not a.ok:
        return AboutResult("no_answer", kind=a.kind)
    others = tuple(c["year"] for c in facts.get("compare_with") or [] if isinstance(c.get("year"), int))
    codes = check.check_about(a.data, year=facts.get("year"), names=names, other_years=others)
    if codes:
        return AboutResult("withheld", codes=codes, model=a.model, label=a.label)
    if not a.data.get("known"):
        return AboutResult("unknown", text=render.ABOUT_UNKNOWN, model=a.model, label=a.label)
    return AboutResult("ok", text=render.render_about(a.data), model=a.model, label=a.label)
