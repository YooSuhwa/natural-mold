'use client'

import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'

import {
  LoginMoldyCanvas,
  type LoginMoldyGaze,
  type LoginMoldyPose,
  type LoginMoldyReaction,
} from './LoginMoldyCanvas'
import type { SproutPose } from './OfficeSproutPortrait'
import type { PointerGaze } from './login-pointer-gaze'

function canvasPose(pose: SproutPose): LoginMoldyPose {
  return pose.mode === 'email' ? (pose.typing ? 'typing' : 'email') : pose.mode
}

export function LoginStudioRenderer({
  children,
  pose,
  failures,
  signedIn,
  pointer,
}: {
  children: ReactNode
  pose: SproutPose
  failures: number
  signedIn: boolean
  pointer?: PointerGaze
}) {
  const celebrated = useRef(false)
  const previousFailures = useRef(failures)
  const [state, setState] = useState<'off' | 'loading' | 'ready'>('off')
  const [gaze, setGaze] = useState<LoginMoldyGaze>(null)
  const [reaction, setReaction] = useState<LoginMoldyReaction>(null)
  const [seenPose, setSeenPose] = useState(pose)
  if (pose !== seenPose) {
    setSeenPose(pose)
    if (pose.mode === 'email') setGaze({ x: pose.x, y: pose.y, source: 'caret' })
    else if (pose.mode === 'idle') setGaze(null)
  }

  useEffect(() => {
    if (process.env.NEXT_PUBLIC_MOLDY_LOGIN_3D === 'false') return
    if (typeof window.WebGL2RenderingContext !== 'function') return
    const preference = window.matchMedia('(prefers-reduced-motion: reduce)')
    const onPreference = () => setState(preference.matches ? 'off' : 'loading')
    const schedule = window.requestAnimationFrame(onPreference)
    preference.addEventListener('change', onPreference)
    return () => {
      window.cancelAnimationFrame(schedule)
      preference.removeEventListener('change', onPreference)
    }
  }, [])

  useEffect(() => {
    if (state !== 'loading') return
    const timer = window.setTimeout(() => setState('off'), 8000)
    return () => window.clearTimeout(timer)
  }, [state])

  useEffect(() => {
    if (state !== 'ready' || !pointer) return
    return pointer.subscribe((target) => setGaze(target && { ...target, source: 'pointer' }))
  }, [pointer, state])

  useEffect(() => {
    const failed = failures > previousFailures.current
    previousFailures.current = failures
    if (state !== 'ready') return
    const celebrate = () => {
      if (celebrated.current) return
      celebrated.current = true
      setReaction({ kind: 'success', count: failures })
    }
    if (signedIn) celebrate()
    else if (failed) setReaction({ kind: 'failure', count: failures })
    window.addEventListener('moldy-login-success', celebrate)
    return () => window.removeEventListener('moldy-login-success', celebrate)
  }, [failures, signedIn, state])

  const onState = useCallback((next: 'ready' | 'off') => setState(next), [])

  return (
    <div className="auth-login-renderer" data-renderer={state === 'ready' ? 'webgl2' : 'fallback'}>
      <div className={state === 'ready' ? 'invisible' : undefined}>{children}</div>
      {state === 'off' ? null : (
        <LoginMoldyCanvas
          pose={canvasPose(pose)}
          gaze={gaze}
          reaction={reaction}
          onState={onState}
        />
      )}
    </div>
  )
}
