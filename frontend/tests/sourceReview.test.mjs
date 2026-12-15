import test from 'node:test'
import assert from 'node:assert/strict'
import {createServer} from 'vite'
import {createSSRApp} from 'vue'
import {renderToString} from '@vue/server-renderer'
import {createPinia} from 'pinia'
import {createRouter,createMemoryHistory} from 'vue-router'
import {
  isQuestionContext,questionContextLocation,sourceReviewQuestion,contextQuestion
} from '../src/utils/questionContext.js'
const memory=new Map()
globalThis.localStorage={getItem:k=>memory.get(k)||null,setItem:(k,v)=>memory.set(k,v),removeItem:k=>memory.delete(k)}
const server=await createServer({configLoader:'runner',server:{middlewareMode:true,hmr:false,ws:false},optimizeDeps:{noDiscovery:true,entries:[]},appType:'custom',logLevel:'error',mode:'test'})
const {useSessionStore}=await server.ssrLoadModule('/src/stores/session.js')
test.after(()=>server.close())
const reply=(body,status=200)=>new Response(JSON.stringify(body),{status,headers:{'Content-Type':'application/json','X-Session-Id':'review-test'}})
const scope={project_id:'project-a',analysis_revision:2,results_revision:3,data_version:'d'.repeat(64)}
function reviewCard(stage='comparison',extra={}){
  const selection=stage==='candidates'
    ? {stage:'candidates',sample_id:0,candidate_input_digest:'a'.repeat(64),snapshot_digest:'b'.repeat(64)}
    : stage==='retest'
      ? {stage:'retest',preview_id:'11111111-1111-4111-8111-111111111111',snapshot_digest:'b'.repeat(64)}
      : {stage:'comparison',comparison_id:'f'.repeat(32),snapshot_digest:'b'.repeat(64)}
  return {id:'c'.repeat(32),kind:'source_review',title:'只读来源复核 · 阶段B同批对照',summary:'仿真/合成示例；保留含零负荷；绝对拟合未独立评估。',
    notice:'只读复核：仅解释服务器快照，不重新计算、不保存、不联网、不认定责任；模型建议非监测规范。',
    scope,selection,excerpt:'缺口/边界：\n· 零负荷在容限内保留\n· 未提供绝对拟合依据\n下一步：由用户回到界面显式确认。',
    source_url:'/simple?context_id='+'c'.repeat(32)+'#source-comparison',...extra}
}
function state(){const v=useSessionStore(createPinia());v.ready=true;v.status={has_data:true,analysis_revision:2,results_revision:3};v.projectState.current={id:'project-a'};return v}

test('来源复核上下文识别、路由与默认问题边界',()=>{
  const c=reviewCard()
  assert.equal(isQuestionContext(c),true)
  assert.equal(isQuestionContext({...c,selection:{...c.selection,snapshot_digest:'bad'}}),false)
  assert.equal(isQuestionContext({...c,selection:{...c.selection,stage:'other'}}),false)
  assert.deepEqual(questionContextLocation(c),{path:'/simple',query:{context_id:c.id},hash:'#source-comparison'})
  const retest=reviewCard('retest')
  assert.deepEqual(questionContextLocation(retest),{path:'/simple',query:{context_id:retest.id},hash:'#source-retest'})
  const candidates=reviewCard('candidates')
  assert.deepEqual(questionContextLocation(candidates),{path:'/simple',query:{context_id:candidates.id},hash:'#source-candidates'})
  for(const stage of ['candidates','comparison','retest']){
    const q=sourceReviewQuestion(stage)
    assert.match(q,/只读/)
    assert.match(q,/不要重新计算/)
    assert.match(q,/外查/)
  }
  assert.match(contextQuestion('source_review'),/只读复核/)
})

test('来源复核来源卡显示只读边界、缺口与下一步，并可回跳简易版',async()=>{
  const {default:Card}=await server.ssrLoadModule('/src/components/QuestionContextCard.vue')
  const pinia=createPinia(),v=useSessionStore(pinia)
  v.status={has_data:true,analysis_revision:2,results_revision:3};v.projectState.current={id:'project-a'}
  const app=createSSRApp(Card,{context:reviewCard(),removable:true,compact:false})
  app.use(pinia)
  const router=createRouter({history:createMemoryHistory(),routes:['/simple','/chat'].map(path=>({path,component:{render:()=>null}}))})
  await router.push('/simple');app.use(router)
  const html=await renderToString(app)
  assert.match(html,/只读来源复核/)
  assert.match(html,/不重新计算/)
  assert.match(html,/零负荷在容限内保留/)
  assert.match(html,/绝对拟合依据/)
  assert.match(html,/复核证据、缺口与下一步/)
  assert.ok(html.includes('href="/simple?context_id='+'c'.repeat(32)+'#source-comparison"'))
})

test('准备只读来源复核卡只创建来源卡并预填草稿，不自动发送/计算/保存，不覆盖已有草稿',async()=>{
  const v=state(),calls=[]
  globalThis.fetch=async(url,options)=>{
    calls.push({url,method:options.method,body:JSON.parse(options.body)})
    return reply(reviewCard())
  }
  const selected=await v.prepareQuestionContext({kind:'source_review',stage:'comparison',comparison_id:'f'.repeat(32)})
  assert.equal(selected.kind,'source_review')
  assert.equal(calls.length,1)
  assert.equal(calls[0].url,'/api/agent/context')
  assert.equal(calls[0].method,'POST')
  assert.equal(calls[0].body.kind,'source_review')
  assert.deepEqual(calls[0].body,{kind:'source_review',stage:'comparison',comparison_id:'f'.repeat(32),
    project_id:'project-a',analysis_revision:2,results_revision:3})
  assert.equal(v.questionContext.id,'c'.repeat(32))
  assert.match(v.chatDraft,/阶段B/)
  assert.match(v.questionContextNotice,/不会自动发送/)
  assert.equal(v.loading,false)
  // Existing user draft is preserved; re-preparing only sends context request.
  v.chatDraft='我编辑中的复核问题'
  await v.prepareQuestionContext({kind:'source_review',stage:'retest',preview_id:'11111111-1111-4111-8111-111111111111'})
  assert.equal(v.chatDraft,'我编辑中的复核问题')
  assert.equal(v.questionContext.id,'c'.repeat(32))
  assert.ok(calls.every(item=>item.url==='/api/agent/context'))
})

test('来源复核侧问上下文预填问题草稿，不自动发送聊天',async()=>{
  const v=state(),calls=[]
  const card=reviewCard()
  const thread={id:'4'.repeat(32),quote:card,messages:[],requests:[],updated_at:'2026-12-16T00:00:00+00:00'}
  globalThis.fetch=async(url,options)=>{
    calls.push({url,method:options.method,body:JSON.parse(options.body)})
    return reply(thread)
  }
  const created=await v.openSideThreadForContext(card)
  assert.equal(created.id,thread.id)
  assert.equal(calls.length,1)
  assert.equal(calls[0].url,'/api/side/threads')
  assert.deepEqual(calls[0].body,{context_id:card.id})
  assert.equal(v.textQuestions.active,thread.id)
  assert.equal(v.textQuestions.open,true)
  assert.equal(v.textQuestions.pendingSide,null)
  assert.match(v.textQuestions.drafts[thread.id],/阶段B/)
  assert.ok(calls.every(item=>!item.url.includes('/chat')))
})
