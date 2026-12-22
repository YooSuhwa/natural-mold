import { act } from '@testing-library/react'

import { LoginStudioRenderer } from '@/components/auth/LoginStudioRenderer'
import { createPointerGaze, type PointerTarget } from '@/components/auth/login-pointer-gaze'

import { render, waitFor } from '../../test-utils'

const character = vi.hoisted(() => ({
  play: vi.fn(() => Promise.resolve()),
  setEyesCovered: vi.fn(),
  setGaze: vi.fn(),
  typingImpulse: vi.fn(),
  cancelTyping: vi.fn(),
  react: vi.fn(),
}))

vi.mock('@moldy/moldy-character', () => ({
  createStage: () => ({ show: () => character, dispose: vi.fn() }),
}))

function pointer(type: string, init: { x?: number; y?: number; kind?: string; related?: Element }) {
  const event = new MouseEvent(type, {
    clientX: init.x ?? 0,
    clientY: init.y ?? 0,
    relatedTarget: init.related ?? null,
    bubbles: true,
  })
  Object.assign(event, { pointerType: init.kind ?? 'mouse', isPrimary: true })
  return event
}

describe('login pointer gaze', () => {
  let frames: FrameRequestCallback[]

  beforeEach(() => {
    frames = []
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback) => {
      frames.push(callback)
      return frames.length
    })
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation((id) => {
      frames[id - 1] = () => undefined
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllEnvs()
    vi.unstubAllGlobals()
  })

  function flush() {
    const pending = frames
    frames = []
    pending.forEach((callback) => callback(0))
  }

  it('reports the page pointer once per frame relative to the mascot', () => {
    const gaze = createPointerGaze()
    const seen: PointerTarget[] = []
    gaze.subscribe((target) => seen.push(target))
    const detach = gaze.attach(() => new DOMRect(100, 100, 200, 200))
    window.dispatchEvent(pointer('pointermove', { x: 0, y: 0 }))
    window.dispatchEvent(pointer('pointermove', { x: 700, y: 200 }))
    window.dispatchEvent(pointer('pointermove', { x: 450, y: -50 }))
    expect(frames).toHaveLength(1)
    flush()
    expect(seen).toEqual([{ x: 250 / 500, y: -250 / 500 }])
    window.dispatchEvent(pointer('pointermove', { x: 5000, y: 200 }))
    flush()
    expect(seen.at(-1)).toEqual({ x: 1, y: 0 })
    detach()
    window.dispatchEvent(pointer('pointermove', { x: 0, y: 0 }))
    expect(frames).toHaveLength(0)
  })

  it('follows touch only while pressed and returns to the front when the pointer leaves the window', () => {
    const gaze = createPointerGaze()
    const seen: PointerTarget[] = []
    gaze.subscribe((target) => seen.push(target))
    const detach = gaze.attach(() => new DOMRect(0, 0, 100, 100))
    window.dispatchEvent(pointer('pointerdown', { x: 180, y: 50, kind: 'touch' }))
    flush()
    expect(seen).toEqual([{ x: 130 / 260, y: 0 }])
    window.dispatchEvent(pointer('pointerup', { x: 180, y: 50, kind: 'touch' }))
    expect(seen.at(-1)).toBeNull()
    window.dispatchEvent(pointer('pointerup', { x: 180, y: 50 }))
    expect(seen).toHaveLength(2)
    window.dispatchEvent(pointer('pointermove', { x: 180, y: 50 }))
    document.body.dispatchEvent(pointer('pointerout', { related: document.body }))
    flush()
    expect(seen).toHaveLength(3)
    document.body.dispatchEvent(pointer('pointerout', {}))
    expect(seen.at(-1)).toBeNull()
    detach()
  })

  it('passes the pointer to the 3D character only after it is ready', async () => {
    vi.stubGlobal('WebGL2RenderingContext', class {})
    vi.stubEnv('NEXT_PUBLIC_MOLDY_LOGIN_3D', '')
    const listeners = new Set<(target: PointerTarget) => void>()
    const source = {
      subscribe(listener: (target: PointerTarget) => void) {
        listeners.add(listener)
        return () => listeners.delete(listener)
      },
    }
    const { container, unmount } = render(
      <LoginStudioRenderer pose={{ mode: 'idle' }} failures={0} signedIn={false} pointer={source}>
        <span>fallback</span>
      </LoginStudioRenderer>,
    )
    expect(listeners.size).toBe(0)
    act(() => flush())
    await act(async () => {
      await Promise.resolve()
    })
    act(() => flush())
    await waitFor(() =>
      expect(container.querySelector('.auth-login-renderer')).toHaveAttribute(
        'data-renderer',
        'webgl2',
      ),
    )
    expect(listeners.size).toBe(1)
    act(() => listeners.forEach((listener) => listener({ x: 0.4, y: -0.2 })))
    expect(character.setGaze).toHaveBeenLastCalledWith({ x: 0.5, y: 0.25, source: 'pointer' })
    act(() => listeners.forEach((listener) => listener(null)))
    expect(character.setGaze).toHaveBeenLastCalledWith(null)
    unmount()
    expect(listeners.size).toBe(0)
  })
})
