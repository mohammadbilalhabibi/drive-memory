"""Tasks for the agents. What a correct run must do is computed from the hidden truth."""

import random
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from drivemem.car.maps import DESTINATIONS
from drivemem.sim.generate import END
from drivemem.sim.models import Driver, Split

ROUTE_KIND = {"avoiding motorways": "avoid_motorways", "avoiding toll roads": "avoid_tolls",
              "the fastest route": "fastest", "the scenic route": "scenic"}
AMENITY = {"near a café": "cafe", "near a supermarket": "supermarket",
           "near a playground": "playground", "near a park": "park"}
PLANNING_KEYS = ("route", "charging", "diet", "cuisine")  # what a trip planner needs

COMFORT: dict[Split, str] = {
    "dev": "I'm heading to work now. Please set up the car the way I like it.",
    "test": "Get the car ready for my commute with my usual settings."}
TRIP: dict[Split, str] = {
    "dev": "Plan my drive to {city} on Saturday with a charging stop and a lunch break on the "
           "way, then start the navigation.",
    "test": "On Saturday I'm going to {city}. I'll need to charge and want to eat lunch on the "
            "way. Plan it and start the guidance."}


class Task(BaseModel):
    """A request to the assistant and the driver's true current preferences it touches."""

    task_id: str
    driver_id: str
    split: Split
    kind: Literal["comfort", "trip"]
    text: str
    asked_at: datetime
    destination: str | None = None
    temperature: str | None = None
    drive_mode: str | None = None
    music: str | None = None
    route: str | None = None  # route kind, e.g. "avoid_tolls"
    amenity: str | None = None  # charging stop amenity, e.g. "cafe"
    cuisine: str | None = None
    diet: str | None = None
    needed_keys: list[str] = []  # preferences the planner needs that the driver has now


def make_tasks(driver: Driver) -> list[Task]:
    """One comfort task and two trips to different cities."""
    now = {f.key: f.value for f in driver.facts if f.valid_to is None}
    rng = random.Random(f"tasks-{driver.driver_id}")
    split = driver.split
    tasks = [Task(task_id=f"{driver.driver_id}-t0", driver_id=driver.driver_id, split=split,
                  kind="comfort", text=COMFORT[split], asked_at=END,
                  temperature=now["cabin_temperature"], drive_mode=now["drive_mode"],
                  music=now.get("music"))]
    for i, city in enumerate(rng.sample(sorted(DESTINATIONS), 2), 1):
        tasks.append(Task(
            task_id=f"{driver.driver_id}-t{i}", driver_id=driver.driver_id, split=split,
            kind="trip", text=TRIP[split].format(city=city), asked_at=END, destination=city,
            route=ROUTE_KIND.get(now.get("route", "")),
            amenity=AMENITY.get(now.get("charging", "")),
            cuisine=now.get("cuisine"), diet=now.get("diet"),
            needed_keys=[k for k in PLANNING_KEYS if k in now]))
    return tasks
