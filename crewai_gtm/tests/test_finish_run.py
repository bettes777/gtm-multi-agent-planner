"""finish_run: completes a stalled run from saved files (LLM mocked)."""
import json
import shutil
from pathlib import Path

from gtm_planner import finish_run

FX = Path(__file__).parent / "fixtures"
LOG = """2026-11-26 16:54:09,100 INFO [gtm_planner.flow] run=x starting
2026-11-26 16:55:00,000 INFO [gtm_planner] run=x stage=head_planner_plan END status=ok latency=50.0s tokens_in=1000 tokens_out=400 cost=$0.0011 retries=0
2026-11-26 17:20:00,000 INFO [gtm_planner] run=x stage=strategy END status=ok latency=300.5s tokens_in=5000 tokens_out=2000 cost=$0.0053 retries=1
"""


def make_run(tmp_path):
    d = tmp_path / "crewai-test"
    d.mkdir()
    ev = json.loads((FX / "sample_evidence.json").read_text())["evidence"][:6]
    for i, e in enumerate(ev):
        e["question_id"] = ["Q1", "Q2", "Q3"][i % 3]
    (d / "01_research_plan.json").write_text(json.dumps({"objective": "x", "questions": [
        {"id": q, "question": q, "search_queries": [q]} for q in ["Q1", "Q2", "Q3", "Q9"]]}))
    (d / "02_evidence.json").write_text(json.dumps(ev))
    (d / "02_evidence_all.json").write_text(json.dumps(ev + [{**ev[0], "evidence_id": "E99", "link_ok": False}]))
    shutil.copy(FX / "sample_analysis.md", d / "03_analysis.md")
    shutil.copy(FX / "sample_strategy.md", d / "04_gtm_strategy.md")
    (d / "run.log").write_text(LOG)
    return d


def test_finish_with_llm(tmp_path):
    d = make_run(tmp_path)
    prompts = []
    res = finish_run.finish(d, call_llm=lambda p: prompts.append(p) or "Summary [E1].\nConfidence note: ok.")
    assert res["summary_status"] == "ok"
    assert len(prompts[0]) < 9000 and "Competitor Table" not in prompts[0]  # analysis not sent
    assert res["kpis"]["coverage"] == 0.75 and res["kpis"]["broken_links_removed"] == 1
    m = res["metrics"]
    assert [s["stage"] for s in m["stages"]][:2] == ["head_planner_plan", "strategy"]
    assert m["total_latency_s"] >= 1550  # 16:54:09 -> 17:20:00 from the log
    doc = (d / "05_gtm_plan.md").read_text()
    assert "Summary [E1]." in doc and "## Run Metrics and Quality Checks" in doc
    assert json.loads((d / "kpis.json").read_text())["coverage"] == 0.75


def test_finish_when_llm_fails(tmp_path):
    d = make_run(tmp_path)

    def boom(_):
        raise TimeoutError("gateway")

    res = finish_run.finish(d, call_llm=boom)
    assert res["summary_status"].startswith("error")
    assert "Executive summary not generated" in (d / "05_gtm_plan.md").read_text()
