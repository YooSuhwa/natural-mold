export const readinessQueryKeys = {
  all: ['readiness'] as const,
  detail: (agentId: string) => ['readiness', agentId] as const,
  summary: (agentId: string) => ['readiness', 'summary', agentId] as const,
}

export const credentialBindingQueryKeys = {
  all: ['credential-bindings'] as const,
}
