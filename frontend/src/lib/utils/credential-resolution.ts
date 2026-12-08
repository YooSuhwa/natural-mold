import type { Credential } from '@/lib/types/credential'
import type { Model } from '@/lib/types/model'

/**
 * Credential definition keys that supply LLM API access. Used by the picker
 * to filter out non-LLM rows (Naver search, Google search, MCP OAuth, ...).
 * Kept in one place so a new provider only needs touching here.
 */
export const LLM_DEFINITION_KEYS = [
  'openai',
  'anthropic',
  'google_genai',
  'azure_openai',
  'openrouter',
  'openai_compatible',
] as const

export function filterLlmCredentials(
  credentials: readonly Credential[] | null | undefined,
): Credential[] {
  if (!credentials) return []
  const llm = new Set<string>(LLM_DEFINITION_KEYS)
  return credentials.filter((c) => llm.has(c.definition_key))
}

/**
 * Pick the credential to use for a model. Returns ``undefined`` only when
 * the user has zero LLM credentials.
 */
export function resolveCredentialForModel(
  model: Pick<Model, 'default_credential_id' | 'provider'>,
  llmCredentials: readonly Credential[],
): string | undefined {
  if (model.default_credential_id) {
    const stored = llmCredentials.find((c) => c.id === model.default_credential_id)
    if (stored) return stored.id
  }
  const exact = llmCredentials.find((c) => c.definition_key === model.provider)
  return (exact ?? llmCredentials[0])?.id
}
