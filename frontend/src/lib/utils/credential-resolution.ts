import type { Credential } from '@/lib/types/credential'
import type { Model } from '@/lib/types/model'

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

export function credentialDefinition(provider: string) {
  return provider === 'google' ? 'google_genai' : provider
}

export function resolveCredentialForModel(
  model: Pick<Model, 'default_credential_id' | 'provider'>,
  llmCredentials: readonly Credential[],
): string | undefined {
  const definition = credentialDefinition(model.provider)
  const matches = llmCredentials.filter((c) => c.definition_key === definition)
  if (model.default_credential_id) {
    return matches.find((c) => c.id === model.default_credential_id)?.id
  }
  return definition === 'openai_compatible' ? undefined : matches[0]?.id
}

export function hasChatOutput(model: Pick<Model, 'output_modalities'>) {
  return !model.output_modalities?.length || model.output_modalities.includes('text')
}
