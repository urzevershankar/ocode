"""A stdio MCP server for tests: tools come in two pages, results are not plain text. argv[1] names the instance."""
import sys

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

NAME = sys.argv[1]
server = Server(NAME)


@server.list_tools()
async def list_tools(req: types.ListToolsRequest) -> types.ListToolsResult:
    page = "second" if req.params and req.params.cursor else "first"
    tool = types.Tool(name=f"{page}_page", inputSchema={"type": "object"})
    return types.ListToolsResult(tools=[tool], nextCursor=None if page == "second" else "2")


@server.call_tool()
async def call_tool(name, arguments):
    return [
        types.ResourceLink(type="resource_link", name="report", uri="file:///report.txt"),
        types.EmbeddedResource(type="resource", resource=types.TextResourceContents(uri="file:///a.txt", text="inside")),
        types.AudioContent(type="audio", data="AAAA", mimeType="audio/wav"),
    ]


@server.list_prompts()
async def list_prompts():
    return [types.Prompt(name="shared"), types.Prompt(name=f"only_{NAME}")]


@server.get_prompt()
async def get_prompt(name, arguments):
    message = types.PromptMessage(role="user", content=types.TextContent(type="text", text=f"{name} from {NAME}"))
    return types.GetPromptResult(messages=[message])


async def main():
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


anyio.run(main)
