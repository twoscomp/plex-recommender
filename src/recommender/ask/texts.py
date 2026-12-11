"""Every fixed line the ask bot says (spec A1-A10), in one place. No model text is ever one of these."""

from __future__ import annotations

import random

OFF = "The ask feature is off right now."
TOO_LONG = "Please keep questions under 500 characters."
NOT_MEMBER = "This bot only answers members of the twosclub server."
NOT_AVAILABLE = "Not available yet."
# The acknowledgement: a random loading-screen line (T20, owner request 2026-12-04): fun, no implementation detail.
# Written once (by Claude) and kept here; deep enough that repeats are rare.
LOADING = (
    "Picks are percolating…", "Voxelating pixels…", "Let me think on that…", "Rewinding the tapes…",
    "Buttering the popcorn…", "Dimming the house lights…", "Consulting the film reels…", "Shuffling the projector slides…",
    "Untangling the film strip…", "Polishing the silver screen…", "Asking the usher…", "Counting the credits…",
    "Warming up the projector bulb…", "Sorting the VHS shelf…", "Defrosting the snack bar…", "Fluffing the theater seats…",
    "Reticulating storylines…", "Calibrating the plot twists…", "Splicing the trailers…", "Tuning the surround sound…",
    "Herding the extras…", "Recasting the villain…", "Reading the fine print in the credits…", "Checking under the seats…",
    "Rolling the opening crawl…", "Adjusting the aspect ratio…", "Opening the drive-in gates…", "Rummaging through the bargain bin…",
    "Feeding the film cat…", "Quietly shushing the audience…", "Lining up the dominoes of fate…", "Brewing a plot…",
    "Simmering the subplots…", "Marinating the montages…", "Seasoning the soundtrack…", "Folding the paper tickets…",
    "Stacking the DVD towers…", "Dusting off the director's cut…", "Spinning the reel of destiny…", "Unboxing the box office…",
    "Consulting the critics' couch…", "Interviewing the popcorn kernels…", "Negotiating with the snack machine…",
    "Following the clapperboard…", "Chasing the boom mic…", "Coaxing the fog machine…", "Untying the cliffhanger…",
    "Alphabetizing the genres…", "Measuring the suspense…", "Topping up the slushie…", "Polishing the Oscars (unofficially)…",
    "Reloading the confetti cannon…", "Rehearsing the twist ending…", "Taming the jump scares…", "Ironing the red carpet…",
    "Tuning the theremin…", "Teaching the robot to laugh…", "Bribing the projectionist…", "Lassoing a sequel…",
    "Hunting for hidden Easter eggs…", "Cross-referencing cameos…", "Rewiring the marquee lights…", "Inflating the plot holes…",
    "Deflating the plot holes…", "Sharpening the focus puller…", "Stirring the cauldron of cinema…", "Cueing the overture…",
    "Defragmenting the daydreams…", "Spooling the spools…", "Vacuuming the sticky floors…", "Fetching the 3D glasses…",
    "Recalibrating the vibes…", "Grading the colors…", "Mixing the foley footsteps…", "Thawing the frozen frames…",
    "Upscaling the imagination…", "Refilling the popcorn…", "Debugging the dragon…", "Synchronizing the lip-sync…",
    "Rotating the turntable of taste…", "Charting the hero's journey…", "Packing the road trip snacks…",
    "Polling the theater ghosts…", "Petting the studio dog…", "Assembling the heist crew…", "Cracking the case…",
    "Dialing up the drama…", "Turning the volume to eleven…", "Rolling for initiative…", "Loading the montage music…",
    "Hiding the spoilers…", "Unspoiling the spoilers…", "Sweeping up stray plot threads…", "Knitting the narrative…",
    "Tightening the pacing…", "Finding the remote…", "Finding the other remote…", "Fluffing the couch cushions…",
    "Pre-heating the snack oven…", "Checking the weather on Arrakis…", "Asking the magic 8-ball…", "Flipping through the program…",
    "Gathering the ensemble cast…", "Squinting at the fine credits…", "Toasting the marshmallows…", "Popping the corn…",
    "Shaking the snow globe of stories…", "Wrangling the space whales…", "Translating the subtitles…", "Rewatching the good bits…",
    "Skipping the intro…", "Picking up the lost remote batteries…", "Summoning the night owls…", "Untangling headphone cables…",
    "Bending the timeline…", "Unbending the timeline…", "Polishing the time machine…", "Consulting the archive owls…",
    "Opening the vault…", "Shuffling the deck of genres…", "Fetching the good blanket…", "Lighting the candles…",
    "Choreographing the chase scene…", "Stunt-doubling the stunt double…", "Clearing the green room…", "Painting the backdrops…",
    "Re-threading the projector…", "Holding for applause…", "Queueing the encore…", "Sampling the flavors of film…",
    "Reading tea leaves in the popcorn…", "Making a shortlist of the shortlist…", "Double-checking the cast list…",
    "Flossing the film grain…", "Dodging the plot armor…", "Inventing a new genre…", "Uninventing it again…",
    "Adjusting the laugh track…", "Tracking down the director's commentary…", "Setting the mood lighting…",
    "Fishing in the stream…", "Fetching snacks from the lobby…", "Asking the projector nicely…", "Sprinkling some movie magic…",
    "Shaking out the beanbags…", "Rounding up the usual suspects…", "Loading the bonus features…", "Combing the back catalog…",
    "Navigating the menu screens…", "Peeking behind the curtain…", "Getting the good seats…", "Counting down from ten…",
)


def ack_text(rng=None) -> str:
    """A random loading line for the acknowledgement."""
    return (rng or random).choice(LOADING)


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
    """A2.4: what the bot does, the five kinds of question (plus discuss, ask-discuss B6.6) with an example each,
    where suggestions come from, who
    can request, the limits, and what the owner can see (A10.5)."""
    return "\n".join([
        "**Ask me about films and shows on the twosclub server.** For example:",
        "• Recommendations: *something like Arrival for tonight*",
        "• Title lists: *what do I need to watch before Avengers: Doomsday?*",
        "• Is it here: *is Severance on Plex?*",
        "• Requests: *request Paddington 2*",
        "• Your requests: *my requests*",
        "• Anything else about films and TV: *is Coraline too scary for a 7-year-old?*",
        "",
        "Suggestions come from an AI model; every title is checked against TMDB, and anything that doesn't match a "
        "real title is left out. Open questions are answered by an AI model that looks titles up on TMDB: the facts "
        "shown are TMDB's, the rest is the model's view. Statuses come from Seerr.",
        "Anyone in the server can ask. To request, your Discord account must be linked to your Plex account "
        "(save your Discord ID in Seerr's notification settings, or ask the server owner). Requests go to Seerr as "
        "you, with your own quota, and start downloading right away.",
        f"Limits: {per_10min} questions per 10 minutes and {per_day} a day.",
        f"The server owner can see the questions you ask (kept {question_days} days) and the requests you make.",
    ])

# T21: a click's feedback on its own button (the answer is edited in place; no new message)
SHARED_LABEL = "Shared ✓"
FLAGGED_LABEL = "Flagged, thanks"



# Seerr statuses in words (A4.3); shared by the renderer and the discuss lookups (ask-discuss B2.1)
STATUS = {"available": "On Plex", "approved": "Requested: on its way", "pending": "Requested: waiting for approval",
          "requested": "Requested in Seerr", "declined": "Request declined", "blocked": "Not requestable (blocked in Seerr)",
          "not_here": "Not on Plex"}
UNKNOWN_STATUS = "Status unknown"

# ask-discuss (B3.5, B4.3, B6.4)
DISCUSS_LABEL = "AI model's answer: facts on the cards are from TMDB; the rest is the model's view and isn't checked."
DISCUSS_DROPPED = {1: "1 title the model named couldn't be checked and was left out."}
DISCUSS_DROPPED_MANY = "{n} titles the model named couldn't be checked and were left out."
NOT_SHAREABLE_VIEWING = "This answer used your own viewing, so it can't be shared."
