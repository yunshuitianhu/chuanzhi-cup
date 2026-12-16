import test from 'node:test'
import assert from 'node:assert/strict'
import {
  TEXT_SIZE_KEY, applyTextSize, chartFontSize, chartLabelSize, normalizeTextSize, readTextSize, textSizeLabel,
} from '../src/utils/textSize.js'
import { readFileSync } from 'node:fs'

test('大字模式偏好：默认标准、只接受 large、可写入并可读回', () => {
  const store = new Map()
  const storage = { getItem: k => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)) }
  assert.equal(readTextSize(storage), 'standard')
  assert.equal(normalizeTextSize('huge'), 'standard')
  assert.equal(textSizeLabel('standard'), '标准字号')
  assert.equal(textSizeLabel('large'), '大字模式')
  const attrs = {}
  const doc = { documentElement: { setAttribute: (k, v) => { attrs[k] = v } } }
  assert.equal(applyTextSize('large', { doc, storage }), 'large')
  assert.equal(attrs['data-text-size'], 'large')
  assert.equal(store.get(TEXT_SIZE_KEY), 'large')
  assert.equal(readTextSize(storage), 'large')
  assert.equal(applyTextSize('standard', { doc, storage }), 'standard')
  assert.equal(attrs['data-text-size'], 'standard')
  assert.equal(readTextSize(storage), 'standard')
})

test('大字模式偏好读写失败不抛错', () => {
  const broken = { getItem() { throw new Error('blocked') }, setItem() { throw new Error('quota') } }
  assert.equal(readTextSize(broken), 'standard')
  assert.equal(applyTextSize('large', { doc: { documentElement: null }, storage: broken }), 'large')
})

test('图表字号令牌：标准 16、大字 18，图内显式刻度/图例字号跟随令牌', () => {
  assert.equal(chartFontSize('standard'), 16)
  assert.equal(chartFontSize('large'), 18)
  assert.equal(chartLabelSize(undefined), 16)
  assert.equal(chartLabelSize('large'), 18)
  for (const file of ['views/ChartsView.vue', 'components/CrossValidation.vue', 'views/RiverView.vue', 'components/BlackSpotResult.vue', 'components/PollutionPlayback.vue']) {
    const src = readFileSync(new URL('../src/' + file, import.meta.url), 'utf8')
    assert.doesNotMatch(src, /fontSize:\s*(16|18)\b/, file)
    assert.match(src, /fontSize: chartFont\.value/, file)
  }
  const util = readFileSync(new URL('../src/utils/textSize.js', import.meta.url), 'utf8')
  assert.doesNotMatch(util, /registerCharts|applyChartFontSize|collectCharts/)
})

test('样式表定义大字模式变量且正文不缩小', () => {
  const css = readFileSync(new URL('../src/styles/main.css', import.meta.url), 'utf8')
  const base = css.match(/:root\{([^}]*)\}/)[1]
  const large = css.match(/html\[data-text-size="large"\]\{([^}]*)\}/)[1]
  const px = (block, name) => Number(block.match(new RegExp(`--${name}:(\\d+)px`))[1])
  for (const name of ['font-body', 'font-content', 'font-control', 'font-small', 'font-label', 'font-key']) {
    assert.ok(px(large, name) > px(base, name), name)
  }
  assert.ok(px(base, 'font-body') >= 18)
  assert.ok(px(base, 'font-control') >= 17)
  assert.ok(px(base, 'font-label') >= 16)
  assert.ok(px(base, 'font-small') >= 15)
})
