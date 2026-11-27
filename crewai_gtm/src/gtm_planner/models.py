"""Pydantic schemas shared by the flow, tasks and tests (no CrewAI import)."""
from __future__ import annotations

from pydantic import BaseModel, Field


class PlannedQuestion(BaseModel):
    id: str = Field(description="Question ID from the brief, e.g. Q1")
    question: str
    search_queries: list[str] = Field(description="2-3 precise web search queries")
    preferred_sources: list[str] = Field(default_factory=list, description="Source types to prefer, e.g. vendor pricing page, industry survey")


class ResearchPlan(BaseModel):
    """Head Planner output: what to research and how."""
    objective: str
    questions: list[PlannedQuestion]
    out_of_scope: list[str] = Field(default_factory=list)


class Evidence(BaseModel):
    """One sourced fact. evidence_id is assigned by the MCP evidence ledger."""
    evidence_id: str
    question_id: str
    claim: str
    url: str
    source_title: str = ""
    snippet: str = ""
    source_tier: str = "secondary"
    accessed_at: str = ""
    link_ok: bool | None = None


class ResearchSummary(BaseModel):
    """Research Agent output. The facts themselves live in the MCP ledger."""
    answered_question_ids: list[str]
    unanswered_question_ids: list[str] = Field(default_factory=list)
    notes: str = ""


class GTMState(BaseModel):
    """CrewAI Flow state, carried between the four agents."""
    run_id: str = ""
    brief: dict = Field(default_factory=dict)
    plan: ResearchPlan | None = None
    evidence: list[Evidence] = Field(default_factory=list)
    research_summary: ResearchSummary | None = None
    analysis_md: str = ""
    strategy_md: str = ""
    executive_summary_md: str = ""
    final_doc_md: str = ""
    kpis: dict = Field(default_factory=dict)
    google_doc_url: str = ""
    pdf_path: str = ""
    status: str = "started"
