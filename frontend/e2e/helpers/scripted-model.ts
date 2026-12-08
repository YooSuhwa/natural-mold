export const SEEDED_SCRIPTED_MODEL_NAME = 'document-artifact-scripted'

export type SeededScriptedModel = { id: string; provider: 'e2e_scripted'; model_name: string }

export function isSeededScriptedModel(value: unknown): value is SeededScriptedModel {
  if (typeof value !== 'object' || value === null) return false
  const row = value as Record<string, unknown>
  return (
    row.provider === 'e2e_scripted' &&
    row.model_name === SEEDED_SCRIPTED_MODEL_NAME &&
    typeof row.id === 'string'
  )
}
