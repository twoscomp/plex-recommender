"""Markdown report for a cycle (design §4.8)."""

from __future__ import annotations

from .config import Config
from .model_labels import model_label
from .pipeline import LaneResult, quality_profile

LANE_TITLES = {"movie": "Movies", "tv": "TV", "anime_movie": "Anime Movies", "anime_tv": "Anime"}
SRC = {"seed_recs": "recs", "discover": "disc", "new_release": "new", "trending": "trend", "llm": "llm", "anticipated": "soon",
       "pin": "pin"}


def _answered(model: str, provider: str | None = None) -> str:
    """Who nominated, in words: the label recorded with the answer (model field or api-base host), else one from
    the model name; "cached answer" when the week's cached answer was reused."""
    if model == "cached":
        return "cached answer"
    return f"answered by {provider or model_label(model)}"


def render_cycle(cfg: Config, results: list[LaneResult], when: str, dry_run: bool, top_n: int = 20) -> str:
    out = [f"# twosclub picks: {when}{' (dry run: nothing added)' if dry_run else ''}", ""]
    out += ["| Library | Picks | Candidates | After filters | LLM asked / resolved / survived / picked |",
            "|---|---|---|---|---|"]
    for r in results:
        l = r.llm
        llm = "off" if l.get("error") == "disabled" else (
            f"failed ({l['error']})" if l.get("error") else
            f"{l.get('asked')} / {l.get('resolved')} / {l.get('survived_filters')} / {l.get('picked')}"
            + (f" ({_answered(l['model'], l.get('provider'))})" if l.get("model") else ""))
        out.append(f"| {LANE_TITLES[r.lane]} | {len(r.picks)} | {r.candidates} | {len(r.ranked)} | {llm} |")
    for r in results:
        pick_ids = {p.c.key for p in r.picks}
        out += ["", f"## {LANE_TITLES[r.lane]}", ""]
        out += ["Picks (would be added): " + "; ".join(
            f"**{p.c.title}** ({p.c.year}), {quality_profile(cfg, p)}" for p in r.picks) or "none", ""]
        out += [f"Top {top_n} by score (**bold** = picked; diversity re-ranking can skip a higher score):", "",
                "| # | Title | Year | Score | Source | Genres | Lang | Reason | seed / taste / qual / breadth / fresh / disc / sat |",
                "|---|---|---|---|---|---|---|---|---|"]
        for i, s in enumerate(r.ranked[:top_n], 1):
            f = s.features
            t = f"**{s.c.title}**" if s.c.key in pick_ids else s.c.title
            t += " (new)" if s.new_release else ""
            src = ", ".join(SRC.get(x, x) for x in sorted(s.c.sources))   # an unknown source never breaks the report
            feats = " / ".join(f"{f[k]:.2f}" for k in ("seed_affinity", "taste", "quality", "breadth", "freshness", "discovery", "saturation"))
            tm = f"[{t}](https://www.themoviedb.org/{s.c.media_type}/{s.c.tmdb_id})"
            out.append(f"| {i} | {tm} | {s.c.year or ''} | {s.score:.3f} | {src} | {', '.join(s.genres[:3])} | "
                       f"{s.details.get('original_language', '')} | {s.reason} | {feats} |")
        drops = ", ".join(f"{k} {v}" for k, v in sorted(r.drops.items(), key=lambda kv: -kv[1]))
        out += ["", f"Filtered out: {drops or 'nothing'}."]
        llm_picks = [s for s in r.ranked if "llm" in s.c.sources][:10]
        if llm_picks:
            out += ["", "LLM nominations that passed the filters (rank in this library): " + "; ".join(
                f"{s.c.title} ({s.c.year}) #{r.ranked.index(s) + 1}" for s in llm_picks)]
    return "\n".join(out) + "\n"
