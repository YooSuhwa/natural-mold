'use client'

import { useEffect, useState } from 'react'

import { parseTimestamp } from '@/lib/utils/format-relative-time'

export function useEvaluationDeadline(timestamp?: string | null, offset = 0) {
  const [now, updateTime] = useState(Date.now)
  const deadline = timestamp ? parseTimestamp(timestamp).getTime() + offset : null
  useEffect(() => {
    if (deadline === null || !Number.isFinite(deadline) || now >= deadline) return
    const timer = window.setTimeout(
      () => updateTime(Date.now()),
      Math.min(2_147_483_647, Math.max(0, deadline - Date.now())),
    )
    return () => window.clearTimeout(timer)
  }, [deadline, now])
  return deadline !== null && (!Number.isFinite(deadline) || now >= deadline)
}

export const EVALUATION_RETENTION_MS = 30 * 86_400_000
