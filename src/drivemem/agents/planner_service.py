"""The trip planner as its own web service (Docker Compose runs it next to the API).

    PLANNER_URL=http://planner:8001 uvicorn drivemem.agents.planner_service:create_app \\
        --factory --host 0.0.0.0 --port 8001

PLANNER_URL is the address the API uses to reach the planner; the planner publishes it in its
agent card. The service has no login, so it must only be reachable inside the private network.
"""

from langchain_core.language_models import BaseChatModel
from starlette.applications import Starlette

from drivemem.agents.planner import build_planner_app
from drivemem.config import Settings, get_settings
from drivemem.llm import make_llm


def create_app(settings: Settings | None = None, llm: BaseChatModel | None = None) -> Starlette:
    """The planner app on the configured chat model. Tests pass a fake model."""
    settings = settings or get_settings()
    if not settings.planner_url:
        raise RuntimeError("set PLANNER_URL: the address the API uses to reach the planner")
    if llm is None:
        if settings.llm_provider == "openai" and not settings.llm_api_key.get_secret_value():
            raise RuntimeError("LLM_API_KEY is missing")
        llm = make_llm(settings)
    return build_planner_app(llm, settings.planner_url.rstrip("/"))
