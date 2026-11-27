"""Finish a run whose last step (Head Planner executive summary) did not complete.

    .venv-pip/bin/python -m gtm_planner.finish_run outputs/<run_id>

Uses the saved outputs (plan, evidence, analysis, strategy), so nothing is
re-researched. The summary request is kept small (strategy + KPIs, no full
analysis) so it fits a token-per-minute-limited gateway. If the LLM call still
fails, the document is written with a clearly labelled placeholder summary.
Metrics are rebuilt from run.log and include the time spent on this step.
"""
from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from gtm_planner import kpi as kpi_mod
from gtm_planner import report

load_dotenv()
END_RE = re.compile(r"stage=(\S+) END status=(\S+) latency=([\d.]+)s tokens_in=(\d+) tokens_out=(\d+) "
                    r"cost=\$([\d.]+) retries=(\d+)")
TS_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")


def stages_from_log(log_text: str) -> tuple[list[dict], float]:
    """Parse completed stages and the elapsed time (first to last log line) from run.log."""
    stages = []
    for line in log_text.splitlines():
        m = END_RE.search(line)
        if m:
            stages.append({"stage": m[1], "status": m[2], "latency_s": float(m[3]), "prompt_tokens": int(m[4]),
                           "completion_tokens": int(m[5]), "cost_usd": float(m[6]), "retries": int(m[7])})
    stamps = [datetime.strptime(m[1], "%Y-%m-%d %H:%M:%S") for m in map(TS_RE.match, log_text.splitlines()) if m]
    elapsed = (stamps[-1] - stamps[0]).total_seconds() if len(stamps) > 1 else 0.0
    return stages, elapsed


def summary_prompt(product: str, strategy_md: str, kpis: dict, max_chars: int = 6000) -> str:
    slim = {k: v for k, v in kpis.items() if k not in ("uncited_claims", "required_sections")}
    return (f"You are the Head Planner compiling the final GTM document for {product}.\n\n"
            f"GTM plan (may be truncated):\n{strategy_md[:max_chars]}\n\nQuality metrics: {json.dumps(slim)}\n\n"
            "Write an executive summary (150-200 words, no heading) for leadership: the opportunity, the recommended "
            "positioning and first ICP, the top 3 launch actions, and the main evidence gaps or risks. Keep any evidence "
            "IDs like [E2] that the plan uses; do not invent new ones. Then add a short paragraph starting "
            "\"Confidence note:\" explaining what the quality metrics mean for how much to trust this plan.")


def finish(run_dir: Path, call_llm=None) -> dict:
    plan = json.loads((run_dir / "01_research_plan.json").read_text())
    qids = [q["id"] for q in plan["questions"]]
    brief = report.select_questions(json.loads(Path(report_default_brief()).read_text()), ",".join(qids))
    evidence = json.loads((run_dir / "02_evidence.json").read_text())
    evidence_all = json.loads((run_dir / "02_evidence_all.json").read_text())
    analysis = (run_dir / "03_analysis.md").read_text()
    strategy = (run_dir / "04_gtm_strategy.md").read_text()

    kpis = kpi_mod.evaluate(qids, evidence, analysis, strategy)
    kpis["broken_links_removed"] = len(evidence_all) - len(evidence)

    t0 = time.time()
    status = "ok"
    try:
        if call_llm is None:
            from gtm_planner.crew_factory import get_llm
            call_llm = get_llm().call
        summary = call_llm(summary_prompt(brief["product_name"], strategy, kpis))
    except Exception as exc:  # noqa: BLE001 - keep the document, label the gap
        status = f"error: {exc}"
        summary = ("(Executive summary not generated: the LLM gateway did not respond within limits. "
                   "See the Go-to-Market Plan and Run Metrics sections.)")
    finish_latency = round(time.time() - t0, 1)

    log_text = (run_dir / "run.log").read_text() if (run_dir / "run.log").exists() else ""
    stages, elapsed = stages_from_log(log_text)
    stages.append({"stage": "head_planner_document (finish_run)", "status": status, "latency_s": finish_latency,
                   "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0, "retries": 0})
    metrics = {"run_id": run_dir.name, "total_latency_s": round(elapsed + finish_latency, 1),
               "total_cost_usd_estimate": round(sum(s["cost_usd"] for s in stages), 5),
               "budget_cap_usd": 1.5, "stages": stages,
               "note": "Original run stopped during the executive-summary step (gateway token limit); finished with "
                       "finish_run.py. Total latency = logged run time + finish step (excludes the stalled attempts' "
                       "time after the last log line). Finish-step tokens not counted."}
    metrics["within_budget"] = metrics["total_cost_usd_estimate"] <= metrics["budget_cap_usd"]
    metrics["latency_under_15_min"] = metrics["total_latency_s"] < 900

    doc = report.assemble_document(brief, summary, analysis, strategy, evidence, kpis, metrics)
    (run_dir / "05_gtm_plan.md").write_text(doc)
    (run_dir / "kpis.json").write_text(json.dumps(kpis, indent=2))
    (run_dir / "run_metrics.json").write_text(json.dumps(metrics, indent=2))
    return {"kpis": kpis, "metrics": metrics, "summary_status": status}


def report_default_brief() -> Path:
    return Path(__file__).resolve().parents[3] / "briefs" / "buildsync_ai_brief.json"


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: python -m gtm_planner.finish_run outputs/<run_id>")
    res = finish(Path(sys.argv[1]))
    k, m = res["kpis"], res["metrics"]
    print(f"summary step: {res['summary_status']}")
    print(f"coverage {k['coverage']:.0%} | source quality {k['source_quality']:.0%} | evidence {k['evidence_count']} | "
          f"broken removed {k['broken_links_removed']} | uncited {k['uncited_claims_count']} | "
          f"all sections {k['all_sections_present']}")
    print(f"latency {m['total_latency_s'] / 60:.1f} min (see note in run_metrics.json) | est. cost ${m['total_cost_usd_estimate']:.4f}")
    print(f"wrote 05_gtm_plan.md, kpis.json, run_metrics.json in {sys.argv[1]}")


if __name__ == "__main__":
    main()
