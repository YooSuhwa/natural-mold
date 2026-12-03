import { apiFetch } from './client'
import type {
  NotificationPage,
  UnreadCount,
  WorkNotificationDestination,
} from '@/lib/types/notification'

const BASE = '/api/notifications'

/** Notification API (plan 14.2, S25; H-02). Rows are the caller's own, current org only. */
export const notificationsApi = {
  list: (limit = 20) =>
    apiFetch<NotificationPage>(`${BASE}?${new URLSearchParams({ limit: String(limit) })}`),
  destination: (id: string) =>
    apiFetch<WorkNotificationDestination>(`${BASE}/${encodeURIComponent(id)}/destination`, {
      cache: 'no-store',
    }),
  resultPath: (id: string) => `${BASE}/${encodeURIComponent(id)}/result`,
  unreadCount: () => apiFetch<UnreadCount>(`${BASE}/unread-count`),
  markRead: (id: string) =>
    apiFetch<void>(`${BASE}/${encodeURIComponent(id)}/read`, { method: 'POST' }),
  markRoomRead: (
    id: string,
    roomId: string,
    messageId: string,
    signal: AbortSignal,
    item?: string,
  ) =>
    apiFetch<void>(
      `${BASE}/${encodeURIComponent(id)}/read?${new URLSearchParams({ room_id: roomId, message_id: messageId, ...(item && { item_id: item }) })}`,
      { method: 'POST', signal },
    ),
  markAllRead: () => apiFetch<{ updated: number }>(`${BASE}/read-all`, { method: 'POST' }),
}
