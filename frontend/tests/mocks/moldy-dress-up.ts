import { vi } from 'vitest'
import type { Appearance } from '@moldy/moldy-character/appearance'
import type { DressUpOptions, DressUpStage, ThumbnailRig } from '@moldy/moldy-character/dress-up'

export interface FakeStage extends DressUpStage {
  agentId: string
  options: DressUpOptions
}

export const stages: FakeStage[] = []

export function createDressUpStage(
  _canvas: HTMLCanvasElement,
  agentId: string,
  _look: Appearance,
  options: DressUpOptions,
): FakeStage {
  const stage: FakeStage = {
    agentId,
    options,
    show: vi.fn(),
    arrive: vi.fn(),
    aim: vi.fn(),
    paintGround: vi.fn(),
    pause: vi.fn(),
    turn: vi.fn(),
    release: vi.fn(),
    nudge: vi.fn(),
    face: vi.fn(),
    gaze: vi.fn(),
    greet: vi.fn(),
    poke: vi.fn(),
    cheer: vi.fn(),
    dispose: vi.fn(),
  }
  stages.push(stage)
  return stage
}

export function createThumbnailRig(): ThumbnailRig {
  return { lost: false, shoot: async () => null, portrait: async () => null, dispose: () => {} }
}

export function shownLook() {
  const stage = stages.at(-1)
  return stage && vi.mocked(stage.show).mock.lastCall?.[0]
}
