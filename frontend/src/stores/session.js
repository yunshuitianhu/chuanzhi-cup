import {textQuestionState,quoteKey,matchesTextQuote,MAX_QUOTE} from '../utils/textQuestions'
import { defineStore } from 'pinia'
import { api, ApiError, errorMessage } from '../api/client'
import { isQuestionContext, questionContextMatches, contextQuestion, sourceReviewQuestion } from '../utils/questionContext'
import { cleanKeyValue, isKeyProvider, validKeyValue } from '../utils/keyState.js'

/**
 * 会话状态 store（Pinia）。
 *
 * 对应原 app.py 的 st.session_state：数据、分析结果、配置集中在此，
 * 各视图组件从这里读取，避免层层传 props。
 */
// 本页运行期间是否曾拿到过同批对照令牌（刷新即清空，不持久化）。
let comparisonTokenHeld = false
/** @returns {boolean} */
function hasComparisonDraft() {
  try {
    const raw = globalThis.sessionStorage?.getItem('wq:comparison-inputs')
    if (!raw) return false
    const parsed = JSON.parse(raw)
    return !!(parsed && parsed.v === 1 && parsed.inputs && typeof parsed.inputs === 'object')
  } catch { return false }
}

// 同批对照草稿 scope 用的会话内单调计数（sessionStorage，不随 Pinia state 重建回退）：每次 adoptProject 完成后 +1。
function bumpRevisionEpoch() {
  try {
    const key = 'wq:revision-epoch'
    const n = (Number(globalThis.sessionStorage?.getItem(key)) || 0) + 1
    globalThis.sessionStorage?.setItem(key, String(n))
    return n
  } catch { return 0 }
}

export const useSessionStore = defineStore('session', {
  /** @returns {import('../types/contracts').SessionState} */
  state: () => ({
    ready: false,            // 后端连通性
    connecting: false,
    bootstrapStage: '',
    loading: false,
    error: '',
    chatMessages: [],
    sideRunning:false,textQuestions:textQuestionState(),
    chatDraft:'',questionContext:null,questionContextNotice:'',questionContextRequest:0,
    simpleChatRequest: 0,
    chatRunning: false,
    chatStreaming: false,
    agentRun: null,
    agentRunAt: 0,
    agentRunRequest: 0,
    agentActiveId: null,
    agentConnectionError: '',
    workspaceRevision: 0,
    switchingProject: false,
    projectState: { projects:[], current:null, river_ui:{}, model:null, restore_error:'' },
    riverForm: null,

    config: { keys: {}, target_water_class: 'V', valid_classes: [] },
    status: {
      has_data: false, rows: 0, video_frames: 0,
      has_black_spots: false, black_spot_count: 0,
      has_cross_validation: false, analysis_done: false,
    },
    preview: { columns: [], rows: [], total: 0 },

    blackSpots: null,        // { result, cluster_fields }
    crossValidation: null,
    comprehensive: null,
    resultsWarnings: [],
    statusRequest: 0,
    resultsRequest: 0,
    projectRequest: 0,
    previewRequest: 0,
    investigationRevision: 0,
    selectedInvestigationId: '',
    sourceComparison: null,
    comparisonInvalidated: false,
    sourceRetestDraft: null,
    simpleStepRequest: 0,
    simpleStepTarget: 0,
    sampleCatalog: [], sampleCatalogLoaded: false, sampleCatalogError: '',
    sampleLastReport: '', sampleLastDetection: null,
  }),

  getters: {
    keysReady: (s) => !!s.config.keys.deepseek,
    canAnalyze: (s) => s.status.has_data,
  },

  actions: {
    /** @param {Pick<import('../types/contracts').SelectedText,'text'|'source'|'title'>} selected
     * @param {'main'|'side'} target @param {import('../types/contracts').QuestionContextScope} [scope] */
    captureTextQuote(selected,target,scope) {
      if(!this.ready||this.switchingProject)return
      if(!selected.text.trim()||selected.text.length>MAX_QUOTE){this.textQuestions.error='引用须为1—3000字，请缩短选区。';return}
      const quote={...JSON.parse(JSON.stringify(selected)),project_id:scope?scope.project_id:this.projectState.current?.id??null,
        analysis_revision:scope?.analysis_revision??this.status.analysis_revision??0,
        results_revision:scope?.results_revision??this.status.results_revision??0}
      if(target==='main'){
        if(this.textQuestions.pendingMain&&quoteKey(this.textQuestions.pendingMain)===quoteKey(quote))return
        this.clearQuestionContext();this.textQuestions.pendingMain=quote
        this.questionContextNotice=selected.source?.kind==='page'?'已加入页面选文，作为待解释材料；已有问题草稿保留。':'已加入选中文字，发送时会核对来源；已有问题草稿保留。'
        if(!this.chatDraft.trim())this.chatDraft='请解释所选文字的含义、依据和适用限制。'
      }else{
        const q=this.textQuestions
        const previous=q.pendingSide
        const key=quoteKey(quote)
        if(!q.active && previous && previous.project_id===quote.project_id && !q.drafts[key]
            && quoteKey({...previous,analysis_revision:quote.analysis_revision,results_revision:quote.results_revision})===key
            && q.drafts[quoteKey(previous)]) {
          q.drafts[key]=q.drafts[quoteKey(previous)]
        }
        q.pendingSide=quote
        const thread=this.textQuestions.threads.find(t=>!t.historical&&matchesTextQuote(quote,t.quote))
        this.textQuestions.active=thread?.id||''
        this.textQuestions.notice=''
        this.textQuestions.open=true;this.textQuestions.error=''
      }
    },
    async preparePendingQuote() {
      const quote=this.textQuestions.pendingMain
      if(!quote)return this.questionContext
      const workspace=this.workspaceRevision,key=quoteKey(quote)
      return this._run(async()=>{
        const card=await api.createQuestionContext({kind:'text_quote',text:quote.text,source:quote.source,
          project_id:quote.project_id,analysis_revision:quote.analysis_revision,results_revision:quote.results_revision})
        if(workspace!==this.workspaceRevision||this.switchingProject||!this.textQuestions.pendingMain||quoteKey(this.textQuestions.pendingMain)!==key)return null
        if(!isQuestionContext(card)||!questionContextMatches(card,this))throw Error('引用版本不匹配，请重新选择。')
        this.questionContext=card;this.textQuestions.pendingMain=null;this.questionContextNotice=''
        return card
      })
    },
    async prepareSideThread() {
      const q=this.textQuestions
      if(q.active){
        const thread=q.threads.find(t=>t.id===q.active)
        if(!thread)throw Error('所选线程已不存在，请重新选择当前来源。')
        return thread
      }
      const quote=q.pendingSide
      if(!quote)throw Error('请先选择一段文字。')
      const workspace=this.workspaceRevision,key=quoteKey(quote)
      const current=()=>workspace===this.workspaceRevision&&!this.switchingProject&&this.textQuestions===q
        &&!q.active&&!!q.pendingSide&&quoteKey(q.pendingSide)===key
      return this._run(async()=>{
        let card
        try {
          card=await api.createQuestionContext({kind:'text_quote',text:quote.text,source:quote.source,
            project_id:quote.project_id,analysis_revision:quote.analysis_revision,results_revision:quote.results_revision})
        } catch (error) {
          if(current() && error instanceof ApiError && error.status===409
              && error.message==='项目或数据版本已变化，请从当前页面重新选择对象。') {
            try { await this.refreshStatus() }
            catch { throw new Error('暂时无法同步项目版本。请复制问题草稿，刷新页面并重新选中文字。') }
            throw new Error('引用版本已过期。问题草稿已保留，请在当前页面重新选中文字后再发送。')
          }
          throw error
        }
        if(!current())return null
        const thread=await api.createSideThread(card.id)
        if(!current())return null
        if(!q.threads.some(t=>t.id===thread.id))q.threads.push(thread)
        if(!q.drafts[thread.id])q.drafts[thread.id]=q.drafts[key]||''
        q.active=thread.id
        return thread
      })
    },
    async loadSideThreads() {
      const workspace=this.workspaceRevision,project=this.projectState.current?.id,request=++this.textQuestions.request
      try{
        const value=await api.sideThreads()
        if(workspace!==this.workspaceRevision||project!==this.projectState.current?.id||request!==this.textQuestions.request||this.switchingProject)return
        const q=this.textQuestions
        q.threads=value.threads;q.run=value.run;q.notice=value.run.save_notice||''
        this.sideRunning=q.streaming||!!value.run.busy
        this.chatRunning=this.chatStreaming||this.sideRunning||!!this.agentRun?.busy
        if(!this.sideRunning&&value.run.run_id)await this.refreshProjects()
      }catch(e){if(workspace===this.workspaceRevision&&request===this.textQuestions.request)this.textQuestions.error='暂时无法核对侧边任务，请重试状态检查。'}
    },
    /** @param {string} [notice] */
    clearQuestionContext(notice='') {
      this.questionContextRequest++
      this.questionContext=null
      this.questionContextNotice=notice
    },
    /** @param {string} id */
    clearQuestionContextById(id) {
      if(this.questionContext?.id===id)this.clearQuestionContext()
    },
    /** @param {import('../types/contracts').QuestionContextSelector} selector
     * @returns {Promise<import('../types/contracts').QuestionContext|null>} */
    async prepareQuestionContext(selector) {
      const withoutData=['rag_excerpt','image_asset','video_frame']
      if(!this.ready || this.switchingProject || (!this.status.has_data && !withoutData.includes(selector.kind)))
        throw new Error('请先载入相应数据，或选择一份实际检索的资料片段。')
      const workspace=this.workspaceRevision, project=this.projectState.current?.id??null
      const revision=this.status.analysis_revision, results=this.status.results_revision??0
      if(typeof revision!=='number')throw new Error('数据版本尚未就绪，请刷新后重试。')
      return this._run(async()=>{
        const ticket=++this.questionContextRequest
        const current=()=>ticket===this.questionContextRequest && workspace===this.workspaceRevision
          && !this.switchingProject && project===(this.projectState.current?.id??null)
          && revision===this.status.analysis_revision && results===(this.status.results_revision??0)
        this.questionContext=null;this.questionContextNotice=''
        try {
          const card=await api.createQuestionContext({...selector,project_id:project,
            analysis_revision:revision,results_revision:results})
          if(!current())return null
          if(!isQuestionContext(card)||!questionContextMatches(card,this))throw new Error('选择的来源格式或版本不匹配，请重新选择。')
          this.questionContext=card
          if(!this.chatDraft.trim())this.chatDraft=card.kind==='source_review'
            ? sourceReviewQuestion(/** @type {Record<string,any>} */(card.selection).stage)
            : contextQuestion(card.kind)
          if(card.kind==='source_review')
            this.questionContextNotice='已准备只读来源复核卡片；请核对后由你显式点击“确认发送复核问题”，不会自动发送、重新计算或保存。'
          return card
        } catch(error) {
          if(!current())return null
          this.questionContextNotice=errorMessage(error)
          throw error
        }
      })
    },
    /** 上传图片并附加为当前问题上下文；上传与建卡共用同一版本检查。 */
    /** @param {File} file @returns {Promise<import('../types/contracts').QuestionContext|null>} */
    async attachMedia(file) {
      const workspace=this.workspaceRevision, project=this.projectState.current?.id??null
      const revision=this.status.analysis_revision, results=this.status.results_revision??0
      const current=()=>workspace===this.workspaceRevision && !this.switchingProject
        && project===(this.projectState.current?.id??null) && revision===this.status.analysis_revision
        && results===(this.status.results_revision??0)
      return this._run(async()=>{
        if(typeof revision!=='number')throw new Error('数据版本尚未就绪，请刷新后重试。')
        const meta=await api.uploadMedia(file)
        if(!current())throw new Error('项目已切换，本次图片未附加到当前对话。')
        const ticket=++this.questionContextRequest
        const card=await api.createQuestionContext({kind:'image_asset',asset_id:meta.asset_id,
          asset_revision:meta.sha256,project_id:project,analysis_revision:revision,results_revision:results})
        if(!current()||ticket!==this.questionContextRequest)return null
        if(!isQuestionContext(card)||!questionContextMatches(card,this))throw new Error('图片附件版本不匹配，请重新选择。')
        this.questionContext=card
        this.questionContextNotice=''
        if(!this.chatDraft.trim())this.chatDraft=contextQuestion('image_asset')
        return card
      })
    },
    /** 用当前主对话来源打开侧边解释线程；不复制图片，只引用同一上下文。 */
    /** @param {import('../types/contracts').QuestionContext} context */
    async openSideThreadForContext(context) {
      if(!isQuestionContext(context))throw new Error('当前来源格式无效，不能打开侧边追问。')
      return this._run(async()=>{
        const thread=await api.createSideThread(context.id)
        const q=this.textQuestions
        if(!q.threads.some(t=>t.id===thread.id))q.threads.push(thread)
        q.active=thread.id;q.pendingSide=null;q.open=true;q.error='';q.notice=''
        if(thread.quote?.kind==='source_review'&&!q.drafts[thread.id])
          q.drafts[thread.id]=sourceReviewQuestion(thread.quote?.selection?.stage)
        return thread
      })
    },
    /** 上传图片并为侧边新建/复用图片线程；不改变主对话当前选择。 */
    /** @param {File} file @returns {Promise<import('../types/contracts').SideThread|null>} */
    async attachSideMedia(file) {
      const workspace=this.workspaceRevision, project=this.projectState.current?.id??null
      const revision=this.status.analysis_revision, results=this.status.results_revision??0
      const current=()=>workspace===this.workspaceRevision && !this.switchingProject
        && project===(this.projectState.current?.id??null) && revision===this.status.analysis_revision
        && results===(this.status.results_revision??0)
      return this._run(async()=>{
        if(typeof revision!=='number')throw new Error('数据版本尚未就绪，请刷新后重试。')
        const meta=await api.uploadMedia(file)
        if(!current())throw new Error('项目已切换，本次图片未附加到侧边线程。')
        const card=await api.createQuestionContext({kind:'image_asset',asset_id:meta.asset_id,
          asset_revision:meta.sha256,project_id:project,analysis_revision:revision,results_revision:results})
        if(!current())return null
        if(!isQuestionContext(card)||!questionContextMatches(card,this))throw new Error('图片附件版本不匹配，请重新选择。')
        const thread=await api.createSideThread(card.id)
        if(!current())return null
        const q=this.textQuestions
        if(!q.threads.some(t=>t.id===thread.id))q.threads.push(thread)
        q.active=thread.id;q.pendingSide=null;q.open=true;q.error='';q.notice=''
        if(!q.drafts[thread.id])q.drafts[thread.id]=contextQuestion('image_asset')
        return thread
      })
    },
    /** 将侧边线程的图片/文字来源转到主对话，沿用同一来源选择。 */
    /** @param {import('../types/contracts').QuestionContext} quote */
    async transferQuoteToMain(quote) {
      if(!isQuestionContext(quote))throw new Error('该侧边来源格式无效，不能转到主对话。')
      /** @type {import('../types/contracts').QuestionContextSelector|null} */
      let selector=null
      const selection=/** @type {Record<string,any>} */(quote.selection)
      if(quote.kind==='text_quote')selector={kind:'text_quote',text:String(quote.excerpt||''),source:selection.source}
      else if(quote.kind==='video_frame')selector={kind:'video_frame',frame_id:Number(selection.frame_id),video_revision:String(selection.video_revision)}
      else if(quote.kind==='image_asset')selector={kind:'image_asset',asset_id:String(selection.asset_id),asset_revision:String(selection.asset_revision)}
      if(!selector)throw new Error('该侧边来源暂不能转到主对话。')
      const card=await this.prepareQuestionContext(selector)
      if(!card)throw new Error('准备期间数据或项目已变化，请从当前来源重新选择。')
      return card
    },
    /** @param {import('../types/contracts').JsonObject} result */
    rememberSourceComparison(result) {
      if(!result || typeof result !== 'object' || !result.comparison_id) return
      /** @type {import('../types/contracts').JsonObject} */
      const scope = result.scope && typeof result.scope === 'object' && !Array.isArray(result.scope) ? result.scope : {}
      this.comparisonInvalidated = false
      comparisonTokenHeld = true
      this.sourceComparison = {
        comparison_id: result.comparison_id,
        workspace: this.workspaceRevision,
        projectId: this.projectState.current?.id ?? null,
        analysis_revision: this.status.analysis_revision ?? 0,
        results_revision: this.status.results_revision ?? 0,
        data_version: scope.data_version ?? null,
        input_fingerprint: scope.input_fingerprint ?? null,
        alignment_fingerprint: scope.alignment_fingerprint ?? null,
        synthetic: result.synthetic === true,
        warning: result.warning ?? null,
        status: result.status ?? null,
        verdict: result.verdict ?? '',
      }
    },
    /** 刷新/离开页面后旧对照令牌不可复用（仅标记提示，不保存旧证据、不自动计算）。 */
    markComparisonExpired() {
      // 刷新/重新进入后：曾在本页持有过令牌、或本地保留了同批对照输入草稿，都视为“旧对照令牌已失效”（仅提示，不复用旧证据、不自动计算）。
      if (!comparisonTokenHeld && !this.comparisonInvalidated && !hasComparisonDraft()) return
      this.comparisonInvalidated = true
    },
    /** @param {string|null} [comparisonId] */
    clearSourceComparison(comparisonId) {
      if(!comparisonId || this.sourceComparison?.comparison_id === comparisonId)
        this.sourceComparison = null
    },
    /** @param {number} step */
    requestSimpleStep(step) {
      const target = Number(step)
      if(!Number.isInteger(target) || target < 0 || target > 3) return
      this.simpleStepTarget = target
      this.simpleStepRequest++
    },
    /** 阶段C显式确认保存新排查任务；不覆盖原草稿，锁忙不重试。 */
/** @param {import('../types/contracts').SourceRetestConfirmRequest} payload
     * @param {AbortSignal} [signal]
     * @param {() => void} [onWaiting]
     * @returns {Promise<import('../types/contracts').JsonObject>} */
    async confirmSourceRetest(payload, signal, onWaiting) {
      return this._run(async()=>{
        const workspace=this.workspaceRevision
        const project=this.projectState.current?.id??null
        const result=await api.confirmSourceRetest(payload, signal, onWaiting)
        if(workspace!==this.workspaceRevision || project!==(this.projectState.current?.id??null))
          throw new Error('项目已切换，复测草稿保存结果未应用到当前页面，请重新载入核对。')
        this.selectedInvestigationId=/** @type {string} */ (result.task_id)
        this.investigationRevision++
        if(this.projectState.current?.id) {
          try {await this.refreshProjects()}
          catch(e) {result.refresh_warning='记录已保存，但项目列表刷新失败，请刷新任务后核对项目版本。'}
        }
        return result
      })
    },
    /** @param {string|null} id @param {import('../types/contracts').JsonObject} payload */
    async saveInvestigation(id,payload) {
      return this._run(async()=>{
        const workspace=this.workspaceRevision
        const result=id?await api.updateInvestigation(id,payload):await api.createInvestigation(payload)
        if(workspace!==this.workspaceRevision)throw new Error('项目已切换，排查结果未应用到当前页面，请重新载入核对。')
        this.selectedInvestigationId=result.task_id
        this.investigationRevision++
        // 已绑定项目的排查修改在后端同步保存；刷新版本号，避免下次另存冲突。
        if(this.projectState.current?.id) {
          try {await this.refreshProjects()}
          catch(e) {result.refresh_warning='记录已保存，但项目列表刷新失败，请刷新任务后核对项目版本。'}
        }
        return result
      })
    },
    /** @param {string} bundle @param {number} position */
    async investigateRecord(bundle,position) {
      return this._run(async()=>{
        const workspace=this.workspaceRevision
        const board=await api.investigations()
        if(workspace!==this.workspaceRevision)throw new Error('项目已切换，请从当前项目重新选择报告记录。')
        const result=await api.createInvestigation({scope_id:board.scope_id,expected_revision:board.revision,
          reference:{bundle_id:bundle,position}})
        if(workspace!==this.workspaceRevision)throw new Error('项目已切换，排查结果未应用到当前页面，请重新载入核对。')
        this.selectedInvestigationId=result.task_id
        this.investigationRevision++
        if(this.projectState.current?.id) {
          try {await this.refreshProjects()}
          catch(e) {result.refresh_warning='记录已保存，但项目列表刷新失败，请刷新任务后核对项目版本。'}
        }
        return result
      })
    },
    /** @param {string} bundle @param {string} card @param {import('../types/analysisCards').AnalysisCardConfirmRequest} payload */
    async confirmAnalysisCard(bundle,card,payload) {
      const workspace=this.workspaceRevision, project=this.projectState.current?.id??null
      const revision=this.status.analysis_revision, results=this.status.results_revision??0
      const current=()=>workspace===this.workspaceRevision && project===(this.projectState.current?.id??null)
        && revision===this.status.analysis_revision && results===(this.status.results_revision??0) && !this.switchingProject
      return this._run(async()=>{
        try {
          const result=await api.confirmAnalysisCard(bundle,card,payload)
          if(!current())return null
          this.selectedInvestigationId=result.task_id
          this.investigationRevision++
          if(project) {
            try {await this.refreshProjects()}
            catch(error) {if(current())result.refresh_warning='记录已保存，但项目列表刷新失败，请刷新后核对项目版本。'}
          }
          return current()?result:null
        } catch(error) {if(!current())return null;throw error}
      })
    },
    beginAgentStream() {
      if(this.chatRunning || this.loading || !this.ready)return false
      this.agentRunRequest++; this.statusRequest++; this.resultsRequest++
      this.chatStreaming=true; this.chatRunning=true
      this.agentRun=null; this.agentActiveId=null; this.agentConnectionError=''
      return true
    },
    /** @param {import('../types/contracts').AgentRun|null} run */
    adoptAgentRun(run) {
      if(run?.analysis_revision !== undefined && run.analysis_revision !== this.status.analysis_revision)return
      if(this.chatStreaming && this.agentActiveId && run?.run_id!==this.agentActiveId)return
      this.agentRun=run
      this.agentRunAt=Date.now()
      this.chatRunning=this.chatStreaming || this.sideRunning || !!run?.busy
    },
    async refreshAgentRun() {
      const request=++this.agentRunRequest, workspace=this.workspaceRevision, project=this.projectState.current?.id
      const current=()=>request===this.agentRunRequest && workspace===this.workspaceRevision && project===this.projectState.current?.id
      try {
        const run=await api.agentRun()
        if(!current())return
        const wasBusy=!!this.agentRun?.busy || this.chatRunning
        this.adoptAgentRun(run)
        this.agentConnectionError=''
        if(wasBusy && !run.busy && !this.chatStreaming) {
          await this.refreshStatus()
          const history=await api.chatHistory()
          if(current())this.chatMessages=history.messages
        }
      } catch(error) {
        if(current())this.agentConnectionError='暂时无法核对任务状态，请恢复连接后重试。'
        throw error
      }
    },
    async stopAgentRun() {
      const id=this.agentRun?.run_id, workspace=this.workspaceRevision
      if(!id || !this.agentRun?.busy)return
      const result=await api.stopAgentRun(id)
      if(workspace===this.workspaceRevision && this.agentRun?.run_id===id)this.adoptAgentRun(result)
    },
    /** @param {import('../types/contracts').QualityConfig} config */
    async updateQualityConfig(config) {
      return this._run(async () => {
        const response = await api.updateQualityConfig(config)
        await this.refreshStatus()
        return response
      })
    },
    /** 重新读取服务端配置状态；只读，不反复轮询外部服务。 */
    async refreshConfig() {
      this.config = await api.config()
      return this.config
    },
    /** 会话密钥保存（值只在本次请求体里发送，不写入 state/本地存储/URL）。
     * @param {import('../types/contracts').KeyProvider} provider @param {string} value
     * @returns {Promise<import('../types/contracts').Config>} */
    async saveKey(provider, value) {
      if (!isKeyProvider(provider)) throw new Error('请选择要配置的服务。')
      const text = cleanKeyValue(value)
      if (!validKeyValue(text)) throw new Error('密钥格式不符合要求（8—2048 位可见 ASCII 字符，不含空格或中文）。')
      const result = await api.configKey({ provider, action: 'save', value: text })
      this.config = result
      return result
    },
    /** 清除会话密钥并恢复服务器默认。 @param {import('../types/contracts').KeyProvider} provider */
    async clearKey(provider) {
      if (!isKeyProvider(provider)) throw new Error('请选择要配置的服务。')
      const result = await api.configKey({ provider, action: 'clear' })
      this.config = result
      return result
    },
    /** 测试已保存的密钥（只发 provider+action；测试会实际请求外部服务，可能消耗额度）。 @param {import('../types/contracts').KeyProvider} provider */
    async testKey(provider) {
      if (!isKeyProvider(provider)) throw new Error('请选择要配置的服务。')
      const result = await api.configKey({ provider, action: 'test' })
      this.config = result
      return result
    },
    /** 读取内置示例目录；只读，不载入数据、不创建演示项目。 */
    async loadSamples(force = false) {
      if (this.sampleCatalogLoaded && !force) return {samples:this.sampleCatalog}
      try {
        const res = await api.samples()
        this.sampleCatalog = Array.isArray(res.samples) ? res.samples : []
        this.sampleCatalogLoaded = true
        this.sampleCatalogError = ''
        return res
      } catch (error) {
        this.sampleCatalogError = errorMessage(error)
        throw error
      }
    },
    /** 载入内置仿真示例到独立演示项目；只在明确点击后调用。 */
    /** @param {string} id @param {boolean} [detect] */
    async loadSample(id, detect = false) {
      const workspace=this.workspaceRevision, project=this.projectState.current?.id??null
      const analysis=this.status.analysis_revision??0, results=this.status.results_revision??0
      return this._run(async()=>{
        const res = await api.loadSample(id,{project_id:project,analysis_revision:analysis,
          results_revision:results,detect,river_form:this.riverForm})
        if(workspace!==this.workspaceRevision||this.switchingProject)
          throw new Error('项目已切换，本次示例载入结果未应用到当前页面。')
        await this.adoptProject(res.project_state)
        let summary=`已载入 ${res.sample.title}：${res.rows} 条记录`
        if(detect&&res.detection){
          if(res.detection.ok){
            summary+=`；筛查完成：${res.detection.black_spots??0} 个预警点`
            if(res.detection.clusters!==undefined&&res.detection.clusters!==null)
              summary+=`、${res.detection.clusters} 个聚类`
            if(res.detection.saved===false)summary+='；项目保存失败，筛查结果仅在当前会话可用'
          }else summary+=`；数据已载入，筛查未完成：${res.detection.error||'未知原因'}`
        }else summary+='；尚未运行筛查。'
        this.sampleLastReport=summary
        this.sampleLastDetection=res.detection||null
        return res
      })
    },
    async refreshProjects() {
      const request = ++this.projectRequest
      const workspace = this.workspaceRevision
      const state = await api.projects()
      if (request !== this.projectRequest || workspace !== this.workspaceRevision) return
      this.projectState = state
      if (this.riverForm === null) this.riverForm = this.projectState.river_ui?.form || null
    },

    /** @param {import('../types/contracts').ProjectState} state */
    async adoptProject(state) {
      this.switchingProject = true
      try {
        this.projectState = state
        this.clearQuestionContext()
        this.sourceComparison = null
        this.comparisonInvalidated = false
        this.sourceRetestDraft = null
        this.simpleStepRequest = 0
        this.simpleStepTarget = 0
        this.chatDraft=''
        this.textQuestions=textQuestionState();this.sideRunning=false
        this.riverForm = state.river_ui?.form || null
        this.preview = { columns:[], rows:[], total:0 }
        this.blackSpots = this.crossValidation = this.comprehensive = null
        this.resultsWarnings = []
        this.chatMessages = []
        this.sampleLastReport = ''
        this.sampleLastDetection = null
        this.config = await api.config()
        await this.refreshStatus()
        this.chatMessages = (await api.chatHistory()).messages
        if (this.status.has_data) await this.refreshPreview()
        this.workspaceRevision++
        bumpRevisionEpoch()
      } catch (e) {
        this.ready = false
        throw e
      } finally { this.switchingProject = false }
    },

    /** @param {string} name @param {boolean} fromCurrent */
    async createProject(name, fromCurrent) {
      return this._run(() => this.changeProject(() => api.createProject({ name, from_current:fromCurrent, river_form:this.riverForm })))
    },

    async saveProject() {
      return this._run(async () => { this.projectState = await api.saveProject({river_form:this.riverForm}) })
    },

    /** @param {string} id */
    async openProject(id) {
      return this._run(() => this.changeProject(() => api.openProject(id,this.riverForm)))
    },

    /** @param {File} file */
    async importProject(file) {
      return this._run(() => this.changeProject(() => api.importProject(file,this.riverForm)))
    },

    /** @param {() => Promise<import('../types/contracts').ProjectState>} request */
    async changeProject(request) {
      this.statusRequest++; this.resultsRequest++; this.projectRequest++; this.previewRequest++
      this.questionContextRequest++
      this.switchingProject = true
      try { await this.adoptProject(await request()) }
      finally { this.switchingProject = false }
    },

    async exportProject() {
      return this._run(async () => {
        const id = this.projectState.current?.id
        if (!id) throw new Error('请先保存项目后再导出')
        const blob = await api.exportProject(id,this.riverForm)
        await this.refreshProjects()
        return blob
      })
    },

    async bootstrap() {
      if (this.connecting || this.loading || this.chatRunning || this.switchingProject) return
      this.connecting = true
      this.ready = false
      this.error = ''
      try {
        this.bootstrapStage = '检查服务连接'
        await api.health(AbortSignal.timeout(10000))
        this.bootstrapStage = '读取配置'
        this.config = await api.config()
        this.bootstrapStage = '恢复数据与分析结果'
        await this.refreshStatus()
        this.bootstrapStage = '恢复对话'
        const history = await api.chatHistory()
        this.chatMessages = history.messages
        this.bootstrapStage = '读取项目目录'
        await this.refreshProjects()
        this.bootstrapStage = '读取数据预览'
        if (this.status.has_data) await this.refreshPreview()
        this.ready = true
        this.bootstrapStage = '已连接'
      } catch (e) {
        this.ready = false
        this.error = `启动检查失败（${this.bootstrapStage}）：${errorMessage(e)}`
      } finally { this.connecting = false }
    },

    /** @template T @param {() => Promise<T>} fn @returns {Promise<T>} */
    async _run(fn) {
      if (this.loading || this.chatRunning) throw new Error('当前任务尚未完成，请稍后重试')
      this.loading = true
      this.error = ''
      try {
        return await fn()
      } catch (e) {
        this.error = errorMessage(e)
        throw e
      } finally {
        this.loading = false
      }
    },

    async refreshStatus() {
      const request = ++this.statusRequest
      const project = this.projectState.current?.id
      const workspace = this.workspaceRevision
      const status = await api.status()
      if (request !== this.statusRequest || project !== this.projectState.current?.id || workspace !== this.workspaceRevision) return
      if (status.analysis_revision !== this.status.analysis_revision) {
        this.chatMessages = []
        this.blackSpots = null
        this.crossValidation = null
        this.comprehensive = null
        this.riverForm = null
        await this.refreshProjects()
      }
      if (request !== this.statusRequest || workspace !== this.workspaceRevision) return
      if (status.results_revision !== this.status.results_revision) {
        this.blackSpots = this.crossValidation = this.comprehensive = null
      }
      this.status = status
      if(this.questionContext && !questionContextMatches(this.questionContext,this))
        this.clearQuestionContext('数据或分析结果已更新，请重新选择上下文；问题草稿仍保留。')
      this.adoptAgentRun(status.agent_run || null)
      if (status.has_data) await this.refreshResults()
      else {
        this.blackSpots = this.crossValidation = this.comprehensive = null
        this.resultsWarnings = []
        this.previewRequest++
        this.preview = { columns:[], rows:[], total:0 }
      }
    },

    async refreshResults() {
      const request = ++this.resultsRequest
      const project = this.projectState.current?.id
      const workspace = this.workspaceRevision
      const revision = this.status.analysis_revision
      const resultsRevision = this.status.results_revision
      const current = () => request === this.resultsRequest && project === this.projectState.current?.id
        && workspace === this.workspaceRevision && revision === this.status.analysis_revision
        && resultsRevision === this.status.results_revision
      try {
        const saved = await api.analysisResults()
        if (!current() || saved.analysis_revision !== revision || saved.results_revision !== resultsRevision) return
        this.blackSpots = saved.black_spots
        this.crossValidation = saved.cross_validation
        this.comprehensive = saved.comprehensive
        this.resultsWarnings = saved.warnings || []
      } catch (e) {
        if (current()) this.resultsWarnings = [`已保存分析结果加载失败：${errorMessage(e)}。可刷新重试。`]
      }
    },

    /** @param {number} [limit] */
    async refreshPreview(limit = 50) {
      const request = ++this.previewRequest
      if (!this.status.has_data) {
        this.preview = { columns:[], rows:[], total:0 }
        return
      }
      const project = this.projectState.current?.id, workspace = this.workspaceRevision
      const revision = this.status.analysis_revision, switching = this.switchingProject
      const current = () => request === this.previewRequest && project === this.projectState.current?.id
        && workspace === this.workspaceRevision && revision === this.status.analysis_revision
        && switching === this.switchingProject && this.status.has_data
      try {
        const result = await api.preview(limit)
        if (current()) this.preview = result
      } catch (error) {
        if (current()) throw error
      }
    },

    /** @param {File} file */
    async uploadData(file) {
      return this._run(async () => {
        const res = await api.uploadData(file)
        await this.refreshStatus()
        await this.refreshPreview()
        // 新数据会清空既有分析，本地状态同步清掉
        this.blackSpots = null
        this.crossValidation = null
        this.comprehensive = null
        return res
      })
    },

    /** @param {File} file */
    async uploadVideo(file) {
      return this._run(async () => {
        const res = await api.uploadVideo(file)
        this.crossValidation = this.comprehensive = null
        await this.refreshStatus()
        return res
      })
    },

    /** @param {import('../types/contracts').WaterClass} cls */
    async setTargetClass(cls) {
      return this._run(async () => {
        const res = await api.setTargetClass(cls)
        this.config = await api.config()
        if (res.analysis_reset) {
          this.blackSpots = null
          this.crossValidation = null
          this.comprehensive = null
          this.riverForm = null
          await this.refreshProjects()
        }
        await this.refreshStatus()
        return res
      })
    },

    async runBlackSpots() {
      return this._run(async () => {
        this.blackSpots = await api.blackSpots()
        this.comprehensive = null
        await this.refreshStatus()
        return this.blackSpots
      })
    },

    /** @param {import('../types/contracts').CrossValidationRequest} payload */
    async runCrossValidation(payload) {
      return this._run(async () => {
        this.crossValidation = await api.crossValidate(payload)
        await this.refreshStatus()
        return this.crossValidation
      })
    },

    async runComprehensive() {
      return this._run(async () => {
        this.comprehensive = await api.comprehensive()
        return this.comprehensive
      })
    },
  },
})
