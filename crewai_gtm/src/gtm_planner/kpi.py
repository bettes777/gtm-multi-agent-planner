"""KPI calculations for a run (no CrewAI import).

coverage            share of brief questions with >=1 evidence item that has a URL (target >= 0.90)
source_quality      share of evidence from primary/top-tier sources (target >= 0.80)
broken_link_rate    share of evidence links that failed check_url (target 0.0)
uncited_claims      analysis/strategy lines that contain figures or factual claims without [E#]
unknown_citations   [E#] tags that don't exist in the evidence ledger (likely hallucinated)
reproducibility     fact overlap between two runs (see compare_runs)
"""
from __future__ import annotations

import re
from typing import Iterable

CITE_RE = re.compile(r"\[(E\d+)\]")
# Lines that state numbers/money/percentages are treated as factual and must be cited.
FACTUAL_RE = re.compile(r"(\$\s?\d|\d+(\.\d+)?\s?%|\b\d{2,}\b)")
TIMELINE_RE = re.compile(r"\b(months?|weeks?|days?|phase|q|icp|step|tier)\s*\d+(\s*[-–/]\s*\d+)*\b|\b30/60/90\b", re.I)


def coverage(question_ids: Iterable[str], evidence: list[dict]) -> float:
    qids = list(question_ids)
    if not qids:
        return 0.0
    answered = {e["question_id"] for e in evidence if e.get("url")}
    return round(sum(q in answered for q in qids) / len(qids), 3)


def source_quality(evidence: list[dict]) -> float:
    if not evidence:
        return 0.0
    good = sum(e.get("source_tier") in ("primary", "top_tier") for e in evidence)
    return round(good / len(evidence), 3)


def broken_link_rate(evidence: list[dict]) -> float:
    checked = [e for e in evidence if e.get("link_ok") is not None]
    if not checked:
        return 0.0
    return round(sum(not e["link_ok"] for e in checked) / len(checked), 3)


def uncited_claims(markdown: str) -> list[str]:
    """Return lines that look factual (contain figures) but cite no evidence ID.

    Headings and table separator rows are skipped, and plan labels (Month 1, Day 30...)
    are ignored, to reduce false positives. Lines marked "assumption" or
    "Interpretation:" are allowed (they are labelled, not presented as facts).
    """
    flagged = []
    for raw in markdown.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or set(line) <= set("|-: "):
            continue
        if "interpretation:" in line.lower():  # labelled interpretation, not a factual claim
            continue
        # Ignore numbers that are only plan labels ("Month 1-2", "Day 30", "Q3", "ICP 2", "E4")
        probe = TIMELINE_RE.sub("", CITE_RE.sub("", line))
        if FACTUAL_RE.search(probe) and not CITE_RE.search(line) and "assumption" not in line.lower():
            flagged.append(line[:200])
    return flagged


def unknown_citations(markdown: str, evidence: list[dict]) -> list[str]:
    known = {e["evidence_id"] for e in evidence}
    return sorted(set(CITE_RE.findall(markdown)) - known, key=lambda x: int(x[1:]))


def required_sections_present(markdown: str, sections: Iterable[str]) -> dict[str, bool]:
    low = markdown.lower()
    return {s: s.lower() in low for s in sections}


REQUIRED_ANALYSIS_SECTIONS = ["Competitor Table", "Pricing Matrix", "SWOT", "7P"]
REQUIRED_GTM_SECTIONS = ["Ideal Customer Profiles", "Value Proposition", "Messaging", "Channels", "Launch Plan"]


def normalise_fact(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()


def compare_runs(evidence_a: list[dict], evidence_b: list[dict]) -> dict:
    """Reproducibility: how many facts recur across two runs.

    A fact 'matches' if the same URL is cited for the same question, or the
    normalised claim text is identical. Score = matches / smaller run size.
    """
    keys_b_url = {(e["question_id"], e["url"].rstrip("/")) for e in evidence_b}
    claims_b = {normalise_fact(e["claim"]) for e in evidence_b}
    matches = sum(((e["question_id"], e["url"].rstrip("/")) in keys_b_url) or (normalise_fact(e["claim"]) in claims_b)
                  for e in evidence_a)
    denom = min(len(evidence_a), len(evidence_b)) or 1
    return {"matching_facts": matches, "run_a": len(evidence_a), "run_b": len(evidence_b),
            "consistency": round(min(matches / denom, 1.0), 3)}


def evaluate(question_ids: list[str], evidence: list[dict], analysis_md: str, strategy_md: str) -> dict:
    body = analysis_md + "\n" + strategy_md
    cov, qual, broken = coverage(question_ids, evidence), source_quality(evidence), broken_link_rate(evidence)
    uncited = uncited_claims(body)
    unknown = unknown_citations(body, evidence)
    sections = {**required_sections_present(analysis_md, REQUIRED_ANALYSIS_SECTIONS),
                **required_sections_present(strategy_md, REQUIRED_GTM_SECTIONS)}
    return {
        "coverage": cov, "coverage_target_met": cov >= 0.9,
        "source_quality": qual, "source_quality_target_met": qual >= 0.8,
        "broken_link_rate": broken, "no_broken_links": broken == 0.0,
        "evidence_count": len(evidence),
        "uncited_claims_count": len(uncited), "uncited_claims": uncited[:25],
        "unknown_citation_ids": unknown,
        "required_sections": sections, "all_sections_present": all(sections.values()),
    }
