import test from 'node:test'
import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
import {CLOCK_CORRECTION_NOTE, CLOCK_CORRECTION_EXAMPLES, CLOCK_CORRECTION_SHORT, clockCorrectionLabel} from '../src/utils/clockCorrection.js'

test('时钟修正说明：记录时间＋修正秒数，正向后移、负向前移', () => {
  assert.match(CLOCK_CORRECTION_NOTE, /记录时间＋修正秒数/)
  assert.match(CLOCK_CORRECTION_NOTE, /正值把记录时间向后移/)
  assert.match(CLOCK_CORRECTION_NOTE, /负值向前移/)
  assert.match(CLOCK_CORRECTION_SHORT, /记录时间＋修正秒数/)
})

test('快慢钟正负例：仪器钟偏慢填 +N（记录时间＋N 秒后移），偏快填 −N（记录时间−N 秒前移）', () => {
  // 仪器钟偏慢 120 秒：实际时间 = 记录时间 + 120 秒 → 填 +120
  assert.match(CLOCK_CORRECTION_EXAMPLES, /偏慢 N 秒.*填 \+N/)
  assert.match(CLOCK_CORRECTION_EXAMPLES, /偏快 N 秒.*填 −N/)
  assert.equal(clockCorrectionLabel(0), '时钟修正 0 s（记录时间＋0 秒，不移动）')
  assert.match(clockCorrectionLabel(120), /\+120 s.*记录时间＋120 秒.*向后移/)
  assert.match(clockCorrectionLabel(-120), /−120 s.*记录时间−120 秒.*向前移/)
  assert.match(clockCorrectionLabel(3600), /\+3600 s/)
  assert.match(clockCorrectionLabel(undefined), /0 s/)
  assert.match(clockCorrectionLabel('NaN'), /0 s/)
  // 非有限输入按 0 显示，不渲染 NaN
  assert.doesNotMatch(clockCorrectionLabel(Infinity), /Infinity|NaN/)
})

test('显示文案接入配准与对照组件，且算法保持“相对时间 = 记录时间 − 原点 + 修正”', async () => {
  const cruise = await readFile(new URL('../src/components/CruiseAlignment.vue', import.meta.url), 'utf8')
  assert.match(cruise, /CLOCK_CORRECTION_NOTE/)
  assert.match(cruise, /CLOCK_CORRECTION_EXAMPLES/)
  assert.match(cruise, /时钟修正为“记录时间＋修正秒数”/)
  const comparison = await readFile(new URL('../src/components/SourceComparison.vue', import.meta.url), 'utf8')
  assert.match(comparison, /仪器时钟修正 秒（记录时间＋修正秒数）/)
  assert.ok(comparison.includes('{{CLOCK_CORRECTION_NOTE}}{{CLOCK_CORRECTION_EXAMPLES}}'))
  assert.match(comparison, /clockCorrectionLabel\(result\.reference\?\.time_offset_s\)/)
  // 算法未改：后端仍在相对时间上直接加 time_offset_s/3600
  const alignment = await readFile(new URL('../../river_model/cruise_alignment.py', import.meta.url), 'utf8')
  assert.ok(alignment.includes("relative = np.asarray((times-origin.tz_convert('UTC')).total_seconds(), dtype=float)/3600+time_offset_s/3600"), '算法保持相对时间+修正')
})
