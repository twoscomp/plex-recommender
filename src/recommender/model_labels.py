"""Which model answered, in words (plan §2.4, E3.1): for the why page (the explainer) and the engine's run
report (T12). Labels only: nothing here is ever a request target (every request names `home-ai`; LiteLLM picks
the provider). Kept out of the clients so they hold no model name but the configured one."""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

UNKNOWN = "provider chosen by LiteLLM"
_LABELS = (("qwen", "the desktop model (Qwen 3.6)"), ("claude-haiku", "Claude Haiku 5.5 (cloud)"),
           ("haiku", "Claude Haiku 5.5 (cloud)"), ("gemini", "Gemini (cloud)"))


_HOSTS = (("anthropic.com", "Claude Haiku 5.5 (cloud)"), ("googleapis.com", "Gemini (cloud)"))
DESKTOP = "the desktop model (Qwen 3.6)"


def _host_label(api_base: str | None) -> str | None:
    """By the provider's host (T7 review): a cloud API by its domain; a private address or a LAN name (no dot,
    or .lan/.local/.home/.localdomain) is the desktop. No address is hard-coded."""
    if not api_base:
        return None
    host = (urlparse(api_base if "://" in api_base else "http://" + api_base).hostname or "").lower()
    for domain, label in _HOSTS:
        if host == domain or host.endswith("." + domain):
            return label
    try:
        if ipaddress.ip_address(host).is_private:
            return DESKTOP
    except ValueError:
        if host and ("." not in host or host.endswith((".lan", ".local", ".home", ".localdomain", ".internal"))):
            return DESKTOP
    return None


def model_label(model: str | None, api_base: str | None = None) -> str:
    """From the response's `model` field, else LiteLLM's `x-litellm-model-api-base` header. What LiteLLM
    reports for a fallback answer is unverified (R4): anything unrecognised gets the spec's wording."""
    text = (model or "").lower()
    for needle, label in _LABELS:
        if needle in text:
            return label
    return _host_label(api_base) or UNKNOWN
