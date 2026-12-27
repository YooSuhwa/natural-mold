import type {
  ExecutionProfile,
  InstallationSummary,
  ResourceOriginSummary,
  ResourcePublicationSummary,
} from './marketplace'
import type { ToolApprovalToolV1 } from './runtime-policy'
import type { SkillHealthSummary, SkillLatestEvaluationSummary } from './skill-evaluation'

export type SkillKind = 'text' | 'package'

export interface SkillCredentialRequirement {
  key: string
  definition_key: string
  required: boolean
  label: string
  description?: string | null
  fields: readonly string[]
  injection: 'env' | 'config'
  scope: 'user' | 'system_dependency' | 'manual'
}

export interface Skill {
  id: string
  is_owner?: boolean
  name: string
  slug: string
  description: string | null
  kind: SkillKind
  version: string | null
  storage_path: string | null
  content_hash: string | null
  size_bytes: number
  used_by_count: number
  package_metadata: Record<string, unknown> | null
  credential_requirements?: readonly SkillCredentialRequirement[] | null
  execution_profile: ExecutionProfile | null
  approval_default?: ToolApprovalToolV1 | null
  current_revision_id?: string | null
  latest_evaluation_summary?: SkillLatestEvaluationSummary | null
  health?: SkillHealthSummary | null
  last_modified_at: string
  created_at: string
  updated_at: string
  origin_summary?: ResourceOriginSummary | null
  publication_summary?: ResourcePublicationSummary | null
  installation?: InstallationSummary | null
}

export interface SkillFileEntry {
  path: string
  size: number
  is_dir: boolean
}

export interface SkillCreateRequest {
  name: string
  slug?: string | null
  description?: string | null
  content: string
  version?: string | null
}

export interface SkillMetadataUpdateRequest {
  name?: string
  description?: string | null
  version?: string | null
}

export interface SkillContentUpdateRequest {
  content: string
}

export interface SkillTextContent {
  content: string
}

export interface SkillRequirement {
  logical_key: string
  kind: 'tool' | 'mcp'
  target_id: string
  required: boolean
  exposure: 'skill'
  operations: ('read' | 'write' | 'delete' | 'send')[]
}
export interface ToolDeclaration {
  key: string
  definition_key?: string | null
  mcp?: { origin: string; tool: string } | null
  required?: boolean
  reason?: string | null
}
export interface SkillDeclaredTool extends ToolDeclaration {
  required: boolean
  candidates: SkillRequirement[]
  blocked: boolean
}
export interface SkillRequirements {
  revision_id: string | null
  etag: string
  requirements: SkillRequirement[]
  unresolved: Record<string, string>
  affected_links: number
  declared: SkillDeclaredTool[]
  turned_off: string[]
}
