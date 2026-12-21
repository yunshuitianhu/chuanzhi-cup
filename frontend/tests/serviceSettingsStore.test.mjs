// 会话密钥 API/Store 集成（Vite 加载真实 client.js + Pinia store；只模拟 HTTP，不发外部请求）。
// 验证：save/test/clear 的请求体、X-Session-Id 头、值不落入 store 状态、失败 4xx 可读错误、清除/换密钥后 config 更新。
import test from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'vite'
import { createPinia } from 'pinia'

const memory = new Map()
const writes = []
globalThis.localStorage = {
  getItem: k => memory.get(k) || null,
  setItem: (k, v) => { writes.push([k, String(v)]); memory.set(k, String(v)) },
  removeItem: k => memory.delete(k),
}
globalThis.sessionStorage = { getItem: () => null, setItem: (k, v) => writes.push([k, String(v)]), removeItem() {} }
const server = await createServer({ configLoader: 'runner', server: { middlewareMode: true, hmr: false, ws: false }, optimizeDeps: { noDiscovery: true, entries: [] }, appType: 'custom', logLevel: 'error', mode: 'test' })
test.after(async () => { await server.close() })
const { api, ApiError, clearSession, sseHeaders } = await server.ssrLoadModule('/src/api/client.js')
const { useSessionStore } = await server.ssrLoadModule('/src/stores/session.js')

const reply = (body, status = 200, sid = 'sess-key-test') => new Response(JSON.stringify(body), {
  status, headers: { 'Content-Type': 'application/json', 'X-Session-Id': sid },
})
const config = (overrides = {}) => ({
  keys: { deepseek: false, amap: false, starcloud: false },
  key_state: {
    deepseek: { configured: false, verified: false, notice: '未配置', source: 'none' },
    amap: { configured: false, verified: false, notice: '未配置', source: 'none' },
    starcloud: { configured: false, verified: false, notice: '未配置', source: 'none' },
  },
  target_water_class: 'V', valid_classes: ['I', 'II', 'III', 'IV', 'V'], ...overrides,
})

test('api.configKey: save 带 value，test/clear 只带 provider+action，且都带 X-Session-Id', async () => {
  clearSession()
  const seen = []
  globalThis.fetch = async (path, options) => {
    seen.push({ path, method: options.method, headers: options.headers, body: options.body })
    return reply(config())
  }
  await api.configKey({ provider: 'deepseek', action: 'save', value: 'sk-fake-session-0001' })
  await api.configKey({ provider: 'deepseek', action: 'test' })
  await api.configKey({ provider: 'amap', action: 'clear' })
  assert.equal(seen[0].path, '/api/config/keys')
  assert.equal(seen[0].method, 'POST')
  assert.equal(seen[0].headers['Content-Type'], 'application/json')
  // 首个请求尚未拿到会话头；响应回传后后续请求携带 X-Session-Id
  assert.equal(seen[0].headers['X-Session-Id'], undefined)
  assert.equal(seen[1].headers['X-Session-Id'], 'sess-key-test')
  assert.equal(seen[2].headers['X-Session-Id'], 'sess-key-test')
  assert.deepEqual(JSON.parse(seen[0].body), { provider: 'deepseek', action: 'save', value: 'sk-fake-session-0001' })
  assert.deepEqual(JSON.parse(seen[1].body), { provider: 'deepseek', action: 'test' })
  assert.equal('value' in JSON.parse(seen[1].body), false)
  assert.deepEqual(JSON.parse(seen[2].body), { provider: 'amap', action: 'clear' })
  assert.equal(sseHeaders()['X-Session-Id'], 'sess-key-test')
})

test('store.saveKey 校验格式、值不进入 state，保存后 config 更新为 session 来源', async () => {
  const store = useSessionStore(createPinia())
  const bodies = []
  globalThis.fetch = async (path, options) => {
    bodies.push({ path, body: options.body, headers: options.headers })
    const parsed = JSON.parse(options.body)
    const state = { configured: true, verified: false, source: 'session', notice: '已填写 DeepSeek Key，但本进程尚未验证；实际成功/失败以本次 AI 请求为准。' }
    return reply(config({ keys: { ...config().keys, [parsed.provider]: true }, key_state: { ...config().key_state, [parsed.provider]: state } }))
  }
  await assert.rejects(store.saveKey('openai', 'sk-fake-00000001'), /服务/)
  await assert.rejects(store.saveKey('deepseek', 'short'), /8—2048/)
  await assert.rejects(store.saveKey('deepseek', 'has space 12345'), /8—2048/)
  assert.equal(bodies.length, 0, '校验失败不发请求')
  await store.saveKey('deepseek', '  sk-fake-session-9999  ')
  assert.equal(bodies.length, 1)
  assert.deepEqual(JSON.parse(bodies[0].body), { provider: 'deepseek', action: 'save', value: 'sk-fake-session-9999' })
  assert.equal(store.config.keys.deepseek, true)
  assert.equal(store.config.key_state.deepseek.source, 'session')
  assert.equal(store.keysReady, true)
  // 密钥值不出现在 store 的任何状态里
  assert.equal(JSON.stringify(store.$state).includes('sk-fake-session-9999'), false)
  assert.equal(writes.some(([, v]) => String(v).includes('sk-fake-session-9999')), false, '不得写入本地存储')
})

test('testKey 只发 provider+action 并以响应为准；4xx 抛可读 ApiError', async () => {
  const store = useSessionStore(createPinia())
  const sent = []
  globalThis.fetch = async (path, options) => {
    const body = JSON.parse(options.body)
    sent.push(body)
    if (body.action === 'test' && body.provider === 'starcloud') {
      return reply(config({ keys: { ...config().keys, starcloud: true }, key_state: { ...config().key_state, starcloud: { configured: true, verified: false, source: 'session', notice: '连接测试失败，请检查网络、密钥、权限及额度。' } } }))
    }
    if (body.action === 'test' && body.provider === 'amap') {
      return reply({ detail: '请先保存密钥。' }, 400)
    }
    return reply(config())
  }
  const failed = await store.testKey('starcloud')
  assert.deepEqual(sent.at(-1), { provider: 'starcloud', action: 'test' })
  assert.equal(failed.key_state.starcloud.verified, false)
  assert.match(failed.key_state.starcloud.notice, /连接测试失败/)
  await assert.rejects(store.testKey('amap'), e => e instanceof ApiError && e.status === 400 && /请先保存密钥/.test(e.message))
  assert.equal(sent.some(b => 'value' in b), false, '测试/清除请求不得携带 value')
  await assert.rejects(store.testKey('bogus'), /服务/)
})

test('清除后恢复服务器默认状态（source=server 或 none）', async () => {
  const store = useSessionStore(createPinia())
  globalThis.fetch = async () => reply(config({
    keys: { ...config().keys, deepseek: true },
    key_state: { ...config().key_state, deepseek: { configured: true, verified: false, source: 'server', notice: '已填写 DeepSeek Key，但本进程尚未验证；实际成功/失败以本次 AI 请求为准。' } },
  }))
  const result = await store.clearKey('deepseek')
  assert.equal(store.config.key_state.deepseek.source, 'server')
  assert.equal(result.keys.deepseek, true)
})
