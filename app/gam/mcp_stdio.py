"""Stdio bridge for clients that can only spawn a local process (PLAN §9):

    python -m gam.mcp_stdio --url http://10.0.0.20:8420/mcp \
        [--user gam --password gam | --token <session token>]

Speaks MCP over stdin/stdout, forwards everything to the server's
streamable-HTTP /mcp endpoint with HTTP Basic (or bearer) credentials.
Requires the `mcp` package: run it from the GAM container
(`docker exec -i <app> python -m gam.mcp_stdio ...`) or any python with
`pip install mcp`. Env fallbacks: GAM_URL, GAM_USER, GAM_PASSWORD. For a
restricted agent, point --user/--password at a dedicated account created on
Settings → Users (PLAN §33); tools outside its permission keys fail as
"permission denied" errors.
"""
import argparse
import asyncio
import os
import sys

from mcp import types
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server


def _headers(args) -> dict:
    if args.token:
        return {"authorization": f"Bearer {args.token}"}
    import base64
    raw = base64.b64encode(f"{args.user}:{args.password}".encode()).decode()
    return {"authorization": f"Basic {raw}"}


async def bridge(url: str, headers: dict) -> None:
    client = create_mcp_http_client(headers=headers)
    async with streamable_http_client(url, http_client=client) as streams:
        from mcp import ClientSession
        async with ClientSession(streams[0], streams[1]) as session:
            init = await session.initialize()
            tools = (await session.list_tools()).tools

            # low-level Server in mcp 2.x: add_request_handler(method,
            # params_type, (ctx, params) -> result); 'initialize' is runner-owned
            server = Server("gam-stdio-bridge")

            async def on_list_tools(_ctx, _params):
                return types.ListToolsResult(tools=tools)

            async def on_call_tool(_ctx, params):
                return await session.call_tool(params.name,
                                               params.arguments or {})

            server.add_request_handler("tools/list", types.RequestParams,
                                       on_list_tools)
            server.add_request_handler("tools/call", types.CallToolRequestParams,
                                       on_call_tool)

            options = server.create_initialization_options()
            # carry the server's instructions across the bridge verbatim
            if getattr(init, "instructions", None):
                options.instructions = init.instructions
            async with stdio_server() as (read, write):
                await server.run(read, write, options)


def main() -> None:
    ap = argparse.ArgumentParser(prog="gam.mcp_stdio",
                                 description="GAM MCP stdio ⇄ streamable-HTTP bridge")
    ap.add_argument("--url", default=os.environ.get("GAM_URL", "http://127.0.0.1:8420/mcp"))
    ap.add_argument("--user", default=os.environ.get("GAM_USER", "gam"))
    ap.add_argument("--password", default=os.environ.get("GAM_PASSWORD", "gam"))
    ap.add_argument("--token", default=os.environ.get("GAM_TOKEN"),
                    help="session/bearer token instead of user+password")
    args = ap.parse_args()
    try:
        asyncio.run(bridge(args.url, _headers(args)))
    except KeyboardInterrupt:
        pass
    except Exception as exc:  # stdio has no other channel to report
        import traceback
        traceback.print_exc(file=sys.stderr)
        print(f"gam.mcp_stdio: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
