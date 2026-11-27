"""Builds single-agent crews from config/agents.yaml and config/tasks.yaml.

Each Flow step runs one small crew, so hand-offs between agents are explicit in
main.py and every interim output can be saved and inspected.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml
from crewai import LLM, Agent, Crew, Process, Task

CONFIG = Path(__file__).parent / "config"


@lru_cache
def _yaml(name: str) -> dict:
    return yaml.safe_load((CONFIG / name).read_text())


def get_llm() -> LLM:
    """Two ways to reach the model:

    1. Through the local relay (recommended for rate-limited gateways; it waits out the
       gateway's token-per-minute 429s):  LLM_BASE_URL=http://127.0.0.1:8010/v1
       MODEL=openai/gpt-5-mini  (the relay adds the real Azure key itself)
    2. Directly: MODEL=azure/gpt-5-mini with AZURE_API_KEY, AZURE_ENDPOINT (or
       AZURE_API_BASE) and AZURE_API_VERSION; or MODEL=openai/... with OPENAI_API_KEY.

    gpt-5 models only accept the default temperature, so TEMPERATURE is only
    passed when set. LLM_TIMEOUT_S defaults to 300 because gateway waits can be long.
    """
    kwargs = {"model": os.environ.get("MODEL", "openai/gpt-5-mini"),
              "timeout": float(os.environ.get("LLM_TIMEOUT_S", "300"))}
    if os.environ.get("LLM_BASE_URL"):
        kwargs["base_url"] = os.environ["LLM_BASE_URL"]
        kwargs["api_key"] = os.environ.get("LLM_API_KEY", "relay")
    if os.environ.get("TEMPERATURE"):
        kwargs["temperature"] = float(os.environ["TEMPERATURE"])
    if os.environ.get("MAX_TOKENS"):
        kwargs["max_tokens"] = int(os.environ["MAX_TOKENS"])
    return LLM(**kwargs)


def build_agent(key: str, tools: list | None = None, max_iter: int = 15) -> Agent:
    cfg = _yaml("agents.yaml")[key]
    return Agent(
        role=cfg["role"], goal=cfg["goal"], backstory=cfg["backstory"],
        llm=get_llm(), tools=tools or [], verbose=True, allow_delegation=False,
        max_iter=max_iter, max_rpm=int(os.environ.get("MAX_RPM", "20")),
    )


def build_crew(agent_key: str, task_key: str, tools: list | None = None,
               output_pydantic=None, max_iter: int = 15) -> Crew:
    agent = build_agent(agent_key, tools, max_iter)
    cfg = _yaml("tasks.yaml")[task_key]
    task = Task(description=cfg["description"], expected_output=cfg["expected_output"],
                agent=agent, output_pydantic=output_pydantic)
    return Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=True)
