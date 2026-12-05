"""`recommender baseline` groups: the engine's picks carry its output tags, not the old `ai-rec`. No network."""

from recommender.cli import baseline_groups


def m(*tags):
    return {"tags": list(tags)}


def test_groups_use_the_engines_real_tags():
    movies = [m("pmm"), m("recommended"), m("recommended-past"), m(), m("pmm", "recommended"), m("ai-rec")]
    g = baseline_groups(movies, ["recommended"])
    assert len(g["kometa (pmm tag)"]) == 1
    assert len(g["recommended (this engine)"]) == 3        # incl. the past tag and a pick that also has pmm
    assert len(g["other (requests)"]) == 2                 # untagged, and the never-used ai-rec
    assert sum(map(len, g.values())) == len(movies)        # every movie in exactly one group


def test_custom_output_tag():
    g = baseline_groups([m("picks"), m("recommended")], ["picks"])
    assert len(g["recommended (this engine)"]) == 1 and len(g["other (requests)"]) == 1


# ---- cmd_baseline end to end (stored snapshot in a tmp DB, fake Radarr, no network) ----

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from recommender import cli
from recommender.config import load_config
from recommender.db import DB

LONG_AGO = "2020-01-01T00:00:00Z"
LONG_AGO_TS = dt.datetime(2020, 1, 1, tzinfo=dt.timezone.utc).timestamp()


class FakeRadarr:
    def movie_history(self, movie_id):
        return []


def _movie(i, *tags):
    return {"id": i, "tmdb_id": 1000 + i, "tags": list(tags), "has_file": True, "file_added": LONG_AGO}


def _play(i):
    return {"media_type": "movie", "tmdb_id": 1000 + i, "percent_complete": 100, "user": "u",
            "date": LONG_AGO_TS + 86400}


def _run(tmp_path, monkeypatch, capsys, movies, plays, tags=("recommended",)):
    db = DB(tmp_path / "t.db")
    rid = db.start_run("collect")
    db.save_snapshot(rid, {"radarr": movies, "plays": plays})
    cfg = SimpleNamespace(output=SimpleNamespace(tags=list(tags)))
    monkeypatch.setattr(cli, "_setup", lambda a: (cfg, db, SimpleNamespace(radarr=FakeRadarr())))
    assert cli.cmd_baseline(SimpleNamespace(window=60)) == 0
    return json.loads(capsys.readouterr().out), rid


def test_cmd_baseline_end_to_end_groups_and_rates(tmp_path, monkeypatch, capsys):
    movies = [_movie(1, "pmm"), _movie(2, "pmm"), _movie(3, "recommended"), _movie(4, "recommended-past"),
              _movie(5), _movie(6, "ai-rec")]
    plays = [_play(1), _play(3), _play(4)]
    out, rid = _run(tmp_path, monkeypatch, capsys, movies, plays)
    assert out["snapshot_run"] == rid
    assert out["kometa (pmm tag)"]["movies"] == 2 and out["kometa (pmm tag)"]["converted_in_window"] == 1
    eng = out["recommended (this engine)"]
    assert eng["movies"] == 2 and eng["converted_in_window"] == 2 and eng["rate_in_window_pct"] == 100.0
    assert out["other (requests)"]["movies"] == 2 and out["other (requests)"]["converted_in_window"] == 0
    assert "ai-rec" not in json.dumps(out)


def test_cmd_baseline_omits_empty_groups(tmp_path, monkeypatch, capsys):
    out, _ = _run(tmp_path, monkeypatch, capsys, [_movie(1, "pmm")], [])
    assert set(out) == {"kometa (pmm tag)", "snapshot_run"}


def test_cmd_baseline_skips_movies_without_file(tmp_path, monkeypatch, capsys):
    gone = {**_movie(1, "recommended"), "has_file": False, "file_added": None}
    out, _ = _run(tmp_path, monkeypatch, capsys, [gone, _movie(2, "recommended")], [])
    assert out["recommended (this engine)"]["movies"] == 1


def test_cmd_baseline_no_snapshot_exits(tmp_path, monkeypatch):
    db = DB(tmp_path / "t.db")
    monkeypatch.setattr(cli, "_setup", lambda a: (SimpleNamespace(output=SimpleNamespace(tags=[])), db, None))
    with pytest.raises(SystemExit, match="collect"):
        cli.cmd_baseline(SimpleNamespace(window=60))


def test_config_example_loads_with_placeholder_hosts(tmp_path):
    p = Path(__file__).resolve().parent.parent / "config.example.yaml"
    # load_config mkdirs the (absolute, container) data_dir, so point it at a tmp dir in a copy first
    import yaml
    raw = yaml.safe_load(p.read_text())
    raw["data_dir"] = str(tmp_path / "data")
    q = tmp_path / "config.yaml"
    q.write_text(yaml.safe_dump(raw))
    cfg = load_config(q)
    assert cfg.output.tags
    import re
    assert not re.search(r"\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+(?:\.\d+)?\b", p.read_text())
