import test from 'node:test'
import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
import {parse,compileScript} from '@vue/compiler-sfc'
import {createRenderer,nextTick,reactive} from 'vue'
const vueURL=import.meta.resolve('vue')
const fixtures={
  router:'export const RouterLink={render:()=>null};',
  store:'export const useSessionStore=()=>globalThis.__uiStore;',
  api:'export const api=new Proxy({},{get:(_,p)=>globalThis.__uiApi?.[p]});',
  toast:'export const toastErr=m=>globalThis.__uiEvents.push(m);export const toastOk=m=>globalThis.__uiEvents.push(m);',
}
const dataURL=s=>'data:text/javascript,'+encodeURIComponent(s)
async function loadScript(file,id,dependency){
  const {descriptor}=parse(await readFile(new URL(file,import.meta.url),'utf8'))
  const code=compileScript(descriptor,{id,inlineTemplate:true}).content
    .replace(/from ['"]([^'"]+)['"]/g,(_m,dep)=>'from '+JSON.stringify(dep==='vue'?vueURL:dependency(dep)))
  return (await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64'))).default
}
const renderer=createRenderer({
  createElement:tag=>({tag,tagName:tag.toUpperCase(),props:{},children:[],style:{},options:[],addEventListener(){},removeEventListener(){}}),
  createText:text=>({text}),createComment:text=>({text}),
  insert(node,parent,anchor=null){if(node.parent){const old=node.parent.children.indexOf(node);if(old>=0)node.parent.children.splice(old,1)}
    node.parent=parent;const i=anchor?parent.children.indexOf(anchor):-1;if(i<0)parent.children.push(node);else parent.children.splice(i,0,node)},
  remove(node){if(node?.parent)node.parent.children.splice(node.parent.children.indexOf(node),1)},
  setText(node,text){node.text=text},setElementText(node,text){node.text=text},
  parentNode:node=>node.parent,nextSibling:node=>node.parent?.children[node.parent.children.indexOf(node)+1]||null,
  patchProp(node,key,_old,value){node.props[key]=value},querySelector:()=>null,
})
const settle=async()=>{await nextTick();await new Promise(r=>setImmediate(r));await nextTick()}
const storeBase=()=>({ready:true,loading:false,chatRunning:false,chatStreaming:false,sideRunning:false,workspaceRevision:1,switchingProject:false,
  projectState:{current:{id:'p'}},status:{has_data:true,analysis_revision:1,results_revision:1,data_identity:{kind:'unknown'}},
  refreshStatus:async()=>{},_run:async fn=>await fn(),textQuestions:{threads:[],active:'',open:false,drafts:{},run:null,streaming:false,notice:'',error:'',request:0,pendingSide:null,sourceCard:null,sourceError:''},keysReady:true})
function cardURL(id){
  return (async()=>{
    const {descriptor}=parse(await readFile(new URL('../src/components/QuestionContextCard.vue',import.meta.url),'utf8'))
    const code=compileScript(descriptor,{id,inlineTemplate:true}).content
      .replace(/from ['"]([^'"]+)['"]/g,(_m,dep)=>'from '+JSON.stringify(dep==='vue'?vueURL:
        dep==='vue-router'?dataURL(fixtures.router):dep==='../stores/session'?dataURL(fixtures.store):
        dep==='../api/client'?dataURL(fixtures.api):new URL('../src/utils/questionContext.js',import.meta.url).href))
    return (await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64'))).default
  })()
}
const htmlOf=root=>{const visit=n=>[typeof n.text==='string'?n.text:(n.props?.innerHTML||''),...(n.children||[]).map(visit)].join('');return visit(root)}

test('QuestionContextCard 未核验引用显示警示并隐藏篡改正文，不显示版本匹配',async()=>{
  const Card=await cardURL('card-unverified')
  globalThis.__uiStore=reactive(storeBase());globalThis.__uiApi={}
  const ctx={id:'a'.repeat(32),kind:'source_review',title:'篡改标题',summary:'篡改摘要：某某企业责任。',
    notice:'篡改说明',excerpt:'篡改正文：某某企业为主要污染源',
    scope:{project_id:'p',analysis_revision:1,results_revision:1,data_version:'d'.repeat(64)},
    selection:{stage:'comparison',comparison_id:'c'.repeat(32),snapshot_digest:'e'.repeat(64)},
    source_url:'/simple?context_id='+'a'.repeat(32),quote_unverified:true}
  const root={children:[]};const app=renderer.createApp(Card,{context:ctx})
  try{
    app.mount(root);await settle()
    const html=htmlOf(root)
    assert.match(html,/未核验历史引用，不能作为当前证据/)
    assert.doesNotMatch(html,/篡改标题|篡改摘要|篡改正文|篡改说明/)
    assert.doesNotMatch(html,/版本匹配/)
  }finally{app.unmount()}
})

test('QuestionContextCard 正常当前引用仍显示原文与版本匹配',async()=>{
  const Card=await cardURL('card-normal')
  globalThis.__uiStore=reactive(storeBase());globalThis.__uiApi={}
  const ctx={id:'a'.repeat(32),kind:'text_quote',title:'所选文字',summary:'出处已核对',notice:'说明',excerpt:'原始引用文字',
    scope:{project_id:'p',analysis_revision:1,results_revision:1,data_version:'d'.repeat(64)},
    selection:{text:'原始引用文字',source:{kind:'help',help_id:'rag_help'}},source_url:'/tech',quote_unverified:false}
  const root={children:[]};const app=renderer.createApp(Card,{context:ctx})
  try{
    app.mount(root);await settle()
    const html=htmlOf(root)
    assert.match(html,/原始引用文字/)
    assert.match(html,/版本匹配/)
  }finally{app.unmount()}
})

let serial=0
async function mountScript(file,name,store,api){
  const {descriptor}=parse(await readFile(new URL(file,import.meta.url),'utf8'))
  const code=compileScript(descriptor,{id:`${name}-${++serial}`}).content
    .replace(/from ['"]([^'"]+)['"]/g,(_m,dep)=>'from '+JSON.stringify(dep==='vue'?vueURL:
      dep==='../stores/session'?dataURL(fixtures.store):dep==='../api/client'?dataURL(fixtures.api):
      dep==='../composables/useToast'?dataURL(fixtures.toast):new URL('../src/utils/traceRequest.js',import.meta.url).href))
  globalThis.__uiStore=reactive(store);globalThis.__uiApi=api;globalThis.__uiEvents=[]
  const Component=(await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64'))).default
  Component.render=()=>null
  const app=renderer.createApp(Component);const vm=app.mount({children:[]});await settle()
  return {state:vm.$.setupState,store:globalThis.__uiStore,app,events:globalThis.__uiEvents,settle}
}

for(const [file,name,method] of [['../src/components/MultiSourceTrace.vue','MultiSourceTrace','multiSource'],['../src/components/StationQuery.vue','StationQuery','queryStations']]){
  test(`${name} 仿真跳过响应标记 syntheticLimited 且不提交补充候选/显示限制`,async()=>{
    const store=storeBase();store.status={...store.status,data_identity:{kind:'synthetic'}}
    let sent=null
    const api={
      provinces: async () => ({provinces:['广东省']}),
      multiSource: async p => { sent=p; return {
        '仿真跳过外查':true,'数据身份':{kind:'synthetic'},
        '仿真使用限制':'当前为仿真/合成示例数据：不查询真实企业、排口、站点或外部服务。',
        '查询用途':'仿真数据仅作受控演示：不执行真实外查。',
        '综合污染源列表':[{'排名':1,'名称':'某某化工有限公司','数据源':'高德POI'}],
        '各数据源贡献':{'高德POI':1},'补充候选数':0,'站点数量':1,
        '站点列表':[{'站名':'真实站'}],'返回条数':1,'搜索半径_m':500,'搜索中心':[30,120]} },
      queryStations: async p => { sent=p; return {
        '仿真跳过外查':true,'数据身份':{kind:'synthetic'},
        '仿真使用限制':'当前为仿真/合成示例数据：不查询真实国控站点、不调用外部网络。',
        '站点数量':1,'站点列表':[{'站名':'真实站'}],'返回条数':1,'数据来源':'仿真'} },
    }
    const v=await mountScript(file,name,store,api)
    try{
      if(name==='MultiSourceTrace')v.state.candidatesText='名称,类型,纬度,经度\n某某化工有限公司,企业,30.028,120.786'
      await v.state.run();await v.settle()
      assert.equal(v.state.syntheticLimited,true)
      assert.equal(sent.candidates_csv,undefined)
      assert.match(v.state.data['仿真使用限制'],/不查询真实/)
      assert.match(v.events.at(-1),/仿真\/合成数据/)
    }finally{v.app.unmount()}
  })
}

test('MultiSourceTrace 非仿真结果保持原查询与补充候选提交',async()=>{
  const store=storeBase();let sent=null
  const api={multiSource:async p=>{sent=p;return {'综合污染源列表':[],'搜索半径_m':500,'数据身份':{kind:'unknown'}}}}
  const v=await mountScript('../src/components/MultiSourceTrace.vue','ms-normal',store,api)
  try{
    v.state.candidatesText='名称,类型,纬度,经度\n受控排口A,排口,30,120'
    await v.state.run();await v.settle()
    assert.equal(v.state.syntheticLimited,false)
    assert.match(sent.candidates_csv,/受控排口A/)
    assert.match(v.events.at(-1),/查询完成/)
  }finally{v.app.unmount()}
})
