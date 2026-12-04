"""Every fixed line the ask bot says (spec A1-A10), in one place. No model text is ever one of these."""

from __future__ import annotations

OFF = "The ask feature is off right now."
TOO_LONG = "Please keep questions under 500 characters."
NOT_MEMBER = "This bot only answers members of the twosclub server."
NOT_AVAILABLE = "Not available yet."
ACK = "Looking that up… This can take a minute or two if the model has to wake up."
OTHER_PERSON = "I can only use your own viewing."
POINTER = "I don't remember earlier messages. Use the buttons under an answer to request its titles."
OFF_TOPIC = ("I can suggest films and shows, list what to watch before a title, check whether something is on Plex, "
             "request titles and show your requests. Type help for examples.")
LINK_HINT = ("To request titles from here, link your account: save your Discord ID in Seerr's notification settings, "
             "or ask the server owner.")
NO_SEERR = "Your Plex account isn't set up in Seerr yet. Ask the server owner."
NO_MODEL = "No answer from the model right now. Try again in a few minutes."
CAPPED = "The bot has answered a lot today; try again tomorrow."
LIMITED_AT = "You've hit the question limit; try again at {at}."
LIMITED_TOMORROW = "You've hit today's question limit; try again tomorrow."
EXPIRED = "This answer has expired; ask again."
NOT_YOURS = "This answer isn't yours."
REQUESTS_OFF = "Requests from Discord are off right now."
NOT_FOUND = "I couldn't find a title called \"{title}\" on TMDB."
TMDB_DOWN = "Couldn't reach TMDB right now, so I can't check titles. Try again in a few minutes."
SEERR_DOWN = "Couldn't check Seerr right now: statuses unknown, requests unavailable."
QUOTA_DOWN = "Couldn't check your Seerr quota right now, so requests are unavailable for this answer."
NEW_TITLE = "This film is new or not out yet; the model may know little about it, so treat the list as a starting point."
NEW_TITLE_TV = "This show is new or not out yet; the model may know little about it, so treat the list as a starting point."
NOT_FOUND_GENERIC = "I couldn't find that title on TMDB."
TARGET_NOT_FOUND = ("I couldn't find the title you asked about on TMDB, so these are the model's suggestions only, "
                    "with no TMDB collection.")
UNCHECKED = "{n} suggestions couldn't be checked in time and were left out."
SHARE_NO_CHANNEL = "There's no channel to share this to."
SHARE_NOT_THIS = "This answer can't be shared."
SHARE_DONE = "Shared."
SHARE_AGAIN = "You've already shared this answer."
SHARE_FORBIDDEN = "I can't post in this channel."
SHARE_FAILED = "Couldn't share that right now. Try again in a minute."
SHARE_UNSURE = "Couldn't confirm the share; it may have been posted, so check the channel."
NOTHING = "I couldn't find titles to suggest for that. Try asking in a different way."
FAILED = "Something went wrong answering that. Try again in a few minutes."
REQUESTS_UNAVAILABLE = "Requests are unavailable right now; try again later."
NOT_PERSONALISED = {
    "unlinked": "Not personalised: your Discord account isn't linked to Plex.",
    "no_snapshot": "Not personalised: there's no viewing data on the server yet.",
    "kids_unknown": "Not personalised this time: the server couldn't check which titles are the kids' this week.",
    "no_history": "Not personalised: there's no viewing of yours to go on yet.",
}
MODEL_LABEL = "Suggested by an AI model. Titles are checked against TMDB; the choice and the notes aren't."
CONFIRM_WARNING = "Confirmed titles start downloading right away."
MORE = "+{n} more. Ask a narrower question to see them."
DROPPED = {1: "1 suggestion couldn't be matched to a real title and was left out."}
DROPPED_MANY = "{n} suggestions couldn't be matched to a real title and were left out."
LOOKUP_MORE = "{n} more titles have that name; add the year to narrow it down."
NO_REQUESTS = "You haven't requested anything through Seerr yet."
REQUESTS_UNREADABLE = "Couldn't look up the titles of your requests right now. Try again in a few minutes."


def help_text(per_10min: int, per_day: int, question_days: int) -> str:
    """A2.4: what the bot does, the five kinds of question with an example each, where suggestions come from, who
    can request, the limits, and what the owner can see (A10.5)."""
    return "\n".join([
        "**Ask me about films and shows on the twosclub server.** Five kinds of question:",
        "• Recommendations: *something like Arrival for tonight*",
        "• Title lists: *what do I need to watch before Avengers: Doomsday?*",
        "• Is it here: *is Severance on Plex?*",
        "• Requests: *request Paddington 2*",
        "• Your requests: *my requests*",
        "",
        "Suggestions come from an AI model; every title is checked against TMDB, and anything that doesn't match a "
        "real title is left out. Statuses come from Seerr.",
        "Anyone in the server can ask. To request, your Discord account must be linked to your Plex account "
        "(save your Discord ID in Seerr's notification settings, or ask the server owner). Requests go to Seerr as "
        "you, with your own quota, and start downloading right away.",
        f"Limits: {per_10min} questions per 10 minutes and {per_day} a day.",
        f"The server owner can see the questions you ask (kept {question_days} days) and the requests you make.",
    ])
