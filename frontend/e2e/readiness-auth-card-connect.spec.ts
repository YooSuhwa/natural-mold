import { API_BASE, apiDeleteOk, apiGetJson, apiPostJson, expect, loginApi, test } from './fixtures'
import { readinessServer, SERVER_ID } from './helpers/readiness-server'
import { installAuthPause } from './helpers/ag-ui-auth-card'
import { isSeededScriptedModel } from './helpers/scripted-model'


interface IdRow {
  id: string
  provider?: string
}

const INTERRUPT = {
  id: 'intr-auth-1',
  value: {
    type: 'auth_required',
    reason: 'auth_needed',
    attempt: 1,
    allowed_decisions: ['respond'],
    items: [
      {
        resource_type: 'mcp_server',
        resource_name: 'Slack',
        tool_names: ['post_message'],
        fixable_by: 'me',
        connect: { kind: 'binding' },
        connection: {
          version: 1,
          reason: 'missing',
          phase: 'in_run',
          required: true,
          resource: { type: 'mcp_server', id: SERVER_ID, name: 'Slack' },
          tool_names: ['post_message'],
          fixable_by: 'me',
          connect: {
            kind: 'binding',
            credential_id: null,
            // In-run items carry no definition; the card takes it from the readiness row.
            definition_key: null,
            scope: null,
            owner_notified: false,
            owner_has_credential: false,
          },
        },
      },
    ],
  },
}

test.describe('Auth card → connect → continue (E2E #5)', () => {
  test('connects from the auth card and resumes the paused run with retry', async ({
    page,
    request,
  }) => {
    const csrf = await loginApi(request)
    const models = (await apiGetJson(request, `${API_BASE}/api/models`)) as IdRow[]
    const model = models.find(isSeededScriptedModel)
    if (!model) throw new Error('Scripted model is not seeded')
    const agent = (await apiPostJson(request, `${API_BASE}/api/agents`, csrf, {
      name: `E2E 인증 카드 ${Date.now()}`,
      model_id: model.id,
      system_prompt: 'Post to Slack.',
    })) as IdRow
    const conversation = (await apiPostJson(
      request,
      `${API_BASE}/api/agents/${agent.id}/conversations`,
      csrf,
      { title: 'auth card' },
    )) as IdRow
    const server = readinessServer()
    try {
      await server.install(page, agent.id)
      const submissions = await installAuthPause(page, conversation.id, INTERRUPT)

      await page.goto(`/agents/${agent.id}/conversations/${conversation.id}`)
      const title = page.getByRole('heading', { name: 'Slack 연결이 필요해요' })
      await expect(title).toBeVisible({ timeout: 20_000 })

      expect(submissions).toHaveLength(0)

      // The card opens the personal connection dialog for this server id directly.
      await page.getByRole('button', { name: 'Slack 연결하기' }).click()
      await expect(page.getByText('연결 대화상자에서 연결을 마쳐 주세요.')).toBeVisible()
      await page.getByRole('dialog').getByRole('button', { name: '내 Slack 연결' }).click()
      await expect(page.getByText('연결했어요')).toBeVisible()

      await expect.poll(() => submissions.length).toBe(1)
      await expect(title).toHaveCount(0)
      expect(submissions).toHaveLength(1)
      expect(server.state.bindCalls).toBe(1)
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${agent.id}`, csrf)
    }
  })
})
