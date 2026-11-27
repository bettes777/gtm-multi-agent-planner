"""Prompt-block builders and final document assembly (no CrewAI import)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from urllib.parse import urlparse

DOC_TEMPLATE_HEADINGS = [
    "Executive Summary", "Research Questions and Coverage", "Market Analysis",
    "Go-to-Market Plan", "Evidence Ledger", "Run Metrics and Quality Checks",
]


# Constraints on the research pipeline itself, not on the product. Agents must not see
# them, or they mistake e.g. the per-run budget cap for a product feature.
SYSTEM_CONSTRAINT_KEYS = {"budget_cap_usd_per_run", "max_latency_minutes"}


def brief_text(brief: dict) -> str:
    qs = "\n".join(f"- {q['id']}: {q['question']}" for q in brief.get("research_questions", []))
    return (f"Product: {brief['product_name']} ({brief.get('disclaimer', '')})\n"
            f"One-liner: {brief.get('one_liner', '')}\nTarget market: {brief.get('target_market', '')}\n"
            f"Problem: {brief.get('problem', '')}\n"
            f"Capabilities: {'; '.join(brief.get('proposed_capabilities', []))}\n"
            f"Business goals: {'; '.join(brief.get('business_goals', []))}\n"
            f"Product constraints: {json.dumps(product_constraints(brief))}\nResearch questions:\n{qs}")


def product_constraints(brief: dict) -> dict:
    return {k: v for k, v in brief.get("constraints", {}).items() if k not in SYSTEM_CONSTRAINT_KEYS}


def brief_summary(brief: dict) -> str:
    return f"{brief['product_name']}: {brief.get('one_liner', '')} Target: {brief.get('target_market', '')}"


def questions_block(planned: list[dict]) -> str:
    out = []
    for q in planned:
        out.append(f"{q['id']}: {q['question']}\n  queries: {' | '.join(q.get('search_queries', []))}"
                   f"\n  prefer: {', '.join(q.get('preferred_sources', []))}")
    return "\n".join(out)


def select_questions(brief: dict, ids: str) -> dict:
    """Keep only the listed question IDs, e.g. "Q1,Q2,Q3,Q9" (used to fit a rate-limited gateway)."""
    wanted = [i.strip() for i in (ids or "").split(",") if i.strip()]
    if not wanted:
        return brief
    kept = [q for q in brief["research_questions"] if q["id"] in wanted]
    if not kept:
        raise SystemExit(f"None of {wanted} are in the brief")
    return {**brief, "research_questions": kept}


def candidates_block(searches: list[dict], brief: dict) -> str:
    """Compact numbered list of search results per question for the Research Agent."""
    qtext = {q["id"]: q["question"] for q in brief.get("research_questions", [])}
    blocks = []
    for s in searches:
        lines = [f"  [{s['id']}-R{i}] ({r.get('tier', '?')}) {r.get('title', '')} | {r['url']}\n      {r.get('snippet', '')}"
                 for i, r in enumerate(s.get("results", []), 1)]
        blocks.append(f"{s['id']}: {qtext.get(s['id'], '')}\n  search: {s.get('query', '')}\n"
                      + ("\n".join(lines) or "  (no results)"))
    return "\n\n".join(blocks)


def evidence_block(evidence: list[dict], max_items: int = 80) -> str:
    rows = [f"{e['evidence_id']} [{e['question_id']}] ({e.get('source_tier', '?')}) {e['claim']} - {e['url']}"
            for e in evidence[:max_items]]
    return "\n".join(rows) or "(no evidence recorded)"


def _md_cell(s: str, n: int = 140) -> str:
    s = (s or "").replace("|", "/").replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def assemble_document(brief: dict, executive_summary: str, analysis_md: str, strategy_md: str,
                      evidence: list[dict], kpis: dict, metrics: dict, implementation: str = "CrewAI") -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    qids = [q["id"] for q in brief.get("research_questions", [])]
    by_q = {q: [e["evidence_id"] for e in evidence if e["question_id"] == q] for q in qids}
    cov_rows = "\n".join(
        f"| {q['id']} | {_md_cell(q['question'], 110)} | {'Yes' if by_q[q['id']] else 'No'} | {', '.join(by_q[q['id']]) or '-'} |"
        for q in brief.get("research_questions", []))
    ev_rows = "\n".join(
        f"| {e['evidence_id']} | {e['question_id']} | {_md_cell(e['claim'])} | {urlparse(e['url']).hostname} | "
        f"{e.get('source_tier', '')} | {e.get('accessed_at', '')[:10]} |" for e in evidence)
    sources = "\n".join(f"- {e['evidence_id']}: {e.get('source_title') or urlparse(e['url']).hostname} - {e['url']}"
                        for e in evidence)
    stage_rows = "\n".join(f"| {s['stage']} | {s['latency_s']} | {s['prompt_tokens']} | {s['completion_tokens']} | "
                           f"${s['cost_usd']:.4f} | {s['retries']} | {s['status']} |" for s in metrics.get("stages", []))
    uncited = "\n".join(f"- {c}" for c in kpis.get("uncited_claims", [])) or "- None flagged"

    return f"""# {brief['product_name']} - Market Research and Go-to-Market Plan

Generated {now} by the {implementation} multi-agent workflow (Head Planner, Research, Analyst, Strategy agents). Run ID: {metrics.get('run_id', '')}.
{brief.get('disclaimer', '')} Facts carry evidence IDs like [E1] that link to the Evidence Ledger. Statements marked (assumption) are proposals to validate.

## Executive Summary

{executive_summary.strip()}

## Research Questions and Coverage

| ID | Question | Answered | Evidence |
|---|---|---|---|
{cov_rows}

## Market Analysis

{analysis_md.strip()}

## Go-to-Market Plan

{strategy_md.strip()}

## Evidence Ledger

| ID | Q | Claim | Source | Tier | Accessed |
|---|---|---|---|---|---|
{ev_rows}

### Sources

{sources}

## Run Metrics and Quality Checks

| KPI | Result | Target |
|---|---|---|
| Coverage (questions with linked sources) | {kpis.get('coverage', 0):.0%} | >= 90% |
| Source quality (primary or top-tier) | {kpis.get('source_quality', 0):.0%} | >= 80% |
| Broken links in final evidence | {kpis.get('broken_link_rate', 0):.0%} | 0% |
| Broken links found and removed | {kpis.get('broken_links_removed', 0)} | - |
| Latency | {metrics.get('total_latency_s', 0) / 60:.1f} min | < 15 min |
| Estimated cost | ${metrics.get('total_cost_usd_estimate', 0):.4f} | <= ${metrics.get('budget_cap_usd', 0):.2f} |
| Uncited factual lines flagged | {kpis.get('uncited_claims_count', 0)} | 0 |
| Unknown evidence IDs cited | {', '.join(kpis.get('unknown_citation_ids', [])) or 'None'} | None |

| Stage | Latency (s) | Tokens in | Tokens out | Est. cost | Retries | Status |
|---|---|---|---|---|---|---|
{stage_rows}

### Lines flagged as possibly uncited

{uncited}
"""
