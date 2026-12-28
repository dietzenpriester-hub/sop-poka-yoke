const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const ts = require('typescript');

function handlerContext() {
  const text = fs.readFileSync(path.join(__dirname, '../src/views/LiveDetection.vue'), 'utf8');
  const script = text.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
  const tree = ts.createSourceFile('LiveDetection.ts', script, ts.ScriptTarget.Latest, true);
  const declaration = tree.statements.find(s => ts.isFunctionDeclaration(s) && s.name?.text === 'handleWsMessage');
  const compiled = ts.transpileModule(declaration.getText(tree), { compilerOptions: { target: ts.ScriptTarget.ES2020 } }).outputText;
  const ctx = { _loadedSopName: '', _displayRunId: '', _retiredRunIds: new Set(), addEvent: () => {} };
  for (const key of ['latestVlm', 'sopStatus']) ctx[key] = { value: null };
  for (const key of ['steps', 'yoloObjects']) ctx[key] = { value: [] };
  for (const key of ['lastUpdateTime', 'snapshotSrc']) ctx[key] = { value: '' };
  ctx.detectionCount = { value: 0 };
  vm.runInNewContext(compiled, ctx);
  return ctx;
}

test('同SN、同样步骤数重测时清除上一运行的绿色步骤及识别结果', () => {
  const ctx = handlerContext();
  const base = { type: 'sop_status', work_order_sn: 'SAME', total_steps: 2, step_names: ['A', 'B'], sop_name: 'SOP' };
  ctx.handleWsMessage({ ...base, run_id: 'RUN-1', current_step_index: 2, event: 'complete', vlm_action: '完成', vlm_matches: true });
  assert.equal(ctx.steps.value[0].status, 'ok');
  ctx.handleWsMessage({ ...base, run_id: 'RUN-2', current_step_index: 0, status: 'running' });
  assert.deepEqual(Array.from(ctx.steps.value, s => s.status), ['active', 'pending']);
  assert.equal(ctx.latestVlm.value, null);
  assert.equal(ctx._displayRunId, 'RUN-2');
  ctx.handleWsMessage({ ...base, run_id: 'RUN-1', current_step_index: 2, event: 'complete' });
  assert.equal(ctx._displayRunId, 'RUN-2');
  assert.deepEqual(Array.from(ctx.steps.value, s => s.status), ['active', 'pending']);
});
