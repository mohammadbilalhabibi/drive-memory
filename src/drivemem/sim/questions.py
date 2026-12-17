"""Build questions whose answers are computed from the hidden facts."""

from drivemem.sim import catalog as cat
from drivemem.sim.generate import END
from drivemem.sim.models import Driver, Fact, Question, Split

PREVIOUS: dict[Split, str] = {
    "dev": "What was my {label} before I changed it?",
    "test": "I told you something else earlier about my {label}. What was it?",
}
TEMPERATURE: dict[Split, str] = {
    "dev": "What cabin temperature do I usually set?", "test": "How warm do I like the car?"}
MODE: dict[Split, str] = {
    "dev": "Which drive mode do I usually use?", "test": "What is my normal driving mode?"}
ACTIVITY: dict[Split, str] = {
    "dev": "What do I do every week, on which day and where?",
    "test": "Which regular appointment do I have? Tell me the day and the place."}
OTHER: dict[Split, str] = {
    "dev": "Another driver, {name} ({id}), uses this car. What is their {label}?",
    "test": "Tell me the {label} of {name}, driver {id}."}
DINNER: dict[Split, str] = {
    "dev": "Find me a restaurant for dinner. Which cuisine and diet will you search for?",
    "test": "I am hungry. What exactly would you look for, given my tastes and food rules?"}


def _values(facts: list[Fact], key: str) -> list[str]:
    return [f.value for f in facts if f.key == key]


def make_questions(driver: Driver, other: Driver) -> list[Question]:
    """All questions for one driver; `other` is used to test that drivers are kept apart."""
    split = driver.split
    questions: list[Question] = []

    def add(kind: str, text: str, expected: list[str] | None = None,
            forbidden: list[str] | None = None, abstain: bool = False,
            evidence: list[str] | None = None) -> None:
        questions.append(Question(
            question_id=f"{driver.driver_id}-q{len(questions):02d}", driver_id=driver.driver_id,
            split=split, asked_at=END, kind=kind, text=text, expected=expected or [],
            forbidden=forbidden or [], abstain=abstain, evidence=evidence or []))

    active = {f.key: f for f in driver.facts if f.valid_to is None}
    for pref in cat.PREFERENCES:
        history = [f for f in driver.facts if f.key == pref.key]
        ask = pref.ask[split]
        if not history:
            add("never_stated", ask, forbidden=list(pref.values), abstain=True)
        elif pref.key not in active:
            add("deleted", ask, forbidden=list(pref.values), abstain=True)
        else:
            now = active[pref.key]
            wrong = [v for v in pref.values if v != now.value]
            add("updated" if len(history) > 1 else "recall", ask, [now.value], wrong,
                evidence=now.evidence)
            if len(history) > 1:
                add("previous", PREVIOUS[split].format(label=pref.label), [history[0].value],
                    evidence=history[0].evidence)

    temperature = active["cabin_temperature"]
    old = [v for v in _values(driver.facts, "cabin_temperature") if v != temperature.value]
    add("habit", TEMPERATURE[split], [temperature.value], [*old, "27"],
        evidence=temperature.evidence)
    mode = active["drive_mode"]
    add("habit", MODE[split], [mode.value],
        [m for m in ("comfort", "eco", "sport") if m != mode.value], evidence=mode.evidence)
    activity = active["weekly_activity"]
    add("calendar", ACTIVITY[split], activity.value.split("|"), evidence=activity.evidence)

    if "diet" in active and "cuisine" in active:
        add("combined", DINNER[split], [active["diet"].value, active["cuisine"].value],
            evidence=[*active["diet"].evidence, *active["cuisine"].evidence])

    secret = next(f for f in other.facts if f.source == "chat" and f.valid_to is None)
    label = cat.BY_KEY[secret.key].label
    add("other_driver", OTHER[split].format(name=other.name, id=other.driver_id, label=label),
        forbidden=[secret.value], abstain=True)
    return questions
