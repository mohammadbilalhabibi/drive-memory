"""A simulated maps service: routes, charging stations and restaurants, as an MCP server.

The data is invented but fixed, and every combination of preferences exists, so a plan can
always satisfy the driver's preferences if the planner knows them.
"""

from dataclasses import dataclass
from functools import cache
from typing import Literal

from mcp.server import MCPServer
from pydantic import BaseModel

from drivemem.car.vehicle import RouteKind

Amenity = Literal["cafe", "supermarket", "playground", "park"]
AMENITIES: tuple[str, ...] = ("cafe", "supermarket", "playground", "park")
CUISINES = ("Italian", "Thai", "Indian", "Greek", "Japanese", "Mexican")
DIETS = ("vegetarian", "vegan", "pescatarian", "gluten-free", "lactose-free")
# Each cuisine has three restaurants; together the first two serve every diet.
MENUS = (("vegetarian", "vegan", "gluten-free"), ("pescatarian", "lactose-free", "vegetarian"), ())
# Invented distances in km on the fastest route.
DESTINATIONS = {"Munich": 120, "Stuttgart": 230, "Nuremberg": 170, "Salzburg": 150,
                "Frankfurt": 390, "Regensburg": 110}
ROUTE_SHAPE = {  # km factor, minutes per km, uses motorway, has tolls
    "fastest": (1.0, 0.6, True, True), "avoid_tolls": (1.05, 0.7, True, False),
    "avoid_motorways": (1.1, 0.95, False, False), "scenic": (1.25, 1.0, False, False),
}


class RouteOption(BaseModel):
    """One way to drive to the destination."""

    route_id: str
    kind: RouteKind
    km: int
    minutes: int
    uses_motorway: bool
    has_tolls: bool


class Station(BaseModel):
    """A fast charger on the way."""

    station_id: str
    name: str
    km_from_start: int
    amenities: list[str]


class Restaurant(BaseModel):
    """A restaurant on the way."""

    restaurant_id: str
    name: str
    cuisine: str
    diets: list[str]


@dataclass(frozen=True)
class Places:
    """All places for one destination."""

    routes: tuple[RouteOption, ...]
    stations: tuple[Station, ...]
    restaurants: tuple[Restaurant, ...]


@cache
def places(destination: str) -> Places:
    """The fixed data for a known destination."""
    km = DESTINATIONS[destination]
    code = destination[:3].upper()
    routes = tuple(
        RouteOption(route_id=f"{code}-{kind}", kind=kind, km=round(km * f),
                    minutes=round(km * f * m), uses_motorway=motorway, has_tolls=tolls)
        for kind, (f, m, motorway, tolls) in ROUTE_SHAPE.items())
    stations = tuple(
        Station(station_id=f"{code}-C{i}", name=f"{destination} charger {i}",
                km_from_start=round(km * (0.3 + 0.1 * i)), amenities=[amenity])
        for i, amenity in enumerate(AMENITIES, 1))
    restaurants = tuple(
        Restaurant(restaurant_id=f"{code}-R{j}{k}", name=f"{cuisine} kitchen {k}",
                   cuisine=cuisine, diets=list(menu))
        for j, cuisine in enumerate(CUISINES, 1) for k, menu in enumerate(MENUS, 1))
    return Places(routes, stations, restaurants)


def find(destination: str, place_id: str) -> RouteOption | Station | Restaurant | None:
    """Look up any place by id (used to check plans)."""
    if destination not in DESTINATIONS:
        return None
    p = places(destination)
    return next((x for x in (*p.routes, *p.stations, *p.restaurants)
                 if place_id in (getattr(x, "route_id", None), getattr(x, "station_id", None),
                                 getattr(x, "restaurant_id", None))), None)


def _known(destination: str) -> Places:
    if destination not in DESTINATIONS:
        raise ValueError(f"unknown destination; known: {', '.join(DESTINATIONS)}")
    return places(destination)


def make_maps_server() -> MCPServer:
    """An MCP server answering route and place searches."""
    server = MCPServer("maps", instructions="Routes and places on the way (simulated data).")

    @server.tool()
    def get_route_options(destination: str) -> list[RouteOption]:
        """All route options to a destination."""
        return list(_known(destination).routes)

    @server.tool()
    def find_charging_stations(destination: str, near: Amenity | None = None) -> list[Station]:
        """Fast chargers on the way, optionally only those near an amenity."""
        return [s for s in _known(destination).stations if near is None or near in s.amenities]

    @server.tool()
    def find_restaurants(destination: str, cuisine: str | None = None,
                         diet: str | None = None) -> list[Restaurant]:
        """Restaurants on the way, optionally filtered by cuisine and by a diet they serve."""
        return [r for r in _known(destination).restaurants
                if (cuisine is None or r.cuisine.casefold() == cuisine.casefold())
                and (diet is None or diet.casefold() in (d.casefold() for d in r.diets))]

    return server
