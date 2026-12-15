import assert from 'node:assert/strict'
import test from 'node:test'
import { inheritChartTextColor } from '../pack-viewer.mjs'

const horizontal = "color: inside ? '#FFFFFF' : (ov?.color ?? '#404040'),"

test('outside bar values use the point override, chart text, then the renderer default', () => {
  const input = "axis: '#404040',\n" + horizontal
  assert.equal(
    inheritChartTextColor(input),
    "axis: '#404040',\ncolor: inside ? '#FFFFFF' : (ov?.color ?? model.defaultTextColor ?? '#404040'),",
  )
})

test('a changed or ambiguous upstream expression needs a new rendering review', () => {
  for (const source of ['', horizontal.repeat(2), horizontal.replace('inside', 'other')]) {
    assert.throws(() => inheritChartTextColor(source), /bar labels/)
  }
})
