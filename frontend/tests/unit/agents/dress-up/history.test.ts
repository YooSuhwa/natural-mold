import type { Appearance } from '@moldy/moldy-character/appearance'
import {
  moveHistory,
  startHistory,
  type DressUpHistory,
  type DressUpManner,
} from '@/lib/agents/dress-up/history'

const START: Appearance = {
  tint: '#7cbcf0',
  shape: 'normal',
  top: 'none',
  head: 'none',
  face: 'none',
  neck: 'none',
  hand: 'none',
}

function change(
  state: DressUpHistory,
  part: Partial<Appearance>,
  manner: DressUpManner = 'pick',
): DressUpHistory {
  return moveHistory(state, { type: 'change', look: { ...state.now, ...part }, manner })
}

describe('moveHistory', () => {
  it('goes back and forward through every look', () => {
    let state = change(startHistory(START), { head: 'beret' })
    state = change(state, { face: 'glasses' })
    state = moveHistory(state, { type: 'undo' })
    expect(state.now).toEqual({ ...START, head: 'beret' })
    state = moveHistory(state, { type: 'undo' })
    expect(state.now).toEqual(START)
    expect(moveHistory(state, { type: 'undo' })).toBe(state)
    state = moveHistory(moveHistory(state, { type: 'redo' }), { type: 'redo' })
    expect(state.now).toEqual({ ...START, head: 'beret', face: 'glasses' })
    expect(moveHistory(state, { type: 'redo' })).toBe(state)
  })

  it('drops the undone looks once something else is picked', () => {
    let state = change(change(startHistory(START), { head: 'beret' }), { head: 'crown' })
    state = change(moveHistory(state, { type: 'undo' }), { neck: 'scarf' })
    expect(state.future).toEqual([])
    expect(state.now).toEqual({ ...START, head: 'beret', neck: 'scarf' })
  })

  it('does not count picking the same look again as a step', () => {
    const state = change(startHistory(START), { head: 'beret' })
    expect(change(state, { head: 'beret' })).toBe(state)
    expect(change(state, { tint: START.tint.toUpperCase() }).past).toHaveLength(1)
  })

  it('undoes one whole slide at a time', () => {
    let state = startHistory(START)
    for (const tint of ['#7cbcf1', '#7cbcf2', '#7cbcf3']) state = change(state, { tint }, 'slide')
    expect(state.past).toHaveLength(1)
    state = moveHistory(state, { type: 'settle' })
    for (const tint of ['#7cbcf4', '#7cbcf5']) state = change(state, { tint }, 'slide')
    expect(state.past).toHaveLength(2)
    state = moveHistory(state, { type: 'undo' })
    expect(state.now.tint).toBe('#7cbcf3')
    expect(moveHistory(state, { type: 'undo' }).now.tint).toBe(START.tint)
  })

  it('starts a new step when a slide follows a pick or an undo', () => {
    let state = change(startHistory(START), { tint: '#7cbcf1' }, 'slide')
    state = change(state, { head: 'beret' })
    state = change(state, { tint: '#7cbcf2' }, 'slide')
    expect(state.past).toHaveLength(3)
    state = change(moveHistory(state, { type: 'undo' }), { tint: '#7cbcf4' }, 'slide')
    expect(moveHistory(state, { type: 'undo' }).now).toEqual({
      ...START,
      tint: '#7cbcf1',
      head: 'beret',
    })
  })

  it('remembers how the latest look was chosen for the stage motion', () => {
    const state = change(startHistory(START), { head: 'beret' }, 'swirl')
    expect(state.manner).toBe('swirl')
    expect(moveHistory(state, { type: 'undo' }).manner).toBe('pick')
  })

  it('keeps a bounded number of steps', () => {
    let state = startHistory(START)
    for (let turn = 0; turn < 90; turn++)
      state = change(state, { tint: `#0000${turn.toString(16).padStart(2, '0')}` })
    expect(state.past).toHaveLength(60)
    expect(state.now.tint).toBe('#000059')
  })
})
