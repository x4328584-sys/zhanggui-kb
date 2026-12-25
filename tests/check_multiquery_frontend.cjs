// Exercise the actual page functions with a minimal DOM; no browser or requests.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const filename = path.resolve(__dirname, '../kb/web/query.html');
const html = fs.readFileSync(filename, 'utf8');
const scripts = [...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)].map(match => match[1]);
assert.ok(scripts.length, 'The page must contain its inline script');
scripts.forEach((source, index) => new vm.Script(source, {filename: `${filename}:script${index}`}));
const source = scripts.join('\n');
const declaration = name => {
  const match = source.match(new RegExp(`^    function ${name}\\([^\\n]*\\{(?:[^\\n]*\\}|[\\s\\S]*?^    \\})`, 'm'));
  assert.ok(match, `Actual ${name} declaration was not found`);
  return match[0];
};
const labels = source.match(/^    const nodeLabels = .*;$/m);
assert.ok(labels);

class Element {
  constructor(tag = 'div') { this.tagName = tag; this.children = []; this.textContent = ''; this.className = ''; }
  append(...nodes) { this.children.push(...nodes); }
}
const calls = {sources: [], releases: [], scrolls: 0};
const context = vm.createContext({
  document: {createElement: tag => new Element(tag)},
  $: () => new Element(),
  renderSources: (...args) => calls.sources.push(args),
  release: (...args) => calls.releases.push(args),
  feedback() {}, connection() {},
  scrollIfNearBottom: () => calls.scrolls++,
});
vm.runInContext([labels[0], ...['element', 'renderProgress', 'completeTask'].map(declaration)].join('\n'), context);
const makeView = () => ({progress: {value: 0}, percent: new Element(), summary: new Element(),
  answer: new Element(), note: new Element(), steps: new Element('ul'), nodeRows: new Map(), hasDelta: false});
const view = makeView();
const parent = 'node_execute_query_plan';
const base = {done_list: ['node_item_name_confirm', 'node_query_plan'], running_list: [parent], total: 4};
context.renderProgress(view, base);
assert.equal(view.nodeRows.get(parent).state.textContent, '进行中');
assert.equal(view.nodeRows.get('node_query_plan').label.textContent, '拆分查询目标');

context.renderProgress(view, {...base, node: parent, subquery_id: 'q1', total_subqueries: 2,
  stage: 'complete', status: 'completed'});
assert.equal(view.nodeRows.get(parent).state.textContent, '进行中', 'Finishing q1 must not finish its parent');
assert.equal(view.nodeRows.get(`${parent}:q1`).state.textContent, '已完成');
context.renderProgress(view, {...base, node: parent, subquery_id: 'q2', total_subqueries: 2,
  stage: 'retrieval', status: 'running'});
assert.equal(view.nodeRows.get(`${parent}:q1`).state.textContent, '已完成');
assert.equal(view.nodeRows.get(`${parent}:q2`).state.textContent, '进行中');
assert.match(view.nodeRows.get(`${parent}:q2`).label.textContent, /子问题 2\/2.*检索资料/);
assert.equal(view.nodeRows.size, 5, 'Parent and both child rows must have separate keys');
assert.equal(view.percent.textContent, '50%', 'Child events must not inflate completed-node progress');

for (const [status, expected] of [['blocked', '缺少前置资料'], ['failed', '检索未完成']]) {
  context.renderProgress(view, {...base, node: parent, subquery_id: 'q2', total_subqueries: 2,
    stage: 'complete', status});
  assert.equal(view.nodeRows.get(`${parent}:q2`).state.textContent, expected);
  assert.equal(view.nodeRows.get(`${parent}:q1`).state.textContent, '已完成');
  assert.equal(view.nodeRows.get(parent).state.textContent, '进行中');
}
view.hasDelta = true;
view.answer.textContent = '已输出的真实增量';
context.renderProgress(view, {...base, message: '处理中'});
assert.equal(view.answer.textContent, '已输出的真实增量', 'Progress must not overwrite answer deltas');

const single = makeView();
const nodes = ['node_item_name_confirm', 'node_search_embedding', 'node_search_embedding_hyde',
  'node_query_kg', 'node_web_search_mcp', 'node_rrf', 'node_rerank', 'node_answer_output'];
context.renderProgress(single, {done_list: nodes.slice(0, 2), running_list: [nodes[2]], total: 8});
assert.equal(single.percent.textContent, '25%');
assert.equal(single.nodeRows.get(nodes[1]).state.textContent, '已完成');
assert.equal(single.nodeRows.get(nodes[2]).state.textContent, '进行中');
const task = {view: single};
const final = {status: 'completed', answer: '最终答案', done_list: nodes, running_list: [], total: 8,
  citations: [{evidence_id: 'doc1'}], image_urls: ['/image.png']};
context.completeTask(task, final);
assert.equal(single.progress.value, 100);
assert.equal(single.percent.textContent, '100%');
assert.equal(single.summary.textContent, '处理进度 · 已完成');
assert.equal(single.answer.textContent, final.answer);
assert.ok([...single.nodeRows.values()].every(row => row.state.textContent === '已完成'));
assert.equal(calls.sources[0][1], final.citations);
assert.equal(calls.sources[0][2], final.image_urls);
assert.equal(calls.releases[0][0], task);
assert.equal(calls.releases[0][1], true);
console.log('PASS: complete inline JavaScript syntax');
console.log('PASS: child completion preserves running parent and independent q1/q2 rows');
console.log('PASS: blocked/failed labels and existing completed child remain correct');
console.log('PASS: subquery events preserve overall progress and existing answer deltas');
console.log('PASS: single-query done/running and final answer/citation/image/progress behavior');
