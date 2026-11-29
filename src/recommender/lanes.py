"""Which library a title belongs in. Checked 2026-11-29 against where existing titles live:
anime = Animation + Japanese/Chinese original language, or TMDB keyword 'anime' (219/219 shows)."""

from __future__ import annotations

LANES = ("movie", "tv", "anime_movie", "anime_tv")
ANIMATION = 16
ANIME_KEYWORD = 210024
ANIME_LANGS = {"ja", "zh", "cn"}


def keyword_ids(details: dict) -> set[int]:
    kw = details.get("keywords") or {}
    return {k["id"] for k in kw.get("keywords", kw.get("results", []))}


def is_anime(media_type: str, genre_ids, language: str, keywords: set[int] | None = None) -> bool:
    if keywords and ANIME_KEYWORD in keywords:
        return True
    return ANIMATION in set(genre_ids) and language in ANIME_LANGS


def lane_of(media_type: str, genre_ids, language: str, keywords: set[int] | None = None) -> str:
    anime = is_anime(media_type, genre_ids, language, keywords)
    if media_type == "movie":
        return "anime_movie" if anime else "movie"
    return "anime_tv" if anime else "tv"


def lane_of_details(media_type: str, details: dict) -> str:
    return lane_of(media_type, [g["id"] for g in details.get("genres", [])],
                   details.get("original_language", ""), keyword_ids(details))


def media_type_of(lane: str) -> str:
    return "movie" if lane in ("movie", "anime_movie") else "tv"
