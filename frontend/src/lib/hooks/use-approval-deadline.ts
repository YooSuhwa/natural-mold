'use client'

import { useCallback, useEffect, useRef, useState } from 'react'

const DEFAULT_TIMEOUT_S = 300
const EXTEND_AMOUNT_S = 60
const EXTEND_COOLDOWN_MS = 30_000
const URGENT_THRESHOLD_S = 60

export interface UseApprovalDeadlineOptions {
  approvalId: string
  initialTimeoutSeconds?: number
  onExpire: () => void
  active?: boolean
}

export interface UseApprovalDeadlineReturn {
  remaining: number
  isUrgent: boolean
  formatted: string
  extend: () => void
}

export function useApprovalDeadline({
  approvalId,
  initialTimeoutSeconds,
  onExpire,
  active = true,
}: UseApprovalDeadlineOptions): UseApprovalDeadlineReturn {
  const initial = initialTimeoutSeconds ?? DEFAULT_TIMEOUT_S
  const deadlineRef = useRef<number | null>(null)
  const lastExtendRef = useRef<number>(0)
  const expiredFiredRef = useRef(false)
  const onExpireRef = useRef(onExpire)
  const [remaining, setRemaining] = useState<number>(initial)

  useEffect(() => {
    onExpireRef.current = onExpire
  }, [onExpire])

  useEffect(() => {
    deadlineRef.current = Date.now() + initial * 1000
    lastExtendRef.current = 0
    expiredFiredRef.current = false
  }, [approvalId, initial])

  useEffect(() => {
    if (!active) return undefined

    const tick = () => {
      const deadline = deadlineRef.current
      if (deadline === null) return
      const next = Math.max(0, (deadline - Date.now()) / 1000)
      setRemaining((prev) => (Math.ceil(prev) === Math.ceil(next) ? prev : next))
      if (next <= 0 && !expiredFiredRef.current) {
        expiredFiredRef.current = true
        onExpireRef.current()
      }
    }
    const start = setTimeout(tick, 0)
    const id = setInterval(tick, 1000)
    return () => {
      clearTimeout(start)
      clearInterval(id)
    }
  }, [active, approvalId, initial])

  const extend = useCallback(() => {
    if (!active) return
    const now = Date.now()
    if (now - lastExtendRef.current < EXTEND_COOLDOWN_MS) return
    lastExtendRef.current = now
    const current = deadlineRef.current ?? now
    const base = Math.max(current, now)
    deadlineRef.current = base + EXTEND_AMOUNT_S * 1000
    expiredFiredRef.current = false
  }, [active])

  return {
    remaining,
    isUrgent: active && remaining > 0 && remaining <= URGENT_THRESHOLD_S,
    formatted: formatTime(remaining),
    extend,
  }
}

function formatTime(seconds: number): string {
  const total = Math.ceil(Math.max(0, seconds))
  const m = Math.floor(total / 60)
  const s = total % 60
  return `${m}:${s.toString().padStart(2, '0')}`
}
