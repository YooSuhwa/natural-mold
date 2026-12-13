export const documentKeys = {
  metadata: (id: string) => ['upload-content', id, 'metadata'] as const,
  pdf: (id: string, version: string, url: string) =>
    version
      ? (['artifacts', 'pdf', id, version, url] as const)
      : (['upload-content', id, 'pdf', url] as const),
  images: (id: string, version: string | null | undefined) =>
    ['artifacts', 'image-resources', id, version] as const,
  draft: (id?: string, proposal?: string) => ['working-draft', id, proposal] as const,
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
