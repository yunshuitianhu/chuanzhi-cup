/** @typedef {import('../types/contracts').JsonObject} JsonObject */
/** @typedef {{method?:string, body?:unknown, isForm?:boolean, binary?:boolean, signal?:AbortSignal, coordinate?:boolean}} RequestOptions */
/**
 * 后端 API 客户端。
 *
 * 会话：后端按 X-Session-Id 区分会话（对应原 Streamlit 的 session_state）。
 * 首次请求不带该头，后端会新建并返回 session_id，之后每个请求都带上。
 */
const BASE = '/api'

let sessionId = localStorage.getItem('wq_session_id') || ''

export function getSessionId() {
  return sessionId
}

export function clearSession() {
  sessionId = ''
  localStorage.removeItem('wq_session_id')
}

/**
 * SSE 请求（Agent 对话）用的请求头。
 *
 * ⚠️ **必须带上 `X-Session-Id`**。SSE 无法用下面的 `request()` 包装器
 * （它要读流式 body），只能自己发 fetch —— 但会话头不能省。
 *
 * 少了它后端会**新建一个空会话**：Agent 的工具全部报"数据未加载"，
 * 而侧栏/顶栏（走 `request()`，带了头）却正常显示"1805 条"。
 * **界面自相矛盾，且接口全部返回 200，极难发现。** 这个坑实际发生过。
 */
export function sseHeaders() {
  /** @type {Record<string,string>} */
  const headers = { 'Content-Type': 'application/json' }
  if (sessionId) headers['X-Session-Id'] = sessionId
  return headers
}

/**
 * 从 SSE 响应里回收后端回传的会话 id。
 *
 * 首次请求没带 id 时后端会新建，并把新 id 放在响应头里 —— 必须接住，
 * 否则后续请求仍会各自新建会话。`request()` 里也有同样一段逻辑。
 */
/** @param {Response} res */
export function adoptSessionFrom(res) {
  const sid = res.headers.get('X-Session-Id')
  if (sid && sid !== sessionId) {
    sessionId = sid
    localStorage.setItem('wq_session_id', sid)
  }
}

class ApiError extends Error {
  /** @param {string} message @param {number} status @param {unknown} payload */
  constructor(message, status, payload) {
    super(message)
    this.status = status
    this.payload = payload
  }
}

/** @param {string} path @param {RequestOptions} options @returns {Promise<unknown>} */
async function readResponse(path, { method = 'GET', body, isForm = false, binary = false, signal } = {}) {
  /** @type {Record<string,string>} */
  const headers = {}
  if (sessionId) headers['X-Session-Id'] = sessionId
  if (!isForm && body !== undefined) headers['Content-Type'] = 'application/json'

  const res = await fetch(BASE + path, {
    method,
    signal,
    headers,
    body: isForm ? /** @type {FormData} */ (body) : (body !== undefined ? JSON.stringify(body) : undefined),
  })

  // 后端在每次响应里回传当前会话 id
  const sid = res.headers.get('X-Session-Id')
  if (sid && sid !== sessionId) {
    sessionId = sid
    localStorage.setItem('wq_session_id', sid)
  }

  if (binary && res.ok) return res.blob()

  /** @type {unknown} */
  let payload = null
  const text = await res.text()
  if (text) {
    try { payload = JSON.parse(text) } catch { payload = text }
  }

  if (!res.ok) {
    // FastAPI 的错误体是 {detail: ...}，尽量把可读信息透出去
    const detail = isRecord(payload) ? payload.detail : undefined
    const msg = Array.isArray(detail)
      ? detail.map((item) => {
        const x=isRecord(item)?item:{}
        const loc=Array.isArray(x.loc)?x.loc:[]
        return `${loc.filter((v) => v !== 'body').join('.')}：${x.msg || '参数无效'}`
      }).join('；')
      : detail || (typeof payload === 'string' ? payload : `HTTP ${res.status}`)
    throw new ApiError(String(msg), res.status, payload)
  }
  return payload
}

/** JSON仅在此边界断言契约；静态类型不替代服务端验证，SSE另有运行时检查。 */
/** @template [T=JsonObject] @param {string} path @param {RequestOptions} [options] @returns {Promise<T>} */
async function request(path, options) {
  return /** @type {T} */ (await readResponse(path, options))
}
/** @param {string} path @param {RequestOptions} options @returns {Promise<Blob>} */
async function requestBlob(path, options) {
  return /** @type {Blob} */ (await readResponse(path, {...options,binary:true}))
}
/** @param {unknown} value @returns {value is Record<string,unknown>} */
function isRecord(value) { return value !== null && typeof value === 'object' && !Array.isArray(value) }
/** @param {unknown} error @returns {string} */
export function errorMessage(error) {
  if (error instanceof Error) return error.message
  if (isRecord(error) && typeof error.message === 'string') return error.message
  return String(error)
}

// 同一会话的只读快照、配准与播放器共用后端 operation_lock。来源回跳页会同时
// 加载来源卡、配准与回放；对这类只读 GET 用前端读槽串行化（空闲时同步发起，
// 不改变单请求时序），避免同页并发互相触发 409。对其他来源的短暂占用只对
// 明确的临时忙错误做有界重试；真实过期、持续忙与其他错误原样抛出。
let readActive = false
/** @type {Array<() => void>} */
const readWaiters = []
/** @template T @param {() => Promise<T>} task @returns {Promise<T>} */
async function withReadSlot(task) {
  if (readActive) {
    /** @type {Promise<void>} */
    const waiting = new Promise(resolve => readWaiters.push(resolve))
    await waiting
  } else readActive = true
  try { return await task() } finally {
    const next = readWaiters.shift()
    if (next) next()
    else readActive = false
  }
}
/** 写操作只排队等待在途/排队的协调读取结束，不自动重试写请求。 */
/** @template T @param {() => Promise<T>} task @param {AbortSignal} [signal] @param {() => void} [onWaiting] @returns {Promise<T>} */
async function coordinatedWrite(task, signal, onWaiting) {
  signal?.throwIfAborted()
  if (readActive) onWaiting?.()
  return withReadSlot(async () => {
    signal?.throwIfAborted()
    return await task()
  })
}
/** @param {unknown} error @returns {boolean} */
function isTemporarySessionBusy(error) {
  return error instanceof ApiError && error.status === 409 && isRecord(error.payload)
    && error.payload.detail === '当前会话正在处理任务，请完成后再重试'
}
/** @template [T=JsonObject] @param {string} path @param {RequestOptions} [options] @returns {Promise<T>} */
async function consistentRead(path, options={}) {
  for(let attempt=0;;attempt++) {
    options.signal?.throwIfAborted()
    try {
      const read = async () => {
        options.signal?.throwIfAborted()
        return await request(path, options)
      }
      return /** @type {T} */ (await (options.coordinate ? withReadSlot(read) : read()))
    } catch(error) {
      if(!isTemporarySessionBusy(error) || attempt>=2 || options.signal?.aborted)throw error
      await new Promise(resolve=>setTimeout(resolve,attempt===0?150:450))
    }
  }
}

export const api = {
  /** @param {Record<string,string>} [params] */
  dataQuality: (params = {}) => consistentRead('/analysis/quality?' + new URLSearchParams(params)),
  /** @param {import('../types/contracts').QualityConfig} body */
  updateQualityConfig: (body) => request('/analysis/quality-config', { method:'POST', body }),
  /** @returns {Promise<import('../types/contracts').ProjectState>} */
  projects: () => consistentRead('/projects', {coordinate:true}),
  /** @param {import('../types/contracts').CreateProjectRequest} payload @returns {Promise<import('../types/contracts').ProjectState>} */
  createProject: (payload) => request('/projects', { method:'POST', body:payload }),
  /** @param {import('../types/contracts').SaveProjectRequest} payload @returns {Promise<import('../types/contracts').ProjectState>} */
  saveProject: (payload) => request('/projects/save', { method:'POST', body:payload }),
  /** @param {string} id @param {Partial<import('../types/contracts').RiverForm>|null} riverForm @returns {Promise<import('../types/contracts').ProjectState>} */
  openProject: (id, riverForm) => request(`/projects/${id}/open`, { method:'POST', body:{river_form:riverForm} }),
  /** @param {string} id @param {Partial<import('../types/contracts').RiverForm>|null} riverForm */
  exportProject: (id, riverForm) => requestBlob(`/projects/${id}/export`, { method:'POST', body:{river_form:riverForm}, binary:true }),
  /** @param {File} file @param {Partial<import('../types/contracts').RiverForm>|null} riverForm @returns {Promise<import('../types/contracts').ProjectState>} */
  importProject: (file, riverForm) => {
    const fd = new FormData()
    fd.append('file', file)
    fd.append('river_form', JSON.stringify(riverForm))
    return request('/projects/import', { method:'POST', body:fd, isForm:true })
  },
  /** @param {AbortSignal} [signal] */
  health: (signal) => request('/health', { signal }),
  /** @returns {Promise<import('../types/contracts').AgentRun>} */
  agentRun: () => request('/agent/run', { signal:AbortSignal.timeout(10000) }),
  /** @param {string} id @returns {Promise<import('../types/contracts').ActiveRun>} */
  stopAgentRun: (id) => request(`/agent/runs/${encodeURIComponent(id)}/stop`, { method:'POST', signal:AbortSignal.timeout(10000) }),
  /** @returns {Promise<{threads:import('../types/contracts').SideThread[],run:import('../types/contracts').SideRun}>} */
  sideThreads: () => request('/side/threads'),
  /** @param {string} context_id @returns {Promise<import('../types/contracts').SideThread>} */
  createSideThread: context_id => request('/side/threads',{method:'POST',body:{context_id}}),
  /** @param {string} id @returns {Promise<import('../types/contracts').SideRun>} */
  stopSideRun: id => request('/side/runs/'+encodeURIComponent(id)+'/stop',{method:'POST'}),
  /** @returns {Promise<import('../types/contracts').ChatHistory>} */
  chatHistory: () => consistentRead('/agent/history', {coordinate:true}),
  /** @param {import('../types/contracts').QuestionContextRequest} body @returns {Promise<import('../types/contracts').QuestionContext>} */
  createQuestionContext: (body) => request('/agent/context',{method:'POST',body}),
  /** @param {string} id @returns {Promise<import('../types/contracts').QuestionContext>} */
  questionContext: (id) => consistentRead('/agent/context/'+encodeURIComponent(id), {coordinate:true}),
  /** @param {string} id */
  reportEvidence: (id) => consistentRead(`/agent/evidence/${encodeURIComponent(id)}`),
  /** @param {string} id @param {string} fact @param {number} [offset] */
  evidenceRows: (id, fact, offset=0) => consistentRead(`/agent/evidence/${encodeURIComponent(id)}/facts/${encodeURIComponent(fact)}/rows?offset=${offset}&limit=20`),
  /** @param {string} id @param {number} position */
  evidenceRecord: (id, position) => consistentRead(`/agent/evidence/${encodeURIComponent(id)}/records/${position}`),
  /** @param {string} id @param {string} tool */
  evidenceTool: (id, tool) => consistentRead(`/agent/evidence/${encodeURIComponent(id)}/tools/${encodeURIComponent(tool)}`),
  /** @param {string} id @returns {Promise<import('../types/analysisCards').AnalysisCardsResponse>} */
  analysisCards: id => consistentRead(`/agent/evidence/${encodeURIComponent(id)}/cards`),
  /** @param {string} id @param {string} card @returns {Promise<import('../types/analysisCards').AnalysisCardPreviewResponse>} */
  previewAnalysisCard: (id,card) => request(`/agent/evidence/${encodeURIComponent(id)}/cards/${encodeURIComponent(card)}/preview`,{method:'POST'}),
  /** @param {string} id @param {string} card @param {import('../types/analysisCards').AnalysisCardConfirmRequest} body @returns {Promise<import('../types/analysisCards').AnalysisCardConfirmResponse>} */
  confirmAnalysisCard: (id,card,body) => request(`/agent/evidence/${encodeURIComponent(id)}/cards/${encodeURIComponent(card)}/confirm`,{method:'POST',body}),
  /** @returns {Promise<{scope_id:string,revision:number,items:import('../types/contracts').JsonObject[]}>} */
  investigations: () => consistentRead('/investigations'),
  /** @param {JsonObject} body @returns {Promise<import('../types/contracts').InvestigationResult>} */
  createInvestigation: (body) => request('/investigations',{method:'POST',body}),
  /** @param {string} id @param {JsonObject} body @returns {Promise<import('../types/contracts').InvestigationResult>} */
  updateInvestigation: (id,body) => request(`/investigations/${encodeURIComponent(id)}`,{method:'PUT',body}),
  /** @returns {Promise<import('../types/contracts').Config>} */
  config: () => request('/config'),
  /** 会话密钥：save 才带 value（仅发送一次，不进入本地存储/URL）；test 测试已保存的配置；clear 恢复服务器默认。 @param {import('../types/contracts').KeyActionRequest} body @returns {Promise<import('../types/contracts').Config>} */
  configKey: (body) => request('/config/keys', { method: 'POST', body }),
  /** @param {import('../types/contracts').WaterClass} val @returns {Promise<{ok:boolean,error?:string,analysis_reset?:boolean,target_water_class?:import('../types/contracts').WaterClass}>} */
  setTargetClass: (val) => request('/config/target-class', { method: 'POST', body: { target_water_class: val } }),

  /** @returns {Promise<import('../types/contracts').DataStatus>} */
  status: () => consistentRead('/data/status', {coordinate:true}),
  /** @param {number} [limit] @returns {Promise<import('../types/contracts').Preview>} */
  preview: (limit = 50) => consistentRead(`/data/preview?limit=${limit}`),
  /** @param {File} file @returns {Promise<import('../types/contracts').MediaAsset>} */
  uploadMedia: (file) => {
    const fd = new FormData()
    fd.append('file', file)
    return request('/media', { method: 'POST', body: fd, isForm: true })
  },
  /** @param {string} id @returns {Promise<Blob>} */
  mediaBlob: (id) => requestBlob(`/media/${encodeURIComponent(id)}`, {}),
  /** @param {string} id */
  deleteMedia: (id) => request(`/media/${encodeURIComponent(id)}`, { method:'DELETE' }),
  /** @returns {Promise<import('../types/contracts').SampleList>} */
  samples: () => request('/data/samples'),
  /** @param {string} id @param {import('../types/contracts').SampleLoadRequest} body @returns {Promise<import('../types/contracts').SampleLoadResponse>} */
  loadSample: (id, body) => request(`/data/samples/${encodeURIComponent(id)}/load`, { method:'POST', body }),
  /** @param {File} file */
  uploadData: (file) => {
    const fd = new FormData()
    fd.append('file', file)
    return request('/data/upload', { method: 'POST', body: fd, isForm: true })
  },
  /** @param {File} file @param {number} [interval] */
  uploadVideo: (file, interval = 5) => {
    const fd = new FormData()
    fd.append('file', file)
    return request(`/data/video?interval=${interval}`, { method: 'POST', body: fd, isForm: true })
  },

  summary: () => consistentRead('/analysis/summary'),
  /** @returns {Promise<import('../types/contracts').AnalysisResults>} */
  analysisResults: () => consistentRead('/analysis/results', {coordinate:true}),
  /** @returns {Promise<import('../types/contracts').BlackSpots>} */
  blackSpots: () => request('/analysis/black-spots', { method: 'POST' }),
  /** @param {import('../types/contracts').CrossValidationRequest} [payload] */
  crossValidate: (payload) => request('/analysis/cross-validate', { method: 'POST', body: payload || {} }),
  /** @returns {Promise<import('../types/contracts').VideoQualityResponse>} */
  videoQuality: (offset = 0) => request(`/video/quality?offset=${offset}&limit=20`),
  /** @param {number} id @param {string} revision @param {AbortSignal} [signal] @returns {Promise<import('../types/contracts').VideoFrameResponse>} */
  videoFrame: (id, revision, signal) => request(`/video/frames/${id}?expected_revision=${encodeURIComponent(revision)}`, {signal}),
  /** @param {Record<string,unknown>} payload @param {AbortSignal} [signal] */
  visionObserve: (payload, signal) => request('/vision/observe', { method:'POST', body:payload, signal }),
  /** @param {import('../types/contracts').VideoSettingsChange} payload */
  saveVideoSettings: (payload) => request('/video/settings', { method:'PUT', body:payload }),
  /** @param {number} id @param {import('../types/contracts').JsonObject} payload */
  saveVideoFrame: (id, payload) => request(`/video/frames/${id}`, { method:'PUT', body:payload }),
  comprehensive: () => request('/analysis/comprehensive'),

  /** @param {AbortSignal} [signal] */
  timeSeries: (signal) => consistentRead('/charts/time-series',{signal}),
  traceMap: () => consistentRead('/charts/trace-map', {coordinate:true}),
  /** @param {Record<string,string>} params @param {AbortSignal} [signal] */
  amapStaticMap: (params, signal) => requestBlob(`/maps/amap-static?${new URLSearchParams(params)}`, { binary:true, signal }),
  crossValidationChart: () => consistentRead('/charts/cross-validation', {coordinate:true}),

  // ---- 国控站点 ----
  provinces: () => request('/stations/provinces'),
  /** @param {{province?:string,keyword?:string,live?:boolean}} [params] */
  queryStations: ({ province = '', keyword = '', live = true } = {}) =>
    request(`/stations?province=${encodeURIComponent(province)}&keyword=${encodeURIComponent(keyword)}&live=${live}`),

  // ---- 多渠道溯源 ----
  /** @param {JsonObject} [payload] */
  multiSource: (payload) => request('/trace/multi-source', { method: 'POST', body: payload || {} }),
  /** @param {number} lat @param {number} lon */
  reverseGeocode: (lat, lon) => request(`/trace/reverse-geocode?lat=${lat}&lon=${lon}`),
  /** 阶段A只读候选预览：不保存、不联网、不触发模型或AI。 */
  /** @param {import('../types/contracts').SourceCandidatesRequest} body @param {AbortSignal} [signal] @returns {Promise<import('../types/contracts').SourceCandidatesResponse>} */
  sourceCandidates: (body, signal) => consistentRead('/trace/source-candidates', { method:'POST', body, signal, coordinate:true }),
  /** 阶段B受控对照计算：排队等待前端协调读取、锁忙不自动重试、无聊天/外部请求。 */
  /** @param {import('../types/contracts').SourceComparisonRequest} body @param {AbortSignal} [signal] @param {() => void} [onWaiting] @returns {Promise<import('../types/contracts').SourceComparisonResponse>} */
  sourceComparison: (body, signal, onWaiting) => coordinatedWrite(
    () => request('/trace/source-comparison', { method:'POST', body, signal }), signal, onWaiting),
  /** 阶段C只读预览/反证分析：排队等待读取，不自动重试、不保存、无AI/联网。 */
  /** @param {import('../types/contracts').SourceRetestRequest} body @param {AbortSignal} [signal] @param {() => void} [onWaiting] @returns {Promise<import('../types/contracts').SourceRetestResponse>} */
  sourceRetest: (body, signal, onWaiting) => coordinatedWrite(
    () => request('/trace/source-retest', { method:'POST', body, signal }), signal, onWaiting),
  /** 阶段C显式确认：新建排查任务（不覆盖原草稿），不自动重试写请求。 */
  /** @param {import('../types/contracts').SourceRetestConfirmRequest} body @param {AbortSignal} [signal] @param {() => void} [onWaiting] @returns {Promise<import('../types/contracts').JsonObject>} */
  confirmSourceRetest: (body, signal, onWaiting) => coordinatedWrite(
    () => request('/trace/source-retest/confirm', { method:'POST', body, signal }), signal, onWaiting),

  // ---- RAG ----
  ragStatus: () => request('/rag/status'),
  /** @param {string} query @param {number} [topK] */
  ragSearch: (query, topK = 5) => request('/rag/search', { method: 'POST', body: { query, top_k: topK } }),

  // ---- 河道模型 ----
  /** @param {string} timezone @param {AbortSignal} [signal] */
  cruiseAudit: (timezone, signal) => consistentRead(`/river/alignment/audit?timezone=${encodeURIComponent(timezone)}`, {signal, coordinate:true}),
  /** @param {AbortSignal} [signal] */
  cruiseAlignment: (signal) => consistentRead('/river/alignment', {signal, coordinate:true}),
  /** @param {Record<string,string>} params @param {AbortSignal} [signal] */
  cruiseReference: (params, signal) => consistentRead('/river/alignment/reference?'+new URLSearchParams(params), {signal, coordinate:true}),
  /** 按当前轨迹航段检查推荐可预览的连续单向片段（只读，不写配置）。 @param {string} timezone @param {AbortSignal} [signal] */
  cruiseSuggestions: (timezone, signal) => consistentRead(`/river/alignment/recommend?timezone=${encodeURIComponent(timezone)}`, {signal, coordinate:true}),
  /** @param {JsonObject} body @param {AbortSignal} [signal] @param {() => void} [onWaiting] */
  setCruiseAlignment: (body, signal, onWaiting) => coordinatedWrite(
    () => request('/river/alignment', {method:'POST',body,signal}), signal, onWaiting),
  /** @param {{alternatives_m:number[], tolerance_mgL:number, revision:number}} body @param {AbortSignal} [signal] */
  /** 与前台读取共用排他队列；等待读取完成，锁忙不自动重试、保留输入。 */
  /** @param {import('../types/contracts').JsonObject} body @param {AbortSignal} [signal] @param {() => void} [onWaiting] */
  compareScenarios: (body, signal, onWaiting) => coordinatedWrite(
    () => request('/river/alignment/compare', {method:'POST',body,signal}), signal, onWaiting),
  riverParams: () => consistentRead('/river/params', {coordinate:true}),
  /** @returns {Promise<Blob>} */
  riverDocument: () => requestBlob('/river/export/document', {}),
  /** @param {import('../types/contracts').RiverInitRequest} [payload] */
  riverInit: (payload) => request('/river/init', { method: 'POST', body: payload || {} }),
  /** @param {import('../types/contracts').HydroRequest} [payload] */
  riverHydro: (payload) => request('/river/hydro', { method: 'POST', body: payload || {} }),
  /** @param {import('../types/contracts').PollutionRequest} [payload] */
  riverPollution: (payload) => request('/river/pollution', { method: 'POST', body: payload || {} }),
  /** @param {AbortSignal} [signal] */
  riverInverseScenarios: (signal) => request('/river/inverse/scenarios', { signal }),
  /** @param {{scenario_id:string, downstream_chainages_m?:number[]}} body @param {AbortSignal} [signal] */
  riverInverse: (body, signal) => request('/river/inverse', { method: 'POST', body, signal }),
  /** @param {number} timeH @param {'ammonia'|'cbod'|'do'} constituent */
  riverProfile: (timeH, constituent) => consistentRead(`/river/profile?time_h=${timeH}&constituent=${constituent}`, {coordinate:true}),
  /** @param {'ammonia'|'cbod'|'do'} [constituent] @param {AbortSignal} [signal] */
  riverPlayback: (constituent = 'ammonia', signal) => consistentRead(`/river/playback?constituent=${encodeURIComponent(constituent)}`, {signal, coordinate:true}),
  /** @param {AbortSignal} [signal] */
  playbackReference: (signal) => consistentRead('/river/playback/reference',{signal, coordinate:true}),
  /** @param {JsonObject} body @param {AbortSignal} [signal] */
  setPlaybackReference: (body,signal) => request('/river/playback/reference',{method:'POST',body,signal}),
}

export { ApiError }
