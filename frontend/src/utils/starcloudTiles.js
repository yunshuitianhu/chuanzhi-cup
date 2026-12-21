/**
 * 星图地球卫星影像瓦片（同源 /api/maps/starcloud/{z}/{x}/{y}，后端使用会话密钥）。
 *
 * 安全要求：瓦片请求必须携带 `X-Session-Id`，否则后端无法定位当前会话的密钥，
 * 或会按无密钥返回 503。Leaflet 默认的 `L.tileLayer(url)` 只能把模板里的内容放进 URL，
 * 会把会话 id 写进 URL（地址栏/日志/Referer 可见），所以这里自定义 `createTile`：
 *  - 不继承 L.TileLayer 的 URL 模板（不调用 getTileUrl / 不读取 options 里的任何地址模板）；
 *  - 用 `fetch(url, { headers: { 'X-Session-Id': sid }, credentials: 'same-origin', cache: 'no-store' })`
 *    取回字节，再转成对象 URL 赋给 `<img>`；`src` 永远不含会话 id；
 *  - 换密钥/恢复连接后调用 `reloadTiles()`：中止在途请求、作废旧代次的迟到响应、
 *    释放已解码瓦片的对象 URL，并按当前会话重新请求（旧的失败瓦片不会阻止重试）；
 *  - 卸载或瓦片离开视口时中止请求并释放对象 URL。
 */
import L from 'leaflet'

const EMPTY_GIF = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7'

/** 瓦片对象 URL 的释放表（弱引用到 img 元素；释放后即使元素残留也不会二次释放）。 */
const tileUrls = new WeakMap()

function releaseTile(el) {
  const state = el && el.__wqTile
  if (!state) return
  state.cancelled = true
  try { state.controller?.abort() } catch { /* 已结束 */ }
  const url = tileUrls.get(el)
  if (url) {
    tileUrls.delete(el)
    try { revokeObjectURL(url) } catch { /* 已释放 */ }
  }
  state.objectUrl = ''
}

// 可替换用于测试（无 DOM 环境）。
let createObjectURL = (blob) => URL.createObjectURL(blob)
let revokeObjectURL = (url) => URL.revokeObjectURL(url)
/** @param {{createObjectURL?: (blob: Blob) => string, revokeObjectURL?: (url: string) => void}} [impl] */
export function setStarcloudObjectUrlImpl(impl = {}) {
  createObjectURL = impl.createObjectURL || ((blob) => URL.createObjectURL(blob))
  revokeObjectURL = impl.revokeObjectURL || ((url) => URL.revokeObjectURL(url))
}

/**
 * @param {{
 *   sessionId?: () => string,
 *   fetchImage?: (url: string, init: RequestInit) => Promise<Response>,
 *   maxZoom?: number,
 *   attribution?: string,
 * }} [options]
 * @returns {import('leaflet').TileLayer}
 */
export function starcloudTileLayer(options = {}) {
  const sessionId = options.sessionId || (() => '')
  const fetchImage = options.fetchImage || ((url, init) => fetch(url, init))
  const maxZoom = options.maxZoom ?? 18
  const attribution = options.attribution ?? '&copy; <a href="https://www.geovisearth.com/">星图地球</a>'
  const TileLayer = L.TileLayer.extend({
    options: {
      maxZoom,
      minZoom: 0,
      attribution,
      tileSize: 256,
      keepBuffer: 1,
    },
    /** 只拼同源路径；会话 id 只进入请求头，绝不进入 URL。 */
    getTileUrl(coords) {
      return `/api/maps/starcloud/${coords.z}/${coords.x}/${coords.y}`
    },
    createTile(coords, done) {
      const img = document.createElement('img')
      img.alt = ''
      img.decoding = 'async'
      img.draggable = false
      img.src = EMPTY_GIF
      const controller = new AbortController()
      const state = { controller, cancelled: false, objectUrl: '', epoch: this._epoch || 0 }
      img.__wqTile = state
      const sid = String(sessionId() || '')
      if (!sid) {
        // 没有会话 id：不发出匿名/无头请求，交给 tileerror 路径（界面提示需先连接/刷新）。
        state.cancelled = true
        queueMicrotask(() => done(new Error('缺少会话 ID，未请求星图瓦片')))
        return img
      }
      const url = this.getTileUrl(coords)
      Promise.resolve()
        .then(() => fetchImage(url, {
          method: 'GET',
          headers: { 'X-Session-Id': sid },
          credentials: 'same-origin',
          cache: 'no-store',
          signal: controller.signal,
        }))
        .then(async (response) => {
          if (state.cancelled) throw new Error('cancelled')
          if (!response) throw new Error('星图影像服务无响应')
          const type = String(response.headers?.get?.('content-type') || '')
          if (response.status === 403) throw new Error('无权访问星图影像（可能受来源限制或额度不足）')
          if (!response.ok) {
            let detail = `星图影像服务返回 HTTP ${response.status}`
            // 后端/代理错误体可能带可读 detail：只取纯文本说明，不读取、不展示任何密钥或会话 id。
            try {
              const text = await response.text()
              const parsed = JSON.parse(text)
              if (typeof parsed?.detail === 'string' && parsed.detail.length <= 120 && !/[A-Za-z0-9_-]{16,}/.test(parsed.detail)) detail = parsed.detail
            } catch { /* 保留通用文案 */ }
            throw new Error(detail)
          }
          const blob = await response.blob()
          if (state.cancelled) throw new Error('cancelled')
          if (!(String(blob.type || '').startsWith('image/') || /^image\//i.test(type))) throw new Error('星图未返回有效影像')
          const objectUrl = createObjectURL(blob)
          tileUrls.set(img, objectUrl)
          state.objectUrl = objectUrl
          return objectUrl
        })
        .then((objectUrl) => {
          if (state.cancelled || controller.signal.aborted) return
          img.onload = () => { img.onload = img.onerror = null; done(null, img) }
          img.onerror = () => { img.onload = img.onerror = null; done(new Error('星图影像瓦片解码失败')) }
          img.src = objectUrl
        })
        .catch((error) => {
          if (state.cancelled || controller.signal.aborted) return
          done(error instanceof Error ? error : new Error('星图影像加载失败'))
        })
      return img
    },
    /** 换密钥/重新连接后：先中止并作废旧瓦片与对象 URL，再按当前会话重新加载（含之前失败的瓦片）。 */
    reloadTiles() {
      const map = this._map
      if (!map) return this
      this._epoch = (this._epoch || 0) + 1
      const tiles = this._tiles || {}
      for (const key of Object.keys(tiles)) {
        const el = tiles[key]?.el
        if (el) releaseTile(el)
      }
      this._tiles = {}
      if (this._container) this._container.innerHTML = ''
      this._tileZoom = undefined
      if (this._loading) this._loading = false
      if (typeof this._resetGrid === 'function') this._resetGrid()
      if (typeof this._update === 'function') this._update(map.getZoom())
      return this
    },
  })
  const layer = new TileLayer()
  const originalOnRemove = layer.onRemove.bind(layer)
  layer.onRemove = function onRemove(map) {
    layer._epoch = (layer._epoch || 0) + 1
    const tiles = layer._tiles || {}
    for (const key of Object.keys(tiles)) {
      const el = tiles[key]?.el
      if (el) releaseTile(el)
    }
    layer._tiles = {}
    originalOnRemove(map)
  }
  return layer
}
