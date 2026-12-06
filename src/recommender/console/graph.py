"""The lineage graph (M1.6, M2.5) as Cytoscape.js elements: `{"nodes": [...], "edges": [...], ...}`.

Nodes: viewers, seed titles, picks, outcomes. Edges: viewer → seed ("finished"), seed → pick ("led to",
weighted), viewer → pick ("finished", from the console's watch events; "answered", every DM and digest
answer of that viewer on that pick, aggregated in its label), pick → outcome (its lifecycle status), and
pick → later pick ("feeds") when a pick later became a seed of another pick. A seed title that was an
earlier pick links back to it (`href`).

Viewers are one node per person: keyed by Plex account (seed finishers, watchers and linked responders
all carry one), labelled once (the latest seed name, then the identity map's name, then "a Plex account
(name unknown)"); node ids are opaque per response, so the JSON carries no Plex ids. Unlinked responders
share one "someone (not linked)" node.

Views: a pick (its top MAX_SEEDS seeds) or a week (every live run whose start falls in the same Mon–Sun
America/Chicago week; each pick's top WEEK_SEEDS seeds). At most MAX_FEEDS fed picks per pick (newest
first; `more_feeds` counts the rest). Past MAX_NODES the lowest-weight seeds go first, then fed picks;
the view's own picks are never removed (`truncated`). The response carries each run's lineage and gaps.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any, Literal

from fastapi import HTTPException, Query, Request
from fastapi.responses import JSONResponse

from ..db import DB
from ..lineage import display_names
from ..feedback.schedule import TZ
from .views_picks import MAX_ID

MAX_SEEDS = 8               # a pick's own view
WEEK_SEEDS = 3              # per pick, in a week's view
MAX_FEEDS = 5               # later picks a pick fed, per pick
MAX_NODES = 150
ANON = "someone (not linked)"
UNKNOWN = "a Plex account (name unknown)"


class _G:
    def __init__(self, db: DB) -> None:
        self.db = db
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: dict[str, dict[str, Any]] = {}
        self._viewer_ids: dict[Any, str] = {}
        self._labels: dict[int, str] | None = None
        self.answers: dict[tuple[str, str], list[str]] = {}
        self.more_feeds = 0

    def node(self, nid: str, label: str, kind: str, **data: Any) -> str:
        self.nodes.setdefault(nid, {"data": {"id": nid, "label": label, "kind": kind, **data}})
        return nid

    def edge(self, src: str, dst: str, kind: str, **data: Any) -> None:
        assert not {"id", "source", "target", "kind"} & set(data), "reserved edge keys"
        eid = f"{kind}:{src}>{dst}"
        self.edges.setdefault(eid, {"data": {"id": eid, "source": src, "target": dst, "kind": kind, **data}})

    def viewer(self, plex_user_id: int | None, name: str | None = None) -> str:
        """One node per person: by Plex account when known, else by name; ids opaque."""
        key: Any = ("id", plex_user_id) if plex_user_id is not None else ("name", name or ANON)
        if key not in self._viewer_ids:
            vid = f"v:{len(self._viewer_ids) + 1}"
            self._viewer_ids[key] = vid
            label = self._label(plex_user_id) if plex_user_id is not None else (name or ANON)
            self.node(vid, label, "viewer")
        return self._viewer_ids[key]

    def _label(self, plex_user_id: int) -> str:
        """The same name everywhere (T24b): `display_names`' precedence, else unknown."""
        if self._labels is None:
            self._labels = display_names(self.db)          # the one precedence (T24b)
        return self._labels.get(plex_user_id, UNKNOWN)

    def out(self, **meta: Any) -> dict[str, Any]:
        for (vid, pid), answers in self.answers.items():
            counts: dict[str, int] = {}
            for a in answers:
                counts[a] = counts.get(a, 0) + 1
            label = ", ".join(f"{a.replace('_', ' ')} ×{n}" if n > 1 else a.replace("_", " ") for a, n in counts.items())
            self.edge(vid, pid, "answered", answer=label, count=len(answers))
        return {"nodes": list(self.nodes.values()), "edges": list(self.edges.values()),
                "more_feeds": self.more_feeds, **meta}


def _pick_node(g: _G, rec: dict[str, Any], **data: Any) -> str:
    label = f"{rec['title']} ({rec['year']})" if rec.get("year") else rec["title"]
    if rec.get("kind") == "resurfaced":                 # resurface R6.1
        label += " · Already on Plex"
    return g.node(f"p:{rec['id']}", label, "pick", href=f"/picks/{rec['id']}", lane=rec["lane"], **data)


def _add_pick(g: _G, rec: dict[str, Any], seeds_cap: int) -> None:
    """One pick with its seeds (and who finished them), outcome, finishers, answers and feeds."""
    db = g.db
    pid = _pick_node(g, rec)
    g.nodes[pid]["data"].pop("fed", None)          # one of the view's own picks: never trimmed
    seeds = db.conn.execute(
        "SELECT cs.seed_tmdb_id, SUM(cs.weight) AS w, MIN(s.rank) AS rank, MIN(s.title) AS title FROM candidate_seed cs"
        " LEFT JOIN seed s ON s.run_id = cs.run_id AND s.lane = cs.lane AND s.tmdb_id = cs.seed_tmdb_id"
        " WHERE cs.run_id = ? AND cs.lane = ? AND cs.media_type = ? AND cs.cand_tmdb_id = ?"
        " GROUP BY cs.seed_tmdb_id ORDER BY w DESC, rank, cs.seed_tmdb_id LIMIT ?",
        (rec["run_id"], rec["lane"], rec["media_type"], rec["tmdb_id"], seeds_cap)).fetchall()
    for s in seeds:
        earlier = db.conn.execute(
            "SELECT id FROM recommendation WHERE media_type = ? AND tmdb_id = ? AND run_id < ? ORDER BY run_id LIMIT 1",
            (rec["media_type"], s["seed_tmdb_id"], rec["run_id"])).fetchone()
        sid = g.node(f"s:{rec['lane']}:{s['seed_tmdb_id']}", s["title"] or f"seed {s['seed_tmdb_id']}", "seed",
                     **({"href": f"/picks/{earlier[0]}", "was_pick": True} if earlier else {}))
        g.edge(sid, pid, "led_to", weight=round(s["w"] or 0, 5))
        for v in db.conn.execute("SELECT plex_user_id, user_name FROM seed_user WHERE run_id = ? AND lane = ?"
                                 " AND tmdb_id = ? AND finished = 1 ORDER BY user_name",
                                 (rec["run_id"], rec["lane"], s["seed_tmdb_id"])):
            g.edge(g.viewer(v["plex_user_id"], v["user_name"]), sid, "finished")
    oid = g.node(f"o:{rec['id']}", rec["status"].replace("_", " "), "outcome")
    g.edge(pid, oid, "outcome")
    # finished: a movie or (old rule) a season event, or a finished-a-season signal; a show-level prompt
    # (tv, season 0) means "started", not finished (tv-feedback)
    for w in db.conn.execute("SELECT plex_user_id FROM watch_event WHERE rec_id = ? AND NOT (media_type = 'tv'"
                             " AND season = 0) UNION SELECT plex_user_id FROM quiet_signal WHERE rec_id = ?"
                             " AND kind = 'finished_season' ORDER BY plex_user_id", (rec["id"], rec["id"])):
        g.edge(g.viewer(w[0]), pid, "finished")
    for f in db.conn.execute("SELECT plex_user_id, answer FROM feedback WHERE rec_id = ? ORDER BY updated_at, id",
                             (rec["id"],)):
        g.answers.setdefault((g.viewer(f["plex_user_id"]), pid), []).append(f["answer"])
    # M2.5: this pick, once watched, became a seed in a later run and led to later picks (newest first)
    fed = db.conn.execute(
        "SELECT DISTINCT rec2.id, rec2.title, rec2.year, rec2.lane, rec2.run_id FROM seed s"
        " JOIN candidate_seed cs ON cs.run_id = s.run_id AND cs.lane = s.lane AND cs.media_type = s.media_type"
        " AND cs.seed_tmdb_id = s.tmdb_id JOIN recommendation rec2 ON rec2.run_id = cs.run_id"
        " AND rec2.lane = cs.lane AND rec2.media_type = cs.media_type AND rec2.tmdb_id = cs.cand_tmdb_id"
        " WHERE s.media_type = ? AND s.tmdb_id = ? AND s.run_id > ? ORDER BY rec2.run_id DESC, rec2.id DESC",
        (rec["media_type"], rec["tmdb_id"], rec["run_id"])).fetchall()
    for later in fed[:MAX_FEEDS]:
        lid = f"p:{later['id']}"
        own = lid in g.nodes and not g.nodes[lid]["data"].get("fed")
        g.edge(pid, _pick_node(g, dict(later), **({} if own else {"fed": True, "run_id": later["run_id"]})), "feeds")
    g.more_feeds += max(0, len(fed) - MAX_FEEDS)


def _rec(db: DB, rec_id: int) -> dict[str, Any] | None:
    r = db.conn.execute("SELECT id, run_id, lane, media_type, tmdb_id, title, year, status, kind FROM recommendation"
                        " WHERE id = ?", (rec_id,)).fetchone()
    return dict(r) if r else None


def _runs_meta(db: DB, run_ids: list[int]) -> list[dict[str, Any]]:
    out = []
    for rid in run_ids:
        r = db.conn.execute("SELECT id, kind, lineage, lineage_gaps FROM run WHERE id = ?", (rid,)).fetchone()
        try:
            gaps = json.loads(r["lineage_gaps"] or "[]")
        except ValueError:
            gaps = ["lineage gaps unreadable"]
        out.append({"run_id": r["id"], "kind": r["kind"], "lineage": r["lineage"] or "none", "gaps": gaps})
    return out


def pick_graph(db: DB, rec_id: int) -> dict[str, Any] | None:
    rec = _rec(db, rec_id)
    if rec is None:
        return None
    g = _G(db)
    _add_pick(g, rec, MAX_SEEDS)
    return _trim(g, view="pick", focus=f"p:{rec_id}", runs=_runs_meta(db, [rec["run_id"]]))


def week_runs(db: DB, run_id: int) -> list[int] | None:
    """The live runs in the same Mon–Sun week (America/Chicago) as this run; a dry run or preview alone."""
    r = db.conn.execute("SELECT id, kind, started_at FROM run WHERE id = ?", (run_id,)).fetchone()
    if r is None:
        return None
    if r["kind"] != "run":
        return [run_id]
    day = dt.datetime.fromtimestamp(r["started_at"], TZ).date()
    monday = dt.datetime.combine(day - dt.timedelta(days=day.weekday()), dt.time(), TZ)
    start, end = monday.timestamp(), (monday + dt.timedelta(days=7)).timestamp()
    return [x[0] for x in db.conn.execute("SELECT id FROM run WHERE kind = 'run' AND started_at >= ? AND started_at < ?"
                                          " ORDER BY id", (start, end))]


def week_graph(db: DB, run_id: int, focus: str | None = None) -> dict[str, Any] | None:
    runs = week_runs(db, run_id)
    if runs is None:
        return None
    g = _G(db)
    for rid in runs:
        for r in db.conn.execute("SELECT id, run_id, lane, media_type, tmdb_id, title, year, status, kind FROM recommendation"
                                 " WHERE run_id = ? ORDER BY lane, score DESC, id", (rid,)):
            _add_pick(g, dict(r), WEEK_SEEDS)
    return _trim(g, view="week", focus=focus, runs=_runs_meta(db, runs))


def _drop(g: _G, nid: str) -> None:
    g.nodes.pop(nid, None)
    g.edges = {k: e for k, e in g.edges.items() if nid not in (e["data"]["source"], e["data"]["target"])}
    g.answers = {k: v for k, v in g.answers.items() if nid not in k}


def _trim(g: _G, *, view: str, focus: str | None, runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Past MAX_NODES: drop the lowest-weight seeds, then fed picks (oldest first), then orphaned
    viewers. The view's own picks always stay."""
    truncated = False
    if len(g.nodes) > MAX_NODES:
        truncated = True
        weight: dict[str, float] = {}
        for e in g.edges.values():
            d = e["data"]
            if d["kind"] == "led_to":
                weight[d["source"]] = max(weight.get(d["source"], 0), d.get("weight", 0))
        order = [sid for sid, _ in sorted(weight.items(), key=lambda kv: (kv[1], kv[0]))]
        fed = [v["data"] for v in g.nodes.values() if v["data"].get("fed")]
        order += [d["id"] for d in sorted(fed, key=lambda d: (d["run_id"], int(d["id"][2:])))]   # oldest first
        for nid in order:
            if len(g.nodes) <= MAX_NODES:
                break
            if g.nodes.get(nid, {}).get("data", {}).get("fed"):
                g.more_feeds += 1                 # hidden later picks are counted, so the page says so
            _drop(g, nid)
            linked = {x for e in g.edges.values() for x in (e["data"]["source"], e["data"]["target"])} | \
                     {x for k in g.answers for x in k}
            for k in [k for k, n in g.nodes.items() if n["data"]["kind"] == "viewer" and k not in linked]:
                g.nodes.pop(k)
    return g.out(view=view, focus=focus, runs=runs, truncated=truncated)


def register(app, templates, db: DB) -> None:
    """GET only. `/api/graph?rec=<id>[&widen=week]` or `?run=<id>`; `/graph` draws it (vendored JS)."""

    def _resolve(rec: int | None, run: int | None, widen: str) -> dict[str, Any]:
        if rec is not None:
            r = _rec(db, rec)
            if r is None:
                raise HTTPException(404, "no such pick")
            return week_graph(db, r["run_id"], focus=f"p:{rec}") if widen == "week" else pick_graph(db, rec)
        if run is not None:
            out = week_graph(db, run)
            if out is None:
                raise HTTPException(404, "no such run")
            return out
        raise HTTPException(400, "pass rec or run")

    @app.get("/api/graph")
    def api_graph(rec: int | None = Query(None, ge=1, le=MAX_ID), run: int | None = Query(None, ge=1, le=MAX_ID),
                  widen: Literal["", "week"] = "") -> JSONResponse:
        return JSONResponse(_resolve(rec, run, widen))

    @app.get("/graph")
    def graph_page(request: Request, rec: int | None = Query(None, ge=1, le=MAX_ID),
                   run: int | None = Query(None, ge=1, le=MAX_ID), widen: Literal["", "week"] = "") -> Any:
        if rec is None and run is None:
            raise HTTPException(400, "pass rec or run")
        if (rec is not None and _rec(db, rec) is None) or (run is not None and week_runs(db, run) is None):
            raise HTTPException(404, "not found")
        return templates.TemplateResponse(request, "graph.html", {"rec": rec, "run": run, "widen": widen})
