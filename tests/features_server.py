"""A server using the newer MCP features. argv: transport ('stdio' or 'http') [port]."""
import os
import sys

import anyio
from mcp import types
from mcp.server.fastmcp import Context, FastMCP
from pydantic import BaseModel

port = int(sys.argv[2]) if len(sys.argv) > 2 else 8000
mcp = FastMCP("features", host="127.0.0.1", port=port)


class Form(BaseModel):
    colour: str


@mcp.tool()
async def progress(ctx: Context) -> str:
    await ctx.report_progress(1, 2, "halfway")
    await anyio.sleep(0.2)
    return "done"


@mcp.tool()
async def sample(ctx: Context) -> str:
    message = types.SamplingMessage(role="user", content=types.TextContent(type="text", text="say hi"))
    try:
        result = await ctx.session.create_message([message], max_tokens=50, related_request_id=ctx.request_id)
    except Exception as e:
        return f"refused: {e}"
    return f"model said {result.content.text}"


@mcp.tool()
async def question(ctx: Context) -> str:
    result = await ctx.elicit("Pick a colour", Form)
    return f"{result.action} {result.data.colour if result.action == 'accept' else ''}".strip()


@mcp.tool()
async def roots(ctx: Context) -> str:
    try:
        return str((await ctx.session.list_roots()).roots[0].uri)
    except Exception:
        return "no roots"


@mcp.tool()
async def grow(ctx: Context) -> str:
    mcp.add_tool(lambda: "new", name="added_later")
    await ctx.session.send_tool_list_changed()
    return "ok"


@mcp.tool()
async def slow(marker: str) -> str:
    try:
        await anyio.sleep(30)
    except anyio.get_cancelled_exc_class():
        open(marker, "w").close()
        raise
    return "finished"


@mcp.tool()
def die() -> str:
    os._exit(1)


mcp.run(transport="streamable-http" if sys.argv[1] == "http" else "stdio")
