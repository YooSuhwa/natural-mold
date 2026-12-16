import type { SandboxAction, SandboxPolicy, SandboxView } from '@/lib/types/sandbox-admin'
import { apiFetch } from './client'

const path = '/api/system/sandboxes'

export const sandboxAdminApi = {
  get: () => apiFetch<SandboxView | null>(path),
  update: (data: { action: SandboxAction; revision: number; policy?: SandboxPolicy }) =>
    apiFetch<SandboxView>(path, { method: 'PUT', body: JSON.stringify(data) }),
}
