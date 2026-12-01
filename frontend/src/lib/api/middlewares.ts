// Middleware catalog (read-only). Backend exposes `/api/middlewares`.

import { apiFetch } from './client'

export interface MiddlewareRegistryItem {
  type: string
  name: string
  display_name: string
  description: string
  category: 'context' | 'planning' | 'safety' | 'reliability' | 'provider' | string
  config_schema: Record<string, unknown>
  provider_specific: string | null
  /** Replaced by another feature (`pii` → `guardrails`): not offered for new agents. */
  superseded_by?: string | null
  /** Never runs (`host_execution`, `test_only`): not offered; an agent that has it can remove it. */
  disabled_reason?: string | null
}

export const middlewaresApi = {
  list: () => apiFetch<MiddlewareRegistryItem[]>('/api/middlewares'),
}
