// 渲染实际Vue组件，检查控件不再落进浏览器的惰性HTML template容器。
import test from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'vite'
import { createSSRApp } from 'vue'
import { renderToString } from '@vue/server-renderer'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

globalThis.localStorage = { getItem:()=>null, setItem:()=>{}, removeItem:()=>{} }
const server=await createServer({configLoader:'runner',server:{middlewareMode:true,hmr:false,ws:false},optimizeDeps:{noDiscovery:true,entries:[]},appType:'custom',logLevel:'error',mode:'test'})
test.after(async()=>{await server.close()})
const { default:RiverView }=await server.ssrLoadModule('/src/views/RiverView.vue')
const { useSessionStore }=await server.ssrLoadModule('/src/stores/session.js')
test('联合对照展示零值、负增益和情景无法区分的边界',async()=>{
  const {default:Results}=await server.ssrLoadModule('/src/components/ScenarioResults.vue')
  const point={record_id:0,time_h:0,chainage_m:200,measured_mgL:0}
  const row={label:'零负荷',requested_m:null,effective_m:null,rmse_mgL:0,gain_mgL:0,within:true,
    worst:{...point,simulated_mgL:0}}
  const data={verdict:'无法区分',matched:3,constituent:'do',pollutant_type:'ammonia',load_kg:1,
    source_start_h:0,duration_min:5,tolerance_mgL:.1,contrast:null,scenarios:[row]}
  const render=()=>renderToString(createSSRApp(Results,{data}))
  assert.match(await render(),/无法区分[\s\S]*溶解氧[\s\S]*#0 · 0 → 0[\s\S]*没有预测差异/)
  data.scenarios.push({...row,label:'备选1',requested_m:101,effective_m:100,rmse_mgL:.02,gain_mgL:-.02})
  data.contrast={...point,spread_mgL:.02,values:[{label:'备选1',mgL:.02}]}
  assert.match(await render(),/101 → 100[\s\S]*-0.02[\s\S]*优先复核记录 #0[\s\S]*备选1 0.02/)
})
test('河道模型默认显示流程入口，无数据也能打开对应的手工建模和污染事件控件',async()=>{
  const pinia=createPinia(),app=createSSRApp(RiverView);app.use(pinia)
  const router=createRouter({history:createMemoryHistory(),routes:[{path:'/river',name:'river',component:{render:()=>null}}]})
  await router.push('/river');app.use(router)
  const menu=await renderToString(app)
  assert.match(menu,/参数来源[\s\S]*配置与水动力[\s\S]*污染情景/)
  assert.equal((menu.match(/class="model-step-arrow"/g)||[]).length,2)
  assert.doesNotMatch(menu,/class="river-workspace"/)
  assert.match(menu,/未载入走航数据，直接从 02 开始/)
  assert.match(menu,/<a[^>]*href="\/river#river-hydrodynamics"[^>]*class="[^"]*recommended-start/)
  useSessionStore(pinia).status.has_data=true
  const loadedMenu=await renderToString(app)
  assert.match(loadedMenu,/已载入走航数据，建议从 01 开始/)
  assert.match(loadedMenu,/<a[^>]*href="\/river#river-parameters"[^>]*class="[^"]*recommended-start/)
  useSessionStore(pinia).status.has_data=false
  await router.push('/river#river-parameters')
  const parameters=await renderToString(app)
  assert.match(parameters,/<a[^>]*href="\/river#river-hydrodynamics"[^>]*>\s*下一步：02 配置与水动力/)
  await router.push('/river#river-hydrodynamics')
  const html=await renderToString(app)
  assert.doesNotMatch(html,/<template(?:\s|>)/i)
  for(const label of ['河段名称','参考水面宽','初始化模型','运行水动力']) {
    assert.ok(html.includes(label),`missing visible control: ${label}`)
  }
  assert.ok((html.match(/<input\b/g)||[]).length>=19)
  assert.match(html,/class="river-workspace"/)
  assert.doesNotMatch(html,/模拟污染事件|河道参数自动检测/)
  await router.push('/river#river-pollution')
  const pollution=await renderToString(app)
  for(const label of ['模拟污染事件','排放开始 h','水质网格细分','4 倍（默认）']) {
    assert.ok(pollution.includes(label),`missing visible control: ${label}`)
  }
  assert.doesNotMatch(pollution,/初始化模型|河段名称/)
})

test('独立网格明确区分水动力断面与细分水质节点',async()=>{
  const {default:Resolution}=await server.ssrLoadModule('/src/components/NumericalResolution.vue')
  const html=await renderToString(createSSRApp(Resolution,{diagnostics:{requested_dt_s:60,
    grid_nodes:397,hydro_grid_nodes:100,wq_refinement:4,min_spacing_m:15.15,max_spacing_m:15.15}}))
  assert.match(html,/水动力断面 100 个/)
  assert.match(html,/共 397 个计算节点/)
  assert.match(html,/未增加实测断面信息/)
})

test('数值分辨率区分请求步长与实际子步，并保留零值',async()=>{
  const {default:Resolution}=await server.ssrLoadModule('/src/components/NumericalResolution.vue')
  const html=await renderToString(createSSRApp(Resolution,{diagnostics:{requested_dt_s:60,
    actual_min_dt_s:.5,actual_max_dt_s:2,transport_substeps:420,grid_nodes:81,
    min_spacing_m:10,max_spacing_m:20,dispersion_min_m2s:0,dispersion_max_m2s:12.6}}))
  assert.match(html,/请求步长 60\.000 s/)
  assert.match(html,/实际输移子步 0\.500–2\.000 s/)
  assert.match(html,/0\.000–12\.600/)
  assert.match(html,/质量守恒不能代替精度验证/)
})

test('旧模拟没有分辨率时明确提示，不补造默认步长',async()=>{
  const {default:Resolution}=await server.ssrLoadModule('/src/components/NumericalResolution.vue')
  const html=await renderToString(createSSRApp(Resolution,{diagnostics:{}}))
  assert.match(html,/本结果未记录数值分辨率/)
  assert.doesNotMatch(html,/请求步长 60/)
})

test('任务进度提供停止按钮与中文工具阶段，结束后不再显示停止',async()=>{
  const {default:Progress}=await server.ssrLoadModule('/src/components/AgentProgress.vue')
  const run={run_id:'controlled',busy:true,status:'running',turn:1,tool_count:1,
    steps:[{id:'step',name:'find_black_spots',status:'running',elapsed_s:1.2}]}
  const running=await renderToString(createSSRApp(Progress,{run,elapsed:2.4}))
  assert.match(running,/停止本轮/);assert.match(running,/筛查异常点/);assert.match(running,/2秒/)
  const ended=await renderToString(createSSRApp(Progress,{run:{...run,busy:false,status:'cancelled',stop_requested:true,stage:'本轮已停止',
    steps:[{...run.steps[0],status:'cancelled'}]},elapsed:3}))
  assert.doesNotMatch(ended,/停止本轮/);assert.match(ended,/已停止/)
  assert.doesNotMatch(ended,/等待当前调用收尾|仍保持锁定/)
})

test('新回答提供证据入口，历史与未完成回答不补造入口',async()=>{
  const {default:Bubble}=await server.ssrLoadModule('/src/components/ChatBubble.vue')
  async function render(props) {
    const app=createSSRApp(Bubble,{role:'assistant',content:'氨氮均值为0。',...props});app.use(createPinia())
    return renderToString(app)
  }
  assert.match(await render({evidence:{id:'actual-bundle'}}),/查看本轮数据与工具证据/)
  assert.doesNotMatch(await render({}),/查看本轮数据与工具证据/)
  assert.doesNotMatch(await render({evidence:{id:'actual-bundle'},incomplete:true}),/查看本轮数据与工具证据/)
  assert.doesNotMatch(await render({role:'user',evidence:{id:'foreign'}}),/查看本轮数据与工具证据/)
})

test('工具和报告中的HTML仅显示为文本',async()=>{
  const {default:Bubble}=await server.ssrLoadModule('/src/components/ChatBubble.vue')
  const app=createSSRApp(Bubble,{role:'assistant',content:'<img src=x onerror="alert(1)">'})
  app.use(createPinia())
  const html=await renderToString(app)
  assert.doesNotMatch(html,/<img\b/)
  assert.match(html,/&lt;img/)
})

test('报告安全排版与原文入口并存，工具日志保持纯文本',async()=>{
  const {default:Bubble}=await server.ssrLoadModule('/src/components/ChatBubble.vue')
  async function render(role) {
    const app=createSSRApp(Bubble,{role,content:'## 受控报告\n\n**DO为0**'});app.use(createPinia())
    return renderToString(app)
  }
  const report=await render('assistant')
  assert.match(report,/<h2>受控报告<\/h2>/);assert.match(report,/<strong>DO为0<\/strong>/)
  assert.match(report,/查看原文/)
  assert.doesNotMatch(await render('tool'),/<h2>|查看原文/)
})
