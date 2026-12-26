export const connectionKeys = {
  all: ['connection-profiles'] as const,
  catalog: (scope: string) => ['connection-profiles', scope, 'catalog'] as const,
  list: (scope: string, definition?: string) =>
    ['connection-profiles', scope, 'list', definition ?? null] as const,
  providers: (tenantId: string) => ['tenant-admin', tenantId, 'connection-providers'] as const,
}
