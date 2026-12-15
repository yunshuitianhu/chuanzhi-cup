import test from 'node:test'
import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
import {parse,compileScript} from '@vue/compiler-sfc'
import {renderToString} from 'vue/server-renderer'
import {h} from 'vue'
import ts from 'typescript'

test('frame review keeps original numbers, distinguishes missing readings and counts conflicts', async () => {
  const source = await readFile(new URL('../src/components/FrameEvents.vue', import.meta.url), 'utf8')
  const script = compileScript(parse(source).descriptor, {id:'events', inlineTemplate:true})
  const js = ts.transpile(script.content, {module:ts.ModuleKind.ESNext, target:ts.ScriptTarget.ES2022})
    .replace(/from ['"]vue['"]/g, 'from ' + JSON.stringify(import.meta.resolve('vue')))
  const component = await import('data:text/javascript;base64,' + Buffer.from(js).toString('base64'))
  const event = {frame:2, kind:'两者均触发', seconds:5, aligned:'10:00:05', nearest:0.25,
    count:1, ammonia:null, oxygen:0}
  const html = await renderToString(h(component.default, {events:[event,
    {...event, frame:7, kind:'仅传感器预警'}]}))
  for (const label of ['#7', '只看不一致（1 帧）', '0.000', '—', '0.25 s']) {
    assert.ok(html.includes(label), label)
  }
})
