// 受控反演面板：场景加载、成功/拒绝、错误和迟到响应。
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { parse, compileScript } from '@vue/compiler-sfc'
import { createRenderer, nextTick, reactive } from 'vue'

const file = new URL('../src/components/InverseExperiment.vue', import.meta.url)
const { descriptor } = parse(await readFile(file, 'utf8'))
const compiled = compileScript(descriptor, { id: 'inverse-experiment-test' })
const fixtureURL = 'data:text/javascript,' + encodeURIComponent(`
export const api = {
  riverInverseScenarios: (...args) => globalThis.__inverseApi.riverInverseScenarios(...args),
  riverInverse: (...args) => globalThis.__inverseApi.riverInverse(...args),
};
export const useSessionStore = () => globalThis.__inverseStore;
export default { render: () => null };
`)
const code = compiled.content.replace(/from ['"]([^'"]+)['"]/g, (_match, source) => {
  const target = source === 'vue' ? import.meta.resolve(source) : fixtureURL
  return `from ${JSON.stringify(target)}`
})

const renderer = createRenderer({
  createElement: tag => ({ tag, children: [] }),
  createText: text => ({ text }),
  createComment: text => ({ text }),
  insert(node, parent) { parent.children.push(node) },
  remove() {}, setText() {}, setElementText() {},
  parentNode: () => null, nextSibling: () => null, patchProp() {},
})
let instance = 0

const scenario = {
  id: 'controlled_uniform_600m_pass', title: '600 m 受控通过案例',
  description: '受控均匀河段', length_m: 600, n_cross_sections: 50,
  candidates_m: [90, 120, 150, 180, 210], expected_status: 'identified_in_scenario',
}
const pass = {
  status: 'identified_in_scenario', reason: '通过给定候选和固定参数情景内的筛查',
  signal_improvement: 100,
  estimate: { source_m: 150, load_kg: .516, response_gain: 1 },
  candidate_fits: [{ source_m: 150, load_kg: .516, weighted_sse: 1.2, response_gain: 1 }],
  near_best_sources_m: [150],
  diagnostics: {
    observation_count: 36, weighted_rmse: .2, signal_improvement: 100, forward_evaluations: 7,
    grid_check: { normalized_rms_difference: .5, limit: 1 },
    holdout: { weighted_rmse: .3, limit: 2 },
  },
  scenario: { ...scenario, expected_status: 'identified_in_scenario' },
  truth: { source_m: 150, load_kg: .5 },
  preview: {
    series: [{ chainage_m: 300, times_h: [0, 1], concentrations_mgL: [.2, .8] }],
    peaks: [{ chainage_m: 300, peak_mgL: .8, peak_time_h: 1 }],
  },
  runtime_seconds: 1.6,
}
const refusal = {
  ...pass, status: 'model_mismatch', estimate: null, preview: null,
  reason: '残差超过观测误差尺度的两倍', preview_error: undefined,
}

async function mount(api) {
  globalThis.__inverseStore = reactive({
    workspaceRevision: 1, switchingProject: false, projectState: { current: null },
  })
  globalThis.__inverseApi = api
  const { default: Component } = await import(
    'data:text/javascript;base64,' + Buffer.from(code).toString('base64') + `#instance-${++instance}`)
  Component.render = () => null
  const app = renderer.createApp(Component)
  const vm = app.mount({ children: [] })
  await nextTick()
  return { state: vm.$.setupState, store: globalThis.__inverseStore, unmount: () => app.unmount() }
}

test('场景只在首次展开时加载，选择第一个固定场景', async () => {
  let calls = 0
  const view = await mount({
    riverInverseScenarios: async () => { calls += 1; return { scenarios: [scenario], scope_notice: '受控' } },
  })
  try {
    assert.equal(view.state.scenarios.length, 0)
    view.state.onToggle({ target: { open: true } })
    await new Promise(resolve => setTimeout(resolve, 0))
    assert.equal(view.state.scenarios.length, 1)
    assert.equal(view.state.selectedId, scenario.id)
    view.state.onToggle({ target: { open: true } })
    await new Promise(resolve => setTimeout(resolve, 0))
    assert.equal(calls, 1)
  } finally { view.unmount() }
})

test('通过场景展示估计、真值对照和下游预览', async () => {
  let sent
  const view = await mount({
    riverInverseScenarios: async () => ({ scenarios: [scenario], scope_notice: '受控' }),
    riverInverse: async body => { sent = body; return pass },
  })
  try {
    await view.state.loadScenarios()
    await view.state.run()
    assert.deepEqual(sent, { scenario_id: scenario.id })
    assert.equal(view.state.result.status, 'identified_in_scenario')
    assert.equal(view.state.running, false)
    assert.match(view.state.statusInfo[0], /识别/)
    assert.ok(view.state.previewOption)
  } finally { view.unmount() }
})

test('拒绝场景不展示估计，也不伪造下游预览', async () => {
  const view = await mount({
    riverInverseScenarios: async () => ({ scenarios: [scenario], scope_notice: '受控' }),
    riverInverse: async () => refusal,
  })
  try {
    await view.state.loadScenarios()
    await view.state.run()
    assert.equal(view.state.result.status, 'model_mismatch')
    assert.equal(view.state.result.estimate, null)
    assert.equal(view.state.previewOption, null)
    assert.match(view.state.statusInfo[0], /拒绝/)
  } finally { view.unmount() }
})

test('接口失败显示真实错误，不保留旧结果', async () => {
  const view = await mount({
    riverInverseScenarios: async () => ({ scenarios: [scenario], scope_notice: '受控' }),
    riverInverse: async () => { throw new Error('反演预算超限') },
  })
  try {
    await view.state.loadScenarios()
    await view.state.run()
    assert.equal(view.state.result, null)
    assert.match(view.state.error, /预算超限/)
    assert.equal(view.state.running, false)
  } finally { view.unmount() }
})

test('切换工作区后丢弃迟到的反演响应', async () => {
  let resolve
  const pending = new Promise(done => { resolve = done })
  const view = await mount({
    riverInverseScenarios: async () => ({ scenarios: [scenario], scope_notice: '受控' }),
    riverInverse: async () => pending,
  })
  try {
    await view.state.loadScenarios()
    const request = view.state.run()
    view.store.workspaceRevision += 1
    await nextTick()
    resolve(pass)
    await request
    assert.equal(view.state.result, null)
    assert.equal(view.state.running, false)
  } finally { view.unmount() }
})
