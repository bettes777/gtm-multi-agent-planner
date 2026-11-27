"""Turn an exported workflow into the "search-first" research design.

    python3 patch_workflow_search_first.py <your_export.json> [output.json]

Why: on a token-per-minute-limited LLM gateway, a tool-calling agent that searches,
reads and records in one long conversation re-sends its growing context on every
step and stalls. Here searches run on the MCP server without the LLM, and the
Research Agent receives one compact list and only calls register_evidence (MCP).

Changes:
  Log: Plan -> Build Search Queries -> MCP: Search (SerpAPI) -> Compact Results -> Research Agent
  - SerpAPI tool node removed from the agent (SerpAPI now runs on the MCP server)
  - MCP Research Tools limited to register_evidence
  - Research Agent prompt rewritten; max iterations 15
  - Google Docs nodes set to OAuth2 authentication
Your model nodes, credentials and other settings are kept.
"""
import json
import sys
import uuid
from pathlib import Path

src = Path(sys.argv[1])
dst = Path(sys.argv[2]) if len(sys.argv) > 2 else src.with_name("gtm_multi_agent_workflow_search_first.json")
wf = json.loads(src.read_text())
nodes = {n["name"]: n for n in wf["nodes"]}
conn = wf["connections"]
RETRY = {"retryOnFail": True, "maxTries": 3, "waitBetweenTries": 5000}

# 1. make room: shift everything from the Research Agent rightwards
SHIFT, X0 = 672, nodes["Research Agent"]["position"][0]
for n in wf["nodes"]:
    if n["position"][0] >= X0:
        n["position"][0] += SHIFT
Y = nodes["Log: Plan"]["position"][1]


def add(name, type_, version, params, x, **extra):
    n = {"parameters": params, "id": str(uuid.uuid4()), "name": name, "type": type_,
         "typeVersion": version, "position": [x, Y], **extra}
    wf["nodes"].append(n)
    nodes[name] = n


add("Build Search Queries", "n8n-nodes-base.code", 2, {"jsCode": r"""
// One SerpAPI query per research question (the planner's first query), no LLM involved.
const lp = $('Log: Plan').first().json;
const queries = lp.plan.questions.map(q => ({ id: q.id, query: (q.search_queries && q.search_queries[0]) || q.question }));
console.log(`[run ${$('Load Brief').first().json.run_id}] ${queries.length} search queries`);
return [{ json: { queries, num: 5 } }];
"""}, X0)

add("MCP: Search (SerpAPI)", "n8n-nodes-base.httpRequest", 4.2, {
    "method": "POST",
    "url": "={{ $('Load Brief').first().json.config.mcp_base }}/api/search_batch",
    "sendBody": True, "specifyBody": "json",
    "jsonBody": "={{ JSON.stringify({ queries: $json.queries, num: $json.num }) }}",
    "options": {"timeout": 180000}}, X0 + 224, **RETRY)

add("Compact Results", "n8n-nodes-base.code", 2, {"jsCode": r"""
// Turn the search results into one short numbered list for the Research Agent.
const lb = $('Load Brief').first().json;
const res = $input.first().json;
const qtext = Object.fromEntries(lb.brief.research_questions.map(q => [q.id, q.question]));
const blocks = [], errors = [];
let n = 0;
for (const s of res.searches || []) {
  if (s.error) errors.push(`${s.id}: ${s.error}`);
  const lines = (s.results || []).map((r, i) =>
    `  [${s.id}-R${i + 1}] (${r.tier}) ${r.title} | ${r.url}\n      ${r.snippet}`);
  n += lines.length;
  blocks.push(`${s.id}: ${qtext[s.id] || ''}\n  search: ${s.query}\n${lines.join('\n') || '  (no results)'}`);
}
console.log(`[run ${lb.run_id}] ${n} search results for ${blocks.length} questions; errors: ${errors.length}`);
if (n === 0) throw new Error(`No search results. Check SERPAPI_API_KEY on the MCP server. Errors: ${errors.join(' | ')}`);
return [{ json: { candidates_block: blocks.join('\n\n'), result_count: n, search_errors: errors } }];
"""}, X0 + 448)

# 2. Research Agent: works only from the compact list, records via MCP
ra = nodes["Research Agent"]
ra["position"][0] = X0 + SHIFT
ra["parameters"]["text"] = """=Run ID: {{ $('Load Brief').first().json.run_id }}
Product: {{ $('Load Brief').first().json.brief.product_name }} - {{ $('Load Brief').first().json.brief.one_liner }}

Web search results have already been collected for each research question. Each result shows its source tier in brackets: primary and top_tier are the most credible; avoid low.

{{ $json.candidates_block }}

Task: for each question, choose the 1-2 most credible results that actually answer it and record each one by calling register_evidence with:
- run_id: "{{ $('Load Brief').first().json.run_id }}"
- question_id: the question ID, e.g. Q1
- claim: one sentence in your own words, supported by the snippet
- url: the result URL exactly as shown
- source_title: the result title
- snippet: the snippet text
Make the register_evidence calls together (in parallel) where possible. Do not search or browse.
Rules: use only what the snippets say. Never invent URLs, numbers or quotes. If no result answers a question, skip it.
Finish with one line listing answered and unanswered question IDs."""
ra["parameters"]["options"]["maxIterations"] = 15

# 3. tools: drop the SerpAPI tool node, keep MCP register_evidence only
if "SerpAPI" in nodes:
    wf["nodes"] = [n for n in wf["nodes"] if n["name"] != "SerpAPI"]
    conn.pop("SerpAPI", None)
mcp = nodes["MCP Research Tools"]
mcp["parameters"]["include"] = "selected"
mcp["parameters"]["includeTools"] = ["register_evidence"]

# 4. rewire the main chain
conn["Log: Plan"] = {"main": [[{"node": "Build Search Queries", "type": "main", "index": 0}]]}
conn["Build Search Queries"] = {"main": [[{"node": "MCP: Search (SerpAPI)", "type": "main", "index": 0}]]}
conn["MCP: Search (SerpAPI)"] = {"main": [[{"node": "Compact Results", "type": "main", "index": 0}]]}
conn["Compact Results"] = {"main": [[{"node": "Research Agent", "type": "main", "index": 0}]]}

# 5. research token estimate now based on the compact list
nodes["Log: Research"]["parameters"]["jsCode"] = r"""
const lb = $('Load Brief').first().json;
const cr = $('Compact Results').first().json;
const out = $input.first().json.output || '';
// ~2 LLM turns over the compact list (estimate; check relay/gateway logs for real usage)
const in_chars = (cr.candidates_block.length + 2000) * 2;
console.log(`[run ${lb.run_id}] research agent finished`);
return [{ json: { research_notes: out,
  stage_record: { stage: 'research_agent', t_ms: Date.now(), in_chars, out_chars: out.length * 3 } } }];
"""

# 6. Google Docs nodes must use OAuth2 (the default is service account)
for n in wf["nodes"]:
    if n["type"] == "n8n-nodes-base.googleDocs":
        n["parameters"]["authentication"] = "oAuth2"

if "Sticky Note" in nodes:
    nodes["Sticky Note"]["parameters"]["content"] = (
        "## GTM Multi-Agent Planner (n8n) - search-first\nTrigger → Load Brief → Head Planner → Build Search Queries → "
        "MCP: Search (SerpAPI on the MCP server) → Compact Results → Research Agent (MCP register_evidence) → "
        "link check + quality gate → Analyst → Strategy → Head Planner summary → Docs Writer → Google Docs → validation → PDF.\n\n"
        "Start first: MCP server (with SERPAPI_API_KEY), relay, n8n.")

wf["name"] = "GTM Multi-Agent Planner (search-first)"
for k in ("id", "versionId"):
    wf.pop(k, None)
wf["pinData"] = {}
dst.write_text(json.dumps(wf, indent=2))
print(f"wrote {dst} ({len(wf['nodes'])} nodes)")
