export const roomQueryKeys = {
  all: ['rooms'] as const,
  query: (orgId: string | undefined, userId: string | undefined, ...key: readonly unknown[]) =>
    ['rooms', orgId, userId, ...key] as const,
}
