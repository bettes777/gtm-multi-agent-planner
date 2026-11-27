"""CrewAI Flow: Head Planner -> Research -> (budget gate) -> Analyst -> Strategy -> Head Planner (document).

Run (from crewai_gtm/, with the MCP server running):
    uv run kickoff                                   # sample brief, Google Docs if configured
    uv run kickoff --brief ../briefs/other.json --no-docs
    uv run plot                                      # writes gtm_flow_plot.html
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import uuid
from datetime import datetime
from pathlib import Path

from crewai.flow.flow import Flow, listen, router, start
from dotenv import load_dotenv

from gtm_planner import kpi as kpi_mod
from gtm_planner import report
from gtm_planner.crew_factory import build_crew
from gtm_planner.models import Evidence, GTMState, PlannedQuestion, ResearchPlan, ResearchSummary
from gtm_planner.observability import RunTracker, retry_with_backoff, setup_logging, usage_from_output
from gtm_planner.tools.mcp_tools import call_mcp_tool, get_mcp_tools, mcp_session

load_dotenv()
log = logging.getLogger("gtm_planner.flow")
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BRIEF = ROOT.parent / "briefs" / "buildsync_ai_brief.json"
OUTPUT_ROOT = Path(os.environ.get("GTM_OUTPUT_DIR", ROOT / "outputs"))

# Per-run context shared by the flow steps (set in run_flow()).
CTX: dict = {"tracker": None, "out_dir": None, "write_docs": False}


def _save(name: str, content) -> None:
    path = CTX["out_dir"] / name
    path.write_text(content if isinstance(content, str) else json.dumps(content, indent=2, default=str))
    log.info("saved %s", path)


def _run_crew(stage: str, crew_args: dict, inputs: dict):
    tracker: RunTracker = CTX["tracker"]
    with tracker.stage(stage) as rec:
        out, retries = retry_with_backoff(lambda: build_crew(**crew_args).kickoff(inputs=inputs), stage=stage)
        rec["usage"], rec["retries"] = usage_from_output(out), retries
    return out


class GTMFlow(Flow[GTMState]):

    # 1. Head Planner: brief -> research plan ------------------------------
    @start()
    def plan(self):
        out = _run_crew("head_planner_plan",
                        dict(agent_key="head_planner", task_key="plan_task", output_pydantic=ResearchPlan),
                        {"brief_text": report.brief_text(self.state.brief)})
        plan: ResearchPlan = out.pydantic or ResearchPlan(objective="fallback: planner output did not parse", questions=[])
        if out.pydantic is None:
            log.warning("Head Planner output did not match ResearchPlan; using the brief's questions as queries")
        planned = {q.id: q for q in plan.questions}
        # Guard: keep exactly the brief's questions, in order, even if the planner dropped or added some.
        plan.questions = [planned.get(q["id"]) or PlannedQuestion(id=q["id"], question=q["question"],
                                                                     search_queries=[q["question"]])
                          for q in self.state.brief["research_questions"]]
        self.state.plan = plan
        _save("01_research_plan.json", plan.model_dump())

    # 2. Research Agent: SerpAPI + MCP tools -> evidence ledger ---------------
    @listen(plan)
    def research(self):
        """Search-first: SerpAPI runs on the MCP server (no LLM); the Research Agent
        gets one compact list and only calls MCP register_evidence. This keeps token
        use low on rate-limited gateways (lesson from the n8n runs)."""
        questions = [q.model_dump() for q in self.state.plan.questions]
        num = int(os.environ.get("SEARCH_RESULTS_PER_QUESTION", "5"))
        with CTX["tracker"].stage("web_search") as rec:
            searches = []
            for q in questions:
                query = (q.get("search_queries") or [q["question"]])[0]
                try:
                    res = call_mcp_tool("web_search", query=query, num=num)
                    searches.append({"id": q["id"], "query": query, "results": res.get("results", [])})
                except Exception as exc:  # noqa: BLE001 - one failed search should not stop the run
                    log.warning("search failed for %s: %s", q["id"], exc)
                    searches.append({"id": q["id"], "query": query, "results": [], "error": str(exc)})
            rec["usage"] = {}
        _save("02_search_results.json", searches)
        if not any(s["results"] for s in searches):
            raise RuntimeError("No search results. Is SERPAPI_API_KEY set in the MCP server's terminal?")

        tools = get_mcp_tools("register_evidence")
        summaries = []

        def run_research(qs, label):
            ids = {q["id"] for q in qs}
            block = report.candidates_block([s for s in searches if s["id"] in ids], self.state.brief)
            out = _run_crew(label, dict(agent_key="research_agent", task_key="research_task", tools=tools,
                                        output_pydantic=ResearchSummary,
                                        max_iter=int(os.environ.get("RESEARCH_MAX_ITER", "15"))),
                            {"run_id": self.state.run_id, "brief_summary": report.brief_summary(self.state.brief),
                             "candidates_block": block})
            summaries.append(out.pydantic.model_dump() if out.pydantic else {"raw": out.raw})

        run_research(questions, "research_agent")

        # Gap-fill pass: questions still without evidence get one more try (only those).
        ledger = call_mcp_tool("list_evidence", run_id=self.state.run_id)["evidence"]
        answered = {e["question_id"] for e in ledger}
        missing = [q for q in questions if q["id"] not in answered]
        if missing and not CTX["tracker"].over_budget:
            log.info("gap-fill research for %s", [q["id"] for q in missing])
            run_research(missing, "research_gap_fill")
            ledger = call_mcp_tool("list_evidence", run_id=self.state.run_id)["evidence"]

        # Link check every source through MCP; drop broken links from downstream use.
        with CTX["tracker"].stage("link_check") as rec:
            checked = []
            for e in ledger:
                e["link_ok"] = bool(call_mcp_tool("check_url", url=e["url"]).get("ok"))
                checked.append(e)
            rec["usage"] = {}
        CTX["broken_removed"] = sum(not e["link_ok"] for e in checked)
        self.state.evidence = [Evidence(**e) for e in checked if e["link_ok"]]
        answered_ids = sorted({e.question_id for e in self.state.evidence}, key=lambda x: (len(x), x))
        self.state.research_summary = ResearchSummary(
            answered_question_ids=answered_ids,
            unanswered_question_ids=[q["id"] for q in questions if q["id"] not in answered_ids],
            notes=" | ".join(s.get("notes", "") for s in summaries if s.get("notes")))
        _save("02_evidence_all.json", checked)
        _save("02_evidence.json", [e.model_dump() for e in self.state.evidence])
        _save("02_research_summaries.json", summaries)

    @router(research)
    def budget_gate(self):
        if CTX["tracker"].over_budget:
            return "over_budget"
        return "within_budget"

    # 3. Analyst Agent: tables + SWOT/7P ----------------------------------
    @listen("within_budget")
    def analyze(self):
        out = _run_crew("analyst", dict(agent_key="analyst_agent", task_key="analysis_task"),
                        {"brief_text": report.brief_text(self.state.brief),
                         "evidence_block": report.evidence_block([e.model_dump() for e in self.state.evidence])})
        self.state.analysis_md = out.raw
        _save("03_analysis.md", out.raw)

    # 4. Strategy Agent: GTM plan -----------------------------------------
    @listen(analyze)
    def strategize(self):
        out = _run_crew("strategy", dict(agent_key="strategy_agent", task_key="strategy_task"),
                        {"brief_text": report.brief_text(self.state.brief), "analysis_md": self.state.analysis_md,
                         "evidence_block": report.evidence_block([e.model_dump() for e in self.state.evidence])})
        self.state.strategy_md = out.raw
        _save("04_gtm_strategy.md", out.raw)

    # 5. Head Planner: executive summary, KPIs, document, export -------------
    @listen(strategize)
    def document(self):
        ev = [e.model_dump() for e in self.state.evidence]
        qids = [q["id"] for q in self.state.brief["research_questions"]]
        kpis = kpi_mod.evaluate(qids, ev, self.state.analysis_md, self.state.strategy_md)
        kpis["broken_links_removed"] = CTX.get("broken_removed", 0)
        out = _run_crew("head_planner_document", dict(agent_key="head_planner", task_key="summary_task"),
                        {"product_name": self.state.brief["product_name"], "analysis_md": self.state.analysis_md,
                         "strategy_md": self.state.strategy_md,
                         "kpis_json": json.dumps({k: v for k, v in kpis.items() if k != "uncited_claims"})})
        self.state.executive_summary_md = out.raw
        self.state.kpis = kpis
        self._write_outputs()
        return self.state.final_doc_md

    @listen("over_budget")
    def stop_over_budget(self):
        log.error("Budget cap reached after research; skipping analysis/strategy. Evidence is saved.")
        self.state.status = "stopped_over_budget"
        CTX["tracker"].save(CTX["out_dir"] / "run_metrics.json")

    def _write_outputs(self):
        tracker: RunTracker = CTX["tracker"]
        ev = [e.model_dump() for e in self.state.evidence]
        metrics = tracker.summary()
        doc = report.assemble_document(self.state.brief, self.state.executive_summary_md, self.state.analysis_md,
                                       self.state.strategy_md, ev, self.state.kpis, metrics)
        self.state.final_doc_md = doc
        _save("05_gtm_plan.md", doc)
        _save("kpis.json", self.state.kpis)

        if CTX["write_docs"]:
            from gtm_planner.tools.docs_writer import GoogleDocsWriter, get_google_services
            with tracker.stage("google_docs_export") as rec:
                docs, drive = get_google_services(os.environ.get("GOOGLE_CREDENTIALS_FILE", "credentials.json"),
                                                  os.environ.get("GOOGLE_TOKEN_FILE", "token.json"))
                writer = GoogleDocsWriter(docs, drive)
                title = f"{self.state.brief['product_name']} GTM Plan (CrewAI) {datetime.now():%Y-%m-%d %H:%M}"
                created, rec["retries"] = retry_with_backoff(lambda: writer.create(title, doc), stage="google_docs")
                check = writer.validate(created["document_id"], report.DOC_TEMPLATE_HEADINGS)
                if not check["valid"]:
                    log.warning("Post-write validation failed, missing: %s", check["missing_headings"])
                pdf = writer.export_pdf(created["document_id"], CTX["out_dir"] / "gtm_plan.pdf")
                self.state.google_doc_url, self.state.pdf_path = created["url"], str(pdf)
                _save("google_doc.json", {**created, "validation": check, "pdf": str(pdf)})
                rec["usage"] = {}
            log.info("Google Doc: %s", self.state.google_doc_url)

        self.state.status = "completed"
        tracker.save(CTX["out_dir"] / "run_metrics.json")


def run_flow(brief: dict, write_docs: bool, run_id: str | None = None) -> GTMState:
    run_id = run_id or f"crewai-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
    out_dir = OUTPUT_ROOT / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    setup_logging(out_dir / "run.log")
    CTX.update(tracker=RunTracker(run_id=run_id), out_dir=out_dir, write_docs=write_docs, broken_removed=0)
    log.info("run=%s starting; outputs in %s", run_id, out_dir)
    with mcp_session():
        flow = GTMFlow()
        flow.kickoff(inputs={"run_id": run_id, "brief": brief})
    m = CTX["tracker"].summary()
    log.info("run=%s finished status=%s latency=%.1fs cost=$%.4f", run_id, flow.state.status,
             m["total_latency_s"], m["total_cost_usd_estimate"])
    return flow.state


def kickoff():
    p = argparse.ArgumentParser(description="Run the GTM multi-agent flow")
    p.add_argument("--brief", default=str(DEFAULT_BRIEF))
    p.add_argument("--no-docs", action="store_true", help="skip Google Docs/PDF export")
    p.add_argument("--run-id", default=None)
    p.add_argument("--questions", default=os.environ.get("QUESTION_IDS", ""),
                   help="comma-separated brief question IDs to research, e.g. Q1,Q2,Q3,Q9 (default: all)")
    a = p.parse_args()
    write_docs = not a.no_docs and os.environ.get("GOOGLE_DOCS_ENABLED", "false").lower() == "true"
    brief = report.select_questions(json.loads(Path(a.brief).read_text()), a.questions)
    state = run_flow(brief, write_docs, a.run_id)
    print(f"\nStatus: {state.status}\nOutputs: {CTX['out_dir']}\nGoogle Doc: {state.google_doc_url or '(not exported)'}")


def plot():
    GTMFlow().plot("gtm_flow_plot")


if __name__ == "__main__":
    kickoff()
