export const SYSTEM_LLM_ROLES = ['text_primary', 'text_fallback', 'image'] as const

export type SystemLlmRole = (typeof SYSTEM_LLM_ROLES)[number]

export const SYSTEM_LLM_CREDENTIAL_KEYS = [
  'openai',
  'anthropic',
  'openrouter',
  'openai_compatible',
] as const

export interface SystemLlmSettingOut {
  role: SystemLlmRole
  credential_id: string | null
  credential_name: string | null
  provider: string | null
  base_url: string | null
  model_name: string | null
  configured: boolean
  updated_at: string
}

export interface SystemLlmSettingUpdate {
  credential_id: string | null
  model_name: string | null
}
