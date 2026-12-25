export const agentQueryKeys = {
  teamPolicy: (agentId: string, generation: number) =>
    ['agents', agentId, 'team-policy', generation] as const,
  all: ['agents'] as const,
  summary: ['agents', 'summary'] as const,
  detail: (agentId: string | null | undefined) => ['agents', agentId] as const,
  appearance: (agentId: string) => ['agents', agentId, 'appearance'] as const,
  imageUpload: (agentId: string) => ['agents', agentId, 'image-upload'] as const,
  ownerOnlyModels: (agentId: string) => ['agents', agentId, 'owner-only-models'] as const,
  guardrails: (agentId: string) => ['agents', agentId, 'guardrails'] as const,
  toolManifestPreview: (agentId: string) => ['agents', agentId, 'tool-manifest-preview'] as const,
}
