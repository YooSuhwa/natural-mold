import type { FieldDef } from './credential'
import type { BindableResourceType } from './readiness'

export interface ConnectionUse {
  resource_type: BindableResourceType
  resource_id: string
  resource_name?: string | null
  is_default: boolean
}

export interface Connection {
  version: string
  id: string
  provider_key: string
  definition_key: string
  label: string
  account_hint: string | null
  status: 'pending' | 'active' | 'auth_needed' | 'revoked'
  is_default: boolean
  used_by: ConnectionUse[]
}

export interface ConnectionService {
  provider_key: string
  name: string
  definition_key: string
  display_name: string
}

export interface ConnectionCatalog {
  enabled: boolean
  items: ConnectionService[]
}

export interface ConnectionStart {
  definition_key: string
  provider_key?: string
  label: string
  scopes?: string[]
  resource?: { type: BindableResourceType; id: string }
}

export type ConnectionStep = { version: string } & (
  | { connection_id: string; kind: 'form'; fields: FieldDef[] }
  | { connection_id: string; kind: 'redirect'; authorization_url: string; state: string }
  | { connection_id: string; kind: 'active' }
)

export type ConnectionInitialStep = Exclude<ConnectionStep, { kind: 'active' }>
export type ConnectionCompletedStep = Exclude<ConnectionStep, { kind: 'form' }>

export interface ConnectionProvider {
  provider_key: string
  name: string
  kind: 'vault' | 'delegated' | 'broker'
  token_storage: string
  docs_url: string
  enabled: boolean
}

export interface ConnectionUpdate {
  label?: string
  is_default?: boolean
}

export type RevocationResult = { revoked_upstream: boolean | 'unsupported' }
