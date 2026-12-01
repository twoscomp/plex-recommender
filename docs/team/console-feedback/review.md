# Review: T24 lineage graph

**Final verdict: PASS** (same reviewer, two re-checks; suite 868/868)

## First review: CHANGES REQUESTED (all fixed)
1. [major] Viewers were keyed by display name from two sources (Tautulli history `user`, Seerr `plexUsername`): one person could be two nodes and two people one. **Fixed:** keyed by Plex user id, with opaque per-response ids and one label each; no Plex ids in the JSON. (The review's premise that `user` is the friendly name was wrong: it's the Plex username; the owner's decision to use friendly names is T24b.)
2. [major] Only the first answer per (viewer, pick) survived. **Fixed:** every answer aggregated into the edge label ("want ×2, loved").
Minors fixed: feeds capped at 5 (newest) with `more_feeds`; "week" is the Mon–Sun Chicago calendar week; no Plex ids in labels; a stable seed order when weights weren't recorded, with each run's lineage and gaps in the response; deterministic ordering; `widen` validated (422); graph.js handles errors and empty graphs, highlights the focus pick; a seed that was an earlier pick links back; the why and run pages link to the graph. Feeds deliberately don't require `converted` (conversion is decided at the window's end).

## Re-check: PASS (three minors fixed)
Fed picks are trimmed oldest first by run (not by id as text); hidden ones are counted in `more_feeds`; MAX_ID is shared.

## Second re-check: PASS, no findings.

Supply chain: cytoscape 3.30.4, dagre 0.8.5, cytoscape-dagre 2.5.0 and htmx 2.0.4, fetched from the npm registry and checked against its sha512; licences and VERSIONS (with file sha256, checked by a test) included. The CSP stays `default-src 'self'`: Cytoscape's one inline style is pre-empted by `static/graph.css` under the id the library checks. Carried: T27 (check the graph in a real browser: no CSP violations). Checklist: one new line (people keyed by stable ids; aggregations keep every row).

The tester's first pass: PASS (858) with a mutation check on the trimming.
