import { act, fireEvent } from '@testing-library/react'

import { LoginForm } from '@/components/auth/LoginForm'
import { OfficeSproutFrame } from '@/components/auth/OfficeSproutFrame'
import {
  OfficeSproutPortrait,
  TYPING_HOLD_MS,
  type SproutPose,
} from '@/components/auth/OfficeSproutPortrait'
import type { PointerTarget } from '@/components/auth/login-pointer-gaze'

import { render } from '../../test-utils'

vi.mock('@moldy/moldy-character', () => ({
  createStage: () => ({ show: () => new Promise(() => {}), dispose: vi.fn() }),
}))

function shown(container: HTMLElement) {
  return container.querySelector('[data-office-sprout]')?.getAttribute('data-image')
}

function fakePointer() {
  const listeners = new Set<(target: PointerTarget) => void>()
  return {
    subscribe(listener: (target: PointerTarget) => void) {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    move: (target: PointerTarget) => act(() => listeners.forEach((listener) => listener(target))),
  }
}

describe('login pose images', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllEnvs()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('preloads all thirteen pose images and shows exactly one', () => {
    const { container } = render(<OfficeSproutPortrait pose={{ mode: 'idle' }} />)
    const images = container.querySelectorAll('[data-office-sprout] img')
    expect(images).toHaveLength(13)
    expect([...images].every((image) => image.getAttribute('loading') === 'eager')).toBe(true)
    expect(container.querySelectorAll('img[data-shown]')).toHaveLength(1)
    expect(shown(container)).toBe('idle')
  })

  it('turns the caret direction into one of nine gaze images', () => {
    const { container, rerender } = render(<OfficeSproutPortrait pose={{ mode: 'idle' }} />)
    const expected: [number, number, string][] = [
      [-0.8, -0.8, 'look-left-up'],
      [0, -0.8, 'look-center-up'],
      [0.8, -0.8, 'look-right-up'],
      [-0.8, 0, 'look-left-middle'],
      [0.05, -0.1, 'look-center-middle'],
      [0.8, 0.1, 'look-right-middle'],
      [-0.5, 0.5, 'look-left-down'],
      [0, 0.9, 'look-center-down'],
      [0.9, 0.9, 'look-right-down'],
    ]
    for (const [x, y, image] of expected) {
      rerender(<OfficeSproutPortrait pose={{ mode: 'email', x, y }} />)
      expect(shown(container)).toBe(image)
    }
  })

  it.each([
    ['1440×900', -0.201, 0.198, 0.396],
    ['390×844', -0.23, 0.23, 0.44],
    ['768×1024', -0.21, 0.21, 0.41],
    ['1280×720', -0.25, 0.25, 0.46],
  ])('looks from the start to the end of the identifier field at %s', (_size, home, end, y) => {
    const { container, rerender } = render(<OfficeSproutPortrait pose={{ mode: 'idle' }} />)
    const images = [home, 0, end].map((x) => {
      rerender(<OfficeSproutPortrait pose={{ mode: 'email', x, y }} />)
      return shown(container)
    })
    expect(images).toEqual(['look-left-down', 'look-center-down', 'look-right-down'])
  })

  it('switches columns and rows at the image edges', () => {
    const { container, rerender } = render(<OfficeSproutPortrait pose={{ mode: 'idle' }} />)
    const at = (x: number, y: number) => {
      rerender(<OfficeSproutPortrait pose={{ mode: 'email', x, y }} />)
      return shown(container)
    }
    expect(at(0.07, 0.19)).toBe('look-center-middle')
    expect(at(0.09, 0.21)).toBe('look-right-down')
    expect(at(-0.09, -0.21)).toBe('look-left-up')
  })

  it('shows the caret direction at once when the identifier field takes focus after the pointer', () => {
    vi.useFakeTimers()
    let now = 1000
    vi.spyOn(performance, 'now').mockImplementation(() => now)
    const pointer = fakePointer()
    const { container, rerender } = render(
      <OfficeSproutPortrait pose={{ mode: 'idle' }} pointer={pointer} />,
    )
    pointer.move({ x: 0.9, y: -0.9 })
    expect(shown(container)).toBe('look-right-up')
    now += 1000
    rerender(<OfficeSproutPortrait pose={{ mode: 'email', x: -0.2, y: 0.4 }} pointer={pointer} />)
    expect(shown(container)).toBe('look-left-down')
  })

  it('shows the typing image for 0.4 seconds after a key and then the caret gaze', () => {
    vi.useFakeTimers()
    const { container, rerender } = render(
      <OfficeSproutPortrait pose={{ mode: 'email', x: -0.8, y: 0.8, typing: true }} />,
    )
    expect(shown(container)).toBe('typing')
    act(() => vi.advanceTimersByTime(TYPING_HOLD_MS - 50))
    rerender(<OfficeSproutPortrait pose={{ mode: 'email', x: -0.7, y: 0.8, typing: true }} />)
    act(() => vi.advanceTimersByTime(TYPING_HOLD_MS - 50))
    expect(shown(container)).toBe('typing')
    act(() => vi.advanceTimersByTime(60))
    expect(shown(container)).toBe('look-left-down')
  })

  it('follows the pointer only after the caret has been quiet for three seconds', () => {
    vi.useFakeTimers()
    let now = 1000
    vi.spyOn(performance, 'now').mockImplementation(() => now)
    const pointer = fakePointer()
    const idle: SproutPose = { mode: 'idle' }
    const { container, rerender } = render(<OfficeSproutPortrait pose={idle} pointer={pointer} />)
    pointer.move({ x: 0.9, y: -0.9 })
    expect(shown(container)).toBe('look-right-up')
    act(() => vi.advanceTimersByTime(3000))
    expect(shown(container)).toBe('idle')
    rerender(<OfficeSproutPortrait pose={{ mode: 'email', x: -0.8, y: 0.8 }} pointer={pointer} />)
    now += 2900
    pointer.move({ x: 0.9, y: -0.9 })
    expect(shown(container)).toBe('look-left-down')
    now += 200
    pointer.move({ x: 0.9, y: -0.9 })
    expect(shown(container)).toBe('look-right-up')
  })

  it('keeps the caret gaze but ignores the pointer while reduced motion is on', () => {
    const changes = new Set<() => void>()
    const query = {
      matches: true,
      addEventListener: (_: string, listener: () => void) => changes.add(listener),
      removeEventListener: (_: string, listener: () => void) => changes.delete(listener),
    }
    vi.stubGlobal('matchMedia', vi.fn(() => query))
    let now = 1000
    vi.spyOn(performance, 'now').mockImplementation(() => now)
    const pointer = fakePointer()
    const { container, rerender } = render(
      <OfficeSproutPortrait pose={{ mode: 'idle' }} pointer={pointer} />,
    )
    pointer.move({ x: 0.9, y: -0.9 })
    expect(shown(container)).toBe('idle')
    rerender(<OfficeSproutPortrait pose={{ mode: 'email', x: -0.8, y: 0.8 }} pointer={pointer} />)
    expect(shown(container)).toBe('look-left-down')
    query.matches = false
    act(() => changes.forEach((listener) => listener()))
    rerender(<OfficeSproutPortrait pose={{ mode: 'idle' }} pointer={pointer} />)
    now += 3100
    pointer.move({ x: 0.9, y: -0.9 })
    expect(shown(container)).toBe('look-right-up')
    query.matches = true
    act(() => changes.forEach((listener) => listener()))
    expect(shown(container)).toBe('idle')
  })

  it.each([
    ['while 3D loads', () => {}],
    ['without WebGL', () => vi.stubGlobal('WebGL2RenderingContext', undefined)],
    ['when 3D is turned off', () => vi.stubEnv('NEXT_PUBLIC_MOLDY_LOGIN_3D', 'false')],
  ])('changes the gaze image from the identifier caret %s', (_label, setup) => {
    vi.stubGlobal('WebGL2RenderingContext', class {})
    setup()
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(
      new DOMRect(0, 0, 250, 250),
    )
    const { container } = render(
      <OfficeSproutFrame>
        <LoginForm onSubmit={vi.fn()} isLoading={false} error={null} />
      </OfficeSproutFrame>,
    )
    const email = container.querySelector<HTMLInputElement>('#login-email')
    if (!email) throw new Error('Missing login controls')
    act(() => email.blur())
    expect(shown(container)).toBe('idle')
    act(() => email.focus())
    expect(shown(container)).toMatch(/^look-/)
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    fireEvent.input(email, { target: { value: 'demo@example.invalid' } })
    expect(shown(container)).toBe('typing')
    act(() => vi.advanceTimersByTime(TYPING_HOLD_MS))
    expect(shown(container)).toMatch(/^look-/)
    expect(container.querySelector('.auth-login-renderer')).toHaveAttribute(
      'data-renderer',
      'fallback',
    )
  })
})
