"""T11 golden test: the cycle's picks on a synthetic world, captured BEFORE the lineage refactor.

`golden.json` was written by the pre-refactor pipeline (see the commit that added it). Any change to
picks, scores, reasons, ranking or drop counts on this fixture fails here: lineage capture must be
observation only.
"""

import json

from cycle_fixture import HERE, TODAY, FakeTmdb, llm_suggestions, recommended, snapshot

from recommender.config import Config
from recommender.pipeline import run_cycle

GOLDEN = HERE / "golden.json"


class FakeLlm:
    def __init__(self, s):
        self.s = s

    def suggestions(self, lane, profile):
        return list(self.s.get(lane, [])), {"lane": lane}


class RecDB:
    def __init__(self, keys):
        self.keys = keys

    def recommended_keys(self):
        return set(self.keys)


def cfg():
    return Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})


def capture(results) -> dict:
    out = {}
    for r in results:
        out[r.lane] = {
            "candidates": r.candidates,
            "drops": dict(sorted(r.drops.items())),
            "seeds": [[s.tmdb_id, s.rank_score] for s in r.profile.seeds],
            "picks": [[p.c.tmdb_id, p.score, p.reason, p.new_release, p.features] for p in r.picks],
            "ranked": [[s.c.tmdb_id, s.score] for s in r.ranked],
        }
    return out


def run_old_style():
    """The call shape the engine uses today (llm object, recommended keys from the DB)."""
    return run_cycle(cfg(), snapshot(), FakeTmdb(), RecDB(recommended()), FakeLlm(llm_suggestions()), today=TODAY)


def test_picks_unchanged():
    assert capture(run_old_style()) == json.loads(GOLDEN.read_text())


if __name__ == "__main__":                      # regenerate (only ever from pre-refactor code)
    GOLDEN.write_text(json.dumps(capture(run_old_style()), indent=1, sort_keys=True))
