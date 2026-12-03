"""LLM candidate source: a model nominates lesser-known titles; it never ranks (design §4.3).

Every request names `llm.model`, by default LiteLLM's `home-ai` group (owner decision 2026-12-01): LiteLLM routes
it to the desktop model and falls back to the cloud by itself; there's no model chain or fallback here (both
attempts of the retry name the same model). The lane's stats record which model answered (`model`, as LiteLLM
reports it; "cached" when the week's cached answer was used), so the report and `run_input` say who nominated.

Responses are cached by prompt hash for 6 days, so a re-run in the same week (or a replay) sees the
same suggestions. Every suggestion must resolve on TMDB with a matching year (+-1) or it's dropped.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time

import httpx

from .clients.tmdb import Tmdb
from .config import Config
from .db import DB
from .ids import norm_title
from .lanes import media_type_of
from .model_labels import model_label
from .profile import TasteProfile

log = logging.getLogger(__name__)

LANE_WORDS = {
    "movie": "live-action or non-Japanese-animated feature films",
    "tv": "live-action or non-Japanese-animated TV series",
    "anime_movie": "anime feature films (Japanese or Chinese animation)",
    "anime_tv": "anime TV series (Japanese or Chinese animation)",
}

SYSTEM = (
    "You recommend titles for a private media server shared by a group of friends. "
    "You only nominate titles; a separate program checks and ranks them. Answer with JSON only."
)


def build_prompt(lane: str, profile: TasteProfile, n: int) -> str:
    seeds = "\n".join(f"- {s.title} ({s.year}) [{', '.join(s.genres)}; watched by {s.engagers}]"
                      for s in profile.seeds)
    genres = ", ".join(f"{g} {w:.0%}" for g, w in list(profile.genres.items())[:8])
    langs = ", ".join(f"{l} {w:.0%}" for l, w in profile.languages.items() if w >= 0.01)
    return f"""The group's most-watched {LANE_WORDS[lane]}, strongest first:
{seeds}

Genre mix: {genres}
Original languages: {langs}

Suggest {n} {LANE_WORDS[lane]} this group has probably not seen and would likely finish.
Rules:
- Favour lesser-known, well-reviewed titles over blockbusters and this week's hits. Any decade is fine.
- Already released and widely available. No titles from the list above.
- Spread across the genres above; don't make them all one genre.
- Use the exact original release year and the common English title.

Return: {{"suggestions": [{{"title": "...", "year": 2004, "why": "one short sentence"}}]}}"""


class LlmSource:
    def __init__(self, cfg: Config, api_key: str, db: DB, tmdb: Tmdb, recorder=None):
        self.cfg, self.key, self.db, self.tmdb = cfg, api_key, db, tmdb
        self.last_model: str | None = None      # who answered the last call (LiteLLM's `model` field)
        self.last_provider: str | None = None   # ...in words, also from LiteLLM's api-base header (never stored raw)
        self.recorder = recorder      # archive.Recorder while a run's cycle is being recorded

    def _chat(self, prompt: str) -> dict:
        """-> the parsed answer. The answering model (as LiteLLM reports it) goes to `self.last_model` and its
        label to `self.last_provider` (from the `model` field, else LiteLLM's `x-litellm-model-api-base` header,
        as the explainer does: LiteLLM may report the alias `home-ai` as the model, R4). The api base is a LAN
        address, so only the label is kept. The return shape stays what overrides (backfill, tests) expect."""
        body = {
            "model": self.cfg.llm.model,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"},
            "chat_template_kwargs": {"enable_thinking": False},
            "temperature": 0.3,
            "max_tokens": 4000,
        }
        r = httpx.post(self.cfg.urls.litellm.rstrip("/") + "/chat/completions", json=body,
                       headers={"Authorization": f"Bearer {self.key}"}, timeout=self.cfg.llm.timeout_s)
        r.raise_for_status()
        resp = r.json()
        self.last_model = resp.get("model") if isinstance(resp.get("model"), str) else None
        self.last_provider = model_label(self.last_model, r.headers.get("x-litellm-model-api-base"))
        return json.loads(resp["choices"][0]["message"]["content"])

    def cache_keys(self, prompt: str) -> list[str]:
        """The cache keys to look under, in order (the model is part of the key, so a model switch asks afresh)."""
        return ["llm:" + hashlib.sha256((self.cfg.llm.model + prompt).encode()).hexdigest()]

    def suggestions(self, lane: str, profile: TasteProfile) -> tuple[list[dict], dict]:
        """-> (resolved suggestions [{result, why, title, year}], stats)"""
        stats = {"lane": lane, "asked": self.cfg.llm.suggestions, "returned": 0, "resolved": 0, "error": None}
        if not (self.cfg.llm.enabled and self.key and self.cfg.urls.litellm and profile.seeds):
            stats["error"] = "disabled"
            return [], stats
        prompt = build_prompt(lane, profile, self.cfg.llm.suggestions)
        keys = self.cache_keys(prompt)
        ck, answer = keys[0], None
        for k in keys:                          # the first is today's model; overrides may add older ones
            answer = self.db.cache_get(k, 6 * 86400)
            if answer is not None:
                ck = k
                break
        stats["model"] = "cached" if answer is not None else None
        if answer is None:
            for attempt in (1, 2):
                try:
                    t = time.time()
                    self.last_model = self.last_provider = None
                    answer = self._chat(prompt)
                    stats["model"] = self.last_model or "not reported"
                    stats["provider"] = self.last_provider or model_label(self.last_model)
                    log.info("llm %s: answered in %.0fs", lane, time.time() - t)
                    break
                except (httpx.HTTPError, ValueError, KeyError) as e:
                    log.warning("llm %s attempt %d failed: %s", lane, attempt, e)
                    if attempt == 1:
                        time.sleep(self.cfg.llm.retry_after_s)
            if answer is None:
                stats["error"] = "unavailable"
                return [], stats
            self.db.cache_put(ck, answer)
        if self.recorder is not None:
            self.recorder.add(ck, answer)
        raw = answer.get("suggestions", []) if isinstance(answer, dict) else []
        stats["returned"] = len(raw)
        out = []
        mt = media_type_of(lane)
        seen_ids = set()
        for s in raw:
            if not isinstance(s, dict) or not s.get("title"):
                continue
            res = self.resolve(mt, str(s["title"]), s.get("year"))
            if res and res["id"] not in seen_ids:
                seen_ids.add(res["id"])
                out.append({"result": res, "why": s.get("why"), "title": s["title"], "year": s.get("year")})
        stats["resolved"] = len(out)
        return out, stats

    def resolve(self, mt: str, title: str, year) -> dict | None:
        try:
            year = int(year)
        except (TypeError, ValueError):
            return None
        want = norm_title(title)
        for y in (year, None):
            for r in self.tmdb.search(mt, title, y):
                d = r.get("release_date") or r.get("first_air_date") or ""
                ry = int(d[:4]) if d[:4].isdigit() else None
                names = {norm_title(r.get("title") or r.get("name") or ""),
                         norm_title(r.get("original_title") or r.get("original_name") or "")}
                if ry is not None and abs(ry - year) <= 1 and want in names:
                    return r
        return None
