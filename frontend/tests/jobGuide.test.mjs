import {test} from 'node:test'
import assert from 'node:assert/strict'
import {nextAction,simpleStepFor,guides} from '../src/utils/jobGuide.js'
import {readFileSync} from 'node:fs'

test('作业指引只依据本次检测状态，零预警不默认进入企业排查',()=>{
  const status={has_data:true,has_detection:true,black_spot_count:2}
  const go=change=>nextAction({...status,...change},false,false)[3]
  assert.equal(go({has_data:false}),'data')
  assert.equal(go({detection_outdated:true,analysis_done:true}),'/tech#black-spot-detect')
  assert.equal(go({has_detection:false}),'/tech#black-spot-detect')
  assert.equal(go({black_spot_count:0}),'/charts#time-series')
  assert.equal(go({}),'/charts#trace-map')
  assert.equal(go({analysis_status:'partial'}),'/chat')
  assert.equal(go({analysis_done:true}),'tasks')
  assert.equal(nextAction(status,true,true)[3],'/chat#agent-progress')
})

test('简易版把指引目标折叠到四步，专业页目标保持完整',()=>{
  assert.equal(simpleStepFor('data'),0)
  for(const target of ['/tech#black-spot-detect','/charts#time-series','/charts#trace-map'])
    assert.equal(simpleStepFor(target),1)
  for(const target of ['/chat','/chat#agent-progress'])assert.equal(simpleStepFor(target),2)
  assert.equal(simpleStepFor('tasks'),3)
  assert.equal(simpleStepFor('/river#river-pollution'),null)
})

test('指引中的每个模块均有对应页面锚点',()=>{
  const view=name=>readFileSync(new URL('../src/views/'+name+'View.vue',import.meta.url),'utf8')
  const pages={'/tech':view('Tech'),'/charts':view('Charts'),'/river':view('River')}
  for(const [,target] of guides){
    if(['data','tasks','/chat'].includes(target))continue
    const [route,anchor]=target.split('#')
    assert.ok(pages[route]?.includes(anchor),target)
  }
})
