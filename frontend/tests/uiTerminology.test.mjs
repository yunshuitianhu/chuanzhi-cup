// 术语/中文化/折叠与草稿安全：仅显示层映射、未知值原样显示、不保存过期证据。
import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {
  COMPARISON_STATUS_LABELS, comparisonHeadline, comparisonStatusText, matchedSummary, predictedLabel, scenarioVerdictLabel,
} from '../src/utils/sourceLabels.js'
import {
  INPUTS_KEY, clearComparisonInputs, loadComparisonInputs, sanitizeInputs, saveComparisonInputs,
} from '../src/utils/comparisonDraft.js'

const read=file=>readFileSync(new URL('../src/'+file,import.meta.url),'utf8')
const memory=()=>{const m=new Map();return {m,getItem:k=>m.has(k)?m.get(k):null,setItem:(k,v)=>m.set(k,String(v)),removeItem:k=>m.delete(k)}}

test('对照状态中文化：已知状态有中文，未知状态原样显示不编造',()=>{
  for(const [key,label] of Object.entries(COMPARISON_STATUS_LABELS)){
    assert.match(label,/[\u4e00-\u9fff]/,key)
    assert.equal(comparisonStatusText(key),label)
  }
  assert.equal(comparisonStatusText('brand_new'),'brand_new')
  assert.equal(comparisonStatusText(null),'—')
  assert.match(comparisonHeadline({status:'ambiguous',relative_groups:[{labels:['零负荷','候选A']},{labels:['候选B']}]}),/本次仍有 3 个情景无法区分，包含零负荷/)
  assert.match(comparisonHeadline({status:'distinguishable_groups',relative_groups:[{labels:['零负荷']},{labels:['候选A']}]}),/可区分为 2 组/)
  assert.match(comparisonHeadline({status:'baseline_only'}),/保留无新增源假设/)
  assert.match(comparisonHeadline({status:'insufficient_evidence'}),/证据不足/)
  assert.equal(comparisonHeadline(null),'')
})

test('可对照统计与情景结论、预测键的中文标签',()=>{
  assert.equal(matchedSummary({evidence:{matched:12,records:20,excluded:8}}),'12 / 20 条可对照，8 条排除')
  assert.equal(matchedSummary({evidence:{matched:3,records:3}}),'3 / 3 条可对照，0 条排除')
  assert.equal(scenarioVerdictLabel({within:true}),'容限内')
  assert.equal(scenarioVerdictLabel({within:false}),'超出容限')
  assert.equal(scenarioVerdictLabel({within:null}),'未判定')
  assert.equal(predictedLabel(null,'zero_load'),'零负荷（无新增源基线）')
  assert.equal(predictedLabel(null,'hyp_x'),'hyp_x')
  assert.equal(predictedLabel({hypothesis_id:'hyp_x',display_label:'上游背景源'},'hyp_x'),'上游背景源')
})

test('对照输入草稿只保存白名单输入与项目范围键，不保存对照令牌/结果/确认',()=>{
  const storage=memory()
  const saved=saveComparisonInputs(storage,'ws1:projA',{
    loadKg:'120',toleranceMgL:'0.2',toleranceBasis:'预先设定',referencePathText:'[[30,120],[30.001,120]]',
    candidates:[{id:'c1',chainage:'150',edited:true},{id:'c2'},null],comparison_id:'f'.repeat(32),result:{status:'ambiguous'},confirmed:true,
  })
  assert.equal(saved,true)
  const raw=JSON.parse(storage.m.get(INPUTS_KEY))
  assert.equal(raw.scope,'ws1:projA')
  assert.equal(raw.inputs.comparison_id,undefined)
  assert.equal(raw.inputs.result,undefined)
  assert.equal(raw.inputs.confirmed,undefined)
  assert.deepEqual(raw.inputs.candidates,[{id:'c1',chainage:'150',edited:true},{id:'c2',chainage:'',edited:false}])
  const loaded=loadComparisonInputs(storage,'ws1:projA')
  assert.equal(loaded.loadKg,'120');assert.equal(loaded.candidates.length,2)
  // 不同项目范围不恢复
  assert.equal(loadComparisonInputs(storage,'ws1:projB'),null)
  // 空输入移除草稿
  assert.equal(saveComparisonInputs(storage,'ws1:projA',{candidates:[],loadKg:''}),false)
  assert.equal(storage.m.has(INPUTS_KEY),false)
  clearComparisonInputs(storage)
  assert.equal(sanitizeInputs('text'),null)
  assert.equal(sanitizeInputs({candidates:[{id:'x'.repeat(500)}]}),null)
})

test('简易版与首页：主导航动作、样例预选不自动载入、过时提示',()=>{
  const results=read('components/simple/SimpleResults.vue')
  assert.match(results,/查看预警记录/);assert.match(results,/查看指标趋势/)
  assert.match(results,/采样记录地图/)
  assert.match(results,/上一条预警/);assert.match(results,/下一条预警/)
  assert.match(results,/fold-panel/);assert.match(results,/表格默认折叠|监测数据表格（前/)
  assert.match(results,/预警采样点和聚类属于规则派生线索，不是已确认污染源/)
  const welcome=read('views/WelcomeView.vue')
  assert.match(welcome,/to="\/simple\?sample=S04#simple-data"/)
  assert.match(welcome,/选择样例不会自动载入，也不会覆盖当前作业/)
  const view=read('views/SimpleView.vue')
  assert.match(view,/:labels="stepLabels"/)
  assert.match(view,/\/\^S\\d\{2\}\$\//)
  const stepper=read('components/simple/SimpleStepper.vue')
  assert.match(stepper,/simple-step-compact/)
  assert.match(stepper,/simple-step-toggle/);assert.match(stepper,/aria-expanded="expanded"/)
  const retest=read('components/SourceRetestDraft.vue')
  assert.match(retest,/原对照令牌在刷新或离开页面后已失效/)
  assert.match(retest,/对照有效 · /)
  const comparison=read('components/SourceComparison.vue')
  assert.match(comparison,/重新填入上次参数继续核对/)
  assert.match(comparison,/可恢复上次填写的对照参数（尚未填入，未运行，需重新确认）/)
  assert.match(comparison,/核对原始证据/)
  assert.match(comparison,/showAllIds/)
})

test('文案术语：不再出现 DeepSeek Key 提示、阶段A 标题、正演/反演可见按钮',()=>{
  const chat=read('views/ChatView.vue')
  assert.match(chat,/未配置服务端模型密钥/)
  assert.doesNotMatch(chat,/DeepSeek Key/)
  const candidates=read('components/SourceCandidates.vue')
  assert.match(candidates,/原始综合污染指数（无量纲，不是浓度）/)
  assert.match(candidates,/还需补充的资料/);assert.match(candidates,/数据边界与说明/)
  assert.doesNotMatch(candidates,/阶段A数据边界/)
  const guide=read('utils/jobGuide.js')
  assert.match(guide,/正向试算验证/);assert.match(guide,/单源反推验证/)
  const cruise=read('components/CruiseAlignment.vue')
  assert.match(cruise,/还不能提交配准：尚未完成 03 污染模拟/)
  assert.match(cruise,/去完成 03 污染模拟/)
  assert.match(cruise,/预览该片段/);assert.match(cruise,/人工确认，填入候选起止/)
  assert.match(cruise,/高级配准参数/)
  assert.doesNotMatch(cruise,/T=0（|模拟T=0的绝对时间/)
})

test('推荐片段前端不残留写死的记录编号建议',()=>{
  const cruise=read('components/CruiseAlignment.vue')
  // 仅初始占位 start=0,end=1；不出现“推荐 0-451”类硬编码
  assert.doesNotMatch(cruise,/451|1317|1569/)
  assert.match(cruise,/api\.cruiseSuggestions/)
})
