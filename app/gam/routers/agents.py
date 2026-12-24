"""/mcp.json - the agent connection document (public).

It is the discovery file an agent setup reads before it connects: endpoint,
auth mode, stdio bridge, live tool count, skill location and prompts. The
Agents screen renders it, and the text lives in gam.agent_connect exactly
once. No auth: nothing here is secret, and an agent needs it before it has
an account.
"""
from fastapi import APIRouter, Request

from .. import agent_connect

router = APIRouter()


@router.get("/mcp.json")
async def mcp_json(request: Request):
    """Connection document for this origin. Host and port come from the
    request, so a LAN name, a tunnel or localhost all answer correctly."""
    return await agent_connect.document(str(request.base_url))
