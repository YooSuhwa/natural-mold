import { act, fireEvent } from '@testing-library/react'

import { LoginForm } from '@/components/auth/LoginForm'
import { LoginStudioRenderer } from '@/components/auth/LoginStudioRenderer'
import { OfficeSproutFrame } from '@/components/auth/OfficeSproutFrame'

import { render, waitFor } from '../../test-utils'

function renderMascot(failures = 0, signedIn = false) {
  return (
    <LoginStudioRenderer pose={{ mode: 'covered' }} failures={failures} signedIn={signedIn}>
      <span>fallback</span>
    </LoginStudioRenderer>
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
    const hands = () => Array.from(container.querySelectorAll('[data-hand] path:last-of-type'),
      (path) => path.getAttribute('d'))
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
    expect(container.querySelector('iframe')).toBeNull()
  })

  it('uses the fallback without loading 3D when motion is reduced', async () => {
    const media = window.matchMedia('(prefers-reduced-motion: reduce)')
    vi.spyOn(window, 'matchMedia').mockReturnValue({ ...media, matches: true })
    const { container } = render(renderMascot())
    await act(() => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())))
    expect(container.querySelector('iframe')).toBeNull()
    expect(container.querySelector('[data-renderer="fallback"]')).toBeInTheDocument()
  })

  it('keeps the fallback available when 3D is disabled at build time', async () => {
    vi.stubEnv('NEXT_PUBLIC_MOLDY_LOGIN_3D', 'false')
    const { container } = render(renderMascot())
    await act(() => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())))
    expect(container.querySelector('iframe')).toBeNull()
  })

  it('sends only the pose and new reactions and restores the fallback on context loss', async () => {
    const { container, rerender } = render(renderMascot())
    const renderer = container.querySelector('.auth-login-renderer')
    await waitFor(() => expect(container.querySelector('iframe')).toBeInTheDocument())
    const child = container.querySelector('iframe')?.contentWindow
    if (!child) throw new Error('Missing renderer')
    const post = vi.spyOn(child, 'postMessage')
    const reply = (type: string) =>
      act(() => {
        window.dispatchEvent(
          new MessageEvent('message', { source: child, origin: location.origin, data: { type } }),
        )
      })
    reply('moldy-login-ready')
    expect(renderer).toHaveAttribute('data-renderer', 'webgl2')
    expect(post).toHaveBeenCalledWith(
      { type: 'moldy-login-pose', pose: 'covered' },
      location.origin,
    )
    rerender(renderMascot(1))
    expect(post).toHaveBeenLastCalledWith(
      { type: 'moldy-login-reaction', reaction: 'failure' },
      location.origin,
    )
    rerender(renderMascot(1, true))
    expect(post).toHaveBeenLastCalledWith(
      { type: 'moldy-login-reaction', reaction: 'success' },
      location.origin,
    )
    reply('moldy-login-unavailable')
    expect(renderer).toHaveAttribute('data-renderer', 'fallback')
    expect(container.querySelector('iframe')).toBeNull()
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
    await waitFor(() => expect(container.querySelector('iframe')).toBeInTheDocument())
    const child = container.querySelector('iframe')?.contentWindow
    const email = container.querySelector<HTMLInputElement>('#login-email')
    const password = container.querySelector<HTMLInputElement>('#login-password')
    if (!child || !email || !password) throw new Error('Missing login controls')
    const post = vi.spyOn(child, 'postMessage')
    act(() => {
      window.dispatchEvent(
        new MessageEvent('message', {
          source: child,
          origin: location.origin,
          data: { type: 'moldy-login-ready' },
        }),
      )
    })
    email.style.paddingInlineStart = '10px'
    const gaze = { type: 'moldy-login-pose', x: -115 / 625, y: 0 }
    fireEvent.input(email, { target: { value: 'demo@example.invalid' } })
    expect(post).toHaveBeenLastCalledWith({ ...gaze, pose: 'typing' }, location.origin)
    fireEvent.keyUp(email, { key: 'Home' })
    expect(post).toHaveBeenLastCalledWith({ ...gaze, pose: 'email' }, location.origin)
    act(() => password.focus())
    expect(post).toHaveBeenLastCalledWith(
      { type: 'moldy-login-pose', pose: 'covered' },
      location.origin,
    )
    post.mockClear()
    fireEvent.input(password, { target: { value: 'sample' } })
    expect(post).not.toHaveBeenCalled()
  })

  it('does not replay a past error when the 3D render finishes loading', async () => {
    const { container } = render(renderMascot(1))
    await waitFor(() => expect(container.querySelector('iframe')).toBeInTheDocument())
    const child = container.querySelector('iframe')?.contentWindow
    if (!child) throw new Error('Missing renderer')
    const post = vi.spyOn(child, 'postMessage')
    act(() => {
      window.dispatchEvent(
        new MessageEvent('message', {
          source: child,
          origin: location.origin,
          data: { type: 'moldy-login-ready' },
        }),
      )
    })
    expect(post).toHaveBeenCalledTimes(1)
    expect(post).toHaveBeenCalledWith(
      { type: 'moldy-login-pose', pose: 'covered' },
      location.origin,
    )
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
