import type { ShareResourceType } from '@/lib/types/grant'

export const grantQueryKeys = {
  all: ['grants'] as const,
  type: (type: ShareResourceType | 'marketplace_item') => ['grants', type] as const,
  resource: (type: ShareResourceType | 'marketplace_item', id: string) =>
    ['grants', type, id] as const,
  access: (type: ShareResourceType, id: string) => ['grants', type, id, 'access'] as const,
  roomProjectionWatches: (roomId: string) => ['room-grant-projection', roomId, 'watches'] as const,
  roomProjection: (roomId: string, grantId: string, grantedAt: string) =>
    ['room-grant-projection', roomId, grantId, grantedAt] as const,
  permissions: (type: string, ids: string) => ['grants', type, 'permissions', ids] as const,
}
