// 服务配置弹窗：密码框、申请链接、保存/测试/清除请求体、仅受信服务器/测试耗额度提示、不持久化值。
// 用真实的组件编译脚本 + 最小渲染器；不启动浏览器、不发外部请求。
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { pathToFileURL, fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'

const project = fileURLToPath(new URL('../../', import.meta.url))
const require = createRequire(pathToFileURL(project + '/frontend/package.json'))
const { parse, compileScript } = await import(pathToFileURL(require.resolve('@vue/compiler-sfc')).href)
const vueURL = pathToFileURL(project + '/frontend/node_modules/vue/dist/vue.runtime.esm-bundler.js').href
const { createRenderer, nextTick, reactive, h } = await import(vueURL)
const keyStateURL = pathToFileURL(project + '/frontend/src/utils/keyState.js').href
const renderer = createRenderer({
  createElement: tag => ({ tag, children: [], props: {}, style: {}, attributes: {} }),
  createText: text => ({ text }), createComment: text => ({ text }),
  insert(node, parent) { parent.children.push(node) }, remove() {},
  setText(node, text) { node.text = text }, setElementText(node, text) { node.text = text },
  parentNode: () => null, nextSibling: () => null,
  patchProp(node, key, _old, value) { node.props[key] = value },
})
const settle = async () => { await nextTick(); await new Promise(r => setImmediate(r)); await nextTick() }
let serial = 0

async function mount({ store: extra = {}, props = {} } = {}) {
  let serialId = ++serial
  const storageWrites = []
  const realStorage = globalThis.localStorage
  globalThis.localStorage = { getItem: () => null, setItem: (k, v) => storageWrites.push([k, v]), removeItem() {} }
  const calls = []
  const store = reactive({
    ready: true, loading: false, chatRunning: false, switchingProject: false, error: '',
    config: {
      keys: { deepseek: false, amap: false, starcloud: false },
      key_state: {
        deepseek: { configured: false, verified: false, source: 'none', notice: '未配置' },
        amap: { configured: false, verified: false, source: 'none', notice: '未配置' },
        starcloud: { configured: false, verified: false, source: 'none', notice: '未配置' },
      },
      target_water_class: 'V', valid_classes: ['I', 'II', 'III', 'IV', 'V'],
    },
    async saveKey(provider, value) {
      calls.push({ action: 'save', provider, value })
      const ok = true
      store.config = { ...store.config, keys: { ...store.config.keys, [provider]: ok }, key_state: { ...store.config.key_state, [provider]: { configured: ok, verified: false, source: 'session', notice: '已填写，但本进程尚未验证；实际成功/失败以本次请求为准。' } } }
      return store.config
    },
    async clearKey(provider) {
      calls.push({ action: 'clear', provider })
      store.config = { ...store.config, keys: { ...store.config.keys, [provider]: false }, key_state: { ...store.config.key_state, [provider]: { configured: false, verified: false, source: 'none', notice: '未配置' } } }
      return store.config
    },
    async testKey(provider) {
      calls.push({ action: 'test', provider })
      store.config = { ...store.config, key_state: { ...store.config.key_state, [provider]: { ...store.config.key_state[provider], verified: true, notice: '连接测试成功。' } } }
      return store.config
    },
    async bootstrap() { calls.push({ action: 'bootstrap' }) },
    async refreshConfig() { calls.push({ action: 'refresh' }) },
    ...extra,
  })
  const fixture = 'data:text/javascript,' + encodeURIComponent(
    'export const useSessionStore=()=>globalThis.__svcStore;' +
    'export const useRoute=()=>({name:"chat",path:"/chat"});' +
    'export const useRouter=()=>({push:(p)=>globalThis.__svcPushed.push(p)});' +
    'export default {render:()=>null}')
  globalThis.__svcStore = store
  globalThis.__svcPushed = []
  const { descriptor } = parse(await readFile(project + '/frontend/src/components/ServiceSettings.vue', 'utf8'))
  const compiled = compileScript(descriptor, { id: 'svc-' + serialId }).content
  const code = compiled.replace(/from ['"]([^'"]+)['"]/g, (_m, dep) => {
    const target = dep === 'vue' ? vueURL
      : dep === '../utils/keyState.js' ? keyStateURL
      : fixture
    return 'from ' + JSON.stringify(target)
  })
  const { default: Component } = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64') + '#' + serialId)
  Component.render = () => null
  Component.props = { variant: { type: String, default: 'sidebar' }, ready: { type: Boolean, default: false }, connecting: { type: Boolean, default: false }, autoInit: { type: Boolean, default: false } }
  Component.emits = ['connected']
  const app = renderer.createApp({ render: () => h(Component, { ...props, ref: 'svc' }) })
  const vm = app.mount({ children: [] })
  await settle()
  const component = vm.$.subTree.component
  const state = component.setupState
  return {
    state, store, calls, storageWrites, vm, app,
    async flush() { await settle(); await settle() },
    close() { app.unmount(); globalThis.localStorage = realStorage },
  }
}

test('三服务都有密码框配置、申请链接和仅受信服务器/测试可能耗额度提示', async () => {
  const m = await mount()
  try {
    m.state.show()
    await m.flush()
    assert.equal(m.state.open, true)
    assert.equal(m.state.rows.length, 3)
    const keys = m.state.rows.map(r => r.key)
    assert.deepEqual(keys, ['deepseek', 'amap', 'starcloud'])
    for (const row of m.state.rows) {
      assert.match(row.applyUrl, /^https:\/\//)
      assert.ok(row.applyLabel.length > 0)
      assert.ok(row.purpose.length > 0)
      assert.ok(row.env.length > 0)
    }
    // 打开时默认选中 AI 必需项
    assert.equal(m.state.activeKey, 'deepseek')
    const source = await readFile(new URL('../src/components/ServiceSettings.vue', import.meta.url), 'utf8')
    assert.match(source, /type="password"/)
    assert.match(source, /受信服务器/)
    assert.match(source, /可能消耗额度/)
    assert.match(source, /autocomplete="new-password"/)
    const script = source.slice(0, source.indexOf('defineExpose'))
    assert.doesNotMatch(script, /localStorage|sessionStorage/)
  } finally { m.close() }
})

test('保存只把值放进一次 save 请求并立即清空输入；不写本地存储、active 行不含密钥', async () => {
  const m = await mount()
  try {
    m.state.show(); await m.flush()
    m.state.drafts.deepseek = '  sk-fake-test-12345678  '
    await m.state.save(m.state.rows.find(r => r.key === 'deepseek'))
    await m.flush()
    assert.deepEqual(m.calls, [{ action: 'save', provider: 'deepseek', value: 'sk-fake-test-12345678' }])
    assert.equal(m.state.drafts.deepseek, '')
    assert.equal(m.store.config.keys.deepseek, true)
    assert.equal(m.store.config.key_state.deepseek.source, 'session')
    assert.match(m.state.results.deepseek, /已保存到本次网页会话/)
    assert.deepEqual(m.storageWrites, [], '不得写入 localStorage/sessionStorage')
    // 状态与提示中不包含密钥值
    assert.ok(!JSON.stringify(m.store.config).includes('sk-fake-test'))
    assert.ok(!JSON.stringify(m.state.errors).includes('sk-fake-test'))
    // 过短或含空格/中文的值被拒，不发请求
    m.state.drafts.deepseek = 'short'
    await m.state.save(m.state.rows.find(r => r.key === 'deepseek'))
    assert.match(m.state.errors.deepseek, /8—2048/)
    assert.equal(m.state.drafts.deepseek, '')
    m.state.drafts.deepseek = 'abc defgh123'
    await m.state.save(m.state.rows.find(r => r.key === 'deepseek'))
    assert.equal(m.calls.filter(c => c.action === 'save').length, 1)
  } finally { m.close() }
})

test('测试只发 provider+action；清除后恢复服务器默认状态；请求忙碌时禁用', async () => {
  const m = await mount()
  try {
    m.state.show(); await m.flush()
    m.state.drafts.starcloud = 'tokfake-00000001'
    await m.state.save(m.state.activeKey === 'starcloud' ? m.state.active : m.state.rows.find(r => r.key === 'starcloud'))
    m.calls.length = 0
    await m.state.test(m.state.rows.find(r => r.key === 'starcloud'))
    assert.deepEqual(m.calls, [{ action: 'test', provider: 'starcloud' }])
    assert.equal(m.store.config.key_state.starcloud.verified, true)
    assert.match(m.state.results.starcloud, /连接测试成功/)
    await m.state.clear(m.state.rows.find(r => r.key === 'starcloud'))
    assert.deepEqual(m.calls.at(-1), { action: 'clear', provider: 'starcloud' })
    assert.equal(m.store.config.keys.starcloud, false)
    assert.match(m.state.results.starcloud, /恢复服务器默认/)
    // 未配置时不能测试/清除（按钮禁用状态由 disabled 计算）
    assert.equal(m.state.rows.find(r => r.key === 'starcloud').ok, false)
    m.store.chatRunning = true
    await m.flush()
    assert.equal(m.state.disabled, true)
    assert.match(m.state.blockedReason, /AI 任务进行中/)
  } finally { m.close() }
})

test('打开按缺失项定位：DeepSeek 未配置优先，其次其它未配置项', async () => {
  const m = await mount()
  try {
    m.store.config.keys = { deepseek: true, amap: false, starcloud: true }
    m.store.config.key_state.deepseek = { configured: true, verified: true, source: 'session', notice: '连接测试成功。' }
    m.store.config.key_state.starcloud = { configured: true, verified: false, source: 'server', notice: '已填写' }
    m.store.config.key_state.amap = { configured: false, verified: false, source: 'none', notice: '未配置' }
    m.state.show()
    assert.equal(m.state.open, true)
    // 未指定服务时定位到第一个未配置项（高德）
    assert.equal(m.state.activeKey, 'amap')
    // 指定服务（立即配置/星图瓦片重试）时定位到该服务
    m.state.openSettingsFor('starcloud')
    assert.equal(m.state.activeKey, 'starcloud')
    await m.flush()
    assert.equal(m.state.active.key, 'starcloud')
    m.state.openSettingsFor('deepseek')
    assert.equal(m.state.activeKey, 'deepseek')
    // 未知服务名保持当前选择
    m.state.openSettingsFor('unknown')
    assert.equal(m.state.activeKey, 'deepseek')
    const rows = m.state.rows
    assert.equal(rows.find(r => r.key === 'deepseek').verified, true)
    assert.equal(m.state.active.key, 'deepseek')
    assert.equal(JSON.stringify(m.state.active).includes('value'), false, 'active 行只含状态，不含密钥值')
    assert.deepEqual(Object.keys(m.state.active).filter(k => /value|secret|token/i.test(k)), [])
  } finally { m.close() }
})

test('欢迎页自动初始化本地会话（仅 bootstrap），页头不自动触发', async () => {
  const m = await mount({ store: { ready: false }, props: { variant: 'welcome', ready: false } })
  try {
    assert.deepEqual(m.calls, [{ action: 'bootstrap' }])
  } finally { m.close() }
  const n = await mount({ store: { ready: true }, props: { variant: 'sidebar', ready: true } })
  try { assert.deepEqual(n.calls, []) } finally { n.close() }
})
