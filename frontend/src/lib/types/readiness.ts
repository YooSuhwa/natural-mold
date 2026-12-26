export type ReadinessResult =
  | 'ready'
  | 'no_permission'
  | 'connect_by_me'
  | 'owner_must_connect'
  | 'unavailable'
export type ReadinessOverall = 'ready' | 'needs_connection' | 'limited' | 'blocked'
export type ReadinessKind =
  | 'llm_model'
  | 'tool'
  | 'mcp_server'
  | 'skill'
  | 'sub_agent'
  | 'middleware'

export interface ReadinessCredential {
  mode: string
  status: string
  credential_id?: string
  definition_key?: string
}

export interface ReadinessAction {
  type: 'request_access' | 'notify_owner' | 'connect' | 'oauth_start' | 'choose_model_key'
  via?: string
}

export interface ReadinessItem {
  kind: ReadinessKind
  required: boolean
  result: ReadinessResult
  id?: string | null
  agent_id?: string
  name?: string | null
  count?: number
  credential?: ReadinessCredential
  action?: ReadinessAction | null
  search_accounts?: Partial<
    Record<'tavily' | 'searxng' | 'owner' | 'caller' | 'operator' | 'company', boolean>
  >
  missing_tools?: string[]
}

export interface AgentReadiness {
  agent_id?: string
  overall: ReadinessOverall
  identity_mode?: string
  items: ReadinessItem[]
}

export interface ReadinessSummary {
  overall: ReadinessOverall
  counts: Partial<Record<ReadinessResult, number>>
}

export type BindableResourceType = 'tool' | 'mcp_server'

export type CredentialMode = 'none' | 'shared' | 'per_user'

export interface CredentialModeResult {
  resource_type: BindableResourceType
  resource_id: string
  credential_mode: CredentialMode
  credential_definition_key: string | null
  binding_count: number
}

export interface CredentialBinding {
  profile_id?: string | null
  is_default?: boolean
  id: string
  resource_type: BindableResourceType
  resource_id: string
  credential_id: string
}
