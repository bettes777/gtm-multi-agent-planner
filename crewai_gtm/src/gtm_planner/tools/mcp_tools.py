"""Connection to the research MCP server (SSE) via crewai_tools.MCPServerAdapter.

The adapter must stay open while agents use the tools, so main.py wraps the whole
flow in `with mcp_session():`. Agents then call get_mcp_tools().
"""
from __future__ import annotations

import json
import logging
import os
from contextlib import contextmanager

from crewai_tools import MCPServerAdapter

log = logging.getLogger("gtm_planner.mcp")
_TOOLS: list = []


def server_params() -> dict:
    return {"url": os.environ.get("MCP_SSE_URL", "http://127.0.0.1:8000/sse"), "transport": "sse"}


@contextmanager
def mcp_session():
    """Open the MCP connection for the whole flow. Only connection failures are
    reported as such; errors raised later inside the flow pass through unchanged."""
    global _TOOLS
    params = server_params()
    log.info("Connecting to MCP server %s", params["url"])
    adapter = MCPServerAdapter(params, connect_timeout=60)
    try:
        tools = adapter.__enter__()
    except Exception as exc:
        raise RuntimeError(
            f"Could not connect to the MCP server at {params['url']}. Start it first "
            f"(cd mcp_server && uv run research-mcp). Original error: {exc}") from exc
    _TOOLS = list(tools)
    log.info("MCP tools loaded: %s", [t.name for t in _TOOLS])
    try:
        yield _TOOLS
    finally:
        _TOOLS = []
        adapter.__exit__(None, None, None)


def get_mcp_tools(*names: str) -> list:
    if not _TOOLS:
        raise RuntimeError("MCP session is not open; run inside mcp_session().")
    return [t for t in _TOOLS if not names or t.name in names]


def call_mcp_tool(name: str, **kwargs):
    """Call an MCP tool directly from flow code (not via an agent) and parse JSON output."""
    (tool,) = get_mcp_tools(name) or [None]
    if tool is None:
        raise RuntimeError(f"MCP tool {name!r} not available")
    raw = tool.run(**kwargs)
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return raw
