"""Builds gtm_multi_agent_workflow.json (the importable n8n workflow).

    python3 build_workflow.py        -> writes gtm_multi_agent_workflow.json

Editing prompts or Code-node JavaScript here and rebuilding avoids hand-escaping
JSON. The sample brief is embedded from ../briefs/buildsync_ai_brief.json.
"""
import json
import uuid
from pathlib import Path

HERE = Path(__file__).parent
BRIEF = json.loads((HERE.parent / "briefs" / "buildsync_ai_brief.json").read_text())
AZURE_DEPLOYMENT = "gpt-5-mini"  # deployment name on the shared Azure OpenAI gateway

nodes, connections = [], {}


def node(name, type_, version, params, pos, **extra):
    n = {"parameters": params, "id": str(uuid.uuid5(uuid.NAMESPACE_URL, name)), "name": name,
         "type": type_, "typeVersion": version, "position": pos, **extra}
    nodes.append(n)
    return name


def link(src, dst, kind="main", out_index=0):
    outs = connections.setdefault(src, {}).setdefault(kind, [])
    while len(outs) <= out_index:
        outs.append([])
    outs[out_index].append({"node": dst, "type": kind, "index": 0})


RETRY = {"retryOnFail": True, "maxTries": 3, "waitBetweenTries": 5000}


def agent(name, prompt, system, pos, max_iter=15):
    return node(name, "@n8n/n8n-nodes-langchain.agent", 1.7,
                {"promptType": "define", "text": "=" + prompt,
                 "options": {"systemMessage": system, "maxIterations": max_iter}}, pos, **RETRY)


def model(name, target, pos):
    node(name, "@n8n/n8n-nodes-langchain.lmChatAzureOpenAi", 1,
         {"model": AZURE_DEPLOYMENT, "options": {}}, pos)
    link(name, target, "ai_languageModel")


def code(name, js, pos):
    return node(name, "n8n-nodes-base.code", 2, {"jsCode": js}, pos)


# ------------------------------------------------------------------ JS --
COMMON_JS = r"""
// ---- shared helpers (repeated in each Code node because n8n nodes are isolated)
function parseJson(s) {
  const fence = s.match(/```(?:json)?\s*([\s\S]*?)```/);
  const t = fence ? fence[1] : s.slice(s.indexOf('{'), s.lastIndexOf('}') + 1);
  return JSON.parse(t);
}
function stageRecords() {
  // Each log node emits {stage, t_ms, in_chars, out_chars}. Latency = gap since previous record.
  const names = ['Load Brief', 'Log: Plan', 'Log: Research', 'Quality Gate', 'Log: Analysis', 'Log: Strategy', 'Log: Summary'];
  const recs = [];
  for (const n of names) { try { recs.push($(n).first().json.stage_record); } catch (e) { /* node not run yet */ } }
  return recs.filter(Boolean);
}
function costReport(cfg) {
  const recs = stageRecords();
  const rows = [];
  for (let i = 1; i < recs.length; i++) {
    const r = recs[i];
    const tin = Math.round(r.in_chars / 4), tout = Math.round(r.out_chars / 4);   // ~4 chars per token (estimate)
    const cost = tin / 1000 * cfg.usd_per_1k_input + tout / 1000 * cfg.usd_per_1k_output;
    rows.push({ stage: r.stage, latency_s: +((r.t_ms - recs[i - 1].t_ms) / 1000).toFixed(1),
                est_tokens_in: tin, est_tokens_out: tout, est_cost_usd: +cost.toFixed(5) });
  }
  const total = rows.reduce((a, r) => a + r.est_cost_usd, 0);
  return { stages: rows, total_est_cost_usd: +total.toFixed(5),
           total_latency_s: recs.length ? +((Date.now() - recs[0].t_ms) / 1000).toFixed(1) : 0,
           budget_cap_usd: cfg.budget_cap_usd, over_budget: total > cfg.budget_cap_usd };
}
"""

LOAD_BRIEF_JS = "const BRIEF = " + json.dumps(BRIEF, indent=1) + r""";
// Webhook callers can POST {"brief": {...}} to override the embedded sample brief.
const body = ($input.first().json || {}).body || {};
const brief = body.brief || BRIEF;
const ts = new Date().toISOString().replace(/[-:T.Z]/g, '').slice(0, 14);
const run_id = `n8n-${ts}-${Math.random().toString(36).slice(2, 6)}`;
const config = {
  mcp_base: 'http://127.0.0.1:8000',          // research MCP server (REST helpers)
  budget_cap_usd: (brief.constraints || {}).budget_cap_usd || 1.5,
  usd_per_1k_input: 0.00025,                   // ASSUMED prices - check your provider's price list
  usd_per_1k_output: 0.002,
  research_context_multiplier: 8               // tool results inflate research context; rough factor
};
const qs = brief.research_questions.map(q => `- ${q.id}: ${q.question}`).join('\n');
const brief_text = `Product: ${brief.product_name} (${brief.disclaimer || ''})
One-liner: ${brief.one_liner}
Target market: ${brief.target_market}
Problem: ${brief.problem}
Capabilities: ${(brief.proposed_capabilities || []).join('; ')}
Business goals: ${(brief.business_goals || []).join('; ')}
Constraints: ${JSON.stringify(brief.constraints || {})}
Research questions:
${qs}`;
console.log(`[run ${run_id}] started`);
return [{ json: { run_id, brief, brief_text, config, started_at: new Date().toISOString(),
                  stage_record: { stage: 'start', t_ms: Date.now(), in_chars: 0, out_chars: 0 } } }];
"""

LOG_PLAN_JS = COMMON_JS + r"""
const lb = $('Load Brief').first().json;
const out = $input.first().json.output || '';
let plan, parse_ok = true;
try { plan = parseJson(out); } catch (e) { parse_ok = false; plan = { objective: 'fallback plan (planner output was not valid JSON)', questions: [] }; }
// Guard: keep exactly the brief's questions, in order
const byId = Object.fromEntries((plan.questions || []).map(q => [q.id, q]));
plan.questions = lb.brief.research_questions.map(q => byId[q.id] || { ...q, search_queries: [q.question] });
const questions_block = plan.questions.map(q =>
  `${q.id}: ${q.question}\n  queries: ${(q.search_queries || []).join(' | ')}\n  prefer: ${(q.preferred_sources || []).join(', ')}`).join('\n');
console.log(`[run ${lb.run_id}] plan parsed=${parse_ok} questions=${plan.questions.length}`);
return [{ json: { plan, parse_ok, questions_block,
  stage_record: { stage: 'head_planner_plan', t_ms: Date.now(), in_chars: lb.brief_text.length + 1500, out_chars: out.length } } }];
"""

LOG_RESEARCH_JS = r"""
const lb = $('Load Brief').first().json;
const plan = $('Log: Plan').first().json;
const out = $input.first().json.output || '';
const in_chars = (plan.questions_block.length + 2500) * lb.config.research_context_multiplier;
console.log(`[run ${lb.run_id}] research agent finished`);
return [{ json: { research_notes: out,
  stage_record: { stage: 'research_agent', t_ms: Date.now(), in_chars, out_chars: out.length * 3 } } }];
"""

QUALITY_GATE_JS = COMMON_JS + r"""
const lb = $('Load Brief').first().json;
const res = $input.first().json;                       // from POST /api/evidence/{run_id}/check_links
const all = res.evidence || [];
const evidence = all.filter(e => e.link_ok);           // drop broken links before analysis
const qids = lb.brief.research_questions.map(q => q.id);
const answered = new Set(evidence.map(e => e.question_id));
const coverage = qids.length ? qids.filter(q => answered.has(q)).length / qids.length : 0;
const good = evidence.filter(e => ['primary', 'top_tier'].includes(e.source_tier)).length;
const source_quality = evidence.length ? good / evidence.length : 0;
const evidence_block = evidence.map(e => `${e.evidence_id} [${e.question_id}] (${e.source_tier}) ${e.claim} - ${e.url}`).join('\n') || '(no evidence recorded)';
const stage_record = { stage: 'link_check', t_ms: Date.now(), in_chars: 0, out_chars: 0 };
const cost = costReport(lb.config);
const over_budget = cost.over_budget;
console.log(`[run ${lb.run_id}] evidence=${evidence.length} broken=${all.length - evidence.length} coverage=${coverage.toFixed(2)} quality=${source_quality.toFixed(2)} est_cost=$${cost.total_est_cost_usd}`);
return [{ json: { evidence, evidence_block, broken_removed: all.length - evidence.length,
  coverage: +coverage.toFixed(3), source_quality: +source_quality.toFixed(3),
  unanswered: qids.filter(q => !answered.has(q)), over_budget, cost_so_far: cost, stage_record } }];
"""


def log_js(stage, src_node_extra_chars):
    return r"""
const lb = $('Load Brief').first().json;
const out = $input.first().json.output || '';
console.log(`[run ${lb.run_id}] STAGE finished, ${out.length} chars`);
return [{ json: { output: out,
  stage_record: { stage: 'STAGE', t_ms: Date.now(), in_chars: lb.brief_text.length + EXTRA, out_chars: out.length } } }];
""".replace("STAGE", stage).replace("EXTRA", src_node_extra_chars)


DOCS_WRITER_JS = COMMON_JS + r"""
const lb = $('Load Brief').first().json;
const qg = $('Quality Gate').first().json;
const analysis = $('Log: Analysis').first().json.output;
const strategy = $('Log: Strategy').first().json.output;
const summary = $('Log: Summary').first().json.output;
const ev = qg.evidence;
const known = new Set(ev.map(e => e.evidence_id));

// ---- hallucination checks: uncited factual lines and unknown evidence IDs
const CITE = /\[(E\d+)\]/g, FACT = /(\$\s?\d|\d+(\.\d+)?\s?%|\b\d{2,}\b)/;
const TIMELINE = /\b(months?|weeks?|days?|phase|q|icp|step|tier)\s*\d+(\s*[-–\/]\s*\d+)*\b|\b30\/60\/90\b/gi;
const body = analysis + '\n' + strategy;
const uncited = body.split('\n').map(l => l.trim()).filter(l => {
  if (!l || l.startsWith('#') || /^[|\-:\s]+$/.test(l)) return false;
  const probe = l.replace(CITE, '').replace(TIMELINE, '');
  return FACT.test(probe) && !/\[E\d+\]/.test(l) && !/assumption/i.test(l);
});
const cited = [...body.matchAll(CITE)].map(m => m[1]);
const unknown_ids = [...new Set(cited.filter(id => !known.has(id)))];
const sections = ['Competitor Table', 'Pricing Matrix', 'SWOT', '7P', 'Ideal Customer Profiles',
                  'Value Proposition', 'Messaging', 'Channels', 'Launch Plan'];
const missing_sections = sections.filter(s => !body.toLowerCase().includes(s.toLowerCase()));

// ---- plain-text document (the Google Docs node inserts plain text)
const md2txt = s => s.replace(/^#{1,6}\s+/gm, '').replace(/\*\*(.+?)\*\*/g, '$1').replace(/^\s*[-*]\s+/gm, '• ');
const cost = costReport(lb.config);
const H = ['EXECUTIVE SUMMARY', 'RESEARCH QUESTIONS AND COVERAGE', 'MARKET ANALYSIS', 'GO-TO-MARKET PLAN',
           'EVIDENCE LEDGER', 'RUN METRICS AND QUALITY CHECKS'];
const covLines = lb.brief.research_questions.map(q => {
  const ids = ev.filter(e => e.question_id === q.id).map(e => e.evidence_id);
  return `${q.id} | ${ids.length ? 'Answered' : 'NOT ANSWERED'} | ${ids.join(', ') || '-'} | ${q.question}`; }).join('\n');
const ledger = ev.map(e => `${e.evidence_id} [${e.question_id}] (${e.source_tier}, accessed ${String(e.accessed_at).slice(0, 10)}) ${e.claim}\n    ${e.url}`).join('\n');
const doc_text = [
  `${lb.brief.product_name} - Market Research and Go-to-Market Plan`,
  `Generated ${new Date().toISOString()} by the n8n multi-agent workflow. Run ID: ${lb.run_id}. ${lb.brief.disclaimer || ''}`,
  'Facts carry evidence IDs like [E1] that point to the Evidence Ledger. Items marked (assumption) are proposals to validate.', '',
  H[0], md2txt(summary), '',
  H[1], covLines, '',
  H[2], md2txt(analysis), '',
  H[3], md2txt(strategy), '',
  H[4], ledger, '',
  H[5],
  `Coverage: ${(qg.coverage * 100).toFixed(0)}% (target >= 90%)`,
  `Source quality (primary/top-tier): ${(qg.source_quality * 100).toFixed(0)}% (target >= 80%)`,
  `Broken links found and removed: ${qg.broken_removed} (final document: 0 broken)`,
  `Latency so far: ${(cost.total_latency_s / 60).toFixed(1)} min (target < 15)`,
  `Estimated cost: $${cost.total_est_cost_usd} (cap $${lb.config.budget_cap_usd}; token counts estimated at 4 chars/token)`,
  `Uncited factual lines flagged: ${uncited.length}`,
  `Unknown evidence IDs cited: ${unknown_ids.join(', ') || 'none'}`,
  `Missing required sections: ${missing_sections.join(', ') || 'none'}`,
  ...cost.stages.map(s => `  ${s.stage}: ${s.latency_s}s, ~${s.est_tokens_in} in / ~${s.est_tokens_out} out tokens, ~$${s.est_cost_usd}`),
  ...(uncited.length ? ['Lines flagged as possibly uncited:', ...uncited.slice(0, 25).map(l => '  • ' + l)] : [])
].join('\n');
return [{ json: { doc_title: `${lb.brief.product_name} GTM Plan (n8n) ${new Date().toISOString().slice(0, 16).replace('T', ' ')}`,
  doc_text, required_headings: H, kpis: { coverage: qg.coverage, source_quality: qg.source_quality,
  broken_links_removed: qg.broken_removed, uncited_claims_count: uncited.length, unknown_citation_ids: unknown_ids,
  missing_sections }, cost } }];
"""

FINAL_LOG_JS = r"""
const lb = $('Load Brief').first().json;
const dw = $('Docs Writer: Assemble').first().json;
const qg = $('Quality Gate').first().json;
const created = $('Create Google Doc').first().json;
const doc_id = created.id || created.documentId;
const content = String($input.first().json.content || JSON.stringify($input.first().json)).toUpperCase();
const missing = dw.required_headings.filter(h => !content.includes(h));
const total_latency_s = +((Date.now() - lb.stage_record.t_ms) / 1000).toFixed(1);
const run_log = {
  run_id: lb.run_id, implementation: 'n8n', started_at: lb.started_at, finished_at: new Date().toISOString(),
  total_latency_s, latency_under_15_min: total_latency_s < 900,
  google_doc_url: `https://docs.google.com/document/d/${doc_id}/edit`,
  post_write_validation: { valid: missing.length === 0, missing_headings: missing },
  kpis: dw.kpis, cost: dw.cost, within_budget: !dw.cost.over_budget,
  evidence: qg.evidence
};
console.log(`[run ${lb.run_id}] DONE in ${total_latency_s}s, doc ${run_log.google_doc_url}, valid=${missing.length === 0}`);
return [{ json: run_log }];
"""

OVER_BUDGET_JS = r"""
const lb = $('Load Brief').first().json;
const qg = $input.first().json;
console.log(`[run ${lb.run_id}] STOPPED: estimated spend $${qg.cost_so_far.total_est_cost_usd} exceeds cap $${lb.config.budget_cap_usd}`);
return [{ json: { run_id: lb.run_id, status: 'stopped_over_budget', cost: qg.cost_so_far, evidence: qg.evidence } }];
"""

# -------------------------------------------------------------- prompts --
PLAN_PROMPT = """You are the Head Planner. Read the product brief and produce a research plan.

BRIEF:
{{ $json.brief_text }}

For EVERY research question in the brief (same IDs; do not add or drop any), write 2-3 precise Google search queries and the source types to prefer.
Return ONLY valid JSON, no commentary, in this shape:
{"objective": "...", "questions": [{"id": "Q1", "question": "...", "search_queries": ["...", "..."], "preferred_sources": ["..."]}], "out_of_scope": ["..."]}"""

PLAN_SYSTEM = ("You are a senior product-strategy lead (orchestrator and documenter). You write focused research plans "
               "and never present uncited facts as certain.")

RESEARCH_PROMPT = """Run ID: {{ $('Load Brief').first().json.run_id }}
Product context: {{ $('Load Brief').first().json.brief.product_name }} - {{ $('Load Brief').first().json.brief.one_liner }} Target: {{ $('Load Brief').first().json.brief.target_market }}

Research these questions:
{{ $json.questions_block }}

Method for each question:
1. Search with the SerpAPI tool using the planned queries.
2. Open the 1-3 most credible results with the fetch_page tool and read them. Prefer primary sources (official vendor pages, government data, company announcements) and top-tier sources (trade associations, research firms, major publications). Avoid forums and SEO blogs.
3. For each useful fact call register_evidence with run_id "{{ $('Load Brief').first().json.run_id }}", the question_id, a one-sentence claim in your own words, the exact URL you fetched, the page title and a short snippet. Record 2-4 facts per question where possible.

Rules: only register facts that appear on a page you actually fetched. Never invent URLs, numbers or quotes. If nothing credible is found, leave the question unanswered.
Finish with a short summary listing answered and unanswered question IDs."""

RESEARCH_SYSTEM = ("You are the Research Agent (finder), a meticulous desk researcher. Every fact you keep must be "
                   "registered with register_evidence so it receives an evidence ID.")

ANALYSIS_PROMPT = """Product brief:
{{ $('Load Brief').first().json.brief_text }}

Evidence ledger (cite these IDs; do not use facts that are not in this list):
{{ $('Quality Gate').first().json.evidence_block }}

Write a Markdown market analysis with exactly these sections:
## Competitor Table  (table: Competitor | Type | Target customer | AI coordination features | Evidence)
## Pricing Matrix  (table: Competitor | Pricing model | Published price points | Notes | Evidence; write "Not published" or "Not found in evidence" rather than guessing)
## Market Context  (market size, growth and AI adoption findings, each with its evidence ID)
## SWOT (for BuildSync AI)
## 7P Synthesis  (Product, Price, Place, Promotion, People, Process, Physical evidence)
## Evidence Gaps

Rules: every sentence or table row that states a fact, number or price ends with its evidence ID(s), e.g. [E4]. Interpretations start with "Interpretation:". Do not invent numbers."""

ANALYSIS_SYSTEM = "You are the Analyst Agent (sense-maker). You separate facts (cited) from interpretation (labelled)."

STRATEGY_PROMPT = """Product brief:
{{ $('Load Brief').first().json.brief_text }}

Market analysis:
{{ $('Log: Analysis').first().json.output }}

Evidence ledger:
{{ $('Quality Gate').first().json.evidence_block }}

Write a Markdown go-to-market plan with exactly these sections:
## Ideal Customer Profiles (2-3 ICPs: firm type and size, buyer and user roles, triggers, pains)
## Value Proposition (positioning statement + 3 differentiators vs the competitors analysed)
## Messaging (table: Audience | Key message | Proof point with evidence ID or "assumption")
## Pricing Approach (label proposed figures as "assumption")
## Channels (prioritised, with why each fits the ICPs)
## Launch Plan (month-by-month for months 1-6: goals, activities, owner role)
## Success Metrics (targets labelled as assumptions)
## Risks and Mitigations

Rules: cite evidence IDs for every factual claim, e.g. [E2]; mark proposals not backed by evidence "(assumption)". Be specific and feasible for a small team."""

STRATEGY_SYSTEM = "You are the Strategy Agent (planner), a B2B SaaS go-to-market strategist with construction-technology experience."

SUMMARY_PROMPT = """You are compiling the final GTM document for {{ $('Load Brief').first().json.brief.product_name }}.

Analysis:
{{ $('Log: Analysis').first().json.output }}

GTM plan:
{{ $('Log: Strategy').first().json.output }}

Quality metrics: coverage {{ $('Quality Gate').first().json.coverage }}, source quality {{ $('Quality Gate').first().json.source_quality }}, unanswered questions {{ $('Quality Gate').first().json.unanswered.join(', ') || 'none' }}.

Write an executive summary (150-250 words, no heading) for leadership: the opportunity, recommended positioning and first ICP, the top 3 launch actions, and the main evidence gaps or risks. Cite evidence IDs for facts. Then add a short paragraph starting "Confidence note:" explaining what the quality metrics mean for how much to trust this plan."""

# ---------------------------------------------------------------- graph --
Y = 300
node("When clicking 'Execute workflow'", "n8n-nodes-base.manualTrigger", 1, {}, [0, Y])
node("Webhook: POST /gtm-plan", "n8n-nodes-base.webhook", 2,
     {"httpMethod": "POST", "path": "gtm-plan", "responseMode": "onReceived", "options": {}}, [0, Y + 200],
     webhookId=str(uuid.uuid5(uuid.NAMESPACE_URL, "gtm-plan-webhook")))
code("Load Brief", LOAD_BRIEF_JS, [220, Y])
agent("Head Planner", PLAN_PROMPT, PLAN_SYSTEM, [440, Y], max_iter=5)
model("Azure OpenAI: Planner", "Head Planner", [440, Y + 220])
code("Log: Plan", LOG_PLAN_JS, [660, Y])
agent("Research Agent", RESEARCH_PROMPT, RESEARCH_SYSTEM, [880, Y], max_iter=60)
model("Azure OpenAI: Research", "Research Agent", [800, Y + 220])
node("SerpAPI", "@n8n/n8n-nodes-langchain.toolSerpApi", 1, {"options": {"gl": "us", "hl": "en"}}, [920, Y + 220])
node("MCP Research Tools", "@n8n/n8n-nodes-langchain.mcpClientTool", 1,
     {"sseEndpoint": "http://127.0.0.1:8000/sse", "include": "selected",
      "includeTools": ["fetch_page", "register_evidence", "classify_source"]}, [1040, Y + 220])
link("SerpAPI", "Research Agent", "ai_tool")
link("MCP Research Tools", "Research Agent", "ai_tool")
code("Log: Research", LOG_RESEARCH_JS, [1100, Y])
node("MCP: Ledger + Link Check", "n8n-nodes-base.httpRequest", 4.2,
     {"method": "POST",
      "url": "={{ $('Load Brief').first().json.config.mcp_base }}/api/evidence/{{ $('Load Brief').first().json.run_id }}/check_links",
      "options": {"timeout": 180000}}, [1320, Y], **RETRY)
code("Quality Gate", QUALITY_GATE_JS, [1540, Y])
node("Within Budget?", "n8n-nodes-base.if", 2, {
    "conditions": {"options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict"},
                   "conditions": [{"id": "b1d6a0e2-0000-4000-8000-000000000001", "leftValue": "={{ $json.over_budget }}",
                                   "rightValue": "", "operator": {"type": "boolean", "operation": "false", "singleValue": True}}],
                   "combinator": "and"}, "options": {}}, [1760, Y])
code("Stop: Over Budget", OVER_BUDGET_JS, [1980, Y + 220])
agent("Analyst Agent", ANALYSIS_PROMPT, ANALYSIS_SYSTEM, [1980, Y], max_iter=5)
model("Azure OpenAI: Analyst", "Analyst Agent", [1980, Y - 220])
code("Log: Analysis", log_js("analyst_agent", "$('Quality Gate').first().json.evidence_block.length + 1500"), [2200, Y])
agent("Strategy Agent", STRATEGY_PROMPT, STRATEGY_SYSTEM, [2420, Y], max_iter=5)
model("Azure OpenAI: Strategy", "Strategy Agent", [2420, Y - 220])
code("Log: Strategy", log_js("strategy_agent", "$('Quality Gate').first().json.evidence_block.length + $('Log: Analysis').first().json.output.length + 1500"), [2640, Y])
agent("Head Planner: Executive Summary", SUMMARY_PROMPT, PLAN_SYSTEM, [2860, Y], max_iter=5)
model("Azure OpenAI: Documenter", "Head Planner: Executive Summary", [2860, Y - 220])
code("Log: Summary", log_js("head_planner_document", "$('Log: Analysis').first().json.output.length + $('Log: Strategy').first().json.output.length"), [3080, Y])
code("Docs Writer: Assemble", DOCS_WRITER_JS, [3300, Y])
node("Create Google Doc", "n8n-nodes-base.googleDocs", 2,
     {"authentication": "oAuth2", "driveId": "myDrive", "folderId": "default", "title": "={{ $json.doc_title }}"},
     [3520, Y], **RETRY)
node("Write Plan to Doc", "n8n-nodes-base.googleDocs", 2,
     {"authentication": "oAuth2", "operation": "update", "documentURL": "={{ $json.id || $json.documentId }}",
      "actionsUi": {"actionFields": [{"object": "text", "action": "insert", "locationChoice": "endOfSegmentLocation",
                                      "text": "={{ $('Docs Writer: Assemble').first().json.doc_text }}"}]}},
     [3740, Y], **RETRY)
node("Read Back Doc", "n8n-nodes-base.googleDocs", 2,
     {"authentication": "oAuth2", "operation": "get",
      "documentURL": "={{ $('Create Google Doc').first().json.id || $('Create Google Doc').first().json.documentId }}",
      "simple": True}, [3960, Y], **RETRY)
code("Validate Doc + Run Log", FINAL_LOG_JS, [4180, Y])
node("Export PDF", "n8n-nodes-base.googleDrive", 3,
     {"operation": "download",
      "fileId": {"__rl": True, "mode": "id",
                 "value": "={{ $('Create Google Doc').first().json.id || $('Create Google Doc').first().json.documentId }}"},
      "options": {"googleFileConversion": {"conversion": {"docsToFormat": "application/pdf"}}, "fileName": "gtm_plan.pdf"}},
     [4400, Y], **RETRY)

for a, b in [("When clicking 'Execute workflow'", "Load Brief"), ("Webhook: POST /gtm-plan", "Load Brief"),
             ("Load Brief", "Head Planner"), ("Head Planner", "Log: Plan"), ("Log: Plan", "Research Agent"),
             ("Research Agent", "Log: Research"), ("Log: Research", "MCP: Ledger + Link Check"),
             ("MCP: Ledger + Link Check", "Quality Gate"), ("Quality Gate", "Within Budget?"),
             ("Analyst Agent", "Log: Analysis"), ("Log: Analysis", "Strategy Agent"),
             ("Strategy Agent", "Log: Strategy"), ("Log: Strategy", "Head Planner: Executive Summary"),
             ("Head Planner: Executive Summary", "Log: Summary"), ("Log: Summary", "Docs Writer: Assemble"),
             ("Docs Writer: Assemble", "Create Google Doc"), ("Create Google Doc", "Write Plan to Doc"),
             ("Write Plan to Doc", "Read Back Doc"), ("Read Back Doc", "Validate Doc + Run Log"),
             ("Validate Doc + Run Log", "Export PDF")]:
    link(a, b)
link("Within Budget?", "Analyst Agent", out_index=0)       # true branch
link("Within Budget?", "Stop: Over Budget", out_index=1)   # false branch

nodes.append({"parameters": {"content": (
    "## GTM Multi-Agent Planner (n8n)\nTrigger → Head Planner → Research Agent (SerpAPI + MCP) → link check + "
    "quality gate → Analyst → Strategy → Head Planner summary → Docs Writer → Google Docs → validation → PDF.\n\n"
    "Before running: start the MCP server (`uv run research-mcp`), then select credentials on every Azure OpenAI, "
    "SerpAPI, Google Docs and Google Drive node."), "height": 220, "width": 520},
    "id": str(uuid.uuid5(uuid.NAMESPACE_URL, "sticky")), "name": "Sticky Note",
    "type": "n8n-nodes-base.stickyNote", "typeVersion": 1, "position": [200, -60]})

workflow = {"name": "GTM Multi-Agent Planner (Head Planner + Research + Analyst + Strategy)",
            "nodes": nodes, "connections": connections, "active": False,
            "settings": {"executionOrder": "v1", "saveManualExecutions": True,
                         "saveDataSuccessExecution": "all", "saveDataErrorExecution": "all"},
            "pinData": {}, "tags": []}
(HERE / "gtm_multi_agent_workflow.json").write_text(json.dumps(workflow, indent=2))
print(f"wrote {len(nodes)} nodes")
