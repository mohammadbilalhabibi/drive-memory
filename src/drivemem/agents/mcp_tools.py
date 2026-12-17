"""Turn the tools of a connected MCP server into tools a LangChain chat model can call."""

import json

from langchain_core.tools import StructuredTool
from mcp import Client


def _text(result) -> str:  # noqa: ANN001 - mcp CallToolResult
    if result.structured_content is not None:
        return json.dumps(result.structured_content, ensure_ascii=False)
    return "\n".join(getattr(block, "text", "") for block in result.content)


async def load_mcp_tools(client: Client) -> list[StructuredTool]:
    """One LangChain tool per MCP tool; calls go through the MCP client.

    Argument checking happens on the MCP server; an invalid call comes back to the model as an
    error text it can correct, never as an exception.
    """
    tools = []
    for tool in (await client.list_tools()).tools:
        async def call(_name: str = tool.name, **arguments: object) -> str:
            result = await client.call_tool(_name, arguments)
            return ("ERROR: " if result.is_error else "") + _text(result)

        tools.append(StructuredTool(name=tool.name, description=tool.description or tool.name,
                                    args_schema=tool.input_schema, coroutine=call))
    return tools
