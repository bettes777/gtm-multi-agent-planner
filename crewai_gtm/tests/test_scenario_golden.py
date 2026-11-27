"""Scenario test: fixed brief + recorded (synthetic) agent outputs -> golden KPIs and document structure.

Run the real flow and save its outputs to compare against new golden values with:
    uv run python -m gtm_planner.evaluate outputs/<run_id>
"""
import json
from pathlib import Path

from gtm_planner import kpi, report
from gtm_planner.observability import RunTracker

HERE = Path(__file__).parent / "fixtures"
BRIEF = json.loads((Path(__file__).resolve().parents[2] / "briefs" / "buildsync_ai_brief.json").read_text())
GOLDEN = json.loads((HERE / "golden_expected.json").read_text())
EVIDENCE = json.loads((HERE / "sample_evidence.json").read_text())["evidence"]
ANALYSIS = (HERE / "sample_analysis.md").read_text()
STRATEGY = (HERE / "sample_strategy.md").read_text()


def test_kpis_match_golden():
    qids = [q["id"] for q in BRIEF["research_questions"]]
    res = kpi.evaluate(qids, EVIDENCE, ANALYSIS, STRATEGY)
    for key in ("coverage", "coverage_target_met", "source_quality", "source_quality_target_met",
                "broken_link_rate", "evidence_count", "uncited_claims_count", "unknown_citation_ids",
                "all_sections_present"):
        assert res[key] == GOLDEN[key], key


def test_document_has_template_structure():
    t = RunTracker(run_id="scenario")
    with t.stage("analyst") as rec:
        rec["usage"] = {"prompt_tokens": 2000, "completion_tokens": 800}
    qids = [q["id"] for q in BRIEF["research_questions"]]
    k = kpi.evaluate(qids, EVIDENCE, ANALYSIS, STRATEGY)
    doc = report.assemble_document(BRIEF, "Summary [E1].", ANALYSIS, STRATEGY, EVIDENCE, k, t.summary())
    assert report.DOC_TEMPLATE_HEADINGS == GOLDEN["doc_headings"]
    for h in GOLDEN["doc_headings"]:
        assert f"## {h}" in doc
    for q in qids:  # every question appears in the coverage table
        assert f"| {q} |" in doc
    assert "| Q10 |" in doc and "| No |" in doc  # unanswered question is visible, not hidden
    assert doc.count("https://") >= len(EVIDENCE)


def test_select_questions_and_candidates_block():
    b = report.select_questions(BRIEF, "Q1, Q9")
    assert [q["id"] for q in b["research_questions"]] == ["Q1", "Q9"]
    assert report.select_questions(BRIEF, "") is BRIEF
    block = report.candidates_block([
        {"id": "Q1", "query": "ai construction pm", "results": [
            {"title": "Procore AI", "url": "https://www.procore.com/ai", "snippet": "Procore AI features", "tier": "primary"}]},
        {"id": "Q9", "query": "contractor channels", "results": []}], b)
    assert "[Q1-R1] (primary) Procore AI | https://www.procore.com/ai" in block
    assert "Q9:" in block and "(no results)" in block


def test_brief_text_hides_pipeline_constraints():
    text = report.brief_text(BRIEF)
    assert "budget_cap_usd_per_run" not in text and "max_latency_minutes" not in text
    assert "United States" in text and "launch_window" in text
