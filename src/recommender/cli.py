from __future__ import annotations

import argparse
import json
import logging
import sys

from .baseline import watch_rate
from .collect import Clients, collect
from .config import Secrets, load_config, load_dotenv
from .db import DB
from .profile import build_profile, render

log = logging.getLogger("recommender")


def _setup(args):
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    load_dotenv()
    cfg = load_config(args.config)
    db = DB(cfg.db_path)
    return cfg, db, Clients.build(cfg, Secrets.from_env(), db)


def cmd_collect(args) -> int:
    cfg, db, c = _setup(args)
    run_id = db.start_run("collect")
    try:
        snap = collect(cfg, c, db)
    except Exception:
        db.finish_run(run_id, "failed")
        raise
    db.save_snapshot(run_id, snap)
    summary = {"run_id": run_id, "plays": len(snap["plays"]), "resolution": snap["resolution"],
               "library": {k: len(v) for k, v in snap["library"].items()},
               "radarr": len(snap["radarr"]), "sonarr": len(snap["sonarr"]), "requests": len(snap["requests"])}
    db.finish_run(run_id, "ok", summary)
    print(json.dumps(summary, indent=2))
    return 0


def cmd_baseline(args) -> int:
    cfg, db, c = _setup(args)
    row = db.conn.execute("SELECT run_id FROM snapshot ORDER BY run_id DESC LIMIT 1").fetchone()
    if row is None:
        raise SystemExit("no snapshot yet: run `recommender collect` first")
    snap = db.load_snapshot(row["run_id"])
    movies = [m for m in snap["radarr"] if m["has_file"] or m["file_added"]]
    groups = {
        "kometa (pmm tag)": [m for m in movies if "pmm" in m["tags"]],
        "ai-rec": [m for m in movies if "ai-rec" in m["tags"] or "ai-rec-past" in m["tags"]],
        "other (requests)": [m for m in movies if not {"pmm", "ai-rec", "ai-rec-past"} & set(m["tags"])],
    }
    out = {name: watch_rate(ms, snap["plays"], c.radarr, db, args.window) for name, ms in groups.items() if ms}
    out["snapshot_run"] = row["run_id"]
    print(json.dumps(out, indent=2))
    return 0


def _latest_snapshot(db: DB) -> tuple[int, dict]:
    row = db.conn.execute("SELECT run_id FROM snapshot ORDER BY run_id DESC LIMIT 1").fetchone()
    if row is None:
        raise SystemExit("no snapshot yet: run `recommender collect` first")
    return row["run_id"], db.load_snapshot(row["run_id"])


def cmd_profile(args) -> int:
    cfg, db, c = _setup(args)
    run_id, snap = _latest_snapshot(db)
    p = build_profile(snap, c.tmdb)
    text = render(p)
    out = cfg.data_dir / "reports" / f"profile-{p.generated_at[:10]}.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text(text)
    print(text)
    log.info("written to %s (snapshot run %s)", out, run_id)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="recommender")
    ap.add_argument("-c", "--config", help="config.yaml (default $RECOMMENDER_CONFIG or /data/config.yaml)")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("collect", help="gather inputs into a snapshot and report ID resolution").set_defaults(fn=cmd_collect)
    b = sub.add_parser("baseline", help="watch rate of Kometa-added vs other movies from the latest snapshot")
    b.add_argument("--window", type=int, default=60)
    b.set_defaults(fn=cmd_baseline)
    sub.add_parser("profile", help="taste profile from the latest snapshot").set_defaults(fn=cmd_profile)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
