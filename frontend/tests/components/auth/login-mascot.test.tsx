import { act, fireEvent } from '@testing-library/react'

import { LoginForm } from '@/components/auth/LoginForm'
import { LoginStudioRenderer } from '@/components/auth/LoginStudioRenderer'
import { OfficeSproutFrame } from '@/components/auth/OfficeSproutFrame'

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
  const createStage = vi.fn(
    (
      _preset: string,
      _canvas: HTMLCanvasElement,
      options: { onContextLoss?: (lost: boolean) => void },
    ) => {
      moldy.loseContext = () => options.onContextLoss?.(true)
      return stage
    },
  )
  return { character, stage, createStage, loseContext: () => {} }
})

vi.mock('@moldy/moldy-character', () => ({ createStage: moldy.createStage }))

function renderMascot(failures = 0, signedIn = false) {
  return (
    <LoginStudioRenderer pose={{ mode: 'covered' }} failures={failures} signedIn={signedIn}>
      <span>fallback</span>
    </LoginStudioRenderer>
  )
}

async function ready(container: HTMLElement) {
  await waitFor(() =>
    expect(container.querySelector('.auth-login-renderer')).toHaveAttribute(
      'data-renderer',
      'webgl2',
    ),
  )
}

function calls() {
  return JSON.stringify(
    [moldy.stage.show, ...Object.values(moldy.character)].map((mock) => mock.mock.calls),
  )
}

describe('Login mascot', () => {
  beforeEach(() => {
    vi.stubEnv('NEXT_PUBLIC_MOLDY_LOGIN_3D', '')
    vi.stubGlobal('WebGL2RenderingContext', class {})
  })

  afterEach(() => {
    vi.unstubAllEnvs()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    vi.clearAllMocks()
  })

  it('covers both eyes during ordinary password entry without WebGL', async () => {
    vi.stubEnv('NEXT_PUBLIC_MOLDY_LOGIN_3D', 'false')
    const { container } = render(
      <OfficeSproutFrame officeLogin={false}>
        <LoginForm onSubmit={vi.fn()} isLoading={false} error={null} />
      </OfficeSproutFrame>,
    )
    const password = container.querySelector<HTMLInputElement>('#login-password')
    const reveal = container.querySelector<HTMLButtonElement>('[data-login-password-toggle]')
    if (!password || !reveal) throw new Error('Missing login password controls')
    act(() => password.focus())
    const hands = () =>
      Array.from(container.querySelectorAll('[data-hand] path:last-of-type'), (path) =>
        path.getAttribute('d'),
      )
    const covered = hands()
    expect(covered).toHaveLength(2)
    expect(container.querySelector('[data-pose=covered]')).toBeInTheDocument()
    fireEvent.click(reveal)
    expect(hands()[0]).toEqual(covered[0])
    expect(hands()[1]).not.toEqual(covered[1])
    fireEvent.click(reveal)
    expect(hands()).toEqual(covered)
    act(() => password.blur())
    expect(container.querySelector('[data-pose=covered]')).toBeNull()
    expect(container.querySelector('canvas')).toBeNull()
    expect(moldy.createStage).not.toHaveBeenCalled()
  })

  it('uses the fallback without loading 3D when motion is reduced', async () => {
    const media = window.matchMedia('(prefers-reduced-motion: reduce)')
    vi.spyOn(window, 'matchMedia').mockReturnValue({ ...media, matches: true })
    const { container } = render(renderMascot())
    await act(() => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())))
    expect(container.querySelector('canvas')).toBeNull()
    expect(moldy.createStage).not.toHaveBeenCalled()
    expect(container.querySelector('[data-renderer="fallback"]')).toBeInTheDocument()
  })

  it('keeps the fallback available when 3D is disabled at build time', async () => {
    vi.stubEnv('NEXT_PUBLIC_MOLDY_LOGIN_3D', 'false')
    const { container } = render(renderMascot())
    await act(() => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())))
    expect(container.querySelector('canvas')).toBeNull()
    expect(moldy.createStage).not.toHaveBeenCalled()
  })

  it('sends only the pose and new reactions and restores the fallback on context loss', async () => {
    const { container, rerender } = render(renderMascot())
    const renderer = container.querySelector('.auth-login-renderer')
    await ready(container)
    expect(moldy.createStage).toHaveBeenCalledWith('login', container.querySelector('canvas'), {
      onContextLoss: expect.any(Function),
    })
    expect(moldy.character.play).toHaveBeenCalledWith('wave')
    expect(moldy.character.setEyesCovered).toHaveBeenLastCalledWith(true, false)
    expect(moldy.character.react).not.toHaveBeenCalled()
    rerender(renderMascot(1))
    expect(moldy.character.react).toHaveBeenLastCalledWith('failure')
    rerender(renderMascot(1, true))
    expect(moldy.character.react).toHaveBeenLastCalledWith('success')
    act(() => window.dispatchEvent(new Event('moldy-login-success')))
    expect(moldy.character.react).toHaveBeenCalledTimes(2)
    act(() => moldy.loseContext())
    expect(renderer).toHaveAttribute('data-renderer', 'fallback')
    expect(container.querySelector('canvas')).toBeNull()
    expect(moldy.stage.dispose).toHaveBeenCalledOnce()
  })

  it('sends typing only for identifier edits, with no field values in the messages', async () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(
      new DOMRect(0, 0, 250, 250),
    )
    const { container } = render(
      <OfficeSproutFrame>
        <LoginForm onSubmit={vi.fn()} isLoading={false} error={null} />
      </OfficeSproutFrame>,
    )
    await ready(container)
    const email = container.querySelector<HTMLInputElement>('#login-email')
    const password = container.querySelector<HTMLInputElement>('#login-password')
    if (!email || !password) throw new Error('Missing login controls')
    email.style.paddingInlineStart = '10px'
    const gaze = { x: 1.25 * (-115 / 625), y: 0, source: 'caret' }
    fireEvent.input(email, { target: { value: 'demo@example.invalid' } })
    expect(moldy.character.setGaze).toHaveBeenLastCalledWith(gaze)
    expect(moldy.character.typingImpulse).toHaveBeenCalledOnce()
    fireEvent.keyUp(email, { key: 'Home' })
    expect(moldy.character.setGaze).toHaveBeenLastCalledWith(gaze)
    expect(moldy.character.typingImpulse).toHaveBeenCalledOnce()
    act(() => password.focus())
    expect(moldy.character.setEyesCovered).toHaveBeenLastCalledWith(true, false)
    expect(calls()).not.toContain('demo@example.invalid')
    vi.clearAllMocks()
    fireEvent.input(password, { target: { value: 'sample' } })
    expect(calls()).toBe(JSON.stringify([[], [], [], [], [], [], []]))
  })

  it('does not replay a past error when the 3D render finishes loading', async () => {
    const { container } = render(renderMascot(1))
    await ready(container)
    expect(moldy.character.setEyesCovered).toHaveBeenCalledOnce()
    expect(moldy.character.setEyesCovered).toHaveBeenCalledWith(true, false)
    expect(moldy.character.react).not.toHaveBeenCalled()
  })

  it('makes room for the keyboard and restores the portrait without treating zoom as typing', () => {
    vi.stubGlobal('WebGL2RenderingContext', undefined)
    const viewport = Object.assign(new EventTarget(), { height: window.innerHeight, scale: 1 })
    vi.stubGlobal('visualViewport', viewport)
    const { container } = render(
      <OfficeSproutFrame>
        <input id="login-password" type="password" />
      </OfficeSproutFrame>,
    )
    const frame = container.querySelector('.auth-card-wrap')
    const resize = (height: number, scale = 1) =>
      act(() => {
        Object.assign(viewport, { height, scale })
        viewport.dispatchEvent(new Event('resize'))
      })
    resize(window.innerHeight - 300)
    expect(frame).toHaveAttribute('data-compact')
    resize(window.innerHeight)
    expect(frame).not.toHaveAttribute('data-compact')
    resize(window.innerHeight - 300, 2)
    expect(frame).not.toHaveAttribute('data-compact')
  })
})
