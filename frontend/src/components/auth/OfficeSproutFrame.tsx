'use client'

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import Image from 'next/image'

import styles from './LoginMascot.module.css'
import { LoginStudioRenderer } from './LoginStudioRenderer'
import { OfficeSproutPortrait, type SproutPose } from './OfficeSproutPortrait'
import { createPointerGaze } from './login-pointer-gaze'
import { OfficeSproutSignals } from './office-sprout-signals'

export function OfficeSproutFrame({
  children,
  officeLogin = true,
  signedIn = false,
}: {
  children: ReactNode
  officeLogin?: boolean
  signedIn?: boolean
}) {
  const frame = useRef<HTMLDivElement>(null)
  const mascot = useRef<HTMLDivElement>(null)
  const [pose, setPose] = useState<SproutPose>({ mode: 'idle' })
  const lookAt = useCallback((x: number, y: number, typing = false) => {
    const bounds = mascot.current?.getBoundingClientRect()
    if (!bounds?.width) return
    const reach = Math.max(260, bounds.width * 2.5)
    const normalized = (v: number) => Math.max(-1, Math.min(1, v / reach))
    setPose({
      mode: 'email',
      typing,
      x: normalized(x - bounds.left - bounds.width / 2),
      y: normalized(y - bounds.top - bounds.height / 2),
    })
  }, [])
  const cover = useCallback(
    (revealed: boolean) => setPose({ mode: revealed ? 'revealed' : 'covered' }),
    [],
  )
  const [failures, setFailures] = useState(0)
  const signals = useMemo(
    () => ({ lookAt, cover, failed: () => setFailures((count) => count + 1) }),
    [lookAt, cover],
  )
  const pointer = useMemo(() => createPointerGaze(), [])
  useEffect(() => pointer.attach(() => mascot.current?.getBoundingClientRect()), [pointer])
  const [compact, setCompact] = useState(false)
  useEffect(() => {
    const viewport = window.visualViewport
    if (!viewport) return
    const resize = () => {
      setCompact(Math.abs(viewport.scale - 1) < 0.01 && window.innerHeight - viewport.height > 120)
    }
    resize()
    viewport.addEventListener('resize', resize)
    return () => viewport.removeEventListener('resize', resize)
  }, [])
  const focus = useCallback(
    (target: EventTarget | null) => {
      if (!(target instanceof HTMLElement) || !frame.current?.contains(target)) {
        setPose({ mode: 'idle' })
        return
      }
      if (
        target instanceof HTMLInputElement &&
        (target.id === 'login-password' || target.type === 'password')
      ) {
        cover(target.type === 'text')
      } else if (target.hasAttribute('data-login-password-toggle')) {
        cover(target.getAttribute('aria-pressed') === 'true')
      } else if (
        target instanceof HTMLInputElement &&
        (target.id === 'login-email' || target.autocomplete === 'username')
      ) {
        const field = target.getBoundingClientRect()
        lookAt(field.left + 10, field.top + field.height / 2)
      } else {
        setPose({ mode: 'idle' })
      }
    },
    [cover, lookAt],
  )

  useEffect(() => {
    const reset = () => setPose({ mode: 'idle' })
    const restore = () => focus(document.hidden ? null : document.activeElement)
    restore()
    window.addEventListener('blur', reset)
    window.addEventListener('focus', restore)
    window.addEventListener('pageshow', restore)
    document.addEventListener('visibilitychange', restore)
    return () => {
      window.removeEventListener('blur', reset)
      window.removeEventListener('focus', restore)
      window.removeEventListener('pageshow', restore)
      document.removeEventListener('visibilitychange', restore)
    }
  }, [focus])

  return (
    <OfficeSproutSignals.Provider value={signals}>
      <div
        ref={frame}
        className={`auth-card-wrap ${styles.frame}`}
        data-compact={compact || undefined}
        onFocusCapture={(event) => focus(event.target)}
        onBlurCapture={(event) => focus(event.relatedTarget)}
      >
        <div ref={mascot} className={styles.character} aria-hidden>
          <LoginStudioRenderer
            pose={pose}
            signedIn={signedIn}
            failures={failures}
            pointer={pointer}
          >
            {officeLogin || pose.mode === 'covered' || pose.mode === 'revealed' ? (
              <OfficeSproutPortrait pose={pose} />
            ) : (
              <Image
                src="/moldy-mascot.webp"
                alt=""
                width={280}
                height={280}
                className={styles.image}
                draggable={false}
                priority
              />
            )}
          </LoginStudioRenderer>
        </div>
        {children}
      </div>
    </OfficeSproutSignals.Provider>
  )
}
