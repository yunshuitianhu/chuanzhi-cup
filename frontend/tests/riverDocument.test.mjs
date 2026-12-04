import test from 'node:test'
import assert from 'node:assert/strict'
import { riverDocumentFilename } from '../src/utils/riverDocument.js'

test('river document filename keeps a readable river name and date', () => {
  const name = riverDocumentFilename('秦淮河', new Date(2026, 11, 4))
  assert.equal(name, '河道分析报告_秦淮河_20261204.docx')
})

test('river document filename strips path and control characters', () => {
  const name = riverDocumentFilename('测试/河:*?"<>|\r\n', new Date(2026, 0, 9))
  assert.equal(name, '河道分析报告_测试_河_20260109.docx')
  assert.ok(!name.includes('/'))
  assert.ok(!name.includes('\n'))
})

test('river document filename falls back when the name is empty', () => {
  assert.equal(riverDocumentFilename('   ', new Date(2026, 4, 1)), '河道分析报告_河道_20260501.docx')
  assert.equal(riverDocumentFilename(null, new Date(2026, 4, 1)), '河道分析报告_河道_20260501.docx')
})
