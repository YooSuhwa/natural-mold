export const roomQueryKeys = {
  all: ['rooms'] as const,
  officeInstallation: ['office', 'installation'] as const,
  query: (orgId: string | undefined, userId: string | undefined, ...key: readonly unknown[]) =>
    ['rooms', orgId, userId, ...key] as const,
  isDirectory: (key: readonly unknown[]) => key[0] === 'rooms' && key[3] === 'list',
}
