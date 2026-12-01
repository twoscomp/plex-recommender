"""Map Tautulli plays to TMDB IDs.

Most history points at items Maintainerr has since deleted, so the library alone covers ~40%.
Order of attempts, each cached forever in id_map:
  1. the item (or its show) is still in Plex: read its Guid array
  2. Plex's metadata provider resolves the plex:// GUID (episode -> show via grandparentGuid)
  3. legacy agent GUIDs (com.plexapp.agents.*) parsed directly
  4. Radarr/Sonarr records matched on exact title + year
Anything else stays unresolved and is left out of the taste profile, never guessed.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from .clients.plex import PlexProvider, external_ids
from .clients.tmdb import Tmdb
from .db import DB

log = logging.getLogger(__name__)

LEGACY = re.compile(r"com\.plexapp\.agents\.(imdb|themoviedb|thetvdb|tmdb|tvdb)://([^/?]+)")


@dataclass(frozen=True)
class Resolved:
    tmdb_id: int
    media_type: str  # movie | tv
    source: str


def norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


class Resolver:
    def __init__(self, db: DB, provider: PlexProvider, tmdb: Tmdb,
                 library: dict[str, dict[str, str]], arr_titles: dict[tuple[str, str, int | None], int]):
        """
        library:    plex rating_key -> external ids, for every item currently in Plex (movies and shows)
        arr_titles: (media_type, normalized title, year) -> tmdb_id from Radarr/Sonarr
        """
        self.db, self.provider, self.tmdb = db, provider, tmdb
        self.library, self.arr_titles = library, arr_titles

    # -- public ------------------------------------------------------------------
    def resolve_play(self, play: dict) -> Resolved | None:
        if play["media_type"] == "movie":
            return self._resolve(
                media_type="movie",
                rating_key=str(play["rating_key"]),
                cache_key=f"plexguid:{play['guid']}",
                guid=play["guid"],
                episode=False,
                title=play["title"],
                year=play.get("year"),
            )
        if play["media_type"] == "episode":
            return self._resolve(
                media_type="tv",
                rating_key=str(play["grandparent_rating_key"]),
                cache_key=f"plexshow-of:{play['grandparent_rating_key']}",
                guid=play["guid"],
                episode=True,
                title=play["grandparent_title"],
                year=None,  # history's year is the episode's, not the show's
            )
        return None

    def resolve_item(self, item: dict, media_type: str) -> Resolved | None:
        """A Plex library item (e.g. a kids-labelled one) resolved exactly as its plays are: its Guids (or the
        library's), then the id map entry its plays use, then the provider / legacy guid / Arr title. An item
        without the id its plays are keyed by (TV: ratingKey; movie: guid) never touches the id map: an empty
        key would be shared by every such item."""
        key = str(item.get("ratingKey") or "")
        guid = item.get("guid") or ""
        ext = external_ids(item) or (self.library.get(key) if key else None)
        if ext:
            r = self._from_external(ext, media_type, "library")
            if r:
                return r
        if not (key if media_type == "tv" else guid):
            tmdb_id = self.arr_titles.get((media_type, norm_title(item.get("title") or ""), item.get("year")))
            return Resolved(tmdb_id, media_type, "arr-title") if tmdb_id else None
        return self._resolve(media_type=media_type, rating_key=key,
                             cache_key=f"plexshow-of:{key}" if media_type == "tv" else f"plexguid:{guid}",
                             guid=guid, episode=False, title=item.get("title") or "", year=item.get("year"))

    # -- internals -----------------------------------------------------------------
    def _resolve(self, *, media_type, rating_key, cache_key, guid, episode, title, year) -> Resolved | None:
        ext = self.library.get(rating_key)
        if ext:
            r = self._from_external(ext, media_type, "library")
            if r:
                return r

        row = self.db.get_id(cache_key)
        if row is not None:
            return Resolved(row["tmdb_id"], row["media_type"], row["source"]) if row["tmdb_id"] else None

        r = None
        if guid.startswith("plex://"):
            r = self._from_provider(guid, media_type, episode)
        elif m := LEGACY.search(guid):
            r = self._from_external({_scheme(m.group(1)): m.group(2)}, media_type, "legacy-guid")
        if r is None:
            tmdb_id = self.arr_titles.get((media_type, norm_title(title), year))
            if tmdb_id is None and year is None:
                tmdb_id = self._unique_title(media_type, norm_title(title))
            if tmdb_id:
                r = Resolved(tmdb_id, media_type, "arr-title")

        self.db.put_id(cache_key, r.tmdb_id if r else None, media_type, r.source if r else "unresolved")
        return r

    def _from_provider(self, guid: str, media_type: str, episode: bool) -> Resolved | None:
        meta = self.provider.metadata(guid)
        if meta and episode:
            show_guid = meta.get("grandparentGuid")
            meta = self.provider.metadata(show_guid) if show_guid else None
        if not meta:
            return None
        return self._from_external(external_ids(meta), media_type, "plex-provider")

    def _from_external(self, ext: dict[str, str], media_type: str, source: str) -> Resolved | None:
        if ext.get("tmdb", "").isdigit():
            return Resolved(int(ext["tmdb"]), media_type, source)
        key = "tv_results" if media_type == "tv" else "movie_results"
        if media_type == "tv" and ext.get("tvdb", "").isdigit():
            hits = self.tmdb.find_by_tvdb(ext["tvdb"]).get(key, [])
            if hits:
                return Resolved(hits[0]["id"], media_type, source + "+tvdb")
        if ext.get("imdb", "").startswith("tt"):
            hits = self.tmdb.find_by_imdb(ext["imdb"]).get(key, [])
            if hits:
                return Resolved(hits[0]["id"], media_type, source + "+imdb")
        return None

    def _unique_title(self, media_type: str, title: str) -> int | None:
        ids = {v for (mt, t, _), v in self.arr_titles.items() if mt == media_type and t == title}
        return ids.pop() if len(ids) == 1 else None


def _scheme(agent: str) -> str:
    return {"themoviedb": "tmdb", "thetvdb": "tvdb"}.get(agent, agent)
