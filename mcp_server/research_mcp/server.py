"""Research MCP server (SSE transport).

Run:  uv run research-mcp            (from the mcp_server folder)
      -> SSE endpoint  http://localhost:8000/sse
      -> health check  http://localhost:8000/health
      -> REST (n8n)    GET  /api/evidence/{run_id}
                       POST /api/evidence/{run_id}/check_links
                       POST /api/search_batch   (needs SERPAPI_API_KEY in the server's environment)

Works with the MCP Python SDK v1 (FastMCP) and v2 (MCPServer).
"""
from __future__ import annotations

import logging
import os

import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from research_mcp import tools_impl as impl

try:  # MCP SDK v1.x
    from mcp.server.fastmcp import FastMCP as _Server
except ImportError:  # MCP SDK v2.x renamed FastMCP -> MCPServer
    from mcp.server.mcpserver import MCPServer as _Server

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("research_mcp")

mcp = _Server("research-mcp")


@mcp.tool()
def web_search(query: str, num: int = 5) -> dict:
    """Google search via SerpAPI. Returns compact results: title, url, snippet (300 chars) and source tier."""
    log.info("web_search q=%s", query)
    return impl.web_search(query, num=num)


@mcp.tool()
def fetch_page(url: str, max_chars: int = 2500) -> dict:
    """Fetch a web page and return its title and readable text (truncated to max_chars).
    Saves a timestamped snapshot and serves cached copies for 24h."""
    log.info("fetch_page url=%s", url)
    return impl.fetch_page(url, max_chars=max_chars)


@mcp.tool()
def check_url(url: str) -> dict:
    """Check whether a URL resolves. Returns ok (bool), HTTP status and final URL."""
    log.info("check_url url=%s", url)
    return impl.check_url(url)


@mcp.tool()
def classify_source(url: str) -> dict:
    """Classify a source URL as primary, top_tier, secondary or low quality."""
    return impl.classify_source(url)


@mcp.tool()
def register_evidence(run_id: str, question_id: str, claim: str, url: str,
                      source_title: str = "", snippet: str = "") -> dict:
    """Record one sourced fact for a research question. Returns the fact with a
    server-assigned evidence_id (E1, E2, ...) that must be cited downstream."""
    log.info("register_evidence run=%s q=%s url=%s", run_id, question_id, url)
    return impl.register_evidence(run_id, question_id, claim, url, source_title, snippet)


@mcp.tool()
def list_evidence(run_id: str) -> dict:
    """Return every evidence item recorded for a run as {"run_id", "count", "evidence": [...]}."""
    items = impl.list_evidence(run_id)
    return {"run_id": run_id, "count": len(items), "evidence": items}


async def health(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "server": "research-mcp"})


# Plain REST helpers for n8n Code/HTTP nodes, which can't speak MCP-over-SSE directly.
async def api_evidence(request: Request) -> JSONResponse:
    run_id = request.path_params["run_id"]
    items = impl.list_evidence(run_id)
    return JSONResponse({"run_id": run_id, "count": len(items), "evidence": items})


async def api_check_links(request: Request) -> JSONResponse:
    """Run check_url on every evidence link for a run; returns items with link_ok."""
    run_id = request.path_params["run_id"]
    items = impl.list_evidence(run_id)

    def check_all():
        for item in items:
            item["link_ok"] = bool(impl.check_url(item["url"]).get("ok"))
        return items

    items = await run_in_threadpool(check_all)
    broken = [i["evidence_id"] for i in items if not i["link_ok"]]
    log.info("check_links run=%s checked=%d broken=%d", run_id, len(items), len(broken))
    return JSONResponse({"run_id": run_id, "count": len(items), "broken_ids": broken, "evidence": items})


async def api_search_batch(request: Request) -> JSONResponse:
    """POST {"queries": [{"id": "Q1", "query": "..."}], "num": 5} -> compact results per query."""
    body = await request.json()
    queries = body.get("queries", [])
    log.info("search_batch %d queries", len(queries))
    result = await run_in_threadpool(impl.search_batch, queries, int(body.get("num", 5)))
    return JSONResponse(result)


def build_app() -> Starlette:
    return Starlette(routes=[
        Route("/health", health),
        Route("/api/search_batch", api_search_batch, methods=["POST"]),
        Route("/api/evidence/{run_id}", api_evidence, methods=["GET"]),
        Route("/api/evidence/{run_id}/check_links", api_check_links, methods=["POST"]),
        Mount("/", app=mcp.sse_app()),
    ])


def main() -> None:
    host = os.environ.get("MCP_HOST", "0.0.0.0")
    port = int(os.environ.get("MCP_PORT", "8000"))
    log.info("Research MCP server on http://%s:%s/sse (data dir: %s)", host, port, impl.DATA_DIR)
    uvicorn.run(build_app(), host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
