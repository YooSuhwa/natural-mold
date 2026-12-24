export const privateChatQueryKeys = {
  assistant: (
    orgId: string | undefined,
    userId: string | undefined,
    agentId: string,
    panel: string,
  ) => ['assistant-chat', orgId, userId, agentId, panel] as const,
  builder: (owner: string, sessionId?: string) =>
    ['conversational-builder', owner, sessionId] as const,
  builderStatus: (owner: string, sessionId?: string) =>
    ['conversational-builder', owner, sessionId, 'status'] as const,
  test: (generation: number, agentId: string, requestId: string) =>
    ['settings-test-conversation', generation, agentId, requestId] as const,
  workflow: (orgId: string | undefined, userId: string | undefined, workflowId: string) =>
    ['workflow-editor-chat', orgId, userId, workflowId] as const,
}
