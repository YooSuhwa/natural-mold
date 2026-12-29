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
  modelRoutes: (tenantId: string, modelId: string) =>
    ['tenant-admin', tenantId, 'models', modelId, 'routes'] as const,
  search: (tenantId: string) => ['tenant-admin', tenantId, 'search-settings'] as const,
  credentials: (tenantId: string) => ['tenant-admin', tenantId, 'credentials'] as const,
  routing: (tenantId: string) => ['tenant-admin', tenantId, 'model-routing'] as const,
  routingSummary: (tenantId: string) =>
    ['tenant-admin', tenantId, 'model-routing-summary'] as const,
  catalog: (tenantId: string) => ['tenant-admin', tenantId, 'catalog-policy'] as const,
  llm: (tenantId: string) => ['tenant-admin', tenantId, 'llm-settings'] as const,
  guardrails: (tenantId: string) => ['tenant-admin', tenantId, 'guardrails'] as const,
  gateSummary: (tenantId: string) =>
    ['tenant-admin', tenantId, 'conversation-gate', 'summary'] as const,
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
