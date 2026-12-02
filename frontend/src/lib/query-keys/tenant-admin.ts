/** Company settings caches (S05–S07). Keyed by company; an org switch purges them (13.11). */
export const tenantAdminKeys = {
  all: (tenantId: string) => ['tenant-admin', tenantId] as const,
  policies: (tenantId: string) => ['tenant-admin', tenantId, 'policies'] as const,
  limits: (tenantId: string) => ['tenant-admin', tenantId, 'limits'] as const,
  publications: (tenantId: string, cursor: string | null) =>
    ['tenant-admin', tenantId, 'publication-requests', cursor] as const,
  members: (tenantId: string, cursor: string | null) =>
    ['tenant-admin', tenantId, 'members', cursor] as const,
  invitations: (tenantId: string, cursor: string | null) =>
    ['tenant-admin', tenantId, 'invitations', cursor] as const,
  models: (tenantId: string) => ['tenant-admin', tenantId, 'models'] as const,
  credentials: (tenantId: string) => ['tenant-admin', tenantId, 'credentials'] as const,
  catalog: (tenantId: string) => ['tenant-admin', tenantId, 'catalog-policy'] as const,
  llm: (tenantId: string) => ['tenant-admin', tenantId, 'llm-settings'] as const,
  guardrails: (tenantId: string) => ['tenant-admin', tenantId, 'guardrails'] as const,
  conversationGate: (tenantId: string) => ['tenant-admin', tenantId, 'conversation-gate'] as const,
  guardrailTemplates: (tenantId: string) =>
    ['tenant-admin', tenantId, 'guardrail-templates'] as const,
  guardrailTemplateVersions: (tenantId: string, templateId: string) =>
    ['tenant-admin', tenantId, 'guardrail-templates', templateId, 'versions'] as const,
  registration: (tenantId: string) => ['tenant-admin', tenantId, 'registration'] as const,
  toolPolicies: (tenantId: string) => ['tenant-admin', tenantId, 'tool-policies'] as const,
  toolPolicyTargets: (tenantId: string) =>
    ['tenant-admin', tenantId, 'tool-policies', 'targets'] as const,
}
