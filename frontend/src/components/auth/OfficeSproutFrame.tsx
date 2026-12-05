'use client'

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { OfficeSproutPortrait, type SproutPose } from './OfficeSproutPortrait'
import { OfficeSproutSignals } from './office-sprout-signals'

/** This frame observes focus and receives only geometry from the public identifier field. */
export function OfficeSproutFrame({ children }: { children: ReactNode }) {
  const frame = useRef<HTMLDivElement>(null)
  const mascot = useRef<HTMLDivElement>(null)
  const [pose, setPose] = useState<SproutPose>({ mode: 'idle' })
  const lookAt = useCallback((x: number, y: number) => {
    const bounds = mascot.current?.getBoundingClientRect()
    if (!bounds?.width) return
    const reach = Math.max(260, bounds.width * 2.5)
    const normalized = (v: number) => Math.max(-1, Math.min(1, v / reach))
    setPose({
      mode: 'email',
      x: normalized(x - bounds.left - bounds.width / 2),
      y: normalized(y - bounds.top - bounds.height / 2),
    })
  }, [])
  const cover = useCallback(
    (revealed: boolean) => setPose({ mode: revealed ? 'revealed' : 'covered' }),
    [],
  )
  const signals = useMemo(() => ({ lookAt, cover }), [lookAt, cover])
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
        className="auth-card-wrap auth-office-wrap"
        onFocusCapture={(event) => focus(event.target)}
        onBlurCapture={(event) => focus(event.relatedTarget)}
      >
        <div ref={mascot} className="auth-office-sprout" aria-hidden>
          <OfficeSproutPortrait pose={pose} />
        </div>
        {children}
      </div>
    </OfficeSproutSignals.Provider>
  )
}
