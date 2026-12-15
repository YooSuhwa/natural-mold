import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'

const script = readFileSync('public/moldy-login-renderer/render.js', 'utf8')

function portrait() {
  let now = 0
  const parent = { postMessage: vi.fn() }
  const canvas = Object.assign(new EventTarget(), {
    getBoundingClientRect: () => ({ width: 260, height: 260 }),
  })
  class Model {
    gl = {}
    onDemandUntil = 0
    s = { armL: { x: 0 }, armR: { x: 0 }, squash: { v: 0 }, tilt: { v: 0 } }
    officeHands = [new Float32Array(4), new Float32Array(4)]
    loginPosture!: {
      beat: (time: number) => number
      joints: number[][]
      arcs: Float32Array[]
      poseArm: (palm: Float32Array, side: number, cover: number, peek: number) => void
    }
    eyesCovered = false
    lookAt = vi.fn()
    play = vi.fn()
    gesture: { key: string } | null = { key: 'wave' }
    setState = vi.fn<(state: string) => void>(() => {
      this.gesture = null
    })
    setEyesCovered(value: boolean) {
      this.eyesCovered = value
    }
    requestLoginFrames(duration: number) {
      this.onDemandUntil = now + duration
    }
  }
  const model = new Model()
  const win = Object.assign(new EventTarget(), {
    location,
    parent,
    Moldy: class {
      constructor() {
        return model
      }
    },
  })
  runInNewContext(script, {
    window: win,
    document: Object.assign(new EventTarget(), { querySelector: () => canvas }),
    performance: { now: () => now },
    matchMedia: () => ({ matches: false }),
    requestAnimationFrame: (callback: () => void) => callback(),
    ResizeObserver: class {
      observe() {}
    },
    AbortController,
    setTimeout: vi.fn(),
    clearTimeout: vi.fn(),
  })
  function send(time: number, pose: string) {
    now = time
    win.dispatchEvent(
      Object.assign(new Event('message'), {
        origin: location.origin,
        source: parent,
        data: { type: 'moldy-login-pose', pose, x: time / 2000, y: 0.5 },
      }),
    )
  }
  return { model, send, beat: (time: number) => model.loginPosture.beat(time) }
}

it('bends around fixed shoulders to cover both eyes and only releases the right eye on reveal', () => {
  const { model, beat } = portrait()
  beat(0)
  const { poseArm, joints, arcs } = model.loginPosture
  for (const [i, rest] of model.officeHands.entries()) {
    const shoulder = joints[i].slice()
    const eye = [i ? 0.236 : -0.196, 0.584, 0.705]
    for (let frame = 0; frame <= 80; frame++) {
      const cover = Math.min(1, frame / 20, (80 - frame) / 20)
      const peek = Math.max(0, 1 - Math.abs(frame - 40) / 20)
      const palm = rest.slice()
      poseArm(palm, i, cover, peek)
      expect(joints[i]).toEqual(shoulder)
      const chord = Math.hypot(...shoulder.map((value, axis) => palm[axis] - value))
      const [x, y, z, height] = arcs[i]
      const length = 2 * Math.hypot(x, y, z) * Math.atan2(chord / 2, height)
      expect(length).toBeCloseTo(0.765, 5)
      const gap = Math.hypot(...eye.map((value, axis) => palm[axis] - value))
      if (cover === 1 && (!i || peek === 0)) expect(gap).toBeLessThan(1e-5)
      if (i && peek === 1) expect(gap).toBeGreaterThan(0.3)
    }
  }
})

it('rests both hands out to the sides above the foot and releases the waving hand', () => {
  const { model, beat } = portrait()
  beat(0)
  for (const [x, y] of model.officeHands) {
    expect(Math.abs(x)).toBeGreaterThan(0.6)
    expect(Math.abs(x)).toBeLessThan(0.8)
    expect(y).toBeGreaterThan(-0.1)
  }
  model.s.armL.x = 1
  beat(500)
  expect(model.officeHands[0][3]).toBe(0)
})

it('finishes each stroke during fast typing, then settles without replaying queued keys', () => {
  const { model, send, beat } = portrait()
  send(0, 'email')
  expect(beat(180)).toBe(0)
  expect(model.setState).not.toHaveBeenCalled()
  for (const time of [500, 560, 620, 660]) send(time, 'typing')
  expect(model.setState).toHaveBeenCalledExactlyOnceWith('idle')
  expect(beat(680)).toBeGreaterThan(0.9)
  expect(model.s.squash.v).toBeLessThan(0)
  expect(beat(860)).toBe(0)
  send(900, 'typing')
  expect(beat(1080)).toBeGreaterThan(0.9)
  expect(beat(1400)).toBe(0)
})

it('cancels a stroke when moving to a private field and does not resume it on focus', () => {
  const { send, beat } = portrait()
  send(0, 'typing')
  expect(beat(120)).toBeGreaterThan(0)
  send(130, 'covered')
  expect(beat(140)).toBe(0)
  send(150, 'email')
  expect(beat(180)).toBe(0)
})
