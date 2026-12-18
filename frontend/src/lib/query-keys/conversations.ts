export const conversationQueryKeys = {
  origins: (id: string, user: string, generation: number) =>
    ['conversations', id, 'origins', user, generation] as const,
  firing: (id: string | null, run: string | null, user: string, generation: number) =>
    ['triggers', id, 'runs', run, generation, user] as const,
  team: (id: string, user: string | undefined, generation: number) =>
    ['conversations', id, 'team', user, generation] as const,
  files: (conversationId: string | null | undefined) =>
    ['conversations', conversationId ?? 'none', 'files'] as const,
  transfer: (id: string, generation: number) =>
    ['conversations', id, 'transfer', generation] as const,
  verifiedTitle: (id: string, userId: string | undefined, orgGeneration: number) =>
    ['conversations', id, 'visible-title', userId, orgGeneration] as const,
  completedRoot: ['conversations', 'unread-chats'] as const,
  completed: (orgId: string | undefined, userId: string | undefined) =>
    ['conversations', 'unread-chats', orgId, userId] as const,
  pageRoot: ['conversations', 'page'] as const,
  agentPageRoot: (agentId: string) => ['agents', agentId, 'conversations', 'page'] as const,
  prefix: (conversationId: string) => ['conversations', conversationId] as const,
  childTasks: (conversationId: string, orgGeneration: number) =>
    ['conversations', conversationId, 'child-tasks', orgGeneration] as const,
  childTask: (conversationId: string, orgGeneration: number, childId: string) =>
    [...conversationQueryKeys.childTasks(conversationId, orgGeneration), childId] as const,
  messages: (conversationId: string) => ['conversations', conversationId, 'messages'] as const,
  steers: (conversationId: string) => ['conversations', conversationId, 'steers'] as const,
  inbox: (conversationId: string) => ['conversations', conversationId, 'inbox'] as const,
  steersBefore: (conversationId: string, before: number) =>
    ['conversations', conversationId, 'steers', 'before', before] as const,
  historyEvidence: (
    conversationId: string,
    messageId: string | undefined,
    historyId: string,
    checkpointId?: string,
    cutoffIndex?: number,
  ) =>
    [
      'conversations',
      conversationId,
      'history-evidence',
      messageId ?? null,
      historyId,
      checkpointId ?? null,
      cutoffIndex ?? null,
    ] as const,
  runMessageLinksLifecycle: (conversationId: string | null) =>
    ['conversations', conversationId ?? 'none', 'run-message-links-lifecycle'] as const,
  runMessageLinkIdentity: (conversationId: string | null, messageId: string | null | undefined) =>
    [
      'conversations',
      conversationId ?? 'none',
      'run-message-link-identity',
      messageId ?? 'none',
    ] as const,
  runMessageLinks: (
    conversationId: string | null,
    messageIdBatch: readonly string[],
    resolutionPhase: 'live' | 'terminal',
    terminalGeneration: number,
  ) =>
    [
      'conversations',
      conversationId ?? 'none',
      'run-message-links',
      messageIdBatch,
      resolutionPhase,
      terminalGeneration,
    ] as const,
}
