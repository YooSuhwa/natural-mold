export const documentKeys = {
  source: (id: string, version: string, upload: boolean) =>
    upload
      ? (['upload-content', id, 'source'] as const)
      : (['artifacts', 'source', id, version] as const),
  hangulText: (id: string) => ['upload-content', id, 'hangul-text'] as const,
  capabilities: ['document-capabilities'] as const,
  attachments: (conversationId: string | null | undefined, search?: string) =>
    ['document-attachments', conversationId, search] as const,
  versions: (
    id: string,
    version: string | null,
    kind: 'viewer' | 'mention' | 'fields' | 'editor',
  ) => ['artifacts', 'versions', id, version, kind] as const,
  jobs: (conversationId: string, runId: string | null | undefined, active: boolean) =>
    ['document-jobs', conversationId, runId, active] as const,
  evidence: (conversationId: string, runId: string | null | undefined) =>
    ['document-evidence', conversationId, runId] as const,
}
