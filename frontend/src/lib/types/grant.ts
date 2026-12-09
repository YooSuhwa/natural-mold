export type ShareResourceType =
  | 'agent'
  | 'skill'
  | 'tool'
  | 'mcp_server'
  | 'credential'
  | 'workflow'
  | 'room'
export type GrantPrincipalType = 'user' | 'group' | 'organization'
export type ShareLevel = 'consumer' | 'viewer' | 'editor' | 'manager' | 'member'
export type AccessLevel = ShareLevel | 'owner' | 'governor'
export type AccessSource = 'owner' | 'direct' | 'group' | 'organization' | 'governance'
export type SharePermission = 'can_share' | 'can_revoke' | 'can_govern'

export interface PrincipalRef {
  type: GrantPrincipalType
  id: string
}

export interface PrincipalView extends PrincipalRef {
  display_name: string | null
  member_count: number | null
}

export interface GrantCreate {
  principal: PrincipalRef
  level: ShareLevel
  /** Allowed for Room grants and the agent consumer level. */
  expires_at?: string | null
  confirm_delegation?: boolean
}

export interface GrantView {
  grant_id: string
  principal: PrincipalRef
  level: ShareLevel
  expires_at: string | null
  granted_by: string | null
  granted_at: string
}

export interface GrantWriteResult extends GrantView {
  projection_status?: 'pending' | 'confirmed'
}

export interface RoomGrantProjection {
  grant_id: string
  projection_status: 'pending' | 'confirmed' | 'denied'
}

export interface RoomGrantProjectionWatch {
  grantId: string
  grantedAt: string
}

export interface GrantList {
  items: GrantView[]
}

export interface AccessEntry {
  grant_id: string | null
  principal: PrincipalView
  level: AccessLevel
  source: AccessSource
  revocable: boolean
  expires_at: string | null
}

export interface AccessList {
  items: AccessEntry[]
  my_permissions: SharePermission[]
  delegations?: DelegatedAccount[]
}

export interface OwnershipTransfer {
  new_owner_id: string
  reason?: string | null
  keep_manager?: boolean
}

export interface OwnershipTransferResult {
  resource_type: ShareResourceType
  resource_id: string
  owner_id: string
  previous_owner_id: string | null
  manager_grant_id: string | null
}

export interface DelegatedAccount {
  resource_type: string
  resource_id: string
  name: string
  credential_id?: string
  credential_name?: string
  owner_name?: string | null
}
