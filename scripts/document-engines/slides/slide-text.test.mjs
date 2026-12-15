import assert from 'node:assert/strict'
import test from 'node:test'
import { browserMetrics } from './slide-text.mjs'

const fallback = {
  metrics: () => ({ ascent: 80, descent: 20, lineHeight: 120 }),
  measure: () => 110,
}
const style = { fontFamily: '갑', fontSizePx: 100, bold: true, italic: false }

test('measure with the same font and compensate for the paint baseline of missing faces', () => {
  const ctx = {
    measureText: (text) => ({ fontBoundingBoxDescent: 24, width: text === '한 글' ? 210 : 56 }),
  }
  const metrics = browserMetrics(
    fallback,
    ctx,
    (name) => name + ', sans-serif',
    () => 7,
  )
  assert.equal(metrics.metrics(style).descent, 31)
  assert.equal(metrics.measure('한 글', style), 210)
  assert.equal(ctx.font, 'bold 100px 갑, sans-serif')
  metrics.measure('a', { ...style, fontFamily: '을', bold: false, kerning: false })
  assert.equal(ctx.font, '100px 을, sans-serif')
  assert.equal(ctx.fontKerning, 'none')
})

test('missing or invalid canvas measurements fall back to deterministic metrics', () => {
  assert.equal(browserMetrics(fallback, null), fallback)
  const ctx = { measureText: () => ({ width: Number.NaN }) }
  const metrics = browserMetrics(
    fallback,
    ctx,
    () => 'sans-serif',
    () => 0,
  )
  assert.equal(metrics.metrics(style).descent, 20)
  assert.equal(metrics.measure('한 글', style), 110)
})
