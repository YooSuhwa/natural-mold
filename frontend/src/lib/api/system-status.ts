import { apiFetch } from './client'
import type { SystemStatusOut } from '@/lib/types/system-status'

export const systemStatusApi = {
  get: () => apiFetch<SystemStatusOut>('/api/system/status'),
}
