# Review: T33 rules console pages

**Final verdict: PASS** (first review PASS with minors; all confirmed fixed; suite 1333/1333)

## Review: PASS, minors fixed and confirmed
- The rules pages used the poller's retrying TMDB client: an outage meant ~2 minutes of waiting and an NPM 504 instead of the message. **Fixed:** their own client, no retries, 5 s.
- `_int` accepted digits `int()` rejects (², 5000 digits): a 500. **Fixed:** ASCII digits, at most 19.
- A tampered media type made a TMDB request before the refusal. **Fixed:** shape check first, nothing fetched for a bad form.
- TMDB failures on preview/save weren't logged. **Fixed:** status only.
- Search answers cached 30 days. **Fixed:** a day.
Notes applied: an audit log line per save and remove; quiet preview logs; "Without the rule", equal columns, a scrollable table; the vacuous assertion dropped. Carried to T34: measure a preview's peak RSS in the 384 MB console before the deploy.

Tester first pass: PASS (1325 + 1 xfail: no TMDB client gave a 500 on a genre preview, fixed), mutation check on the home page's preview filter.
