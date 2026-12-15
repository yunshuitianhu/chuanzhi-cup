import test from 'node:test'
import assert from 'node:assert/strict'
import {fileURLToPath} from 'node:url'
import {createServer} from 'vite'
import {createSSRApp} from 'vue'
import {renderToString} from '@vue/server-renderer'
import {createPinia} from 'pinia'
import {createRouter,createMemoryHistory} from 'vue-router'
const server=await createServer({configLoader:'runner',server:{middlewareMode:true,hmr:false,ws:false},optimizeDeps:{noDiscovery:true,entries:[]},appType:'custom',logLevel:'error',mode:'test',resolve:{alias:[{find:'leaflet/dist/leaflet.css',replacement:fileURLToPath(new URL('./fixtures/mapLayerStub.js',import.meta.url))},{find:/^leaflet$/,replacement:fileURLToPath(new URL('./fixtures/mapLayerStub.js',import.meta.url))}]}})
test.after(()=>server.close())
test('无Key的AI界面明确降级并禁用发起按钮，不产生伪回答',async()=>{
 globalThis.localStorage={getItem:()=>null,setItem:()=>{},removeItem:()=>{}}
 globalThis.requestAnimationFrame=()=>0
 globalThis.cancelAnimationFrame=()=>{}
 const {default:C}=await server.ssrLoadModule('/src/components/simple/SimpleAIInsight.vue')
 const app=createSSRApp(C);app.use(createPinia())
 const router=createRouter({history:createMemoryHistory(),routes:[{path:'/simple',component:{render:()=>null}}]})
 await router.push('/simple');app.use(router)
 const html=await renderToString(app)
 assert.match(html,/基础检测可用/);assert.match(html,/disabled/);assert.match(html,/确认发送/)
})

test('简易表格保留0与缺测，转义导入文本',async()=>{
 const {default:C}=await server.ssrLoadModule('/src/components/simple/SimpleDataTable.vue')
 const {useSessionStore}=await server.ssrLoadModule('/src/stores/session.js')
 const pinia=createPinia(),store=useSessionStore(pinia)
 store.preview={columns:['ammonia_nitrogen','ph','datetime'],rows:[{ammonia_nitrogen:0,ph:null,datetime:'<unsafe>'}],total:1}
 const app=createSSRApp(C);app.use(pinia)
 const html=await renderToString(app)
 assert.match(html,/>0<\/td>/);assert.match(html,/缺测/);assert.match(html,/&lt;unsafe&gt;/)
})
test('简易版第2步提供排查可能来源入口与显著仿真标识',async()=>{
 globalThis.localStorage={getItem:()=>null,setItem:()=>{},removeItem:()=>{}}
 globalThis.requestAnimationFrame=()=>0
 globalThis.cancelAnimationFrame=()=>{}
 const {default:C}=await server.ssrLoadModule('/src/components/simple/SimpleResults.vue')
 const {useSessionStore}=await server.ssrLoadModule('/src/stores/session.js')
 const pinia=createPinia(),store=useSessionStore(pinia)
 store.ready=true
 store.status={has_data:true,has_detection:true,detection_outdated:false,rows:10,black_spot_count:2,
  analysis_revision:1,results_revision:0,data_identity:{kind:'synthetic'},
  sample_meta:{id:'S04',data_kind:'synthetic'},time_range:['2026-01-01','2026-01-02']}
 store.blackSpots={result:{'聚类热点数':1},cluster_fields:[]}
 store.preview={columns:[],rows:[],total:0}
 const app=createSSRApp(C);app.use(pinia)
 const router=createRouter({history:createMemoryHistory(),routes:['/simple','/charts','/river','/tech'].map(path=>({path,component:{render:()=>null}}))})
 await router.push('/simple');app.use(router)
 const html=await renderToString(app)
 assert.match(html,/排查可能来源/)
 assert.match(html,/仿真示例数据/)
 assert.match(html,/请选择预警采样记录/)
 assert.match(html,/本次没有筛查预警点/)
 assert.match(html,/操作指引/)
})
test('进入建议页不创建任务，明确人工确认与未实施身份',async()=>{
 const {default:C}=await server.ssrLoadModule('/src/components/simple/SimpleNextActions.vue')
 const app=createSSRApp(C);app.use(createPinia());app.component('RouterLink',{template:'<a><slot /></a>'})
 const html=await renderToString(app)
 assert.match(html,/显式保存后/);assert.match(html,/并非 AI 生成结论/);assert.doesNotMatch(html,/class="investigation-board"/)
})
