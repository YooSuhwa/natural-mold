import { act } from '@testing-library/react'

import { LoginStudioRenderer } from '@/components/auth/LoginStudioRenderer'
import { OfficeSproutFrame } from '@/components/auth/OfficeSproutFrame'
import type { SproutPose } from '@/components/auth/OfficeSproutPortrait'
import type { PointerTarget } from '@/components/auth/login-pointer-gaze'

import { render, waitFor } from '../../test-utils'

const moldy = vi.hoisted(() => {
  const character = {
    play: vi.fn(() => Promise.resolve()),
    setEyesCovered: vi.fn(),
    setGaze: vi.fn(),
    typingImpulse: vi.fn(),
    cancelTyping: vi.fn(),
    react: vi.fn(),
  }
  const stage = { show: vi.fn(() => character), dispose: vi.fn() }
  const createStage = vi.fn((): typeof stage => stage)
  return { character, stage, createStage }
})

vi.mock('@moldy/moldy-character', () => ({ createStage: moldy.createStage }))

function fakePointer() {
  const listeners = new Set<(target: PointerTarget) => void>()
  return {
    subscribe(listener: (target: PointerTarget) => void) {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    attach: () => () => {},
    move: (target: PointerTarget) => act(() => listeners.forEach((listener) => listener(target))),
  }
}

function mascot(pose: SproutPose = { mode: 'idle' }, pointer?: ReturnType<typeof fakePointer>) {
  return (
    <LoginStudioRenderer pose={pose} failures={0} signedIn={false} pointer={pointer}>
      <span>fallback</span>
    </LoginStudioRenderer>
  )
}

const renderer = (container: HTMLElement) =>
  container.querySelector('.auth-login-renderer')?.getAttribute('data-renderer')

const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 30)))

describe('login 3D lifecycle', () => {
  beforeEach(() => {
    vi.stubEnv('NEXT_PUBLIC_MOLDY_LOGIN_3D', '')
    vi.stubGlobal('WebGL2RenderingContext', class {})
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllEnvs()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    vi.clearAllMocks()
  })

  it('disposes the stage when the login screen goes away', async () => {
    const { container, unmount } = render(mascot())
    await waitFor(() => expect(renderer(container)).toBe('webgl2'))
    expect(moldy.stage.dispose).not.toHaveBeenCalled()
    unmount()
    expect(moldy.stage.dispose).toHaveBeenCalledOnce()
  })

  it('does not load 3D when the browser has no WebGL 2', async () => {
    vi.stubGlobal('WebGL2RenderingContext', undefined)
    const { container } = render(mascot())
    await settle()
    expect(moldy.createStage).not.toHaveBeenCalled()
    expect(container.querySelector('canvas')).toBeNull()
    expect(renderer(container)).toBe('fallback')
  })

  it('returns to the fallback when the 3D stage cannot start', async () => {
    moldy.createStage.mockImplementationOnce(() => {
      throw new Error('no context')
    })
    const { container } = render(mascot())
    await waitFor(() => expect(moldy.createStage).toHaveBeenCalledOnce())
    await settle()
    expect(container.querySelector('canvas')).toBeNull()
    expect(renderer(container)).toBe('fallback')
  })

  it('gives up on 3D after eight seconds without a first frame', async () => {
    const frame = vi.spyOn(window, 'requestAnimationFrame')
    frame.mockImplementationOnce((callback) => {
      callback(0)
      return 1
    })
    frame.mockImplementation(() => 2)
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const { container } = render(mascot())
    await act(async () => {
      await Promise.resolve()
    })
    expect(container.querySelector('canvas')).not.toBeNull()
    await act(async () => {
      vi.advanceTimersByTime(7900)
    })
    expect(container.querySelector('canvas')).not.toBeNull()
    await act(async () => {
      vi.advanceTimersByTime(200)
    })
    expect(container.querySelector('canvas')).toBeNull()
    expect(renderer(container)).toBe('fallback')
  })

  it('returns to the fallback when the page is hidden for the back-forward cache', async () => {
    const { container } = render(mascot())
    await waitFor(() => expect(renderer(container)).toBe('webgl2'))
    act(() => window.dispatchEvent(new Event('pagehide')))
    expect(renderer(container)).toBe('fallback')
    expect(moldy.stage.dispose).toHaveBeenCalledOnce()
  })

  it('bounces for caret typing only, not for pointer moves while typing', async () => {
    const pointer = fakePointer()
    const typing: SproutPose = { mode: 'email', x: -0.2, y: 0.4, typing: true }
    const { container, rerender } = render(mascot({ mode: 'idle' }, pointer))
    await waitFor(() => expect(renderer(container)).toBe('webgl2'))
    rerender(mascot(typing, pointer))
    expect(moldy.character.typingImpulse).toHaveBeenCalledOnce()
    pointer.move({ x: 0.6, y: -0.6 })
    pointer.move({ x: -0.6, y: 0.2 })
    expect(moldy.character.setGaze).toHaveBeenLastCalledWith({
      x: -0.75,
      y: -0.25,
      source: 'pointer',
    })
    expect(moldy.character.typingImpulse).toHaveBeenCalledOnce()
  })

  it('shrinks the 3D character on success with the scale property only', async () => {
    const animate = vi.fn()
    vi.stubGlobal('HTMLCanvasElement', HTMLCanvasElement)
    HTMLCanvasElement.prototype.animate = animate
    const { container, rerender } = render(mascot())
    await waitFor(() => expect(renderer(container)).toBe('webgl2'))
    rerender(
      <LoginStudioRenderer pose={{ mode: 'idle' }} failures={0} signedIn pointer={undefined}>
        <span>fallback</span>
      </LoginStudioRenderer>,
    )
    expect(moldy.character.react).toHaveBeenCalledWith('success')
    expect(animate).toHaveBeenCalledOnce()
    const [frames] = animate.mock.calls[0]
    expect(frames).toEqual([{ scale: '1' }, { scale: '.9' }])
    expect(JSON.stringify(frames)).not.toContain('transform')
    delete (HTMLCanvasElement.prototype as { animate?: unknown }).animate
  })

  it('stops listening to the pointer when the login frame goes away', () => {
    vi.stubGlobal('WebGL2RenderingContext', undefined)
    const { unmount } = render(
      <OfficeSproutFrame>
        <input id="login-email" />
      </OfficeSproutFrame>,
    )
    unmount()
    const frame = vi.spyOn(window, 'requestAnimationFrame')
    window.dispatchEvent(new PointerEvent('pointermove', { clientX: 10, clientY: 10 }))
    expect(frame).not.toHaveBeenCalled()
  })
})
