"""Settings: non-secret config from YAML, secrets from environment variables."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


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
    model: str = "qwen3.6-35b-a3b"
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
    "anime_movie": Lane(cap=1, app="radarr", root="/data/media/movies-anime", profile="UHD Bluray + WEB"),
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
        names = cls.model_fields.keys()
        values = {n: os.environ.get(n.upper(), "") for n in names}
        missing = [n.upper() for n, f in cls.model_fields.items() if f.is_required() and not values[n]]
        if missing:
            raise SystemExit(f"missing environment variables: {', '.join(missing)}")
        return cls(**values)


class Lifecycle(BaseModel):
    conversion_window_days: int = 60
    download_grace_days: int = 30


class Schedule(BaseModel):
    weekday: int = 0          # Monday = 0 (local time, TZ env)
    time: str = "10:00"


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
    schedule: Schedule = Schedule()

    @property
    def db_path(self) -> Path:
        return self.data_dir / "engine.db"

    def sections(self, *roles: str) -> list[str]:
        return [sid for sid, role in self.plex_sections.items() if role in roles]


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
