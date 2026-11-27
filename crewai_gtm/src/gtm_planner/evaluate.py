"""Re-score saved runs and measure reproducibility across runs (no CrewAI import).

    uv run python -m gtm_planner.evaluate outputs/<run_a>                  # KPIs for one run
    uv run python -m gtm_planner.evaluate outputs/<run_a> outputs/<run_b>  # + reproducibility
    uv run python -m gtm_planner.evaluate --n8n n8n_evidence.json          # score an n8n run's evidence

Works for n8n too: paste the n8n "evidence" JSON array into a file and pass --n8n.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from gtm_planner import kpi

BRIEF = Path(__file__).resolve().parents[3] / "briefs" / "buildsync_ai_brief.json"


def load_run(run_dir: Path) -> dict:
    ev = json.loads((run_dir / "02_evidence.json").read_text())
    analysis = (run_dir / "03_analysis.md").read_text() if (run_dir / "03_analysis.md").exists() else ""
    strategy = (run_dir / "04_gtm_strategy.md").read_text() if (run_dir / "04_gtm_strategy.md").exists() else ""
    metrics = json.loads((run_dir / "run_metrics.json").read_text()) if (run_dir / "run_metrics.json").exists() else {}
    return {"evidence": ev, "analysis": analysis, "strategy": strategy, "metrics": metrics}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("runs", nargs="*", type=Path)
    p.add_argument("--n8n", type=Path, help="JSON file with an n8n run's evidence array")
    p.add_argument("--brief", type=Path, default=BRIEF)
    a = p.parse_args()
    qids = [q["id"] for q in json.loads(a.brief.read_text())["research_questions"]]

    runs = [load_run(r) for r in a.runs]
    if a.n8n:
        data = json.loads(a.n8n.read_text())
        runs.append({"evidence": data["evidence"] if isinstance(data, dict) else data,
                     "analysis": "", "strategy": "", "metrics": {}})
    report = []
    for name, r in zip([str(x) for x in a.runs] + (["n8n"] if a.n8n else []), runs):
        k = kpi.evaluate(qids, r["evidence"], r["analysis"], r["strategy"])
        report.append({"run": name, **{key: k[key] for key in ("coverage", "source_quality", "broken_link_rate",
                                                              "evidence_count", "uncited_claims_count",
                                                              "unknown_citation_ids", "all_sections_present")},
                       "latency_s": r["metrics"].get("total_latency_s"),
                       "cost_usd": r["metrics"].get("total_cost_usd_estimate")})
    if len(runs) >= 2:
        report.append({"reproducibility_run1_vs_run2": kpi.compare_runs(runs[0]["evidence"], runs[1]["evidence"])})
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
