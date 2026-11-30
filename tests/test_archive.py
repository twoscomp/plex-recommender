"""The response archive (T13): record what a run read, replay from it without the network."""

import json
import re
import zlib

import httpx
import pytest
from cycle_fixture import MOVIE_IDS, TODAY, TV_IDS, FakeTmdb, llm_suggestions, recommended, snapshot

from recommender import archive
from recommender.archive import NOT_FOUND, ArchiveMiss, ArchiveTmdb, Recorder
from recommender.clients.tmdb import Tmdb
from recommender.config import Config
from recommender.db import DB
from recommender.pipeline import run_cycle


def cfg():
    return Config.model_validate({"urls": {"tautulli": "", "plex": "", "seerr": "", "radarr": "", "sonarr": ""}})


def fixture_transport(calls):
    """Serves the synthetic world over HTTP, as TMDB would (404 for unknown titles)."""
    fake = FakeTmdb()

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        q = {k: v for k, v in req.url.params.items() if k != "api_key"}
        path = req.url.path.removeprefix("/3")
        if m := re.fullmatch(r"/(movie|tv)/(\d+)", path):
            d = fake.details(m.group(1), int(m.group(2)))
            return httpx.Response(200, json=d) if d else httpx.Response(404, json={"status_code": 34})
        if m := re.fullmatch(r"/(movie|tv)/(\d+)/recommendations", path):
            mt, tid = m.group(1), int(m.group(2))
            if tid not in (MOVIE_IDS if mt == "movie" else TV_IDS) or tid % 41 == 0:   # some real 404s
                return httpx.Response(404, json={"status_code": 34})
            return httpx.Response(200, json={"results": fake.recommendations(mt, tid, int(q.get("page", 1)))})
        if m := re.fullmatch(r"/discover/(movie|tv)", path):
            return httpx.Response(200, json={"results": fake.discover(m.group(1), **q)})
        if m := re.fullmatch(r"/trending/(movie|tv)/week", path):
            return httpx.Response(200, json={"results": fake.trending(m.group(1), int(q.get("page", 1)))})
        if path.startswith("/collection/"):
            return httpx.Response(200, json=fake.cached(path))
        return httpx.Response(404, json={})

    return httpx.MockTransport(handler)


def capture(res):
    return {r.lane: [[p.c.tmdb_id, p.score, p.reason] for p in r.picks] + [[s.c.tmdb_id, s.score] for s in r.ranked]
            for r in res}


def test_keys_read_during_run_archived_zlib_dedup(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    calls = []
    tmdb = Tmdb("k", d, transport=fixture_transport(calls), retries=0)
    tmdb.cached("/movie/1001", 30 * 86400)                       # read before recording: not archived
    rec = Recorder()
    tmdb.recorder = rec
    tmdb.details("movie", 1001)                                   # different params: a network read
    tmdb.cached("/movie/1001", 30 * 86400)                        # a cache hit is archived too
    assert tmdb.recommendations("movie", 99999, 1) == []          # a 404 turned into [] (uncached)
    d.cache_put('tmdb:/collection/50?{"x": 1}', {"parts": []})
    d.cache_put('tmdb:/collection/51?{"x": 1}', {"parts": []})   # same body under two keys
    tmdb.cached("/collection/50", None, x=1)
    tmdb.cached("/collection/51", None, x=1)
    tmdb.recorder = None
    tmdb.details("movie", 1002)                                   # after recording: not archived
    counts = archive.save(d, run, rec)
    keys = {r[0] for r in d.conn.execute("SELECT key FROM run_response WHERE run_id = ?", (run,))}
    assert keys == set(rec.bodies) and len(keys) == 5
    assert not any("1002" in k for k in keys)
    assert rec.bodies['tmdb:/movie/99999/recommendations?{"page": 1}'] == NOT_FOUND
    assert counts == {"keys": 5, "new_blobs": 3}                  # identical bodies share a blob: the two
    #                                                               details reads, and the two collections
    for blob, in d.conn.execute("SELECT body FROM response_blob"):
        json.loads(zlib.decompress(blob))                         # zlib(JSON)
    run2 = d.start_run("run")
    assert archive.save(d, run2, rec) == {"keys": 5, "new_blobs": 0}   # a later run reuses the blobs
    assert archive.load(d, run) == rec.bodies


def test_archive_tmdb_never_hits_network():
    bodies = {'tmdb:/movie/1?{"append_to_response": "external_ids,release_dates,keywords"}': {"id": 1, "title": "A"},
              'tmdb:/movie/2/recommendations?{"page": 1}': NOT_FOUND,
              'tmdb:/movie/3?{"append_to_response": "external_ids,release_dates,keywords"}': NOT_FOUND}
    t = ArchiveTmdb(bodies)
    t.http = None                                                 # any network use would crash
    assert t.details("movie", 1) == {"id": 1, "title": "A"}
    assert t.recommendations("movie", 2, 1) == []                 # the live code's 404 handling, replayed
    assert t.details("movie", 3) == {}                            # ...and details' 404 branch writes nothing
    with pytest.raises(ArchiveMiss):
        t.details("movie", 4)                                     # never read by the run: refuse, don't fetch
    with pytest.raises(ArchiveMiss):
        t.get("/movie/4")


def test_replay_from_archive_matches_and_ignores_later_cache(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    calls = []
    tmdb = Tmdb("k", d, transport=fixture_transport(calls), retries=0)
    rec = Recorder()
    tmdb.recorder = rec
    kw = dict(today=TODAY, recommended=recommended(), llm_suggestions=llm_suggestions())
    live = run_cycle(cfg(), snapshot(), tmdb, None, None, **kw)
    tmdb.recorder = None
    archive.save(d, run, rec)
    assert calls and len(rec.bodies) > 50
    assert NOT_FOUND in rec.bodies.values()                      # the negative-answer path really ran
    d.conn.execute("UPDATE http_cache SET body = '{}'")           # the cache moves on (next week's run)
    d.conn.commit()
    replay = run_cycle(cfg(), snapshot(), ArchiveTmdb(archive.load(d, run)), None, None, **kw)
    assert capture(replay) == capture(live)


def test_prune_older_than(tmp_path):
    d = DB(tmp_path / "e.db")
    now = 1_800_000_000.0
    old = d.conn.execute("INSERT INTO run (started_at, kind, status) VALUES (?, 'run', 'ok')", (now - 500 * 86400,)).lastrowid
    new = d.conn.execute("INSERT INTO run (started_at, kind, status) VALUES (?, 'run', 'ok')", (now - 10 * 86400,)).lastrowid
    d.conn.commit()
    r_old, r_new = Recorder(), Recorder()
    r_old.add("k:only-old", {"a": 1})
    r_old.add("k:shared", {"b": 2})
    r_new.add("k:shared", {"b": 2})
    archive.save(d, old, r_old)
    archive.save(d, new, r_new)
    out = archive.prune(d, 400, now=now)
    assert out == {"responses": 2, "blobs": 1}                    # the shared body stays
    assert archive.load(d, old) == {} and archive.load(d, new) == {"k:shared": {"b": 2}}


def test_record_run_failure_is_reported_not_raised(tmp_path, monkeypatch):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    rec = Recorder()
    rec.add("k", {"x": 1})
    monkeypatch.setattr(archive, "save", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk full")))
    assert archive.record_run(d, run, rec).startswith("response archive not recorded: RuntimeError")
    assert archive.record_run(d, run, None) is None


def test_llm_answer_recorded_under_its_cache_key(tmp_path):
    from recommender.llm import LlmSource
    from recommender.profile import Seed, TasteProfile
    d = DB(tmp_path / "e.db")
    c = cfg()
    c.urls.litellm = "http://llm"
    rec = Recorder()
    llm = LlmSource(c, "key", d, Tmdb("k", d, transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"results": []}))), recorder=rec)
    llm.tmdb.recorder = rec
    p = TasteProfile("movie", "2026-11-29", 1, {"Drama": 1.0}, {"en": 1.0}, {}, 0.0, {}, [1.0],
                     seeds=[Seed(1, "movie", "A", 2000, 1.0, 1, 1, 1.0, ["Drama"], "en")])
    from recommender import llm as llmmod
    ck = "llm:" + llmmod.hashlib.sha256((c.llm.model + llmmod.build_prompt("movie", p, c.llm.suggestions)).encode()).hexdigest()
    d.cache_put(ck, {"suggestions": [{"title": "B", "year": 2001, "why": "x"}]})
    llm.suggestions("movie", p)
    assert rec.bodies[ck] == {"suggestions": [{"title": "B", "year": 2001, "why": "x"}]}
    assert any(k.startswith("tmdb:/search/movie") for k in rec.bodies)   # its TMDB lookups too


# --- T13 test pass: wiring, failure paths, boundaries, secrets ------------------------------------
from types import SimpleNamespace  # noqa: E402

from recommender import cli, lineage  # noqa: E402
from recommender.clients.base import ApiError  # noqa: E402


def _run_once_env(tmp_path, monkeypatch, tmdb, cycle_fn):
    from recommender import act, lifecycle
    c = cfg()
    c.data_dir = tmp_path
    d = DB(tmp_path / "engine.db")
    monkeypatch.setattr(act, "preflight", lambda *a: {})
    monkeypatch.setattr(act, "add_picks", lambda *a: [])
    monkeypatch.setattr(lifecycle, "update", lambda *a, **k: {})
    monkeypatch.setattr(cli, "run_cycle", cycle_fn)
    return c, d, SimpleNamespace(radarr=None, sonarr=None, tmdb=tmdb), SimpleNamespace(litellm_api_key="")


def _real_cycle(*a, **k):
    return run_cycle(cfg(), snapshot(), FakeTmdb(), None, None, today=TODAY,
                     recommended=recommended(), llm_suggestions=llm_suggestions())


def test_recorder_reset_when_run_cycle_raises(tmp_path, monkeypatch):
    tmdb = Tmdb("k", DB(tmp_path / "x.db"), transport=fixture_transport([]), retries=0)

    def boom(cfg_, snap, t, *a, **k):
        assert t.recorder is not None                          # it was recording while the cycle ran
        t.details("movie", 1001)
        raise RuntimeError("cycle blew up")

    monkeypatch.setattr(cli, "collect", lambda *a: snapshot())
    c, d, clients, secrets = _run_once_env(tmp_path, monkeypatch, tmdb, boom)
    with pytest.raises(RuntimeError):
        cli.run_once(c, d, clients, secrets, dry_run=False, no_llm=True)
    assert tmdb.recorder is None                               # no leak into later calls on the shared client
    assert d.conn.execute("SELECT status FROM run").fetchone()[0] == "failed"
    assert d.conn.execute("SELECT COUNT(*) FROM run_response").fetchone()[0] == 0   # nothing half-archived


def test_run_once_archives_cycle_reads_only_not_collect(tmp_path, monkeypatch):
    d0 = DB(tmp_path / "engine.db")
    tmdb = Tmdb("k", d0, transport=fixture_transport([]), retries=0)

    def collect(cfg_, clients, db):
        clients.tmdb.details("movie", 1003)                    # collect-phase read
        assert clients.tmdb.recorder is None
        return snapshot()

    def cyc(cfg_, snap, t, *a, **k):
        t.details("movie", 1001)
        return _real_cycle()

    monkeypatch.setattr(cli, "collect", collect)
    c, _, clients, secrets = _run_once_env(tmp_path, monkeypatch, tmdb, cyc)
    s = cli.run_once(c, d0, clients, secrets, dry_run=False, no_llm=True)
    run = d0.conn.execute("SELECT id FROM run ORDER BY id DESC LIMIT 1").fetchone()[0]
    keys = set(archive.load(d0, run))
    assert any("/movie/1001" in k for k in keys) and not any("/movie/1003" in k for k in keys)
    assert tmdb.recorder is None and s["lineage"] == "recorded"


def test_report_joins_lineage_and_archive_messages(tmp_path, monkeypatch):
    d0 = DB(tmp_path / "engine.db")
    tmdb = Tmdb("k", d0, transport=fixture_transport([]), retries=0)
    monkeypatch.setattr(cli, "collect", lambda *a: snapshot())
    c, _, clients, secrets = _run_once_env(tmp_path, monkeypatch, tmdb, _real_cycle)
    monkeypatch.setattr(lineage, "persist_cycle", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("lineage down")))
    monkeypatch.setattr(archive, "save", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("archive down")))
    s = cli.run_once(c, d0, clients, secrets, dry_run=False, no_llm=True)
    assert "lineage not recorded: RuntimeError: lineage down" in s["lineage"]
    assert "; response archive not recorded: RuntimeError: archive down" in s["lineage"]
    text = open(s["report"]).read()
    assert "lineage down" in text and "archive down" in text
    assert d0.conn.execute("SELECT status FROM run").fetchone()[0] == "ok"      # the run itself still succeeded


def test_archive_failure_alone_reported_lineage_still_recorded(tmp_path, monkeypatch):
    d0 = DB(tmp_path / "engine.db")
    tmdb = Tmdb("k", d0, transport=fixture_transport([]), retries=0)
    monkeypatch.setattr(cli, "collect", lambda *a: snapshot())
    c, _, clients, secrets = _run_once_env(tmp_path, monkeypatch, tmdb, _real_cycle)
    monkeypatch.setattr(archive, "save", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("archive down")))
    s = cli.run_once(c, d0, clients, secrets, dry_run=False, no_llm=True)
    assert s["lineage"].startswith("response archive not recorded") and "lineage" not in s["lineage"].split(":")[0]
    assert d0.conn.execute("SELECT lineage FROM run").fetchone()[0] == "native"


def test_busy_db_archive_fails_safe(tmp_path, monkeypatch):
    import sqlite3

    from recommender import db as dbmod
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_S", 0.2)
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    rec = Recorder()
    rec.add("k", {"x": 1})
    other = sqlite3.connect(tmp_path / "e.db", timeout=0.1, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        msg = archive.record_run(d, run, rec)
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert msg and msg.startswith("response archive not recorded") and len(msg) <= 300
    assert not d.conn.in_transaction
    assert d.conn.execute("SELECT COUNT(*) FROM run_response").fetchone()[0] == 0
    assert d.conn.execute("SELECT COUNT(*) FROM response_blob").fetchone()[0] == 0


def test_dry_run_command_resets_recorder_and_archives(tmp_path, monkeypatch):
    c = cfg()
    c.data_dir = tmp_path
    d = DB(tmp_path / "engine.db")
    tmdb = Tmdb("k", d, transport=fixture_transport([]), retries=0)
    seen = {}

    def cyc(cfg_, snap, t, *a, **k):
        seen["rec"] = t.recorder
        t.details("movie", 1001)
        return _real_cycle()

    monkeypatch.setattr(cli, "_setup", lambda args: (c, d, SimpleNamespace(tmdb=tmdb)))
    monkeypatch.setattr(cli, "_latest_snapshot", lambda db: (1, snapshot()), raising=False)
    monkeypatch.setattr(cli.Secrets, "from_env", classmethod(lambda cls: SimpleNamespace(litellm_api_key="")))
    monkeypatch.setattr(cli, "run_cycle", cyc)
    (tmp_path / "reports").mkdir()
    args = SimpleNamespace(no_llm=True, snapshot=None, fresh=False, config=None)
    cli.cmd_dry_run(args)                                         # a setup break must fail, not skip
    assert seen["rec"] is not None and tmdb.recorder is None
    run = d.conn.execute("SELECT id FROM run WHERE kind = 'dry-run'").fetchone()[0]
    assert archive.load(d, run)                                  # the dry run's reads were archived


def test_non_404_error_not_recorded_and_404_reraised():
    calls = []

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(500 if "boom" in req.url.path else 404, json={})

    class _Mem:
        def cache_get(self, k, a):
            return None

        def cache_put(self, k, v):
            pass

    t = Tmdb("k", _Mem(), transport=httpx.MockTransport(handler), retries=0)
    t.recorder = rec = Recorder()
    with pytest.raises(ApiError):
        t.cached("/boom")
    assert rec.bodies == {}
    with pytest.raises(ApiError) as ei:
        t.cached("/gone")
    assert ei.value.status == 404 and list(rec.bodies.values()) == [NOT_FOUND]


def test_details_404_replays_as_empty_dict_identically(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    tmdb = Tmdb("k", d, transport=fixture_transport([]), retries=0)
    tmdb.recorder = rec = Recorder()
    live = tmdb.details("movie", 99999)
    assert live == {}
    assert d.cache_get('tmdb:/movie/99999?{"append_to_response": "external_ids,release_dates,keywords"}', None) == {}
    tmdb.recorder = None
    archive.save(d, run, rec)
    t = ArchiveTmdb(archive.load(d, run))
    assert t.details("movie", 99999) == live
    assert d.cache_get("tmdb:/never", None) is None              # replay wrote nothing to the cache


def test_recorder_first_body_wins():
    r = Recorder()
    r.add("k", NOT_FOUND)
    r.add("k", {"later": 1})
    assert r.bodies["k"] == NOT_FOUND


def test_save_replaces_a_runs_mapping(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    a, b = Recorder(), Recorder()
    a.add("k1", {"v": 1})
    b.add("k2", {"v": 2})
    archive.save(d, run, a)
    archive.save(d, run, b)
    assert archive.load(d, run) == {"k2": {"v": 2}}


def test_llm_resolve_uses_archive_search_and_misses_raise():
    from recommender.llm import LlmSource
    c = cfg()
    key = 'tmdb:/search/movie?{"query": "Alpha", "year": 2000}'
    hit = {"id": 7, "title": "Alpha", "release_date": "2000-05-01"}
    t = ArchiveTmdb({key: {"results": [hit]}})
    t.http = None
    llm = LlmSource(c, "k", None, t)
    assert llm.resolve("movie", "Alpha", 2000) == hit
    with pytest.raises(ArchiveMiss):
        llm.resolve("movie", "Beta", 2001)                       # not read by the run: no network, no guess


def test_prune_boundaries_and_empty(tmp_path):
    d = DB(tmp_path / "e.db")
    now = 1_800_000_000.0
    assert archive.prune(d, 400, now=now) == {"responses": 0, "blobs": 0}
    ids = {}
    for name, age in (("exact", 400), ("just_over", 400 * 86400 + 1), ("just_under", 400 * 86400 - 1)):
        started = now - (age if name != "exact" else 400 * 86400)
        ids[name] = d.conn.execute("INSERT INTO run (started_at, kind, status) VALUES (?, 'run', 'ok')",
                                   (started,)).lastrowid
        r = Recorder()
        r.add("k:" + name, {"n": name})
        d.conn.commit()
        archive.save(d, ids[name], r)
    out = archive.prune(d, 400, now=now)
    assert out == {"responses": 1, "blobs": 1}                   # only the strictly older run goes
    assert archive.load(d, ids["just_over"]) == {}
    assert archive.load(d, ids["exact"]) and archive.load(d, ids["just_under"])
    assert archive.prune(d, 400, now=now) == {"responses": 0, "blobs": 0}   # idempotent


@pytest.mark.parametrize("arg,days", [("400d", 400.0), ("400", 400.0), ("400days", 400.0), ("0.5d", 0.5)])
def test_archive_prune_cli_parsing(tmp_path, monkeypatch, capsys, arg, days):
    c = cfg()
    c.data_dir = tmp_path
    seen = {}
    monkeypatch.setattr(cli, "load_config", lambda p: c)
    monkeypatch.setattr(cli, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(archive, "prune", lambda db, n, now=None: seen.setdefault("days", n) and {"responses": 0, "blobs": 0})
    extra = ["--force"] if days < 30 else []                     # under 30 days needs --force
    assert cli.main(["archive-prune", "--older-than", arg, *extra]) == 0
    assert seen["days"] == days
    assert json.loads(capsys.readouterr().out) == {"responses": 0, "blobs": 0}


def test_archive_prune_requires_older_than():
    with pytest.raises(SystemExit):
        cli.main(["archive-prune"])


def test_api_key_never_in_archived_keys_or_bodies(tmp_path):
    secret = "SECRET-TMDB-KEY-0123"
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    seen_urls = []

    def spy(req):
        seen_urls.append(str(req.url))
        return fixture_transport([]).handle_request(req)

    tmdb = Tmdb(secret, d, transport=httpx.MockTransport(spy), retries=0)
    tmdb.recorder = rec = Recorder()
    run_cycle(cfg(), snapshot(), tmdb, None, None, today=TODAY, recommended=recommended(),
              llm_suggestions=llm_suggestions())
    tmdb.recorder = None
    archive.save(d, run, rec)
    assert any(secret in u for u in seen_urls)                    # the client does send it (query param)...
    for key, body in archive.load(d, run).items():                # ...but it never reaches the archive
        assert secret not in key and secret not in json.dumps(body)
    for key, h, blob in d.conn.execute("SELECT rr.key, rb.hash, rb.body FROM run_response rr JOIN response_blob rb USING (hash)"):
        assert secret not in key and secret.encode() not in zlib.decompress(blob)



# --- T13 review fixes -----------------------------------------------------------------------------
def test_archive_prune_refuses_small_or_malformed_values(tmp_path, monkeypatch):
    c = cfg()
    c.data_dir = tmp_path
    monkeypatch.setattr(cli, "load_config", lambda p: c)
    monkeypatch.setattr(cli, "load_dotenv", lambda *a, **k: None)
    called = []
    monkeypatch.setattr(archive, "prune", lambda *a, **k: called.append(1) or {})
    for bad in ("0", "-5", "29d", "lots"):
        with pytest.raises(SystemExit):
            cli.main(["archive-prune", "--older-than", bad])
    assert called == []


def test_recorder_holds_compressed_bodies_and_isnt_affected_by_later_mutation():
    rec = Recorder()
    body = {"results": [{"id": 1, "title": "A"}]}
    rec.add("k1", body)
    rec.add("k2", {"results": [{"id": 1, "title": "A"}]})        # same content: one blob
    body["results"].append({"id": 2})                           # a caller mutating its object later
    rec.add("k1", {"other": True})                               # first body per key wins
    assert len(rec.blobs) == 1 and all(isinstance(b, bytes) for b in rec.blobs.values())
    assert rec.bodies == {"k1": {"results": [{"id": 1, "title": "A"}]}, "k2": {"results": [{"id": 1, "title": "A"}]}}


def test_prune_drops_orphan_mappings(tmp_path):
    d = DB(tmp_path / "e.db")
    rec = Recorder()
    rec.add("k", {"x": 1})
    archive.save(d, 999, rec)                                    # no run row 999 (e.g. a deleted preview)
    assert archive.prune(d, 400) == {"responses": 1, "blobs": 1}


def test_details_404_recorded_live_then_replayed(tmp_path):
    d = DB(tmp_path / "e.db")
    run = d.start_run("run")
    tmdb = Tmdb("k", d, transport=fixture_transport([]), retries=0)
    rec = Recorder()
    tmdb.recorder = rec
    assert tmdb.details("movie", 99999) == {}                    # 404 live: cached as {} by the client
    tmdb.recorder = None
    archive.save(d, run, rec)
    assert ArchiveTmdb(archive.load(d, run)).details("movie", 99999) == {}


def test_cache_key_is_shared_by_client_and_archive():
    assert Tmdb.cache_key("/movie/1", page=2, a="b") == 'tmdb:/movie/1?{"a": "b", "page": 2}'
    t = ArchiveTmdb({Tmdb.cache_key("/movie/1", page=2): {"ok": 1}})
    assert t.cached("/movie/1", page=2) == {"ok": 1}


def test_run_once_writes_the_archive(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from recommender import act, lifecycle
    c = cfg()
    c.data_dir = tmp_path
    d = DB(tmp_path / "engine.db")
    tmdb = SimpleNamespace(recorder=None)

    def cyc(*a, **k):
        tmdb.recorder.add('tmdb:/movie/1?{}', {"id": 1})           # what a real cycle's reads do
        return _real_cycle()

    monkeypatch.setattr(cli, "collect", lambda *a: snapshot())
    monkeypatch.setattr(act, "preflight", lambda *a: {})
    monkeypatch.setattr(act, "add_picks", lambda *a: [])
    monkeypatch.setattr(lifecycle, "update", lambda *a, **k: {})
    monkeypatch.setattr(cli, "run_cycle", cyc)
    s = cli.run_once(c, d, SimpleNamespace(radarr=None, sonarr=None, tmdb=tmdb), SimpleNamespace(litellm_api_key=""),
                     dry_run=False, no_llm=True, trigger="manual")
    run = d.conn.execute("SELECT id FROM run ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert archive.load(d, run) == {'tmdb:/movie/1?{}': {"id": 1}} and tmdb.recorder is None
    assert s["lineage"] == "recorded"
