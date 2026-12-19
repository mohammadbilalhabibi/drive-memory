"""A simulated car whose controls are MCP tools. Every call is recorded for evaluation."""

from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from pydantic import Field

DriveMode = Literal["comfort", "eco", "sport"]
RouteKind = Literal["fastest", "scenic", "avoid_motorways", "avoid_tolls"]
# The tools that change how the cabin feels. The assistant gets them only when a request may
# ask for them (see drivemem.agents.scope); a new cabin tool must be added here.
COMFORT_TOOLS = frozenset({"set_cabin_temperature", "set_drive_mode", "play_music"})


@dataclass
class CarState:
    """The car's current settings and the list of tool calls that changed them."""

    cabin_temperature: float = 20.0
    drive_mode: str = "comfort"
    music: str | None = None
    navigation: dict[str, Any] | None = None
    battery_percent: int = 64
    actions: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


def make_car_server(car: CarState) -> MCPServer:
    """An MCP server controlling one car. One server instance per car."""
    server = MCPServer("car", instructions="Controls of the driver's car (simulated).")

    @server.tool()
    def set_cabin_temperature(celsius: Annotated[float, Field(ge=16, le=28)]) -> str:
        """Set the cabin temperature in degrees Celsius (16 to 28)."""
        car.cabin_temperature = celsius
        car.actions.append(("set_cabin_temperature", {"celsius": celsius}))
        return f"Cabin temperature set to {celsius:g} °C."

    @server.tool()
    def set_drive_mode(mode: DriveMode) -> str:
        """Switch the drive mode."""
        car.drive_mode = mode
        car.actions.append(("set_drive_mode", {"mode": mode}))
        return f"Drive mode set to {mode}."

    @server.tool()
    def play_music(genre: Annotated[str, Field(min_length=1, max_length=40)]) -> str:
        """Play music of the given genre."""
        car.music = genre
        car.actions.append(("play_music", {"genre": genre}))
        return f"Playing {genre}."

    @server.tool()
    def start_navigation(destination: Annotated[str, Field(min_length=1, max_length=80)],
                         route: RouteKind,
                         stops: Annotated[list[str], Field(max_length=5)]) -> str:
        """Start route guidance to a destination with a route type and stop ids on the way."""
        car.navigation = {"destination": destination, "route": route, "stops": list(stops)}
        car.actions.append(("start_navigation", dict(car.navigation)))
        return f"Navigation to {destination} started ({route}, {len(stops)} stops)."

    @server.tool()
    def get_vehicle_status() -> dict[str, Any]:
        """Current settings, battery and range."""
        return {"cabin_temperature": car.cabin_temperature, "drive_mode": car.drive_mode,
                "music": car.music, "battery_percent": car.battery_percent,
                "range_km": car.battery_percent * 4}

    return server
