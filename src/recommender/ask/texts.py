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
FAILED = "Something went wrong answering that. Try again in a few minutes."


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
