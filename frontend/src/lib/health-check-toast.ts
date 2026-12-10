'use client'

import { toast } from 'sonner'
import type { HealthCheckEntry } from '@/lib/types/health'

export function announceHealthResult(result: HealthCheckEntry): void {
  if (result.status === 'healthy') {
    toast.success(`Healthy · ${result.latency_ms ?? '—'} ms`)
    return
  }
  if (result.status === 'degraded') {
    toast.warning(`Degraded · ${result.error_message ?? 'partial response'}`)
    return
  }
  const detail = result.error_message ?? result.error_kind ?? 'no detail'
  const label = result.status === 'unhealthy' ? 'Unhealthy' : 'Probe failed'
  toast.error(`${label} · ${detail}`)
}
