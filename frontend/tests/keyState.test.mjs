import test from 'node:test'
import assert from 'node:assert/strict'
import {
  KEY_ROWS, KEY_APPLY_URLS, cleanKeyValue, isKeyProvider, keyRows, keyTag, testResultText, validKeyValue,
} from '../src/utils/keyState.js'

test('未配置、已填写未验证和已验证分开显示，并标明会话或服务器来源', () => {
  const rows = keyRows(
    { deepseek: true, amap: false, starcloud: true },
    {
      deepseek: { configured: true, verified: false, source: 'session' },
      amap: { configured: false, verified: false, source: 'none' },
      starcloud: { configured: true, verified: true, source: 'server' },
    },
  )
  assert.deepEqual(rows.map((row) => row.key), ['deepseek', 'amap', 'starcloud'])
  assert.equal(rows[0].source, 'session')
  assert.equal(keyTag(rows[0]), '已填写（未验证） · 仅本次网页会话（刷新仍有效，服务重启需重填）')
  assert.equal(keyTag(rows[1]), '未配置（可选）')
  assert.equal(rows[2].source, 'server')
  assert.equal(keyTag(rows[2]), '已验证 · 服务器默认')
  assert.equal(rows[2].verified, true)
  assert.equal(rows[0].verified, false)
})

test('AI 功能所需密钥缺失时说明需要配置', () => {
  const rows = keyRows({}, {})
  assert.equal(keyTag(rows[0]), '未配置（AI功能需要）')
  assert.equal(rows[0].required, true)
  assert.equal(rows[0].source, 'none')
})

test('旧响应没有 source 字段时：已配置按服务器默认显示，不当作会话密钥', () => {
  const [deepseek] = keyRows({ deepseek: true }, { deepseek: { configured: true, verified: false } })
  assert.equal(deepseek.source, 'server')
  assert.equal(keyTag(deepseek), '已填写（未验证） · 服务器默认')
})

test('notice 只透传字符串，缺失时为空；测试提示不推断成功', () => {
  const rows = keyRows({ deepseek: true }, {
    deepseek: { configured: true, verified: false, notice: '已填写，尚未验证' },
    amap: { notice: null },
  })
  assert.equal(rows[0].notice, '已填写，尚未验证')
  assert.equal(rows[1].notice, '')
  assert.equal(testResultText({ ok: false }), '')
  assert.equal(testResultText(rows[0]), '已填写，尚未验证')
  assert.match(testResultText({ ok: true, verified: false, notice: '' }), /尚未测试/)
  assert.equal(testResultText({ ok: true, verified: true, notice: '连接测试成功。' }), '连接测试成功。')
  assert.equal(testResultText({ ok: true, verified: false, notice: '连接测试失败，请检查网络、密钥、权限及额度。' }),
    '连接测试失败，请检查网络、密钥、权限及额度。')
})

test('服务名、申请链接与输入格式校验', () => {
  assert.deepEqual(KEY_ROWS.map((row) => row.key), ['deepseek', 'amap', 'starcloud'])
  for (const row of KEY_ROWS) {
    assert.match(row.applyUrl, /^https:\/\//)
    assert.equal(KEY_APPLY_URLS[row.key], row.applyUrl)
  }
  assert.equal(isKeyProvider('deepseek'), true)
  assert.equal(isKeyProvider('openai'), false)
  assert.equal(isKeyProvider(null), false)
  assert.equal(cleanKeyValue('  sk-test  '), 'sk-test')
  assert.equal(validKeyValue('  sk-test-1234  '), true)
  assert.equal(validKeyValue('sk-test'), false, '少于 8 位视为无效')
  assert.equal(validKeyValue('1234567'), false)
  assert.equal(validKeyValue('12345678'), true)
  assert.equal(validKeyValue(''), false)
  assert.equal(validKeyValue('   '), false)
  assert.equal(validKeyValue('密钥密钥密钥密钥'), false)
  assert.equal(validKeyValue('abc defgh'), false, '含空格无效')
  assert.equal(validKeyValue('a'.repeat(2049)), false)
  assert.equal(validKeyValue('a'.repeat(2048)), true)
})
