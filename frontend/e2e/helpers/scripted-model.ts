import type { APIRequestContext } from '@playwright/test'
import { API_BASE, apiGetJson } from '../fixtures'

export const SEEDED_SCRIPTED_MODEL_NAME = 'document-artifact-scripted'

export type SeededScriptedModel = {
  id: string
  provider: 'e2e_scripted'
  model_name: typeof SEEDED_SCRIPTED_MODEL_NAME
}

export function isSeededScriptedModel(value: unknown): value is SeededScriptedModel {
  if (typeof value !== 'object' || value === null) return false
  const row = value as Record<string, unknown>
  return (
    row.provider === 'e2e_scripted' &&
    row.model_name === SEEDED_SCRIPTED_MODEL_NAME &&
    typeof row.id === 'string'
  )
}

export async function scriptedModelId(request: APIRequestContext): Promise<string> {
  const catalog = await apiGetJson(request, API_BASE + '/api/models')
  const model = Array.isArray(catalog) ? catalog.find(isSeededScriptedModel) : undefined
  if (!model) throw new Error('Missing seeded E2E model: ' + SEEDED_SCRIPTED_MODEL_NAME)
  return model.id
}
