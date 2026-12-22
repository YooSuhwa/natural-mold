import { sameAppearance, type Appearance } from '@moldy/moldy-character/appearance'

export type DressUpManner = 'pick' | 'swirl' | 'slide'

export interface DressUpHistory {
  past: Appearance[]
  now: Appearance
  future: Appearance[]
  manner: DressUpManner
  sliding: boolean
}

export type DressUpMove =
  | { type: 'change'; look: Appearance; manner: DressUpManner }
  | { type: 'settle' }
  | { type: 'undo' }
  | { type: 'redo' }

const LONGEST_PAST = 60

export function startHistory(look: Appearance): DressUpHistory {
  return { past: [], now: look, future: [], manner: 'pick', sliding: false }
}

export function moveHistory(state: DressUpHistory, move: DressUpMove): DressUpHistory {
  const { past, now, future } = state
  if (move.type === 'settle') return state.sliding ? { ...state, sliding: false } : state
  if (move.type === 'undo') {
    const back = past.at(-1)
    if (!back) return state
    return {
      past: past.slice(0, -1),
      now: back,
      future: [now, ...future],
      manner: 'pick',
      sliding: false,
    }
  }
  if (move.type === 'redo') {
    const [next, ...rest] = future
    if (!next) return state
    return { past: [...past, now], now: next, future: rest, manner: 'pick', sliding: false }
  }
  if (sameAppearance(now, move.look)) return state
  const sliding = move.manner === 'slide'
  return {
    past: sliding && state.sliding ? past : [...past, now].slice(-LONGEST_PAST),
    now: move.look,
    future: [],
    manner: move.manner,
    sliding,
  }
}
