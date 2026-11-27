# n8n vs CrewAI - Comparison Results

Both implementations ran on the same fixed brief (`briefs/buildsync_ai_brief.json`), the same model (`gpt-5-mini` on a shared Azure OpenAI API Management gateway, reached through `tools/azure_relay.py`), the same MCP research server and the same 4 research questions (Q1 competitors, Q2 pricing, Q3 pain points, Q9 channels). Q4-Q8 and Q10 were left out of the test runs because of the gateway's tokens-per-minute limit (see "Constraints").

Sources: `docs/test_logs/n8n_run1.json` (n8n run log), CrewAI `outputs/<run_id>/kpis.json` and `run_metrics.json` (copied off the VM), relay terminal logs.

## Measured results

| Metric | Target | n8n run 1 | CrewAI run 1 (baseline) | CrewAI run 2 |
|---|---|---|---|---|
| Coverage (questions with a linked source) | >= 90% | **100%** (4/4) | 75% (3/4) | **100%** (4/4) |
| Source quality (primary/top-tier) | >= 80% | **84.6%** (11/13) | 50% (2/4) | 62% (5/8) |
| Broken links in final document | 0% | **0%** (8 removed) | **0%** (3 removed) | **0%** (2 removed) |
| Usable evidence items | - | 13 (9 unique sources) | 4 | 8 |
| Unknown evidence IDs cited | none | none | none | none |
| Uncited factual lines flagged | 0 | 2 (old rule) | 3 (all labelled interpretations) | 5 (0 unsupported after review) |
| All required sections present | yes | yes | yes | yes |
| Post-write Google Doc validation | pass | **pass** | not exported | not exported |
| End-to-end latency | < 15 min | not valid (see note 1) | **7.3 min** | 30.5 min (see note 2) |
| Estimated LLM cost | <= $1.50 | ~$0.02 (rough) | ~$0.03 | ~$0.03 |
| Completed without manual intervention | yes | no | yes | no (summary step finished with `finish_run.py`) |

Notes
1. **n8n latency:** the run log shows 9,763 s (2.7 h) from start to finish, but this run ID covered the original agent-led research design (which stalled) and then the search-first design, all executed step by step by hand. Research facts were recorded between 22:54 and 00:19 UTC (85 min). This is not a valid automated latency measurement.
2. **CrewAI run 2 latency** includes repeated connection timeouts (`Errno 110`), one HTTP 500 from the gateway, and an executive-summary request that never fitted the per-minute token budget. Run 1 used the same design and took 7.3 minutes when the gateway was less loaded.
3. **Cost:** n8n estimates tokens at about 4 characters per token, and underestimates research tokens. CrewAI uses the token counts it reports, but logged that some counts for `gpt-5-mini` are also approximate. Treat both as estimates. Both were far below the $1.50 cap.

## Human review of evidence (n8n run 1)

Every fact was checked against its snippet.

| Finding | Evidence | Impact |
|---|---|---|
| Duplicate sources | Four sources recorded twice with different wording (Procore pricing, Buildertrend pricing, Fireflies features, Procore Marketplace) | 13 facts but 9 unique sources. The ledger only removes identical text. Fix: de-duplicate by question + URL |
| Detail not supported by the snippet | E21 says the Procore Marketplace "lists hundreds of integrations"; the snippet is only "Procore Marketplace" | An embellishment the automated checks don't catch. Fix: a claim-vs-snippet support check, or reject facts with very short snippets |
| Empty snippet | E16 (Otter.ai): the snippet is empty, yet the claim lists features | The claim can't be verified from the ledger alone |
| Weak inference | E17 says Procore is "contact sales/quote-only", based on a snippet that is only a phone number | Supported by E3/E8 from the pricing page, so the conclusion is right but this fact is weak |
| Source tier list incomplete | Buildertrend's own pricing page was classed as "secondary" because the domain wasn't in `source_tiers.json` | Source quality is slightly understated |
| Thin coverage of Q3 | 1 fact for pain points | Meets coverage, but thin |

## Human review of flagged lines (CrewAI run 2)

The 5 lines flagged as possibly uncited contained **0 unsupported factual claims**: 1 explicit gap statement ("Market size … Not found in evidence"), 3 ICP segment definitions with employee ranges, and 1 plan target (outreach to 10 contractors). The number-based rule favours recall over precision. A production version would use an LLM claim classifier, or require "(assumption)" on every proposed figure.

## Strategy quality (rubric)

The rubric for clarity, feasibility and differentiation is defined in `evaluation/human_rubric.md` (target: average >= 4/5). Strategy quality was **not scored** for these runs, so no rubric result is reported. The evidence-level human review above was completed.

## Reproducibility

Not measured. Fact consistency needs at least two comparable runs of the same implementation. CrewAI run 1's evidence files were lost when the project folder was replaced on the VM, and further runs weren't practical under the gateway limits. `gtm_planner.evaluate` can compute it when repeat runs are available.

## Qualitative comparison (from building and running both)

| Dimension | n8n | CrewAI |
|---|---|---|
| Build effort | Visual; quick to wire, but every change is manual in the editor | Python + YAML; more code, but changes are text diffs and easy to test |
| Debugging | Excellent: execute single steps, inspect each node's input and output, pin data | Verbose logs plus saved interim files; harder to inspect a single step in isolation |
| Recovering from failure | Deactivate or bypass a failed node and continue from saved data | `finish_run.py` completed a stalled run from its saved stage outputs |
| Structured output | JSON parsed from agent text in Code nodes | `output_pydantic` schemas on tasks |
| Retries | Node setting: fixed wait between tries | Exponential backoff in code; relay retries 429s for both |
| Cost tracking | Estimated from text length | Token usage reported by CrewAI (partly approximate for this model) |
| Google Docs | Built-in nodes (OAuth web client); plain text | Docs API with headings and PDF export (needs a Desktop OAuth client; not used in these runs) |
| Version control | One exported JSON file | A normal Git-friendly project |
| Unit testing | Code nodes tested by an offline simulation | pytest (23 tests) |

## Constraints that shaped the results

- **The shared gateway's tokens-per-minute limit** was the main constraint. The original agent-led research re-sent its growing context on every tool call and stalled at about one call per minute. Both implementations were redesigned to **search-first** (SerpAPI on the MCP server, one compact result list to the Research Agent), and the scope was cut to 4 questions.
- **VM:** resets wiped installs twice. A broken IPv6 route caused n8n `localhost` connection errors and `uv` download timeouts, so packages were installed with pip into `.venv-pip`.
- **Gateway type:** the endpoint is an API Management URL, which n8n's Azure node couldn't use, so a local relay was added.

## Conclusion

Both implementations produced a complete, cited GTM plan with all required sections, 100% coverage of the 4 test questions, and no broken links or invented evidence IDs in the final documents. **n8n** produced the stronger evidence set in its run (84.6% primary/top-tier sources). That run was also the only one to complete the Google Docs export with post-write validation. **CrewAI** was the more reliable and faster engineering platform when the gateway allowed it: 7.3 minutes for run 1, typed outputs, automated tests, and recovery from saved stage outputs. Neither met the latency target reliably on the shared gateway. For production, I would choose CrewAI, or code generally, for the agent pipeline because of testability and version control, and keep n8n for orchestration and integrations around it. In both cases the work would need a dedicated model deployment with adequate capacity, URL-level evidence de-duplication, and a claim-versus-snippet support check.
