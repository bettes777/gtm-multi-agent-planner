"""CrewAI tool wrapper around serpapi_core.serpapi_search."""
from __future__ import annotations

import json
from typing import Type

from crewai.tools import BaseTool
from pydantic import BaseModel, Field

from gtm_planner.tools.serpapi_core import serpapi_search


class SerpApiInput(BaseModel):
    query: str = Field(description="A precise Google search query")
    num: int = Field(default=8, description="Number of results (max 10)")


class SerpApiSearchTool(BaseTool):
    name: str = "serpapi_google_search"
    description: str = (
        "Search Google through SerpAPI. Returns JSON with title, url, snippet, source and date "
        "for each organic result. Use precise queries; prefer official and industry sources."
    )
    args_schema: Type[BaseModel] = SerpApiInput

    def _run(self, query: str, num: int = 8) -> str:
        return json.dumps(serpapi_search(query, num=min(num, 10)), indent=1)
