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

export interface ModelLiveState {
  live_state: 'closed' | 'open' | 'half_open'
  open_until: string | null
  last_error_kind: string | null
}

export type HealthSummaryEntry = Omit<HealthCheckEntry, 'id' | 'status' | 'checked_at'> & {
  live_state?: ModelLiveState['live_state']
  open_until?: string | null
  last_error_kind?: string | null
  health_version?: string | null
  status: HealthStatus | null
  checked_at: string | null
}

export interface RunHealthCheckInput {
  targetKind: HealthTargetKind
  targetId: string
  credentialId?: string | null
}
