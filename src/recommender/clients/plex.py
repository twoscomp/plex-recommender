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
