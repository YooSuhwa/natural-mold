import { apiFetch } from './client'

export interface MiddlewareRegistryItem {
  type: string
  name: string
  display_name: string
  description: string
  category: 'context' | 'planning' | 'safety' | 'reliability' | 'provider' | string
  config_schema: Record<string, unknown>
  provider_specific: string | null
  superseded_by?: string | null
  disabled_reason?: string | null
}

export const middlewaresApi = {
  list: () => apiFetch<MiddlewareRegistryItem[]>('/api/middlewares'),
}
