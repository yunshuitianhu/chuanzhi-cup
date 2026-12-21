/**
 * 外部服务密钥状态：区分未配置、会话/服务器来源、已填写未验证、已验证（测试成功/失败）。
 *
 * 配置存在只说明 .env / 当前网页会话里填了值，不代表本进程成功调用过外部服务；
 * 实际成功/失败以每次请求的结果为准。notice/source/verified 来自 /api/config 的 key_state。
 */
export const KEY_ROWS = [
  { name: 'DeepSeek', key: 'deepseek', env: 'DEEPSEEK_API_KEY', required: true, purpose: 'AI 问答与报告解释',
    applyUrl: 'https://platform.deepseek.com/api_keys', applyLabel: '申请 DeepSeek API Key' },
  { name: '高德地图', key: 'amap', env: 'AMAP_KEY', required: false, purpose: '街道底图与周边检索',
    applyUrl: 'https://lbs.amap.com/dev/key/app', applyLabel: '申请高德 Web服务 Key' },
  { name: '星图地球', key: 'starcloud', env: 'CLOUD_TOKEN', required: false, purpose: '卫星影像瓦片',
    applyUrl: 'https://www.geovisearth.com/mycenter/myApply', applyLabel: '申请星图地球 Token' },
]
export const KEY_PROVIDERS = KEY_ROWS.map((row) => row.key)
export const KEY_APPLY_URLS = Object.fromEntries(KEY_ROWS.map((row) => [row.key, row.applyUrl]))
/** 会话密钥长度范围（与后端一致：8—2048 位可见 ASCII，不含空格）。 */
export const MIN_KEY_LENGTH = 8
export const MAX_KEY_LENGTH = 2048

/** @param {unknown} value */
export function isKeyProvider(value) {
  return typeof value === 'string' && KEY_PROVIDERS.includes(value)
}

/** @param {unknown} value @returns {string} */
export function cleanKeyValue(value) {
  return typeof value === 'string' ? value.trim() : ''
}

/** 与后端一致：只接受可见 ASCII（! — ~，不含空格），长度 8—2048。 @param {unknown} value @returns {boolean} */
export function validKeyValue(value) {
  const text = cleanKeyValue(value)
  return text.length >= MIN_KEY_LENGTH && text.length <= MAX_KEY_LENGTH && /^[!-~]+$/.test(text)
}

/**
 * @param {Record<string,boolean>} [keys]
 * @param {Record<string,{configured?:boolean,verified?:boolean,notice?:string,source?:string}>} [keyState]
 */
export function keyRows(keys = {}, keyState = {}) {
  return KEY_ROWS.map((row) => {
    const state = keyState[row.key] || {}
    const ok = !!keys[row.key]
    const source = ok ? (state.source === 'session' || state.source === 'server' ? state.source : 'server') : 'none'
    return {
      ...row,
      ok,
      source,
      verified: ok && state.verified === true,
      notice: typeof state.notice === 'string' ? state.notice : '',
    }
  })
}

/**
 * @param {{ok:boolean,verified?:boolean,source?:string,required?:boolean}} row
 */
export function keyTag(row) {
  if (!row.ok) return row.required ? '未配置（AI功能需要）' : '未配置（可选）'
  const by = row.source === 'session' ? '仅本次网页会话（刷新仍有效，服务重启需重填）' : '服务器默认'
  return (row.verified ? '已验证' : '已填写（未验证）') + ' · ' + by
}

/** 测试结果只从响应里的 verified/notice 读出，不推断成功。 @param {{ok?:boolean,verified?:boolean,notice?:string}|null} [row] */
export function testResultText(row) {
  if (!row?.ok) return ''
  if (row.verified) return row.notice || '连接测试成功。'
  return row.notice || '已填写但尚未测试；测试会实际请求外部服务，可能消耗额度。'
}
