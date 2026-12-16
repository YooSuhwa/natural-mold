import type { APIRequestContext, Page } from '@playwright/test'
import { API_BASE, apiDeleteOk, apiPostJson, isRecord, loginApi } from '../fixtures'
import type { DesignLocale } from './design-baseline'
import { scriptedModelId } from './scripted-model'

export type DesignContext = { page: Page; request: APIRequestContext; locale: DesignLocale }
export const resourceName = 'ResearchWorkspace'.repeat(4)
export const resourceId = '00000000-0000-4000-8000-000000000021'
export const created = '2026-01-01T00:00:00Z'

export function requirement(name = resourceName) {
  return {
    version: 1,
    reason: 'missing',
    phase: 'admission',
    required: true,
    resource: { type: 'mcp_server', id: resourceId, name },
    tool_names: ['search'],
    fixable_by: 'me',
    connect: {
      kind: 'binding',
      credential_id: null,
      definition_key: 'http_bearer',
      scope: null,
      owner_notified: false,
      owner_has_credential: false,
    },
  }
}

function createdId(result: unknown) {
  if (!isRecord(result) || typeof result.id !== 'string') throw new Error('Missing fixture ID')
  return result.id
}

export async function withAgent(
  { request }: DesignContext,
  run: (agent: string, conversation: () => Promise<string>) => Promise<void>,
) {
  const csrf = await loginApi(request)
  const agent = createdId(
    await apiPostJson(request, API_BASE + '/api/agents', csrf, {
      name: 'Research assistant',
      model_id: await scriptedModelId(request),
      system_prompt: 'Research documents.',
    }),
  )
  const endpoint = API_BASE + '/api/agents/' + agent
  try {
    await run(agent, async () =>
      createdId(
        await apiPostJson(request, endpoint + '/conversations', csrf, { title: 'Research' }),
      ),
    )
  } finally {
    await apiDeleteOk(request, endpoint, csrf)
  }
}
