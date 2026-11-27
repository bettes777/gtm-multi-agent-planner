# Multi-Agent Market Research and GTM Planning (n8n, MCP and CrewAI)

A four-agent system that turns a product brief into a cited market analysis and a go-to-market (GTM) plan, then exports it to Google Docs (with a PDF). It is built twice, once in **n8n** and once in **CrewAI**, around one shared **MCP research server**, so the two approaches can be compared on the same brief.

> **Sample brief:** *BuildSync AI*, a **fictional** AI coordination assistant for mid-sized US general contractors (meeting minutes, RFI/submittal tracking, stakeholder updates). It is defined in `briefs/buildsync_ai_brief.json`. Swap in any brief with the same fields.

### Highlights
- **Four agents, two frameworks:** Head Planner, Research, Analyst and Strategy agents in an **n8n** workflow and a **CrewAI Flow**, sharing one **MCP** research server (SerpAPI search, link checks, source-quality tiers, an evidence ledger).
- **Traceable output:** every fact gets a server-assigned evidence ID ([E1]…), links are verified before use, and quality gates flag uncited claims and invented IDs.
- **Results** (4 research questions): both produced complete, cited plans with **100% coverage** and **0 broken links** in the final documents; n8n reached **84.6% primary/top-tier sources**; CrewAI ran end to end in **7.3 minutes** at about **$0.03** of model usage. See section 8.
- **Engineering under real constraints:** a tokens-per-minute-limited LLM gateway forced a **search-first redesign** (search outside the LLM, compact results to the agent). A small relay handled rate limits, and runs were recovered from saved stage outputs. Fifteen live issues and their fixes are documented in section 7.

---

## 1. Repository structure

```
gtm-multi-agent-planner/
├── briefs/buildsync_ai_brief.json      # fixed project brief (10 research questions)
├── mcp_server/                         # shared MCP research server (UV project)
│   ├── research_mcp/server.py          #   MCP tools over SSE + REST helpers for n8n
│   ├── research_mcp/tools_impl.py      #   fetch/snapshot, link check, source tiers, evidence ledger
│   ├── research_mcp/source_tiers.json  #   source-quality domain lists (editable)
│   ├── scripts/mcp_curl_test.sh        #   curl test of the MCP protocol
│   └── tests/                          #   unit tests (mocked network)
├── n8n/
│   ├── gtm_multi_agent_workflow_search_first.json  # ← final n8n workflow (import this)
│   ├── patch_workflow_search_first.py  #   converts an export to the search-first design
│   ├── gtm_multi_agent_workflow.json   #   first version (agent-led research, Azure nodes)
│   ├── build_workflow.py               #   generates the first version
│   └── tests/simulate_workflow.js      #   offline test of the first version's Code nodes
├── tools/azure_relay.py                # OpenAI-style relay to an Azure API Management gateway (429 retries)
├── crewai_gtm/                         # CrewAI project (UV structure)
│   ├── pyproject.toml                  #   [tool.crewai] type = "flow"
│   ├── .env.example
│   ├── src/gtm_planner/
│   │   ├── main.py                     #   CrewAI Flow (hand-offs, router, export)
│   │   ├── config/agents.yaml, tasks.yaml
│   │   ├── crew_factory.py, models.py  #   agents/tasks, pydantic schemas
│   │   ├── tools/                      #   MCP adapter, Google Docs writer, SerpAPI helpers
│   │   ├── observability.py, kpi.py    #   logging, retries, cost, KPIs
│   │   ├── report.py, evaluate.py      #   document assembly, run scoring
│   │   ├── finish_run.py               #   completes a stalled run from saved stage outputs
│   │   └── chat_app.py                 #   Streamlit chatbot (open a finished run, ask questions)
│   └── tests/                          #   unit + scenario (golden) tests
├── evaluation/                         # rubric + n8n vs CrewAI comparison and evidence review
└── docs/test_logs/                     # saved test output
```

## 2. Architecture

```mermaid
flowchart LR
    B["Project brief"] --> HP["Head Planner<br/>research plan"]
    HP --> Q["Build search queries"]
    Q --> M[("Research MCP server<br/>SerpAPI search, link check,<br/>source tiers, evidence ledger")]
    M --> C["Compact results<br/>title, URL, snippet, tier"]
    C --> RA["Research Agent<br/>selects and records facts"]
    RA -->|"register_evidence"| M
    M -->|"verified evidence IDs"| G{"Within budget?"}
    G -->|"no"| X["Stop, keep evidence"]
    G -->|"yes"| AN["Analyst Agent<br/>competitors, pricing, SWOT, 7P"]
    AN --> ST["Strategy Agent<br/>ICPs, value proposition, messaging,<br/>channels, launch plan"]
    ST --> HD["Head Planner<br/>executive summary and KPIs"]
    HD --> D["Docs Writer"] --> GD["Google Doc"] --> V["Read back and validate"] --> P["PDF"]
```

**Search-first research:** searches run on the MCP server (no LLM involved); the Research Agent receives one compact list of results and only records the facts it selects. This keeps LLM token use low, which mattered on a rate-limited gateway (see section 4.1).

| Agent | Role | Tools | Output |
|---|---|---|---|
| Head Planner | Orchestrator and documenter | none | Research plan (search queries per question); executive summary and confidence note |
| Research Agent | Finder | MCP `register_evidence` (search results are provided by the MCP server's `web_search`) | Evidence ledger (server-assigned IDs E1, E2…) |
| Analyst Agent | Sense-maker | evidence ledger | Competitor table, pricing matrix, market context, SWOT, 7P, evidence gaps (Markdown, cited) |
| Strategy Agent | Planner | analysis + ledger | ICPs, value proposition, messaging, pricing approach, channels, 6-month launch plan, metrics, risks |

**MCP research server** (`mcp_server/`, SSE at `http://127.0.0.1:8000/sse`):

| Tool | Purpose |
|---|---|
| `web_search(query, num)` | Google search through SerpAPI; returns title, URL, 300-character snippet and source tier; cached for 24h |
| `fetch_page(url)` | Fetches a page, extracts the text, saves a **timestamped snapshot**, serves a 24h cache |
| `check_url(url)` | Confirms that a link resolves (HEAD, falls back to GET) |
| `classify_source(url)` | Tiers: `primary`, `top_tier`, `secondary`, `low` (see `source_tiers.json`) |
| `register_evidence(run_id, question_id, claim, url, ...)` | Adds a fact to the run's ledger and returns its **evidence ID** |
| `list_evidence(run_id)` | Returns the ledger |

REST helpers for n8n Code/HTTP nodes, which can't speak MCP over SSE: `POST /api/search_batch`, `GET /api/evidence/{run_id}` and `POST /api/evidence/{run_id}/check_links`.

### How the design meets the KPIs and risks

| Goal or risk | Implementation |
|---|---|
| Coverage ≥90% with linked sources | Every fact needs a URL; coverage = questions with ≥1 linked fact. CrewAI runs a gap-fill research pass for unanswered questions |
| Source quality ≥80%, 0% broken links | `classify_source` tiers each source; every link is checked and broken ones are removed before analysis |
| Latency <15 min | Stage timings logged; research batched (CrewAI); the run log reports `latency_under_15_min` |
| Reproducibility ≥80% | SerpAPI and page caches; fixed brief; `evaluate.py` compares facts across runs |
| Cost within budget cap | Per-stage token/cost tracking; budget router stops the run after research if the cap is exceeded |
| Hallucinations | Server-assigned evidence IDs; lines with figures but no `[E#]` are flagged; cited IDs not in the ledger are flagged |
| Source volatility | Snapshots with timestamps and content hashes; `accessed_at` on every fact |
| API rate limits | Exponential backoff (MCP fetches, SerpAPI in CrewAI); `max_rpm` on CrewAI agents; n8n node retries |
| Formatting drift | Fixed document template; after writing, the doc is **read back and validated** for the required headings |
| Logging and retries | CrewAI: `outputs/<run_id>/run.log` + `run_metrics.json`; n8n: console logs in Code nodes + run log JSON |

## 3. Setup (Ubuntu VM)

**Prerequisites:** Python 3.10-3.13; Node.js (use a version your n8n release supports; see n8n's install docs); `uv`; API access for SerpAPI and your LLM; a Google Cloud project for Docs export.

```bash
# uv (Python project manager)
curl -LsSf https://astral.sh/uv/install.sh | sh
# n8n
npm install -g n8n
```

### 3.1 Start the MCP server (needed by both implementations)

```bash
cd mcp_server
uv sync
uv run research-mcp                 # serves http://0.0.0.0:8000/sse
# new terminal: verify
curl http://localhost:8000/health
bash scripts/mcp_curl_test.sh       # handshake + tools/list + tool calls -> PASS
```

### 3.2 Credentials

| Credential | Where to get it | n8n | CrewAI (`.env`) |
|---|---|---|---|
| LLM | Shared Azure OpenAI gateway (API Management; deployment `gpt-5-mini`) or OpenAI | *Azure OpenAI* credential, select on the 5 model nodes | `MODEL`, `AZURE_API_KEY`, `AZURE_ENDPOINT`, `AZURE_API_VERSION` |
| SerpAPI | serpapi.com dashboard | *SerpApi* credential on the SerpAPI node | `SERPAPI_API_KEY` |
| Google | Google Cloud Console: enable **Google Docs API** and **Google Drive API**, configure the OAuth consent screen, add yourself as a test user | *Google Docs OAuth2* + *Google Drive OAuth2* credentials: create an OAuth **Web** client and paste in the redirect URL that n8n shows in the credential dialog | OAuth **Desktop app** client → save as `crewai_gtm/credentials.json`; the first run opens a browser and saves `token.json` |

To use standard OpenAI instead of Azure: in n8n, replace each *Azure OpenAI Chat Model* node with an *OpenAI Chat Model* node. In CrewAI, set `MODEL=openai/gpt-4o-mini` and `OPENAI_API_KEY`.

## 4. Implementation 1: n8n

1. `n8n start`, then open `http://localhost:5678`.
2. **Workflows → Import from File** → `n8n/gtm_multi_agent_workflow.json`.
3. Open each node with a warning and select its credential: 5 × Azure OpenAI, SerpAPI, 3 × Google Docs, Google Drive. On **Azure OpenAI** nodes, confirm the model/deployment name matches your gateway.
4. On **MCP Research Tools**, confirm the SSE endpoint `http://127.0.0.1:8000/sse`. If n8n runs in Docker, use `http://host.docker.internal:8000/sse` and set the same host in `config.mcp_base` inside **Load Brief**.
5. Click **Execute workflow**. You can also `POST` a brief to the webhook path `/gtm-plan` (use the test URL while the editor is open).

**Node chain:** Trigger → Load Brief → **Head Planner** → Log: Plan → **Research Agent** (SerpAPI + MCP) → Log: Research → MCP: Ledger + Link Check → Quality Gate → Within Budget? → **Analyst Agent** → Log: Analysis → **Strategy Agent** → Log: Strategy → **Head Planner: Executive Summary** → Log: Summary → **Docs Writer: Assemble** → Create Google Doc → Write Plan to Doc → Read Back Doc → Validate Doc + Run Log → Export PDF.

- **Retries:** agent, HTTP and Google nodes have *Retry On Fail* (3 tries, 5s apart; n8n's wait is fixed, not exponential).
- **Logging and cost:** each `Log:` node records a timestamp and text size. **Validate Doc + Run Log** outputs the full run log (latency per stage, estimated tokens and cost, KPIs, doc URL, validation result, evidence). Token counts are **estimated** at about 4 characters per token; the chat-model sub-nodes in the execution view show the provider-reported usage.
- **Debugging:** test node by node with **Execute step** (called "Execute Node" in older n8n versions), starting at Load Brief. Pinning an agent's output lets you rerun later nodes without new LLM calls.
- **Editing:** change prompts in `n8n/build_workflow.py`, run `python3 build_workflow.py`, and re-import.

### 4.1 Search-first research (used for the final n8n runs)

The shared LLM gateway enforces a **tokens-per-minute** limit. With the original design, the Research Agent searched, read pages and recorded facts in one long tool-calling conversation; each step re-sent the growing context, so almost every call waited ~60 s for the token budget (see `docs/test_logs`). The research section was therefore redesigned:

`Log: Plan → Build Search Queries → MCP: Search (SerpAPI) → Compact Results → Research Agent (MCP register_evidence) → …`

- SerpAPI runs on the **MCP server** (`web_search` tool and `POST /api/search_batch`), not inside the LLM conversation. The key is set only in the server's environment (`SERPAPI_API_KEY`), never in the workflow file.
- Results are trimmed to title, URL, 300-character snippet and source tier, then given to the Research Agent as one list.
- The Research Agent's only tool is MCP `register_evidence`, so it needs a few small LLM calls instead of dozens of growing ones.
- Test runs use 4 of the 10 brief questions (Q1, Q2, Q3, Q9: competitors, pricing, pain points, channels) because of the same limit; coverage is measured against those 4.
- Trade-off: evidence comes from search snippets rather than full pages, so it is shallower; every URL is still link-checked and every claim still carries an evidence ID.

Workflow file: `n8n/gtm_multi_agent_workflow_search_first.json` (generated from the edited export by `n8n/patch_workflow_search_first.py`).

Start the MCP server with the SerpAPI key:

```bash
cd mcp_server
read -s -p "SerpAPI key: " SERPAPI_API_KEY; echo
export SERPAPI_API_KEY
uv run research-mcp
```

### 4.2 Changes after the first runs

After the first CrewAI run (and applied to both implementations for later runs):
- **Uncited-claims check:** lines labelled `Interpretation:` are no longer flagged; they are marked as interpretation, not presented as fact. (The first CrewAI run flagged 3 such lines; n8n run 1 used the old rule.)
- **Pipeline constraints hidden from agents:** the per-run budget cap and latency target are constraints on this research system, not on the product. Run 1's analyst treated them as product features, so agents now only see product constraints (geography, launch window).
- **Research depth:** the Research Agent is asked for 2-3 facts per question, preferring primary and top-tier sources (run 1 recorded too few facts: 4 usable after the link check).

## 5. Implementation 2: CrewAI

The CrewAI flow uses the same search-first research as n8n (section 4.1): `web_search` runs on the MCP server, then the Research Agent records facts with MCP `register_evidence`. LLM calls go through the local relay (`LLM_BASE_URL=http://127.0.0.1:8010/v1`, `MODEL=openai/gpt-5-mini`), which waits out the gateway's token-per-minute limit. `QUESTION_IDS=Q1,Q2,Q3,Q9` matches the n8n runs.

```bash
cd crewai_gtm
uv sync --extra chat                    # add --extra azure only if calling Azure directly without the relay
cp .env.example .env                    # fill in keys
uv run kickoff --no-docs                # end-to-end run, local outputs only
# set GOOGLE_DOCS_ENABLED=true in .env, then:
uv run kickoff                          # + Google Doc + PDF
uv run plot                             # flow diagram -> gtm_flow_plot.html
```

**Flow (`main.py`):** `plan` (@start) → `research` (@listen) → `budget_gate` (@router: `within_budget` / `over_budget`) → `analyze` → `strategize` → `document`. Each step runs one single-agent crew, so hand-offs are explicit and every interim output is saved:

```
outputs/<run_id>/
  01_research_plan.json   02_evidence.json (+ 02_evidence_all.json with broken links)
  03_analysis.md          04_gtm_strategy.md       05_gtm_plan.md (final document)
  kpis.json               run_metrics.json         run.log
  google_doc.json         gtm_plan.pdf             (when Docs export is on)
```

**Chatbot:**

```bash
.venv-pip/bin/streamlit run src/gtm_planner/chat_app.py   # uv install: uv run --extra chat streamlit run src/gtm_planner/chat_app.py
```

The sidebar can **open a finished run** from `outputs/` (no new LLM run needed) or start a new one. A typical review: open a run, check the KPI summary, browse the GTM plan, Analysis, Evidence and Run metrics tabs, then ask follow-up questions answered with evidence IDs (e.g. *"What do competitors charge, and how confident are we?"*).

## 6. Testing

| Level | What | Command | Result in the build environment |
|---|---|---|---|
| Unit: MCP tools | fetch + snapshot + cache, backoff on 429/5xx (no retry on 404), link check with HEAD→GET fallback, source tiers, evidence IDs + dedupe; network mocked | `cd mcp_server && uv run pytest` | **13 passed** |
| MCP protocol (curl) | SSE handshake, `tools/list`, tool calls | `bash scripts/mcp_curl_test.sh` | **PASS**: 5 tools listed, calls return results |
| Unit: CrewAI tools | SerpAPI parse/cache/429 backoff/API error; Google Docs request building, UTF-16 indexes, create/validate/PDF with a mocked client; retries, cost tracker, budget flag; KPI functions | `cd crewai_gtm && uv run pytest` | **18 passed** (with scenario tests) |
| Scenario (golden) | Fixed brief + recorded synthetic outputs → KPIs and document structure must match `tests/fixtures/golden_expected.json` | included above | passed |
| n8n Code nodes | Every Code node run in order with mocked agent/Google outputs; checks the planner guard, broken-link removal, KPIs, validation and the over-budget branch | `cd n8n && node tests/simulate_workflow.js` | **SIMULATION PASSED**; KPIs identical to the Python version |
| n8n nodes live | Each node with Execute step | in the n8n editor | Done on the Ubuntu VM, including Google Docs create/write/read-back validation and PDF export |
| End-to-end | Full runs of both implementations | sections 4 and 5 | n8n run 1; CrewAI runs 1 and 2 (run 2 completed with `finish_run.py`). Results in section 8 |
| Human review | Evidence checked against snippets; strategy rubric defined in `evaluation/human_rubric.md` | manual | Evidence review done (see `evaluation/comparison_results.md`); strategy quality not scored |
| Comparison | `evaluation/comparison_results.md` | after runs | Done for 1 n8n run and 2 CrewAI runs (repeat runs limited by the gateway) |

Logs are in `docs/test_logs/`. The scenario fixtures are **synthetic** (clearly labelled) and only test the pipeline logic, not research quality.

## 7. Errors encountered and resolutions

| # | Error | Cause | Resolution |
|---|---|---|---|
| 1 | `No module named 'mcp.server.fastmcp'` | MCP Python SDK v2 renamed `FastMCP` to `MCPServer` | `server.py` imports either one; the app is built from `sse_app()`, which exists in both versions |
| 2 | curl test printed no responses although 5 arrived | `jq` `// empty` inside an object drops the whole object | Use `// null` / `// []` defaults |
| 3 | Risk of `list_evidence` arriving as several content blocks | MCP returns list results item by item | Tool returns one dict `{run_id, count, evidence}` |
| 4 | n8n Code nodes can't call MCP-over-SSE tools | SSE needs a session stream | Added REST helpers `/api/evidence/...` to the same server |
| 5 | All link checks failed in the build sandbox (`403 ... agent proxy`) | Sandbox has no outbound web access | Not a code issue; works on a VM with internet access |

Likely issues on the VM:

| Symptom | Fix |
|---|---|
| `Could not connect to the MCP server` (CrewAI) / MCP node error (n8n) | Start `uv run research-mcp` first; check port 8000; for Docker use `host.docker.internal` |
| n8n Azure OpenAI node: `Connection error.` although curl to the gateway works | The gateway is an API Management URL (`*.azure-api.net`); n8n built its URL from *Resource Name* (`<name>.openai.azure.com`, which doesn't exist). Fix: run `tools/azure_relay.py` and use **OpenAI Chat Model** nodes with an OpenAI credential whose Base URL is `http://127.0.0.1:8010/v1` |
| n8n `Connection error.` to the relay or MCP server although `curl localhost:...` works | n8n (Node.js) may resolve `localhost` to IPv6 `::1`, while the relay and MCP server listen on IPv4. Use `127.0.0.1` in the credential Base URL, the MCP node's SSE endpoint, and `mcp_base` in Load Brief |
| Research Agent takes 30+ minutes; relay shows `429 ... Token limit ... Try again in ~60 seconds` on almost every call | Gateway tokens-per-minute limit; the agent re-sends its growing context each step. Fix: search-first design (section 4.1), fewer questions, `reasoningEffort: low` on the chat model nodes |
| Azure `DeploymentNotFound` | The model/deployment name must match the gateway's deployment exactly |
| `Unsupported value: 'temperature'` | gpt-5 models only accept the default; leave `TEMPERATURE` unset |
| Agent stops with "max iterations" | Raise `RESEARCH_MAX_ITER` (CrewAI) or *Max Iterations* on the Research Agent node, or lower `RESEARCH_BATCH_SIZE` |
| Google `redirect_uri_mismatch` | n8n: paste the exact redirect URL from the credential dialog into the OAuth client. CrewAI: use a **Desktop app** client |
| Google `access_denied` | Add your account as a test user on the OAuth consent screen |
| SerpAPI 429 | Backoff retries automatically; reruns hit the cache; reduce queries per question |
| Planner returns invalid JSON (n8n) | Log: Plan falls back to the brief's questions; check `parse_ok` in its output |
| Google Docs / Drive node shows a parameter warning after import | Re-select the drive/folder (Create Google Doc) or *Google File Conversion → Docs → PDF* (Export PDF) in the node UI; option names differ between n8n versions |

### Errors during the live runs

| # | Symptom | Cause | Resolution |
|---|---|---|---|
| L1 | n8n Azure OpenAI node: `Connection error.`, although curl to the gateway worked | The endpoint is an API Management URL (`*.azure-api.net`); the n8n node built `<resource>.openai.azure.com`, which doesn't exist (curl to it returned `000`) | `tools/azure_relay.py` relays OpenAI-style requests to the gateway's Azure path; n8n uses **OpenAI Chat Model** nodes with Base URL `http://127.0.0.1:8010/v1` |
| L2 | n8n credential API version differed from the notebook | n8n defaulted to `2025-03-01-preview`; the gateway was tested with `2024-12-01-preview` | Set to `2024-12-01-preview` (in the relay) |
| L3 | n8n `Connection error.` to the relay although `curl localhost:8010` worked | Node.js resolved `localhost` to IPv6 `::1`; the relay listens on IPv4 | Use `127.0.0.1` everywhere (credential Base URL, MCP SSE endpoint, `mcp_base`) |
| L4 | Executing a single n8n step returned "No output data" | Two triggers feed Load Brief; step execution started from the Webhook trigger, which waits for a request | Deactivated the Webhook trigger |
| L5 | Research Agent 429 `Token limit … Try again in 60 seconds` on almost every call; 1 fact after about 45 minutes | Gateway tokens-per-minute limit; the tool-calling agent re-sent its growing context (search results, full pages) on every step | Relay waits and retries 429s; **search-first redesign** (section 4.1); 4 questions; `reasoningEffort: low` |
| L6 | n8n Research Agent `Request timed out.` | A single call waited longer than the 5-minute node timeout | Evidence was already in the MCP ledger: deactivated the agent node and continued from the ledger |
| L7 | Google OAuth: "Invalid … must not contain a path" | Redirect URL pasted under *Authorized JavaScript origins* | Put it under *Authorized redirect URIs* |
| L8 | Google OAuth `Error 403: access_denied` | App in Testing mode; the account was a test user in a *different* project (a second Google Cloud project) from the OAuth client (`My First Project`) | Added the account as a test user in the client's project (project number = Client ID prefix) |
| L9 | VM reset: project folder, uv and n8n gone | Cloud VM environment was reset | Reinstalled; the n8n workflow was restored from an exported JSON; results kept off the VM |
| L10 | `uv` timed out downloading packages; `curl` worked | Broken IPv6 route; `curl -6` failed, `curl -4` worked, and uv kept trying IPv6 | Installed with `pip` into `.venv-pip` (Python 3.11 venv) |
| L11 | CrewAI: "Could not connect to the MCP server … No search results" | SerpAPI key not set in the MCP server's terminal. The message was misleading: a bug labelled every in-flow error as a connection failure | Set `SERPAPI_API_KEY` in the server tab; fixed `mcp_session()` to label only real connection failures |
| L12 | CrewAI run 1 evidence lost | The project folder was replaced before unzipping an update | KPIs recorded in the comparison; from then on, outputs copied off the VM after each run and `unzip -o` used without deleting |
| L13 | CrewAI run 2: relay `Errno 110 Connection timed out`, one HTTP 500, then `BrokenPipeError` | Transient gateway/network problems; 429 waits exceeded CrewAI's 5-minute client timeout, so the client hung up before the relay replied | Retries recovered the analyst and strategy steps; the executive summary never fitted the token budget, so the run was completed from saved outputs with `finish_run.py` (smaller request, 10-minute timeout) |
| L14 | Run 1 analyst treated the $1.50 budget cap and 15-minute target as product features | Pipeline constraints were in the brief text given to agents | Agents now see only product constraints (`report.SYSTEM_CONSTRAINT_KEYS`) |
| L15 | Reviewing results in the chatbot would have needed another long run | The chat app started a new run from its button | Added "Open a finished run" (loads `outputs/<run_id>`); each chat answer is one LLM call |

## 8. Results and comparison (n8n vs CrewAI)

Same brief, model, MCP server and 4 questions (Q1, Q2, Q3, Q9). Full details, human evidence review and conclusion: `evaluation/comparison_results.md`.

| Metric | Target | n8n run 1 | CrewAI run 1 | CrewAI run 2 |
|---|---|---|---|---|
| Coverage | >= 90% | **100%** | 75% | **100%** |
| Source quality | >= 80% | **84.6%** | 50% | 62% |
| Broken links in final document | 0% | **0%** (8 removed) | **0%** (3 removed) | **0%** (2 removed) |
| Usable evidence | - | 13 (9 unique sources) | 4 | 8 |
| Unknown evidence IDs | none | none | none | none |
| Latency | < 15 min | not valid (manual, mixed designs) | **7.3 min** | 30.5 min (gateway errors) |
| Estimated cost | <= $1.50 | ~$0.02 | ~$0.03 | ~$0.03 |
| Google Doc + validation | pass | **pass** | not exported | not exported |

Key findings
- Both produced complete, cited plans with all required sections and no invented evidence IDs.
- The **gateway's tokens-per-minute limit** decided latency, not the framework: CrewAI took 7.3 min on a quieter gateway and 30.5 min under errors.
- Human review found issues the KPIs missed: duplicate sources, and one claim embellished beyond its snippet ("hundreds of integrations"). The proposed fixes are URL-level de-duplication and a claim-vs-snippet support check.
- n8n is stronger for step-by-step debugging and integrations; CrewAI for typed outputs, testing, version control and recovering from saved stage outputs.

## 9. Scalability and enterprise readiness

The design patterns carry over to an enterprise setting; the infrastructure here was built for a single VM and a single user, and would need hardening.

**What already scales (the ideas)**
- Separated agent roles that can be tested, improved or replaced on their own
- A shared tool layer (MCP) used by both n8n and CrewAI, so tools are written once
- Evidence traceability: IDs, link verification, and checks for uncited claims and invented IDs, which support auditability
- Quality gates, per-stage cost and latency tracking, and a budget stop
- Token-efficient design (search-first) for capacity-limited model endpoints

**What would need to change**

| Area | As built | Production |
|---|---|---|
| Hosting | Services started by hand on one VM | Containerised services, managed restarts, autoscaling |
| Model capacity | Shared gateway with a low tokens-per-minute limit, plus a local relay | Dedicated deployment sized for load, with a request queue and backoff |
| Data | Evidence ledger as local JSON files | Database with backups and access control |
| Security | Unauthenticated local endpoints; keys typed into terminals | Authenticated APIs, a secrets manager, network policies |
| Google integration | Personal OAuth app in testing mode with broad Drive scope | Verified app or service account with least-privilege scopes |
| Concurrency | One run at a time | Parallel runs (e.g. n8n queue mode with workers; CrewAI behind a job queue) |
| Observability | Console logs and JSON run logs | Centralised logging, tracing, dashboards and alerts |
| Quality | Unit tests, simulations, heuristic source tiers | Benchmark sets, regression evaluation of outputs, claim-vs-source checks, human sign-off |
| Governance | None formal | Data-privacy review, rules for web content, audit trails, role-based access |

**Also to review before production:** n8n's licence terms for the intended commercial use, and moving the MCP server from SSE to the newer streamable-HTTP transport in the MCP specification.

**Path:** (1) pilot with a dedicated model deployment, database and authenticated services, with human review of every plan; (2) harden with monitoring, secrets management and evaluation sets; (3) scale with queued parallel runs, team-level access control and governance sign-off.

## 10. Limitations and things to verify

- **Limited runs.** One n8n run and two CrewAI runs on 4 of the 10 questions, because of the shared gateway's token limit and VM resets. Reproducibility across repeat runs wasn't measured.
- **Evidence from search snippets.** The search-first design is fast and cheap, but snippets are shallow and can be over-interpreted (see the human review). A production version should fetch the cited page for each kept fact, or check claim support automatically.
- **Library versions:** written against current CrewAI docs (`crewai.flow.flow`, `MCPServerAdapter`, `output_pydantic`, `LLM.call`). If `uv sync` picks a much older or newer CrewAI, check those APIs.
- **n8n node versions:** the JSON uses AI Agent v1.7, MCP Client Tool v1, Google Docs v2, Google Drive v3 and IF v2. Importing into a much older n8n may show unknown nodes.
- **Cost figures are estimates.** Prices in `.env.example` / Load Brief are placeholders; check your provider's current price list.
- **Source tiers are heuristic.** Review `source_tiers.json` for your market.
- Research quality depends on what SerpAPI returns on the day; snapshots record exactly what was read.
