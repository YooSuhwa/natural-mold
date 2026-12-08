import { apiFetch } from './client'
import type {
  AccessRequestApprove,
  AccessRequestCreate,
  AccessRequestPage,
  AccessRequestView,
  RequestBox,
} from '@/lib/types/access-request'

const BASE = '/api/access-requests'

function decision(id: string, action: 'approve' | 'deny' | 'cancel', body: object = {}) {
  return apiFetch<AccessRequestView>(`${BASE}/${encodeURIComponent(id)}/${action}`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export const accessRequestsApi = {
  create: (body: AccessRequestCreate) =>
    apiFetch<AccessRequestView | undefined>(BASE, { method: 'POST', body: JSON.stringify(body) }),
  list: (box: RequestBox, cursor?: string | null) => {
    const params = new URLSearchParams({ box })
    if (cursor) params.set('cursor', cursor)
    return apiFetch<AccessRequestPage>(`${BASE}?${params.toString()}`)
  },
  approve: (id: string, body: AccessRequestApprove = {}) => decision(id, 'approve', body),
  deny: (id: string, note?: string | null) => decision(id, 'deny', { note: note ?? null }),
  cancel: (id: string) => decision(id, 'cancel'),
}
