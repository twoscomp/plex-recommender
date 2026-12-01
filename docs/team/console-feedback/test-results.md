Task: T24    Date: 2026-11-30    Result: PASS
Suite: 858/858  (command: uv run pytest -q)

New/changed tests (tests/test_graph.py, 7 existing + 7 added = 14):
- test_pick_without_lineage_is_valid: pick with no candidate_seed gives pick + outcome, one edge (M1.6).
- test_edges_closed_and_no_duplicates: every edge source/target is a node; node and edge ids unique (week view).
- test_trimmed_graph_edges_closed: after trimming (40 picks, truncated) edges stay closed, no orphan viewers.
- test_week_with_zero_recommendations_and_unknown_widen: empty week gives no nodes; widen=bogus falls back to pick view; rec=0 gives 422.
- test_html_in_viewer_names_stays_data: "<script>" name is JSON data only, absent from the page; graph.js has no innerHTML or document.write.
- test_feeds_across_several_later_runs: one pick feeding picks in 3 later runs gives 3 feeds edges (M2.5).
- test_vendor_hashes_match_versions: sha256 in VERSIONS matches the 4 vendored files.
- Existing T24 tests (ego graph, feeds, size cap, widen to week, errors, no CDN, CSP) kept unchanged and pass.

Mutation check: replacing _trim's orphan-viewer cleanup with `pass` made test_default_view_size_cap and test_trimmed_graph_edges_closed fail. Source restored; 14/14 pass.

Failures: none.

Untested criteria (and why):
- graph.js rendering and dagre layout run in a browser; no JS runner here. Only static checks (no innerHTML, no http, CSP stylesheet id).
- The minified vendor files' sha512 against the npm registry needs the network; only the local sha256 is checked.

## Re-run after review fixes (main session)
Result: PASS. Viewers are one node per Plex account with opaque ids and one label (Tautulli "Sam" and Seerr "samk" with the same Plex id are one node; another account named "Sam" stays separate; no Plex ids in the JSON); every answer is kept (aggregated per viewer and pick, e.g. "want ×2, loved"); feeds are capped at 5 (newest) with a `more_feeds` count and never cross media types; "week" is the Mon–Sun Chicago calendar week (a topoff joins its Monday); a seed that was an earlier pick links back; each run's lineage and gaps are in the response; `widen` is validated (422); graph.js handles errors and empty graphs; the graph is linked from the why and run pages; `/api/graph` and `/graph` are timed on the synthetic year.
