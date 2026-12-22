"""Settings: non-secret config from YAML, secrets from environment variables."""

from __future__ import annotations

import datetime as dt
import os
import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator


class Urls(BaseModel):
    tautulli: str
    plex: str
    seerr: str
    radarr: str
    sonarr: str
    litellm: str = ""


class History(BaseModel):
    days: int = 730
    half_life_days: float = 240
    user_cap: float = 0.15
    seeds_per_lane: dict[str, int] = Field(default_factory=lambda: {
        "movie": 25, "tv": 15, "anime_movie": 10, "anime_tv": 15})


class Lane(BaseModel):
    cap: int
    new_release_slots: int = 0    # picks reserved for the best new release, if one qualifies
    app: str                      # radarr | sonarr
    root: str
    profile: str
    series_type: str | None = None
    monitor: str | None = None    # sonarr only


class Llm(BaseModel):
    enabled: bool = True
    model: str = "home-ai"        # LiteLLM's group (owner, 2026-12-01): it routes and falls back to the cloud itself
    suggestions: int = 30         # per lane
    timeout_s: float = 300
    retry_after_s: float = 180


class Discover(BaseModel):
    max_candidates_per_lane: int = 300
    new_release_days_movie: int = 180     # digital/physical release within this window
    new_release_days_tv: int = 365        # first aired within this window (season 1 must be complete)
    new_release_pages: int = 2
    seed_rec_pages: int = 2
    discover_genres: int = 6
    discover_languages: int = 3
    trending_pages: int = 2


class Filters(BaseModel):
    min_votes_movie: int = 50
    min_votes_tv: int = 30
    min_bayes: float = 6.3
    min_rating: float = 6.8        # raw TMDB vote average, live action
    min_rating_anime: float = 7.0  # anime ratings on TMDB run higher
    watched_pct: int = 10
    min_runtime_movie: int = 60
    theatrical_grace_days: int = 120
    exclude_genres: list[int] = Field(default_factory=lambda: [10763, 10764, 10766, 10767])  # news, reality, soap, talk
    exclude_keywords: list[int] = Field(default_factory=lambda: [9716, 12197, 194008])  # stand-up, compilation, edited from tv series
    anticipated_sequels: bool = True   # allow an unreleased sequel if >= N users watched an earlier part
    anticipated_min_watchers: int = 3
    anticipated_days_before: int = 30  # ...and theatrical release is at most this many days away (or past)
    franchise_rule: bool = True   # movies: only the first film of a franchise unless the server has/watched part of it


class Scoring(BaseModel):
    weights: dict[str, float] = Field(default_factory=lambda: {
        "seed_affinity": 0.20, "taste": 0.25, "quality": 0.35, "breadth": 0.05,
        "freshness": 0.05, "discovery": 0.10, "saturation": -0.10})  # light tie-breaker; phase 5 feedback learns the rest
    # "probably seen elsewhere": log-ramp between these vote counts, x age ramp (0 when new)
    saturation_votes: dict[str, list[int]] = Field(default_factory=lambda: {
        "movie": [3000, 20000], "tv": [1000, 8000], "anime_movie": [2000, 10000], "anime_tv": [1500, 8000]})
    saturation_age_years: list[float] = Field(default_factory=lambda: [1.5, 3.0])
    diversity_lambda: float = 0.3
    bayes_m: float | None = None   # None: median vote count of the lane's candidates (anime has far fewer votes)
    bayes_c: float = 6.8


DEFAULT_LANES = {
    "movie": Lane(cap=3, new_release_slots=1, app="radarr", root="/data/media/movies", profile="UHD Bluray + WEB"),
    "tv": Lane(cap=2, new_release_slots=1, app="sonarr", root="/data/media/tv", profile="WEB-DL (1080p/720p)",
               series_type="standard", monitor="firstSeason"),
    "anime_movie": Lane(cap=1, app="radarr", root="/data/media/movies-anime", profile="Remux-1080p - Anime"),   # D3 2026-12-22
    "anime_tv": Lane(cap=1, app="sonarr", root="/data/media/tv-anime", profile="Remux-1080p - Anime",
                     series_type="anime", monitor="firstSeason"),
}


class Output(BaseModel):
    tags: list[str] = Field(default_factory=lambda: ["recommended"])
    collection_size: int = 10
    uhd_shows: list[int] = Field(default_factory=list)
    uhd_show_profile: str = "WEB-DL (2160p)"
    lanes: dict[str, Lane] = Field(default_factory=lambda: dict(DEFAULT_LANES))


class Secrets(BaseModel):
    tmdb_api_key: str
    tautulli_api_key: str
    plex_token: str
    seerr_api_key: str
    radarr_api_key: str
    sonarr_api_key: str
    litellm_api_key: str = ""
    kuma_push_url: str = ""

    @classmethod
    def from_env(cls) -> "Secrets":
        return cls(**_from_env(cls))


class ConsoleSecrets(BaseModel):
    """The console's secrets. No Radarr or Sonarr keys. The Seerr key is the admin key: since discord-ask it also
    files Seerr requests, only as the asking user (`X-Api-User`) and only after their Confirm. The LiteLLM key is
    the engine's shared `home-ai` key (owner decisions 2026-12-01 and 2026-12-03: the explainer and ask share it),
    optional: absent, the explainer and ask's model questions stay off."""
    tmdb_api_key: str = Field(repr=False)          # repr=False: a logged or printed object never shows a key
    tautulli_api_key: str = Field(repr=False)
    plex_token: str = Field(repr=False)
    seerr_api_key: str = Field(repr=False)
    discord_bot_token: str = Field("", repr=False)   # absent: the bot stays off, the console still runs
    litellm_api_key: str = Field("", repr=False)     # absent: the explainer and ask's model questions stay off
    brave_search_api_key: str = Field("", repr=False)   # absent: no web_search lookup (web-search W9)

    @classmethod
    def from_env(cls) -> "ConsoleSecrets":
        return cls(**_from_env(cls))


def _from_env(model: type[BaseModel]) -> dict[str, str]:
    """Read each field from the upper-cased env var; exit naming (never printing) the missing ones."""
    values = {n: os.environ.get(n.upper(), "") for n in model.model_fields}
    missing = [n.upper() for n, f in model.model_fields.items() if f.is_required() and not values[n]]
    if missing:
        raise SystemExit(f"missing environment variables: {', '.join(missing)}")
    return values


class Lifecycle(BaseModel):
    conversion_window_days: int = 60
    # no file this many days after it was added (or released, if later): the pick failed. Its Arr entry is
    # unmonitored and retagged `recommended-failed`, and its lane gets a replacement in that run
    download_grace_days: int = 7
    replace_failed_per_lane: int = 2      # most replacements a lane gets per run for picks that failed later
    # after the adds, wait up to this long for their searches; a pick whose search finished without a grab is
    # swapped for the lane's next candidate (0 = off)
    grab_check_minutes: float = 5.0
    grab_retries_per_lane: int = 2


class Schedule(BaseModel):
    weekday: int = 0          # Monday = 0 (local time, TZ env)
    time: str = "10:00"


class Console(BaseModel):
    listen: str = "0.0.0.0:8080"
    # Host names the console answers to. Requests with any other Host header are refused, which
    # stops DNS rebinding from turning a web page into a same-origin client (there's no login).
    # The deployment names (NPM host, Swarm service name for the health probe) are set in
    # config.yaml, so a missing one fails loudly (400) at deploy rather than silently.
    allowed_hosts: list[str] = Field(default_factory=lambda: ["localhost", "127.0.0.1"])
    disk_alert_tb: float = Field(2.5, gt=0)   # the scoreboard's disk alert for recommended + recommended-past (M1.7)

    @property
    def host_port(self) -> tuple[str, int]:
        """"8080", "127.0.0.1:9000", "[::]:8080" -> (host, port); no host means all interfaces."""
        host, _, port = self.listen.rpartition(":")
        return host.strip("[]") or "0.0.0.0", int(port)


class Discord(BaseModel):
    guild_id: str = ""
    digest_channel_id: str = ""      # Activity Feed channel (a private test channel while staging)
    dm_enabled: bool = False
    dm_allowlist: list[int] = Field(default_factory=list)  # Plex user IDs; empty = all linked viewers
    digest_enabled: bool = False
    quiet_hours: list[str] = Field(default_factory=lambda: ["22:00", "09:00"])
    dm_cap_per_7d: int = 2
    dm_answer_days: int = 7
    digest_close_days: int = 14

    @field_validator("quiet_hours")
    @classmethod
    def _quiet_hours(cls, v: list[str]) -> list[str]:
        """Two HH:MM times, checked at startup rather than inside the DM loop."""
        if len(v) != 2 or not all(re.fullmatch(r"\d{2}:\d{2}", t) for t in v):
            raise ValueError('quiet_hours must be two "HH:MM" times, e.g. ["22:00", "09:00"]')
        for t in v:
            dt.time.fromisoformat(t)
        return v


class Summaries(BaseModel):
    enabled: bool = False


class Explain(BaseModel):
    """The console's pick explainer (pick-explainer). Console only: the engine ignores this section.
    Every request names `model` (`home-ai`): LiteLLM's routing picks the provider and falls back to the cloud
    itself, so there's no fallback model here. Off when `enabled` is false, `urls.litellm` is empty or the console
    has no LiteLLM key."""
    enabled: bool = False                               # the master switch (plan §2.8); prod turns it on at deploy
    model: str = "home-ai"
    timeout_s: float = Field(60, gt=0, le=190)          # one call, on demand (E4.3)
    batch_timeout_s: float = Field(180, gt=0, le=190)   # one call, post-run batch and backfill
    batch_window_h: float = Field(2, gt=0, le=24)       # the post-run batch window (plan §2.5)
    daily_limit: int = Field(100, ge=1, le=100)         # units (one pick's generation) per Chicago day (E7.1)
    # usage tuning 5: Brave searches per Chicago day for About texts the model couldn't write (needs
    # BRAVE_SEARCH_API_KEY; 0 = off). Its own cap, apart from discuss's `ask.web_search_per_day`
    web_search_per_day: int = Field(20, ge=0, le=500)
    # A unit is at most 3 calls; 3 x 190 s stays under the attempt sweep (explainer.store.STALE_S, 600 s). The
    # sweep also runs only when the single worker claims its next unit, so a running unit is never swept (T1).
    # Note: once an engine image with this class ships (T12), a bad value here stops the engine loading too.


class Ask(BaseModel):
    """discord-ask: questions to the bot by DM and `/ask`, and Seerr requests as the asker. Console only: the engine
    ignores this section. Every request to the model names `model` (`home-ai`), with no fallback model.
    `requests_enabled` turns off requests and leaves answers; `enabled` turns off the whole feature. A console
    restart applies a change; the switches are read again at every click."""
    enabled: bool = False                                    # master switch (A9.4); prod turns it on at deploy
    requests_enabled: bool = False                           # requests switch (A9.4); prod: on (owner: day one)
    allow_discord_ids: list[str] = Field(default_factory=list)  # the brake (A9.3); empty = everyone in the guild
    per_10min: int = Field(5, ge=1, le=100)                  # questions per person per 10 minutes (A8.1)
    per_day: int = Field(20, ge=1, le=1000)                  # questions per person per Chicago day
    owner_plex_ids: list[int] = Field(default_factory=list)  # Plex user ids that get owner_per_day
    owner_per_day: int = Field(50, ge=1, le=1000)
    model_calls_per_day: int = Field(1000, ge=2, le=2000)    # server-wide (A8.2), separate from explain.daily_limit;
                                                             # 1000 since ask-discuss (B6.1): a runaway backstop only
    model: str = Field("home-ai", min_length=1)
    timeout_s: float = Field(175, gt=0, le=180)              # per question, both calls together (A7.3)
    concurrency: int = Field(2, ge=1, le=4)                  # questions in the model stage at once
    answer_minutes: int = Field(30, ge=1, le=120)            # controls stop working after this (A6.10)
    max_titles: int = Field(10, ge=1, le=10)                 # titles shown per answer (A4.1)
    new_title_days: int = Field(365, ge=0, le=3650)          # "new or not out yet" warning (A3.6)
    question_days: int = Field(30, ge=1, le=30)              # question text kept (A9.2)
    dm_hint: bool = False                                    # T19: the one-line ask-bot pointer on post-watch DMs
    log_channel_id: str = ""                                 # T22: an OWNER-ONLY channel id; "" = no log
    discuss_enabled: bool = False                            # ask-discuss B6.5: open film/TV questions; off = off-topic
    discuss_rounds: int = Field(6, ge=1, le=10)              # B3.7: lookup rounds before the answer is forced
    web_search_enabled: bool = False                         # web-search W9: needs BRAVE_SEARCH_API_KEY too
    web_search_per_day: int = Field(300, ge=1, le=5000)      # W2: daily backstop on Brave calls, all askers

    @field_validator("log_channel_id", mode="before")
    @classmethod
    def _log_channel_digits(cls, v: object) -> str:
        v = "" if v is None else str(v).strip()
        if v and not v.isdigit():
            raise ValueError("ask.log_channel_id must be a channel id (digits) or empty")
        return v
    # The stale sweep (ask.store.STALE_S, 600 s) counts from the claim. A question's deadline is timeout_s from receipt,
    # including the wait for a concurrency slot, so claim to finish stays under 600 s as long as the DB waits around
    # it (at most 30 s each) do: timeout_s is capped at 180 s for that margin.
    # Note: once an engine image with this class ships, a bad value here stops the engine loading too.

    @field_validator("allow_discord_ids", mode="before")
    @classmethod
    def _snowflakes(cls, v: list) -> list[str]:
        """Ids written as YAML numbers are taken as text (an int is exact up to 2^63, which covers Discord ids)."""
        if not isinstance(v, list) or not all(isinstance(x, (str, int)) and not isinstance(x, bool) for x in v):
            raise ValueError("allow_discord_ids must be a list of Discord user ids")
        v = [str(x).strip() for x in v]
        if not all(re.fullmatch(r"\d{15,21}", x) for x in v):
            raise ValueError("allow_discord_ids must be Discord user ids (digits)")
        return v


def ask_wired(cfg: "Config", secrets: ConsoleSecrets) -> bool:
    """The ask handlers (DMs, `/ask`, buttons) exist: there's a bot token and a guild. `ask.enabled` is NOT part of
    this: `/ask` stays registered in Discord whatever the config says, so the handlers must exist to answer "The
    ask feature is off right now" (A9.4). `enabled` and `requests_enabled` are checked per question and per click."""
    return bool(secrets.discord_bot_token and cfg.discord.guild_id)


def ask_model_on(cfg: "Config", secrets: ConsoleSecrets) -> bool:
    """Model questions can be answered: wired, with the LiteLLM key and URL. Without them the no-model kinds still
    work and model questions get "No answer from the model right now"."""
    return bool(ask_wired(cfg, secrets) and secrets.litellm_api_key and cfg.urls.litellm)


RESURFACE_LANES = ("movie", "tv", "anime_movie", "anime_tv")


class Resurface(BaseModel):
    """resurface: each weekly run may also bring back one good unwatched title already on Plex (engine).
    `enabled: false` is shadow mode: the choice is computed and reported, never marked. `per_week: 0` computes
    nothing. Read at engine start: a change applies after an engine restart (not during the Monday run)."""
    enabled: bool = False
    per_week: int = Field(1, ge=0, le=2)
    min_days_on_server: int = Field(30, ge=0)
    started_pct: int = Field(10, ge=1, le=100)
    rotation: list[str] = Field(default_factory=lambda: ["movie", "tv", "movie", "anime_tv", "movie", "tv",
                                                         "anime_movie"])
    tag: str = Field("resurfaced", min_length=1)
    past_tag: str = Field("resurfaced-past", min_length=1)
    leaving_soon_match: str = Field("Leaving Soon", min_length=1)   # a collection whose title contains this
    personal_prefix: str = Field("Movies for ", min_length=1)        # a collection whose title starts with this
    own_collection_match: str = Field("twosclub", min_length=1)     # our own rows, skipped by the Home-row rule
    exempt_collections: list[str] = Field(default_factory=lambda: ["Asian Cinema", "MyAnimeList Top Movies"])

    @field_validator("rotation")
    @classmethod
    def _rotation_known(cls, v: list[str]) -> list[str]:
        if len(v) != 7 or any(x not in RESURFACE_LANES for x in v):
            raise ValueError(f"resurface.rotation must list 7 libraries from {RESURFACE_LANES}")
        return v

    @model_validator(mode="after")
    def _tags_distinct(self) -> "Resurface":
        if not self.tag or self.tag == self.past_tag or {self.tag, self.past_tag} & {"recommended", "recommended-past"}:
            raise ValueError("resurface.tag and past_tag must be distinct and never the new picks' tags")
        return self


class Feedback(BaseModel):
    min_responses: int = 8
    clamp: list[float] = Field(default_factory=lambda: [0.7, 1.3])
    answer_weight: float = 0.5


class Config(BaseModel):
    dry_run: bool = True
    data_dir: Path = Path("/data")
    urls: Urls
    # Plex section id -> role (movies | tv | anime | anime_movies)
    plex_sections: dict[str, str] = Field(default_factory=dict)
    history: History = History()
    llm: Llm = Llm()
    discover: Discover = Discover()
    filters: Filters = Filters()
    scoring: Scoring = Scoring()
    output: Output = Output()
    lifecycle: Lifecycle = Lifecycle()
    resurface: Resurface = Resurface()
    schedule: Schedule = Schedule()
    # Console service only; the engine ignores these (and older engine images ignore unknown keys).
    console: Console = Console()
    discord: Discord = Discord()
    summaries: Summaries = Summaries()
    feedback: Feedback = Feedback()
    explain: Explain = Explain()
    ask: Ask = Ask()

    @property
    def db_path(self) -> Path:
        return self.data_dir / "engine.db"

    def sections(self, *roles: str) -> list[str]:
        return [sid for sid, role in self.plex_sections.items() if role in roles]

    @model_validator(mode="after")
    def _resurface_tags_not_the_new_picks(self) -> "Config":
        """resurface R3.1: a resurfaced title never carries the new picks' tags."""
        theirs = set(self.output.tags) | {"recommended-past"}
        if {self.resurface.tag, self.resurface.past_tag} & theirs:
            raise ValueError("resurface.tag/past_tag must differ from output.tags and recommended-past")
        return self

    @model_validator(mode="after")
    def _ask_log_not_public(self) -> "Config":
        """T22: the ask log carries question text and names; it must never be the (public) digest channel."""
        if self.ask.log_channel_id and self.ask.log_channel_id == str(self.discord.digest_channel_id or "").strip():
            raise ValueError("ask.log_channel_id is the digest channel: the ask log must be an owner-only channel")
        return self


def load_config(path: str | os.PathLike | None = None) -> Config:
    path = Path(path or os.environ.get("RECOMMENDER_CONFIG", "/data/config.yaml"))
    with open(path) as f:
        cfg = Config.model_validate(yaml.safe_load(f))
    if not cfg.data_dir.is_absolute():
        cfg.data_dir = (path.parent / cfg.data_dir).resolve()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    return cfg


def load_dotenv(path: str | os.PathLike = ".env") -> None:
    """Minimal .env loader for development; real deployments set env vars directly."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())
