from gtm_planner import kpi


def ev(i, q, tier="primary", url=None, ok=True):
    return {"evidence_id": f"E{i}", "question_id": q, "claim": f"claim {i}", "url": url or f"https://x.gov/{i}",
            "source_tier": tier, "link_ok": ok}


def test_coverage_and_quality():
    e = [ev(1, "Q1"), ev(2, "Q2", "secondary"), ev(3, "Q2", "top_tier")]
    assert kpi.coverage(["Q1", "Q2", "Q3", "Q4"], e) == 0.5
    assert kpi.source_quality(e) == 0.667


def test_broken_link_rate():
    assert kpi.broken_link_rate([ev(1, "Q1", ok=False), ev(2, "Q1")]) == 0.5
    assert kpi.broken_link_rate([]) == 0.0


def test_uncited_claims_flags_numbers_without_ids():
    md = "## Market\n- Market is $5B [E1]\n- Adoption is 40%\n- Month 1-2: run beta\n- Price $99 (assumption)\n| --- | --- |"
    assert kpi.uncited_claims(md) == ["- Adoption is 40%"]


def test_unknown_citations_detects_hallucinated_ids():
    assert kpi.unknown_citations("see [E1] and [E42]", [ev(1, "Q1")]) == ["E42"]


def test_compare_runs_reproducibility():
    a = [ev(1, "Q1", url="https://a.gov/x"), ev(2, "Q2", url="https://b.gov/y")]
    b = [ev(7, "Q1", url="https://a.gov/x/"), ev(8, "Q3", url="https://c.gov/z")]
    res = kpi.compare_runs(a, b)
    assert res["matching_facts"] == 1 and res["consistency"] == 0.5


def test_labelled_interpretations_are_not_uncited_claims():
    md = ("- Interpretation: Opportunity - mid-sized GCs (50-500 employees) may adopt faster.\n"
          "- Procore charges 30% more for AI features")
    assert kpi.uncited_claims(md) == ["- Procore charges 30% more for AI features"]
