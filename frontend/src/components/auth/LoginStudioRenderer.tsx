'use client'

import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'

import type { SproutPose } from './OfficeSproutPortrait'

export function LoginStudioRenderer({
  children,
  pose,
  failures,
  signedIn,
}: {
  children: ReactNode
  pose: SproutPose
  failures: number
  signedIn: boolean
}) {
  const t = useTranslations('auth.login')
  const frame = useRef<HTMLIFrameElement>(null)
  const celebrated = useRef(false)
  const previousFailures = useRef(failures)
  const [state, setState] = useState<'off' | 'loading' | 'ready'>('off')

  useEffect(() => {
    if (process.env.NEXT_PUBLIC_MOLDY_LOGIN_3D === 'false') return
    if (typeof window.WebGL2RenderingContext !== 'function') return
    const preference = window.matchMedia('(prefers-reduced-motion: reduce)')
    const onPreference = () => setState(preference.matches ? 'off' : 'loading')
    const schedule = window.requestAnimationFrame(onPreference)
    preference.addEventListener('change', onPreference)
    const onMessage = (event: MessageEvent<{ type?: string }>) => {
      if (event.origin !== window.location.origin || event.source !== frame.current?.contentWindow)
        return
      if (event.data?.type === 'moldy-login-ready') setState('ready')
      if (event.data?.type === 'moldy-login-unavailable') setState('off')
    }
    window.addEventListener('message', onMessage)
    return () => {
      window.cancelAnimationFrame(schedule)
      preference.removeEventListener('change', onPreference)
      window.removeEventListener('message', onMessage)
    }
  }, [])

  useEffect(() => {
    if (state !== 'loading') return
    const timer = window.setTimeout(() => setState('off'), 8000)
    return () => window.clearTimeout(timer)
  }, [state])

  useEffect(() => {
    if (state !== 'ready') return
    frame.current?.contentWindow?.postMessage(
      pose.mode === 'email'
        ? {
            type: 'moldy-login-pose',
            pose: pose.typing ? 'typing' : pose.mode,
            x: pose.x,
            y: pose.y,
          }
        : { type: 'moldy-login-pose', pose: pose.mode },
      window.location.origin,
    )
  }, [pose, state])

  useEffect(() => {
    const failed = failures > previousFailures.current
    previousFailures.current = failures
    if (state !== 'ready') return
    // An Office redirect can unload the frame before the session query renders.
    const celebrate = () => {
      if (celebrated.current) return
      celebrated.current = true
      frame.current?.contentWindow?.postMessage(
        { type: 'moldy-login-reaction', reaction: 'success' },
        window.location.origin,
      )
    }
    if (signedIn) celebrate()
    else if (failed) {
      frame.current?.contentWindow?.postMessage(
        { type: 'moldy-login-reaction', reaction: 'failure' },
        window.location.origin,
      )
    }
    window.addEventListener('moldy-login-success', celebrate)
    return () => window.removeEventListener('moldy-login-success', celebrate)
  }, [failures, signedIn, state])

  return (
    <div className="auth-login-renderer" data-renderer={state === 'ready' ? 'webgl2' : 'fallback'}>
      <div className={state === 'ready' ? 'invisible' : undefined}>{children}</div>
      {state === 'off' ? null : (
        <iframe
          ref={frame}
          src="/moldy-login-renderer/index.html"
          title={t('mascotTitle')}
          tabIndex={-1}
          aria-hidden
          className="auth-login-renderer-frame"
        />
      )}
    </div>
  )
}
