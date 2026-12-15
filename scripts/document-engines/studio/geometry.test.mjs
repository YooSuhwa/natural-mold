import assert from 'node:assert/strict'
import test from 'node:test'
import { imageOverlaps, cellOverflow, excerptText } from './geometry.mjs'

const cell = { x: 7, y: 8, w: 120, h: 60, cellIdx: 1 }
const table = {
  type: 'table', x: 5, y: 8, w: 300, h: 200,
  secIdx: 0, paraIdx: 41, controlIdx: 0, cells: [cell],
}
const icon = {
  type: 'image', secIdx: 0, paraIdx: 41, outerTableControlIdx: 0,
  cellIdx: 1, x: 8, y: 8, w: 16, h: 16,
}
const run = { secIdx: 0, parentParaIdx: 41, controlIdx: 0, cellIdx: 1, x: 28, y: 9, w: 19, h: 12 }

test('an inline picture fits its own cell without obscuring text', () => {
  assert.equal(imageOverlaps(icon, [run], [table]), false)
  assert.equal(imageOverlaps(icon, [{ ...run, x: 11 }], [table]), true)
  assert.equal(imageOverlaps({ ...icon, x: 124 }, [], [table]), true)
  assert.equal(imageOverlaps(icon, [], [{ ...table, paraIdx: 42 }]), true)
  assert.equal(imageOverlaps(icon, [], [{ ...table, secIdx: 1 }]), true)
  assert.equal(imageOverlaps(icon, [], [table, { ...table, controlIdx: 1 }]), true)
})

test('only an unanchored exact cell background may sit behind its label', () => {
  const bg = { type: 'image', x: 7, y: 8, w: 120, h: 60 }
  assert.equal(imageOverlaps(bg, [run], [table]), false)
  assert.equal(imageOverlaps({ ...bg, paraIdx: 41 }, [run], [table]), true)
  assert.equal(imageOverlaps({ ...bg, w: 110 }, [run], [table]), true)
  assert.equal(imageOverlaps(bg, [{ ...run, parentParaIdx: 42 }], [table]), true)
  assert.equal(imageOverlaps(bg, [{ ...run, cellIdx: 5 }], [table]), true)
  assert.equal(imageOverlaps(bg, [{ ...run, x: 122 }], [table]), true)
})

test('a label contained in a sibling shape still checks the actual shape boundaries', () => {
  const shape={type:'shape',secIdx:0,paraIdx:41,outerTableControlIdx:0,cellIdx:2,x:145,y:10,w:60,h:20}
  const label={...run,x:151,y:12}
  assert.equal(cellOverflow(label,cell,[shape]),false)
  assert.equal(cellOverflow({...label,x:199},cell,[shape]),true)
  assert.equal(cellOverflow(label,cell,[{...shape,paraIdx:43}]),true)
  assert.equal(cellOverflow({...label,y:22},cell,[shape]),true)
})

test('a label inside a polygon can still be clipped by the next row of its own column', () => {
  const head = { ...cell, y: 415.7, h: 21.9 }
  const sibling = { ...head, cellIdx: 2, x: 127, h: 32 }
  const cells = new Map([[1, head], [2, sibling]])
  const shape = { secIdx: 0, paraIdx: 41, outerTableControlIdx: 0, cellIdx: 1,
    x: 10, y: 419.4, w: 113, h: 21.9 }
  const label = { ...run, y: 430.4, h: 12.8 }
  assert.equal(cellOverflow(label,head,[shape],cells),true)
  assert.equal(cellOverflow({...label,y:424},head,[shape],cells),false)
  const other = { ...shape, cellIdx: 2, x: 130 }
  assert.equal(cellOverflow({...label,x:151},head,[other],cells),false)
  assert.equal(cellOverflow({...label,x:151},head,[other],new Map([[2,{ ...sibling, h:21.9 }]])),true)
})

test('page excerpts distinguish line breaks and table cells from styled inline text', () => {
  const run = { x: 143.6, y: 783.7, h: 12.5, w: 20, paraIdx: 0, cellIdx: 1, text: '협의' }
  assert.equal(excerptText([
    run,
    { ...run, x: 163.6, y: 784.2, text: '로' },
    { ...run, y: 801.5, text: '정한다.' },
    { ...run, y: 801.5, cellIdx: 2, text: '담당\u00a0미정' },
  ]), '협의로 정한다. 담당 미정')
  assert.equal(excerptText([]), '')
})
