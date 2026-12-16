/** @typedef {import('../types/contracts').QuestionContext} QuestionContext */
/** @param {unknown} value @returns {value is QuestionContext} */
export function isQuestionContext(value) {
  if (!value || typeof value !== 'object') return false
  const item=/** @type {Record<string,any>} */(value), scope=item.scope
  if(item.kind==='source_review'){
    const selection=item.selection
    if(!selection||typeof selection!=='object'||Array.isArray(selection))return false
    if(!['candidates','comparison','retest'].includes(selection.stage))return false
    if(typeof selection.snapshot_digest!=='string'||!/^[a-f0-9]{64}$/.test(selection.snapshot_digest))return false
  }
  return typeof item.id==='string' && /^[a-f0-9]{32}$/.test(item.id)
    && ['sample','time_range','video_frame','rag_excerpt','text_quote','image_asset','scenario','source_review'].includes(item.kind)
    && typeof item.title==='string' && item.title.length<=1000
    && typeof item.summary==='string' && item.summary.length<=5000
    && typeof item.notice==='string' && item.notice.length<=5000
    && typeof item.source_url==='string'
    && !!item.selection && typeof item.selection==='object' && !Array.isArray(item.selection)
    && !!scope && typeof scope==='object'
    && (scope.project_id===null || typeof scope.project_id==='string')
    && Number.isInteger(scope.analysis_revision) && scope.analysis_revision>=0
    && Number.isInteger(scope.results_revision) && scope.results_revision>=0
    && typeof scope.data_version==='string' && /^[a-f0-9]{64}$/.test(scope.data_version)
    && (item.excerpt===undefined || (typeof item.excerpt==='string' && item.excerpt.length<=10000))
    && (item.excerpt_truncated===undefined || typeof item.excerpt_truncated==='boolean')
}
/** @param {QuestionContext} item @param {Pick<import('../types/contracts').SessionState,'status'|'projectState'>} state */
export function questionContextMatches(item,state) {
  return item.scope.project_id===(state.projectState.current?.id??null)
    && item.scope.analysis_revision===state.status.analysis_revision
    && item.scope.results_revision===(state.status.results_revision??0)
}
/** Rebuild local navigation; imported message metadata never supplies a URL to execute.
 * @param {unknown} item */
export function questionContextLocation(item) {
  if (!isQuestionContext(item)) return null
  if(item.kind==='text_quote') {
    const source=item.selection.source
    if(!source||typeof source!=='object'||Array.isArray(source))return null
    const src=source
    if(src.kind==='page') {
      if(typeof src.path!=='string'||!['/chat','/charts','/river','/tech'].includes(src.path))return null
      const anchor=typeof src.anchor==='string'&&/^[A-Za-z][A-Za-z0-9_:-]{0,99}$/.test(src.anchor)?src.anchor:'main-content'
      return {path:src.path,query:{text_context:item.id},hash:'#'+anchor}
    }
    const mid=typeof src.message_id==='string'?src.message_id:''
    const hid=typeof src.help_id==='string'?src.help_id:''
    const anchor=src.kind==='message'&&/^[a-f0-9]{64}$/.test(mid)?'message-'+mid:src.kind==='help'&&['rag_help','screening_help','model_help','grid_help'].includes(hid)?hid:'text-source-return'
    return {path:src.kind==='message'?'/chat':'/tech',query:{text_context:item.id},hash:'#'+anchor}
  }
  if(item.kind==='image_asset')return {path:'/chat',query:{context_id:item.id},hash:'#image-asset'}
  if(item.kind==='scenario')return {path:'/river',query:{context_id:item.id},hash:'#river-pollution'}
  if(item.kind==='source_review'){
    const stage=/** @type {Record<string,unknown>} */(item.selection).stage
    const hash=stage==='candidates'?'#source-candidates':stage==='comparison'?'#source-comparison':'#source-retest'
    return {path:'/simple',query:{context_id:item.id},hash}
  }
  const hashes={sample:'#trace-map',time_range:'#time-series',video_frame:'#video-quality',rag_excerpt:'#rag-search'}
  return {path:item.kind==='rag_excerpt'?'/tech':'/charts',query:{context_id:item.id},hash:hashes[item.kind]}
}
/** @param {import('../types/contracts').QuestionContextKind} kind */
export function contextQuestion(kind) {
  return {text_quote:'请解释所选文字的含义、依据和适用限制。',sample:'请用约300字给我一份行动简报。这个采样点的主要水质问题是什么？可能是生活污水排口吗？请结合氨氮形态、硝化和相邻读数判断，并告诉我复查最该带什么便携设备。',
    time_range:'请分析所选时段的变化，区分真实观测、缺测和推测。',
    video_frame:'请先说明这帧画面实际能看到什么，再结合记录解释；看不清或不能判断的地方直接说明。',
    image_asset:'请先说明这张图片里实际能看到什么，再结合当前记录解释；看不清或不能判断的地方直接说明。',
    scenario:'请复核这组排放情景对照：先解释零负荷与各情景的误差和容限内项，再列出支持与反对证据、缺失信息，以及能推翻当前假设的复测方案。不要把最小误差当作唯一来源、企业或责任认定。',
    source_review:'请只基于这份服务器只读复核快照，解释当前步骤的证据、支持/反证/未知项与缺口、并列与零负荷（如适用）、绝对拟合边界及下一步动作；不要重新计算、保存、联网/外查或作责任认定。',
    rag_excerpt:'请解释所选资料片段的含义、适用条件与证据限制。'}[kind]
}
/** @param {unknown} stage */
export function sourceReviewQuestion(stage) {
  if(stage==='candidates') return '请只基于这份阶段A候选清单只读快照，解释候选依据与未核实项、缺失资料和资料线索边界，并说明下一步需要用户做什么；不要重新计算、联网/外查、保存或作来源/责任认定。'
  if(stage==='comparison') return '请只基于这份阶段B同批对照只读快照，解释固定观测与容限、绝对拟合边界、并列与零负荷、支持/反证/未知项和下一步；不要重新计算、保存、联网/外查、按最小误差选来源或作责任/概率判断。'
  if(stage==='retest') return '请只基于这份阶段C复测草稿只读快照，解释保留假设的支持/反证/未知项、可比预测与不可区分项、相对时段和上游对照边界及缺口；不要重新计算、保存、联网/外查或作责任认定。'
  return '请只基于当前服务器只读复核快照解释证据、缺口与下一步；不要重新计算、保存、联网/外查或作责任认定。'
}
