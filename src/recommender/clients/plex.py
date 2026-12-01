from __future__ import annotations

from .base import ApiError, BaseClient

PROVIDER_URL = "https://metadata.provider.plex.tv"


def external_ids(item: dict) -> dict[str, str]:
    """{'tmdb': '123', 'tvdb': '456', 'imdb': 'tt..'} from a Plex item's Guid array."""
    out = {}
    for g in item.get("Guid") or []:
        scheme, _, value = g["id"].partition("://")
        out[scheme] = value
    return out


class Plex(BaseClient):
    name = "plex"

    def __init__(self, url: str, token: str, **kw):
        super().__init__(url, headers={"Accept": "application/json", "X-Plex-Token": token}, **kw)

    def section_items(self, section_id: str) -> list[dict]:
        return self.get(f"/library/sections/{section_id}/all", includeGuids=1)["MediaContainer"].get("Metadata", [])

    def labelled_items(self, section_id: str, label: str) -> list[dict]:
        """Items of a section carrying a label (e.g. maintainerr_keep_kids), with Guids. The label
        isn't in the default listing, so it's filtered server-side."""
        return self.get(f"/library/sections/{section_id}/all", label=label,
                        includeGuids=1)["MediaContainer"].get("Metadata", [])


    def identity(self) -> str:
        """This server's machineIdentifier (the Watch on Plex link needs it)."""
        return self.get("/identity")["MediaContainer"]["machineIdentifier"]

    def recently_added(self, section_id: str, size: int = 100) -> list[dict]:
        """A section's newest top-level items (movies or shows), with Guids. Not `/recentlyAdded`, which
        returns episodes for TV sections, whose Guids aren't the show's TMDB id."""
        return self.get(f"/library/sections/{section_id}/all", sort="addedAt:desc", includeGuids=1,
                        **{"X-Plex-Container-Start": 0, "X-Plex-Container-Size": size})["MediaContainer"].get("Metadata", [])


    def existing_keys(self, rating_keys: list[str], chunk: int = 100) -> set[str]:
        """Which of these ratingKeys this server still has, via `/library/metadata/<k1>,<k2>,...`.
        Whether Plex answers a batch holding one missing key with the others or with a 404 for the
        whole batch isn't relied on: a batch of several keys that 404s is asked again one key at a
        time (it only costs anything when something is gone). A single key's 404 means it's gone."""
        out: set[str] = set()
        keys = [k for k in dict.fromkeys(str(k) for k in rating_keys) if k.isdigit()]
        for i in range(0, len(keys), chunk):
            batch = keys[i:i + chunk]
            items = self._metadata_or_none(batch)
            if items is None and len(batch) > 1:
                for k in batch:
                    one = self._metadata_or_none([k])
                    out |= {str(it.get("ratingKey")) for it in (one or [])}
                continue
            out |= {str(it.get("ratingKey")) for it in (items or [])}
        return out

    def _metadata_or_none(self, keys: list[str]) -> list[dict] | None:
        try:
            return self.get("/library/metadata/" + ",".join(keys))["MediaContainer"].get("Metadata", [])
        except ApiError as e:
            if e.status != 404:
                raise
            return None


class PlexProvider(BaseClient):
    """Plex's online metadata service. Resolves plex:// GUIDs even for items no longer in the library."""

    name = "plex-provider"

    def __init__(self, token: str, url: str = PROVIDER_URL, **kw):
        super().__init__(url, headers={"Accept": "application/json", "X-Plex-Token": token}, **kw)

    def metadata(self, plex_guid: str) -> dict | None:
        """plex://movie/<id> | plex://show/<id> | plex://episode/<id> -> metadata dict, None if unknown."""
        rid = plex_guid.rsplit("/", 1)[-1]
        try:
            items = self.get(f"/library/metadata/{rid}")["MediaContainer"].get("Metadata", [])
        except ApiError as e:
            if "HTTP 404" in str(e):
                return None
            raise
        return items[0] if items else None
