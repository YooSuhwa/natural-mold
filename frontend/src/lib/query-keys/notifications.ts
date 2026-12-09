export const notificationQueryKeys = {
  all: ['notifications'] as const,
  org: (orgId: string | null | undefined) => ['notifications', orgId ?? null] as const,
  list: (orgId: string | null | undefined) => ['notifications', orgId ?? null, 'list'] as const,
  unread: (orgId: string | null | undefined) =>
    ['notifications', orgId ?? null, 'unread-count'] as const,
}
