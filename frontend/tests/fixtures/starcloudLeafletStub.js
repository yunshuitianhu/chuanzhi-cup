// 只用于无 DOM 的瓦片请求头/生命周期检查；不模拟浏览器视觉结果。
class Layer {
  constructor() { this.options = {} }
  onRemove() {}
  static extend(properties) {
    class Custom extends Layer {}
    Object.assign(Custom.prototype, properties)
    return Custom
  }
}
export const point = (x, y) => ({ x, y })
const leaflet = {
  Layer,
  // 自定义 createTile 继承 L.TileLayer（只取类，不发 URL 模板请求）
  TileLayer: class TileLayer extends Layer { onRemove() {} },
  point,
  latLngBounds: (a, b) => [a, b],
  // 自定义 createTile 的图层只需要 Layer.extend 与实例创建；URL 模板 tileLayer 会给测试抓出违规调用。
  tileLayer() { throw new Error('星图瓦片不得使用 L.tileLayer 的 URL 模板（会把会话 id 写进 URL）') },
}
export default leaflet
export { leaflet as L }
