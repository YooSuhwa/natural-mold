import { apiFetch } from './client'
import type {
  AccessList,
  GrantCreate,
  GrantList,
  GrantWriteResult,
  OwnershipTransfer,
  OwnershipTransferResult,
  RoomGrantProjection,
  ShareResourceType,
} from '@/lib/types/grant'

function resourcePath(type: ShareResourceType, id: string): string {
  return `/api/resources/${type}/${encodeURIComponent(id)}`
}

function readAccess<T>(type: ShareResourceType, path: string) {
  return type === 'room' ? apiFetch<T>(path, { cache: 'no-store' }) : apiFetch<T>(path)
}

/** Share, access-list and ownership-transfer API (plan 9.7, E-01). */
export const grantsApi = {
  list: (type: ShareResourceType, id: string) =>
    readAccess<GrantList>(type, `${resourcePath(type, id)}/grants`),
  create: (type: ShareResourceType, id: string, body: GrantCreate) =>
    apiFetch<GrantWriteResult>(`${resourcePath(type, id)}/grants`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  access: (type: ShareResourceType, id: string) =>
    readAccess<AccessList>(type, `${resourcePath(type, id)}/access`),
  roomProjection: (roomId: string, grantId: string, grantedAt: string, signal: AbortSignal) => {
    const params = new URLSearchParams({ granted_at: grantedAt })
    const path = `${resourcePath('room', roomId)}/grants/${encodeURIComponent(grantId)}/projection`
    return apiFetch<RoomGrantProjection>(`${path}?${params}`, { cache: 'no-store', signal })
  },
  transfer: (type: ShareResourceType, id: string, body: OwnershipTransfer) =>
    apiFetch<OwnershipTransferResult>(`${resourcePath(type, id)}/transfer`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  revoke: (grantId: string) =>
    apiFetch<void>(`/api/grants/${encodeURIComponent(grantId)}`, { method: 'DELETE' }),
}
