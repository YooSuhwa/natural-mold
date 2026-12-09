import { API_BASE, apiDeleteOk, apiGetJson, apiPostJson, expect, loginApi, test } from './fixtures'
import { readinessServer } from './helpers/readiness-server'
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
    reason: 'expired',
    attempt: 1,
    allowed_decisions: ['respond'],
    items: [
      {
        resource_type: 'mcp_server',
        resource_name: 'Slack',
        tool_names: ['post_message'],
        fixable_by: 'me',
        connect: { kind: 'binding' },
      },
    ],
  },
}

test.describe('Auth card → connect → continue (E2E #5)', () => {
  test.skip(process.env.E2E_ORG_AUTHZ !== '1', 'Requires E2E_ORG_AUTHZ=1 in the scripted-full lane')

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
      await expect(page.getByText('연결이 필요합니다')).toBeVisible({ timeout: 20_000 })
      await expect(page.getByText('Slack', { exact: true }).first()).toBeVisible()

      expect(submissions).toHaveLength(0)

      await page.getByRole('button', { name: '연결하기', exact: true }).first().click()
      const panel = page.getByRole('dialog')
      await panel.getByRole('button', { name: '연결하기' }).click()
      await page.getByRole('button', { name: '내 Slack 연결' }).click()
      await expect(page.getByText('연결했어요')).toBeVisible()

      await expect.poll(() => submissions.length).toBe(1)
      await expect(page.getByText('연결이 필요합니다')).toHaveCount(0)
      expect(submissions).toHaveLength(1)
      expect(server.state.bindCalls).toBe(1)
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${agent.id}`, csrf)
    }
  })
})
