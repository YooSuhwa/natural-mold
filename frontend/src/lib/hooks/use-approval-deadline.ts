'use client'

import { useEffect, useRef, useState } from 'react'

interface DeadlineOptions {
  approvalId: string
  expiresAt?: string | null
  onExpire?: () => void
  active?: boolean
}

// The server owns expiration. A missing optional time has no timer and a
// required but unverified deadline (null) cannot authorize a response.
export function parseDeadline(value: string | null | undefined) {
  if (
    !value ||
    !/^\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/.test(
      value,
    )
  )
    return NaN
  const date = value.slice(0, 10)
  const midnight = Date.parse(date + 'T00:00:00Z')
  if (!Number.isFinite(midnight) || new Date(midnight).toISOString().slice(0, 10) !== date)
    return NaN
  return Date.parse(value)
}

function formatClock(seconds: number) {
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  const prefix = hours ? `${hours}:${String(minutes).padStart(2, '0')}` : minutes
  return `${prefix}:${String(seconds % 60).padStart(2, '0')}`
}

export function useApprovalDeadline({
  approvalId,
  expiresAt,
  onExpire,
  active = true,
}: DeadlineOptions) {
  const [now, setNow] = useState(Date.now)
  const fired = useRef<string | null>(null)
  const deadline = parseDeadline(expiresAt)
  const hasDeadline = expiresAt !== undefined
  const invalid = hasDeadline && !Number.isFinite(deadline)
  const remaining = Number.isFinite(deadline) ? Math.max(0, Math.ceil((deadline - now) / 1000)) : 0
  const expired = hasDeadline && remaining === 0
  const id = JSON.stringify([approvalId, expiresAt])

  useEffect(() => {
    if (!active || expired || !Number.isFinite(deadline)) return
    const tick = () => setNow(Date.now())
    const first = setTimeout(tick, 0)
    const interval = setInterval(tick, 1000)
    const end = setTimeout(tick, Math.max(0, Math.min(deadline - Date.now(), 2147483647)))
    document.addEventListener('visibilitychange', tick)
    window.addEventListener('pageshow', tick)
    return () => {
      clearTimeout(first)
      clearInterval(interval)
      clearTimeout(end)
      document.removeEventListener('visibilitychange', tick)
      window.removeEventListener('pageshow', tick)
    }
  }, [deadline, active, expired])

  useEffect(() => {
    if (!active || !expired || !onExpire || fired.current === id) return
    fired.current = id
    onExpire()
  }, [active, expired, id, onExpire])

  return {
    hasDeadline,
    expired,
    invalid,
    remaining,
    isUrgent: remaining > 0 && remaining <= 60,
    formatted: hasDeadline ? formatClock(remaining) : '',
  }
}
