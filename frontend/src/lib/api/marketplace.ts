import { apiFetch } from './client'
import type { MarketplaceAclList } from '@/lib/types/marketplace-acl'
import type {
  AgentBlueprint,
  CredentialRequirement,
  CreateAgentFromBlueprintBody,
  InstallMarketplaceItemBody,
  KSkillSyncStatus,
  MarketplaceInstallation,
  MarketplaceItem,
  MarketplaceItemACLBody,
  MarketplaceItemPatchBody,
  MarketplaceItemsPage,
  MarketplaceListFilters,
  MarketplaceVersionDetail,
  MarketplaceVersionSummary,
  PublishAgentBody,
  PublishMcpServerBody,
  PublishNewVersionBody,
  PublishSkillBody,
  SkillCredentialBinding,
  SkillRunKeys,
  UpdateInstallationBody,
} from '@/lib/types/marketplace'
import type { Agent } from '@/lib/types'

function buildSearch(filters?: MarketplaceListFilters): string {
  if (!filters) return ''
  const params = new URLSearchParams()
  const {
    resource_type,
    q,
    visibility,
    category,
    installed,
    install_state,
    support_level,
    source_kind,
    is_listed,
    limit,
    offset,
  } = filters
  if (resource_type) params.set('resource_type', resource_type)
  if (q) params.set('q', q)
  if (visibility) visibility.forEach((v) => params.append('visibility', v))
  if (category) category.forEach((c) => params.append('category', c))
  if (typeof installed === 'boolean') params.set('installed', String(installed))
  if (install_state) params.set('install_state', install_state)
  if (support_level) params.set('support_level', support_level)
  if (source_kind) params.set('source_kind', source_kind)
  if (typeof is_listed === 'boolean') params.set('is_listed', String(is_listed))
  if (typeof limit === 'number') params.set('limit', String(limit))
  if (typeof offset === 'number') params.set('offset', String(offset))
  const qs = params.toString()
  return qs ? `?${qs}` : ''
}

export const marketplaceApi = {
  list: (filters?: MarketplaceListFilters) =>
    apiFetch<MarketplaceItem[]>(`/api/marketplace/items${buildSearch(filters)}`),

  page: (filters?: MarketplaceListFilters) =>
    apiFetch<MarketplaceItemsPage>(`/api/marketplace/items/page${buildSearch(filters)}`),

  get: (itemId: string) => apiFetch<MarketplaceItem>(`/api/marketplace/items/${itemId}`),

  listVersions: (itemId: string) =>
    apiFetch<MarketplaceVersionSummary[]>(`/api/marketplace/items/${itemId}/versions`),

  getVersion: (versionId: string) =>
    apiFetch<MarketplaceVersionDetail>(`/api/marketplace/versions/${versionId}`),

  plan: (
    itemId: string,
    versionId: string,
    token: string,
    excludedPaths: string[] = [],
    bindings?: Record<string, string>,
    installationId?: string,
  ) =>
    apiFetch<{
      plan_id: string
      client_request_id: string
      enabled: boolean
      digest: string
      expires_at: string
      choices: Record<string, Record<string, string>>
      accounts: Record<string, string>
      bindings: Record<string, string>
      bindings_required: {
        paths: string[]
        required: boolean
        operations: ('read' | 'write' | 'send' | 'delete' | 'delegate')[]
      }[]
      dependencies: {
        path: string
        can_exclude: boolean
        required: boolean
        status: string
        operations: string[]
      }[]
    }>('/api/marketplace/items/' + itemId + '/install-plan', {
      method: 'POST',
      body: JSON.stringify({
        version_id: versionId,
        client_request_id: token,
        excluded_paths: excludedPaths,
        bindings,
        installation_id: installationId,
      }),
    }),
  install: (itemId: string, body: InstallMarketplaceItemBody) =>
    apiFetch<MarketplaceInstallation>(`/api/marketplace/items/${itemId}/install`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  updateInstallation: (installationId: string, body: UpdateInstallationBody) =>
    apiFetch<MarketplaceInstallation>(`/api/marketplace/installations/${installationId}/update`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  deleteInstallation: (installationId: string, deleteResource = false) =>
    apiFetch<void>(
      `/api/marketplace/installations/${installationId}?delete_resource=${deleteResource}`,
      { method: 'DELETE' },
    ),

  publishFromSkill: (skillId: string, body: PublishSkillBody) =>
    apiFetch<MarketplaceItem>(`/api/marketplace/items/from-skill/${skillId}`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  publishFromMcp: (serverId: string, body: PublishMcpServerBody) =>
    apiFetch<MarketplaceItem>(`/api/marketplace/items/from-mcp/${serverId}`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  publishFromAgent: (agentId: string, body: PublishAgentBody) =>
    apiFetch<MarketplaceItem>(`/api/marketplace/items/from-agent/${agentId}`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  publishNewVersion: (itemId: string, skillId: string, body: PublishNewVersionBody) =>
    apiFetch<MarketplaceItem>(`/api/marketplace/items/${itemId}/versions/from-skill/${skillId}`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  publishNewMcpVersion: (itemId: string, serverId: string, body: PublishNewVersionBody) =>
    apiFetch<MarketplaceItem>(`/api/marketplace/items/${itemId}/versions/from-mcp/${serverId}`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  publishNewAgentVersion: (itemId: string, agentId: string, body: PublishNewVersionBody) =>
    apiFetch<MarketplaceItem>(`/api/marketplace/items/${itemId}/versions/from-agent/${agentId}`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  patchItem: (itemId: string, body: MarketplaceItemPatchBody) =>
    apiFetch<MarketplaceItem>(`/api/marketplace/items/${itemId}`, {
      method: 'PATCH',
      body: JSON.stringify(body),
    }),

  replaceACL: (itemId: string, body: MarketplaceItemACLBody) =>
    apiFetch<MarketplaceItem>(`/api/marketplace/items/${itemId}/acl`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  listACL: (itemId: string) => apiFetch<MarketplaceAclList>(`/api/marketplace/items/${itemId}/acl`),

  removeACLEntry: (itemId: string, userId: string) =>
    apiFetch<void>(`/api/marketplace/items/${itemId}/acl/${userId}`, {
      method: 'DELETE',
    }),

  disableItem: (itemId: string) =>
    apiFetch<MarketplaceItem>(`/api/marketplace/items/${itemId}/disable`, {
      method: 'POST',
    }),

  enableItem: (itemId: string) =>
    apiFetch<MarketplaceItem>(`/api/marketplace/items/${itemId}/enable`, {
      method: 'POST',
    }),

  adminSetListed: (itemId: string, isListed: boolean) =>
    apiFetch<MarketplaceItem>(`/api/marketplace/admin/items/${itemId}/listed`, {
      method: 'POST',
      body: JSON.stringify({ is_listed: isListed }),
    }),

  kSkillSyncStatus: () =>
    apiFetch<KSkillSyncStatus>('/api/marketplace/admin/k-skill/sync', {
      method: 'POST',
    }),

  moderationQueue: () =>
    apiFetch<MarketplaceItem[]>('/api/marketplace/items?is_listed=false&visibility=public'),
}

export const agentBlueprintApi = {
  list: () => apiFetch<AgentBlueprint[]>('/api/agent-blueprints'),
  get: (blueprintId: string) => apiFetch<AgentBlueprint>(`/api/agent-blueprints/${blueprintId}`),
  createAgent: (blueprintId: string, body: CreateAgentFromBlueprintBody) =>
    apiFetch<Agent>(`/api/agent-blueprints/${blueprintId}/create-agent`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
}

export const skillCredentialApi = {
  listRequirements: (skillId: string) =>
    apiFetch<CredentialRequirement[]>(`/api/skills/${skillId}/credential-requirements`),

  listBindings: (skillId: string) =>
    apiFetch<SkillCredentialBinding[]>(`/api/skills/${skillId}/credential-bindings`),

  setBinding: (skillId: string, requirementKey: string, credentialId: string) =>
    apiFetch<SkillCredentialBinding>(
      `/api/skills/${skillId}/credential-bindings/${encodeURIComponent(requirementKey)}`,
      {
        method: 'PUT',
        body: JSON.stringify({ credential_id: credentialId }),
      },
    ),

  deleteBinding: (skillId: string, requirementKey: string) =>
    apiFetch<void>(
      `/api/skills/${skillId}/credential-bindings/${encodeURIComponent(requirementKey)}`,
      { method: 'DELETE' },
    ),

  runKeys: (agentId: string, skillId: string) =>
    apiFetch<SkillRunKeys>(
      `/api/agents/${encodeURIComponent(agentId)}/skills/${encodeURIComponent(skillId)}/run-keys`,
    ),
}
