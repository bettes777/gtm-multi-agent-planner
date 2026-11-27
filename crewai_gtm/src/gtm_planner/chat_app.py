"""CrewAI GTM chatbot (Streamlit) - interactive front end for running and reviewing plans.

Run (from crewai_gtm/):
    .venv-pip/bin/streamlit run src/gtm_planner/chat_app.py        (pip install)
    uv run --extra chat streamlit run src/gtm_planner/chat_app.py  (uv install)

Sidebar, two ways to get a plan:
  - "Open a finished run": loads a run folder from outputs/ (no new LLM run needed)
  - "Run a new workflow": runs the four-agent flow (MCP server + relay must be running)
Chat: follow-up questions are answered from the plan and evidence ledger, with
evidence IDs. Each answer is one short LLM call.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

from gtm_planner import report
from gtm_planner.crew_factory import get_llm
from gtm_planner.main import CTX, DEFAULT_BRIEF, OUTPUT_ROOT, run_flow

load_dotenv()
st.set_page_config(page_title="GTM Multi-Agent Planner (CrewAI)", layout="wide")
st.title("GTM Multi-Agent Planner")
st.caption("Head Planner → Research Agent → Analyst Agent → Strategy Agent · CrewAI Flow + MCP + SerpAPI")

ss = st.session_state
ss.setdefault("messages", [])
ss.setdefault("run", None)  # dict: run_id, status, kpis, metrics, analysis_md, strategy_md, final_doc_md, evidence, google_doc_url


def _read(folder: Path, name: str, default=""):
    p = folder / name
    if not p.exists():
        return default
    return json.loads(p.read_text()) if name.endswith(".json") else p.read_text()


def load_run(folder: Path) -> dict:
    gdoc = _read(folder, "google_doc.json", {})
    return {"run_id": folder.name, "status": "completed" if (folder / "05_gtm_plan.md").exists() else "incomplete",
            "kpis": _read(folder, "kpis.json", {}), "metrics": _read(folder, "run_metrics.json", {}),
            "analysis_md": _read(folder, "03_analysis.md"), "strategy_md": _read(folder, "04_gtm_strategy.md"),
            "final_doc_md": _read(folder, "05_gtm_plan.md"), "evidence": _read(folder, "02_evidence.json", []),
            "google_doc_url": gdoc.get("url", "")}


def summary_message(run: dict) -> str:
    k, m = run["kpis"], run["metrics"]
    lat = m.get("total_latency_s")
    return (f"Run **{run['run_id']}** ({run['status']}).\n\n"
            f"- Coverage: {k.get('coverage', 0):.0%} (target ≥ 90%)\n"
            f"- Source quality: {k.get('source_quality', 0):.0%} (target ≥ 80%)\n"
            f"- Evidence items: {k.get('evidence_count', 0)}; broken links removed: {k.get('broken_links_removed', 0)}\n"
            f"- Latency: {(lat / 60) if lat else 0:.1f} min · est. cost ${m.get('total_cost_usd_estimate', 0):.4f}\n"
            f"- Google Doc: {run['google_doc_url'] or 'not exported'}\n\n"
            "Ask me about the plan, e.g. *Who is the first ICP?* or *What do competitors charge?*")


with st.sidebar:
    st.header("Open a finished run")
    runs = sorted([p for p in Path(OUTPUT_ROOT).glob("crewai-*") if p.is_dir()],
                  key=lambda p: p.stat().st_mtime, reverse=True)
    if runs:
        choice = st.selectbox("Run folder", [p.name for p in runs])
        if st.button("Open run", type="primary"):
            ss.run = load_run(Path(OUTPUT_ROOT) / choice)
            ss.messages = [{"role": "assistant", "content": summary_message(ss.run)}]
    else:
        st.caption("No finished runs in outputs/ yet.")

    st.divider()
    st.header("Run a new workflow")
    upload = st.file_uploader("Brief (JSON, optional)", type="json")
    brief = json.loads(upload.read()) if upload else json.loads(Path(DEFAULT_BRIEF).read_text())
    q_ids = st.text_input("Question IDs (blank = all)", value=os.environ.get("QUESTION_IDS", "Q1,Q2,Q3,Q9"))
    brief = report.select_questions(brief, q_ids)
    st.write(f"**{brief['product_name']}**: {brief.get('one_liner', '')}")
    st.caption(brief.get("disclaimer", ""))
    with st.expander(f"{len(brief['research_questions'])} research questions"):
        for q in brief["research_questions"]:
            st.write(f"**{q['id']}** {q['question']}")
    export = st.checkbox("Export to Google Docs + PDF", value=False)
    if st.button("Run multi-agent workflow"):
        with st.status("Running agents (this can take several minutes)...", expanded=True) as status:
            st.write("Head Planner → Research → Analyst → Strategy → Docs")
            try:
                state = run_flow(brief, write_docs=export)
                status.update(label=f"Finished: {state.status}", state="complete")
                ss.run = load_run(CTX["out_dir"])
                ss.messages = [{"role": "assistant", "content": summary_message(ss.run)}]
            except Exception as exc:  # noqa: BLE001 - show the error in the UI
                status.update(label="Run failed", state="error")
                st.exception(exc)

run = ss.run
if run and run["final_doc_md"]:
    tabs = st.tabs(["GTM plan", "Analysis", "Evidence", "Run metrics"])
    tabs[0].markdown(run["strategy_md"])
    tabs[1].markdown(run["analysis_md"])
    tabs[2].dataframe(run["evidence"])
    tabs[3].json({"kpis": run["kpis"], "metrics": run["metrics"]})
    st.download_button("Download full GTM document (.md)", run["final_doc_md"], file_name="gtm_plan.md")

for msg in ss.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])

if prompt := st.chat_input("Ask about the GTM plan..."):
    ss.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)
    with st.chat_message("assistant"):
        if not run or not run["final_doc_md"]:
            answer = "Open a finished run (or run the workflow) from the sidebar first."
        else:
            with st.spinner("Thinking (the shared gateway may make this slow)..."):
                try:
                    answer = get_llm().call(
                        "You answer questions about a go-to-market plan. Use ONLY the document below. "
                        "Cite evidence IDs like [E3] for facts. If the document does not contain the answer, say so.\n\n"
                        f"DOCUMENT:\n{run['final_doc_md'][:40000]}\n\nQUESTION: {prompt}")
                except Exception as exc:  # noqa: BLE001
                    answer = f"Sorry, the model call failed: {exc}"
        st.markdown(answer)
    ss.messages.append({"role": "assistant", "content": answer})
