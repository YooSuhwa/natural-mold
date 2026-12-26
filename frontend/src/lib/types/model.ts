export type ModelSource = 'litellm' | 'openrouter' | 'manual'

export type ModelKind = 'chat' | 'embedding'

export type ModelListKind = ModelKind | 'all'

export const DEFAULT_EMBEDDING_DIMENSIONS = 1024
export const MAX_EMBEDDING_DIMENSIONS = 4096

export interface ModelRankings {
  lmarena?: number
  livebench?: number
  aa_index?: number
}

export interface Model {
  version?: string
  successor_model_id?: string | null
  id: string
  provider: string
  model_name: string
  display_name: string
  kind: ModelKind
  embedding_dimensions: number | null
  base_url: string | null
  is_default: boolean
  is_visible: boolean
  cost_per_input_token: number | null
  cost_per_output_token: number | null
  cost_per_cache_read_token?: number | null
  cost_per_cache_write_token?: number | null
  retires_on?: string | null
  context_window: number | null
  max_output_tokens: number | null
  input_modalities: string[] | null
  output_modalities: string[] | null
  supports_vision: boolean | null
  supports_function_calling: boolean | null
  supports_reasoning: boolean | null
  supports_temperature?: boolean
  supports_top_p?: boolean
  source: ModelSource | null
  default_credential_id: string | null
  agent_count: number
  agent_count_scope?: 'company' | null
  rankings: ModelRankings | null
  created_at: string
}

export interface DiscoveredModel {
  model_name: string
  display_name: string
  source: ModelSource
  provider: string
  context_window: number | null
  max_output_tokens: number | null
  cost_per_input_token: number | null
  cost_per_output_token: number | null
  cost_per_cache_read_token?: number | null
  cost_per_cache_write_token?: number | null
  retires_on?: string | null
  input_modalities: string[] | null
  output_modalities: string[] | null
  supports_vision: boolean | null
  supports_function_calling: boolean | null
  supports_reasoning: boolean | null
  already_registered: boolean
  rankings: ModelRankings | null
}

export type ModelRankingKey = keyof ModelRankings

export type ModelSortKey = ModelRankingKey | 'display_name'
export type ModelSortOrder = 'asc' | 'desc'

export interface ListModelsOptions {
  sort_by?: ModelSortKey
  order?: ModelSortOrder
  include_hidden?: boolean
  kind?: ModelListKind
}

export interface ModelCreate {
  provider: string
  model_name: string
  display_name: string
  kind?: ModelKind
  embedding_dimensions?: number | null
  base_url?: string | null
  cost_per_input_token?: number | null
  cost_per_output_token?: number | null
  cost_per_cache_read_token?: number | null
  cost_per_cache_write_token?: number | null
  retires_on?: string | null
  context_window?: number | null
  max_output_tokens?: number | null
  input_modalities?: string[] | null
  output_modalities?: string[] | null
  supports_vision?: boolean | null
  supports_function_calling?: boolean | null
  supports_reasoning?: boolean | null
  source?: ModelSource | null
  is_default?: boolean
  is_visible?: boolean
  default_credential_id?: string | null
}

export interface ModelUpdate {
  successor_model_id?: string | null
  display_name?: string
  kind?: ModelKind
  embedding_dimensions?: number | null
  base_url?: string | null
  cost_per_input_token?: number | null
  cost_per_output_token?: number | null
  cost_per_cache_read_token?: number | null
  cost_per_cache_write_token?: number | null
  retires_on?: string | null
  context_window?: number | null
  max_output_tokens?: number | null
  input_modalities?: string[] | null
  output_modalities?: string[] | null
  supports_vision?: boolean | null
  supports_function_calling?: boolean | null
  supports_reasoning?: boolean | null
  is_default?: boolean
  is_visible?: boolean
  default_credential_id?: string | null
}

export type ModelPick =
  | { mode: 'list'; model_id: string }
  | { mode: 'custom'; provider: string; model_name: string }

export type ModelTestErrorKind = 'auth' | 'not_found' | 'rate_limit' | 'timeout' | 'other'

export interface ModelTestError {
  kind: ModelTestErrorKind
  message: string
  raw: string | null
}

export interface ModelTestRawRequest {
  url: string
  method: string
  headers: Record<string, string>
  body: unknown
}

export interface ModelTestRawResponse {
  status_code: number
  headers: Record<string, string>
  body: unknown
}

export interface ModelTestResponse {
  success: boolean
  response: string | null
  latency_ms: number
  tokens_in: number | null
  tokens_out: number | null
  estimated_cost_usd: number | null
  error: ModelTestError | null
  raw_request: ModelTestRawRequest | null
  raw_response: ModelTestRawResponse | null
  curl_command: string | null
}

export interface ModelTestPreviewRequest {
  provider: string
  model_name: string
  base_url?: string | null
  credential_id: string
  kind?: ModelKind
  embedding_dimensions?: number | null
}
