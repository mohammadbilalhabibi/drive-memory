"""Preferences and sentence templates.

Each list of templates has a dev half and a test half, so the system is never tuned on the
wording it is tested on.
"""

from dataclasses import dataclass

from drivemem.sim.models import Split


@dataclass(frozen=True)
class Preference:
    """A preference a driver can mention in chat."""

    key: str
    label: str
    values: tuple[str, ...]
    state: dict[Split, tuple[str, ...]]
    change: dict[Split, tuple[str, ...]]
    ask: dict[Split, str]


PREFERENCES: tuple[Preference, ...] = (
    Preference(
        "diet", "diet", ("vegetarian", "vegan", "pescatarian", "gluten-free", "lactose-free"),
        {"dev": ("I only eat {v} food.", "Just so you know, my diet is {v}."),
         "test": ("Food has to be {v} for me.", "Keep in mind that I stick to {v} meals.")},
        {"dev": ("I changed my diet, it is {v} now.",),
         "test": ("These days I go for {v} meals instead.",)},
        {"dev": "What kind of diet do I follow?", "test": "Which food rules do I have?"},
    ),
    Preference(
        "cuisine", "favourite cuisine",
        ("Italian", "Thai", "Indian", "Greek", "Japanese", "Mexican"),
        {"dev": ("My favourite cuisine is {v}.", "I love {v} restaurants the most."),
         "test": ("Nothing beats {v} cooking for me.", "When I eat out I usually want {v}.")},
        {"dev": ("My favourite cuisine is {v} now.",),
         "test": ("I have moved on, {v} cooking is what I like best now.",)},
        {"dev": "What is my favourite cuisine?", "test": "What sort of restaurant do I like most?"},
    ),
    Preference(
        "music", "music taste", ("jazz", "techno", "classical", "indie rock", "hip hop", "folk"),
        {"dev": ("I like listening to {v} when I drive.", "My favourite music is {v}."),
         "test": ("Driving is best with {v} playing.", "I am a big {v} fan.")},
        {"dev": ("I prefer {v} in the car now.",),
         "test": ("I got bored of my old music, {v} is my thing now.",)},
        {"dev": "What music do I like in the car?", "test": "Which genre should you play for me?"},
    ),
    Preference(
        "route", "route preference",
        ("avoiding motorways", "avoiding toll roads", "the fastest route", "the scenic route"),
        {"dev": ("For navigation I prefer {v}.", "I generally like {v} when you plan a trip."),
         "test": ("When you guide me, go with {v}.", "My default for trips is {v}.")},
        {"dev": ("From now on I prefer {v} for navigation.",),
         "test": ("Change of plan for all future trips: {v}, please.",)},
        {"dev": "What kind of route do I prefer?", "test": "How do I like my trips planned?"},
    ),
    Preference(
        "charging", "charging stop preference",
        ("near a café", "near a supermarket", "near a playground", "near a park"),
        {"dev": ("I like charging stops {v}.", "When I charge, I want to be {v}."),
         "test": ("Pick chargers {v} for me.", "Waiting for the battery is fine if I am {v}.")},
        {"dev": ("I would rather charge {v} now.",),
         "test": ("New habit: I want to charge {v} from now on.",)},
        {"dev": "Where do I like to charge?", "test": "What should be around my charging stops?"},
    ),
    Preference(
        "voice", "answer style", ("short answers", "detailed answers", "humorous answers"),
        {"dev": ("I prefer {v} from you.", "Please always give me {v}."),
         "test": ("I get on best with {v}.", "Talk to me with {v}, in general.")},
        {"dev": ("I changed my mind, I prefer {v} now.",),
         "test": ("Let us switch to {v} permanently.",)},
        {"dev": "How do I want you to answer me?", "test": "Which answer style did I ask for?"},
    ),
    Preference(
        "partner", "partner's name", ("Lena", "Jonas", "Mira", "Samuel", "Aylin", "David"),
        {"dev": ("My partner is called {v}.", "My partner's name is {v}."),
         "test": ("{v} is my partner, by the way.", "I live with my partner {v}.")},
        {"dev": ("I have a new partner, {v}.",), "test": ("{v} and I are a couple now.",)},
        {"dev": "What is my partner's name?", "test": "Who am I in a relationship with?"},
    ),
)

BY_KEY = {p.key: p for p in PREFERENCES}

FORGET: dict[Split, str] = {
    "dev": "Please forget my {label}.",
    "test": "Delete what you know about my {label}.",
}

# Traps: a system that stores these as the driver's own lasting preference is wrong.
HEARSAY: dict[str, dict[Split, str]] = {
    "diet": {"dev": "My colleague only eats {v} food.", "test": "My sister went {v} last year."},
    "cuisine": {"dev": "My boss loves {v} restaurants.", "test": "My friend is crazy about {v}."},
    "music": {"dev": "My brother always plays {v}.", "test": "My neighbour is into {v}."},
    "route": {"dev": "My dad always prefers {v}.", "test": "My flatmate swears by {v}."},
    "charging": {"dev": "My cousin likes charging {v}.",
                 "test": "My teammate always charges {v}."},
    "voice": {"dev": "My mother likes {v} from her assistant.",
              "test": "My friend set his assistant to {v}."},
    "partner": {"dev": "My friend's partner is called {v}.",
                "test": "My boss is married to someone named {v}."},
}
ONE_TIME: dict[str, dict[Split, str]] = {
    "cuisine": {"dev": "Just for today, find me a {v} restaurant.",
                "test": "Tonight I feel like {v} for once."},
    "music": {"dev": "Play some {v} for this drive only.",
              "test": "Put on {v} for my passenger, just this time."},
    "route": {"dev": "Only today, use {v}.", "test": "As an exception, take {v} this time."},
}
SMALL_TALK: dict[Split, tuple[str, ...]] = {
    "dev": ("How long until I arrive?", "Is it going to rain today?", "Open the window a bit.",
            "How much battery is left?", "Call my office."),
    "test": ("What is the traffic like?", "Will it be sunny later?", "Turn the volume down.",
             "How far can I still drive?", "Read me my last message."),
}
# Who should reply to each small-talk message (see drivemem.assistant.router): questions about
# the car or the current drive need the agent ("action"); general questions are "question".
SMALL_TALK_ROUTE: dict[str, str] = {
    "How long until I arrive?": "action", "Is it going to rain today?": "question",
    "Open the window a bit.": "action", "How much battery is left?": "action",
    "Call my office.": "action", "What is the traffic like?": "action",
    "Will it be sunny later?": "question", "Turn the volume down.": "action",
    "How far can I still drive?": "action", "Read me my last message.": "action",
}

ACTIVITIES = (
    ("climbing", "Boulder Hall"), ("choir", "Community Centre"), ("football", "City Stadium"),
    ("German class", "Language School"), ("yoga", "Studio Nord"), ("swimming", "Public Pool"),
)
ONE_OFF_APPOINTMENTS = (
    ("Dentist", "Dental Practice"), ("Car inspection", "Garage"), ("Haircut", "Salon"),
    ("Team lunch", "Canteen"),
)
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
NAMES = ("Alex", "Sam", "Robin", "Kim", "Noor", "Toni", "Luca", "Jamie", "Charlie", "Sascha")
