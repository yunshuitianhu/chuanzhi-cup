import test from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

// 用真实 Leaflet 的无头瓦片对象验证：请求头带 X-Session-Id，URL 不含会话 id；
// 换密钥重新加载后旧瓦片释放、迟到响应丢弃；卸载时中止在途请求。
// 极简 DOM：只提供 <img> 创建，供 createTile 使用；不模拟布局。
const createdImages = []
globalThis.document = {
  addEventListener() {}, removeEventListener() {},
  createElement(tag) {
    const el = {
      tagName: String(tag).toUpperCase(), attributes: {}, style: {}, onload: null, onerror: null,
      setAttribute(name, value) { this.attributes[name] = String(value) },
      get src() { return this.attributes.src ?? '' },
      set src(value) { this.attributes.src = String(value) },
      getAttribute(name) { return this.attributes[name] ?? null },
    }
    createdImages.push(el)
    return el
  },
}

const server = await createServer({
  configLoader: 'runner', server: { middlewareMode: true, hmr: false, ws: false },
  optimizeDeps: { noDiscovery: true, entries: [] }, appType: 'custom', logLevel: 'error', mode: 'test',
  resolve: { alias: [{ find: /^leaflet$/, replacement: fileURLToPath(new URL('./fixtures/starcloudLeafletStub.js', import.meta.url)) }, { find: 'leaflet/dist/leaflet.css', replacement: fileURLToPath(new URL('./fixtures/starcloudLeafletStub.js', import.meta.url)) }] },
})
test.after(async () => { await server.close() })
const { starcloudTileLayer, setStarcloudObjectUrlImpl } = await server.ssrLoadModule('/src/utils/starcloudTiles.js')
const { point } = await server.ssrLoadModule('/tests/fixtures/starcloudLeafletStub.js')

const tick = () => new Promise((resolve) => setImmediate(resolve))

test('星图瓦片用 fetch + createTile 带 X-Session-Id，URL 不含会话 id', async () => {
  const calls = []
  const created = []
  setStarcloudObjectUrlImpl({ createObjectURL: (blob) => { const url = `blob:tile-${created.length}`; created.push({ url, type: blob.type }); return url }, revokeObjectURL: (url) => revocations.push(url) })
  const revocations = []
  const layer = starcloudTileLayer({
    sessionId: () => 'sid-secret-123',
    fetchImage: async (url, init) => { calls.push({ url, init }); return new Response(new Blob(['webp'], { type: 'image/webp' }), { status: 200, headers: { 'content-type': 'image/webp' } }) },
  })
  const results = []
  const img = layer.createTile({ z: 15, x: 26000, y: 14000 }, (err) => results.push(err))
  assert.ok(img.__wqTile, 'createTile 应返回 img 并挂状态')
  assert.equal(img.getAttribute('src'), 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7')
  await tick(); await tick(); await tick()
  assert.equal(calls.length, 1)
  assert.equal(calls[0].url, '/api/maps/starcloud/15/26000/14000')
  assert.ok(!calls[0].url.includes('sid-secret-123'), '会话 id 不得出现在 URL')
  assert.equal(calls[0].init.headers['X-Session-Id'], 'sid-secret-123')
  assert.equal(calls[0].init.credentials, 'same-origin')
  assert.equal(calls[0].init.cache, 'no-store')
  assert.equal(calls[0].init.method, 'GET')
  // img.src 是对象 URL，不含会话 id
  assert.ok(String(img.src).startsWith('blob:tile-'))
  assert.ok(!String(img.src).includes('sid-secret-123'))
  img.onload()
  assert.deepEqual(results, [null])
})

test('没有会话 id 时不发匿名请求，交给 tileerror', async () => {
  let calls = 0
  const layer = starcloudTileLayer({ sessionId: () => '', fetchImage: async () => { calls++; throw new Error('不应请求') } })
  const errors = []
  layer.createTile({ z: 1, x: 0, y: 0 }, (err) => errors.push(err))
  await tick()
  assert.equal(calls, 0)
  assert.equal(errors.length, 1)
  assert.match(errors[0].message, /会话/)
})

test('非 2xx 不写字面量密钥/会话 id，提示可读原因', async () => {
  const bodies = [
    { status: 503, statusText: 'Service Unavailable', body: JSON.stringify({ detail: '未配置星图影像 Token，请在后端配置 CLOUD_TOKEN。' }) },
    { status: 502, statusText: 'Bad Gateway', body: JSON.stringify({ detail: '星图影像服务返回 HTTP 401，请检查权限、额度或切换底图。' }) },
    { status: 403, statusText: 'Forbidden', body: 'https://tiles1.geovisearth.com/x?token=SECRET_TOKEN' },
  ]
  for (const item of bodies) {
    const layer = starcloudTileLayer({
      sessionId: () => 'sid-should-not-leak',
      fetchImage: async () => new Response(item.body, { status: item.status, headers: { 'content-type': 'application/json' } }),
    })
    const errors = []
    layer.createTile({ z: 2, x: 1, y: 1 }, (err) => errors.push(err))
    await tick(); await tick(); await tick()
    assert.equal(errors.length, 1)
    assert.ok(errors[0] instanceof Error)
    assert.ok(!String(errors[0].message).includes('SECRET_TOKEN'))
    assert.ok(!String(errors[0].message).includes('sid-should-not-leak'))
  }
})

test('换密钥 reloadTiles 中止旧请求、释放对象 URL，迟到的旧响应不完成瓦片', async () => {
  let revocations = []
  let made = 0
  setStarcloudObjectUrlImpl({ createObjectURL: () => `blob:gen-${++made}`, revokeObjectURL: (u) => revocations.push(u) })
  const signals = []
  const headersSeen = []
  let release
  const layer = starcloudTileLayer({
    sessionId: () => 'session-one',
    fetchImage: (url, init) => {
      signals.push(init.signal)
      headersSeen.push(init.headers['X-Session-Id'])
      if (signals.length === 1) return new Promise((resolve) => { release = resolve })
      return Promise.resolve(new Response(new Blob(['x'], { type: 'image/webp' }), { status: 200, headers: { 'content-type': 'image/webp' } }))
    },
  })
  // 构造图层内部状态（与 Leaflet GridLayer 结构一致）
  let updated = 0
  layer._map = { getZoom: () => 15 }
  layer._container = { innerHTML: 'old' }
  layer._tiles = {}
  layer._update = () => { updated++ }
  layer._resetGrid = () => {}
  const done1 = []
  const tile1 = layer.createTile({ z: 15, x: 1, y: 1 }, (err) => done1.push(err))
  layer._tiles['15:1:1'] = { el: tile1, coords: { z: 15, x: 1, y: 1 } }
  await tick()
  const firstSignal = signals[0]
  assert.equal(firstSignal.aborted, false)
  // 换密钥：中止旧请求并重新请求
  layer.reloadTiles()
  assert.equal(firstSignal.aborted, true, '旧在途请求被中止')
  assert.equal(updated, 1)
  assert.equal(layer._container.innerHTML, '')
  // 旧请求迟到返回（resolve）——不得 done 成功、不得留下对象 URL
  release(new Response(new Blob(['late'], { type: 'image/webp' }), { status: 200, headers: { 'content-type': 'image/webp' } }))
  await tick(); await tick(); await tick()
  assert.equal(done1.length, 0, '被作废的瓦片迟到响应不调用 done')
  assert.equal(made, 0, '旧响应不生成对象 URL')
  // 新瓦片用当前会话 id
  const done2 = []
  const tile2 = layer.createTile({ z: 15, x: 1, y: 1 }, (err) => done2.push(err))
  await tick(); await tick(); await tick()
  assert.equal(headersSeen.length, 2)
  assert.equal(headersSeen[1], 'session-one')
  assert.equal(String(tile2.src), 'blob:gen-1')
  tile2.onload()
  assert.deepEqual(done2, [null])
  // 卸载：释放对象 URL
  layer._tiles = { '15:1:1': { el: tile2 } }
  layer.onRemove(layer._map)
  assert.deepEqual(revocations, ['blob:gen-1'])
})

test('换密钥后会话 id 读取最新值（同实例内第二次 reload 使用新 id）', async () => {
  let sid = 'session-one'
  const seen = []
  const layer = starcloudTileLayer({
    sessionId: () => sid,
    fetchImage: async (url, init) => { seen.push(init.headers['X-Session-Id']); return new Response(new Blob(['x'], { type: 'image/webp' }), { status: 200, headers: { 'content-type': 'image/webp' } }) },
  })
  layer._map = { getZoom: () => 15 }; layer._container = { innerHTML: '' }; layer._tiles = {}; layer._update = () => {}; layer._resetGrid = () => {}
  layer.createTile({ z: 1, x: 0, y: 0 }, () => {})
  await tick(); await tick()
  sid = 'session-two'
  layer.createTile({ z: 1, x: 1, y: 0 }, () => {})
  await tick(); await tick()
  assert.deepEqual(seen, ['session-one', 'session-two'])
})
