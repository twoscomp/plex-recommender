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


class Config(BaseModel):
    dry_run: bool = True
    data_dir: Path = Path("/data")
    urls: Urls
    # Plex section id -> role (movies | tv | anime | anime_movies)
    plex_sections: dict[str, str] = Field(default_factory=dict)
    history: History = History()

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
