// Offline simulation of the n8n workflow's Code nodes (no n8n needed).
// Agent / Google / HTTP nodes are replaced by fixture outputs; every Code node runs for real.
//   node tests/simulate_workflow.js
const fs = require('fs'), path = require('path');
const wf = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'gtm_multi_agent_workflow.json')));
const fx = path.join(__dirname, '..', '..', 'crewai_gtm', 'tests', 'fixtures');
const evidence = JSON.parse(fs.readFileSync(path.join(fx, 'sample_evidence.json'))).evidence;
evidence.push({ ...evidence[0], evidence_id: 'E19', url: 'https://dead.example.com/404', link_ok: false });
const brief = JSON.parse(fs.readFileSync(path.join(__dirname, '..', '..', 'briefs', 'buildsync_ai_brief.json')));

const outputs = {};
const $ = name => { if (!(name in outputs)) throw new Error(`node ${name} has not run`); return { first: () => ({ json: outputs[name] }) }; };
async function runCode(name, inputJson) {
  const js = wf.nodes.find(n => n.name === name).parameters.jsCode;
  const fn = new Function('$', '$input', 'console', `return (async () => {${js}})();`);
  const res = await fn($, { first: () => ({ json: inputJson }) }, { log: m => console.log('   log:', m) });
  outputs[name] = res[0].json;
  return outputs[name];
}
const fake = (name, json) => { outputs[name] = json; return json; };

(async () => {
  const lb = await runCode('Load Brief', {});
  const plan = { objective: 'x', questions: brief.research_questions.slice(0, 8).map(q => ({ ...q, search_queries: ['q1', 'q2'] })) };
  fake('Head Planner', { output: '```json\n' + JSON.stringify(plan) + '\n```' });
  const lp = await runCode('Log: Plan', outputs['Head Planner']);
  console.assert(lp.parse_ok && lp.plan.questions.length === 10, 'planner guard restores all 10 questions');
  fake('Research Agent', { output: 'Answered Q1-Q9; Q10 unanswered.' });
  await runCode('Log: Research', outputs['Research Agent']);
  fake('MCP: Ledger + Link Check', { run_id: lb.run_id, evidence });
  const qg = await runCode('Quality Gate', outputs['MCP: Ledger + Link Check']);
  console.assert(qg.broken_removed === 1 && qg.evidence.length === 18, 'broken link removed');
  console.assert(qg.coverage === 0.9 && qg.over_budget === false, 'coverage + budget');
  fake('Analyst Agent', { output: fs.readFileSync(path.join(fx, 'sample_analysis.md'), 'utf8') });
  await runCode('Log: Analysis', outputs['Analyst Agent']);
  fake('Strategy Agent', { output: fs.readFileSync(path.join(fx, 'sample_strategy.md'), 'utf8') });
  await runCode('Log: Strategy', outputs['Strategy Agent']);
  fake('Head Planner: Executive Summary', { output: 'Summary of the opportunity [E1].\nConfidence note: synthetic.' });
  await runCode('Log: Summary', outputs['Head Planner: Executive Summary']);
  const dw = await runCode('Docs Writer: Assemble', {});
  console.assert(dw.kpis.uncited_claims_count === 1, 'one uncited line (same as Python KPI)');
  console.assert(JSON.stringify(dw.kpis.unknown_citation_ids) === '["E99"]', 'unknown id E99 found');
  console.assert(dw.kpis.missing_sections.length === 0, 'all sections present');
  fake('Create Google Doc', { id: 'DOC123' });
  fake('Write Plan to Doc', { id: 'DOC123' });
  fake('Read Back Doc', { documentId: 'DOC123', content: dw.doc_text });
  const fin = await runCode('Validate Doc + Run Log', outputs['Read Back Doc']);
  console.assert(fin.post_write_validation.valid, 'post-write validation passes');
  console.log('\nKPIs:', JSON.stringify(dw.kpis));
  console.log('Cost stages:', JSON.stringify(dw.cost.stages.map(s => s.stage)));
  console.log('Doc URL:', fin.google_doc_url, '| doc length:', dw.doc_text.length, 'chars');
  // over-budget branch
  outputs['Load Brief'].config.budget_cap_usd = 0.000001;
  const qg2 = await runCode('Quality Gate', outputs['MCP: Ledger + Link Check']);
  console.assert(qg2.over_budget === true, 'budget gate trips');
  const stop = await runCode('Stop: Over Budget', qg2);
  console.log('Over-budget branch status:', stop.status);
  fs.writeFileSync(path.join(__dirname, 'simulated_doc_text.txt'), dw.doc_text);
  console.log('SIMULATION PASSED');
})().catch(e => { console.error('SIMULATION FAILED', e); process.exit(1); });
