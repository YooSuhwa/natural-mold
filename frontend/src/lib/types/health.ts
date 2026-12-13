export type HealthStatus = 'healthy' | 'unhealthy' | 'degraded' | 'unknown'

export type HealthTargetKind = 'model' | 'mcp_server'

export interface HealthCheckEntry {
  id: string
  target_kind: HealthTargetKind
  target_id: string
  status: HealthStatus
  latency_ms: number | null
  error_kind: string | null
  error_message: string | null
  checked_at: string
  name?: string | null
}

// A target can exist before its first check. History entries always have a timestamp.
export type HealthSummaryEntry = Omit<HealthCheckEntry, 'id' | 'status' | 'checked_at'> & {
  status: HealthStatus | null
  checked_at: string | null
}

export interface RunHealthCheckInput {
  targetKind: HealthTargetKind
  targetId: string
  credentialId?: string | null
}
