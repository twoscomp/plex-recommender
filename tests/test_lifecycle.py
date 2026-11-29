import json
import time

from recommender.config import Config
from recommender.db import DB
from recommender.lifecycle import rotate

DAY = 86400


class FakeArr:
    def __init__(self):
        self.calls = []

    def tag_id(self, label):
        return {"recommended": 1, "recommended-past": 2}[label]

    def edit_tags(self, ids, tags, apply):
        self.calls.append((sorted(ids), tags, apply))


def test_rotation_keeps_newest_n_imported_per_library():
    cfg = Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""},
                                 "output": {"collection_size": 2}})
    db = DB(":memory:")
    now = time.time()
    for i in range(4):  # movies imported 4,3,2,1 days ago; arr ids 10..13
        db.conn.execute("""INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources,
                           features, added_at, arr_id, imported_at, status)
                           VALUES (1,'movie','movie',?,?,0.5,'[]','{}',?,?,?,'imported')""",
                        (100 + i, f"m{i}", now, 10 + i, now - (4 - i) * DAY))
    db.conn.execute("""INSERT INTO recommendation (run_id, lane, media_type, tmdb_id, title, score, sources,
                       features, added_at, arr_id, status) VALUES (1,'movie','movie',999,'pending',0.5,'[]','{}',?,99,'added')""", (now,))
    snap = {"radarr": [{"id": i, "tags": ["recommended"]} for i in (10, 11, 12, 13, 99)], "sonarr": []}
    r, s = FakeArr(), FakeArr()
    out = rotate(cfg, db, snap, r, s, dry_run=False)
    assert out["rotated_out"] == 2
    assert r.calls == [([10, 11], [1], "remove"), ([10, 11], [2], "add")]   # two oldest out; pending one untouched
    r2 = FakeArr()
    rotate(cfg, db, snap, r2, s, dry_run=True)
    assert r2.calls == []
