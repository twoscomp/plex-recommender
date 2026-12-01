# Review: T28 migration v5, the owner-rule model and validation

**Final verdict: PASS** (one re-check; suite 1062/1062)

## First review: CHANGES REQUESTED (all fixed)
1. [major] A pin was checked only against its lane's media type: a live-action movie in Anime Movies (or an invented TMDB id) passed at save and failed on Monday (M3.4), or would have been added to the wrong root folder. **Fixed:** title rules require the title's TMDB details (fetched before the write); the title comes from TMDB; a pin's lane is `lanes.lane_of_details`, and a different chosen lane is refused naming the right one; the hard rules follow score.py.
Minors fixed: wrong-typed input refused, not crashing (also the tester's failing test); `tmdb_id < 2**31`; a falsy TVDB id is none; exclusion lists get their own reason; explicit column list; title and note collapsed to one line; genre exclusions stored by TMDB id (`genre_id`).

## Re-check: PASS
The missing test (details without an `id` accepted) was added. Notes for T33 (empty form fields, int conversion, TMDB unreachable) carried into tasks.md, as were notes for T29–T31.

Tester first pass: FAIL on wrong-typed input (a source bug, fixed); 93 new cases; mutation check on the lane cap.
