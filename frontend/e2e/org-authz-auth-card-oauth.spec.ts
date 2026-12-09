import { API_BASE, apiDeleteOk, apiGetJson, apiPostJson, expect, loginApi, test } from './fixtures'
import { installAuthPause } from './helpers/ag-ui-auth-card'
import { isSeededScriptedModel } from './helpers/scripted-model'


interface IdRow {
  id: string
  provider?: string
}

const CREDENTIAL_ID = '33333333-3333-4333-8333-333333333333'
const INTERRUPT = {
  id: 'intr-auth-oauth',
  value: {
    type: 'auth_required',
    reason: 'expired',
    attempt: 2,
    allowed_decisions: ['respond'],
    items: [
      {
        resource_type: 'mcp_server',
        resource_name: 'Slack',
        tool_names: ['post_message'],
        credential_id: CREDENTIAL_ID,
        fixable_by: 'me',
        connect: { kind: 'oauth' },
      },
    ],
  },
}

test.describe('Auth card → OAuth popup → retry (G-05)', () => {
  test.skip(process.env.E2E_ORG_AUTHZ !== '1', 'Requires E2E_ORG_AUTHZ=1 in the scripted-full lane')

  test('restores the card after reload and retries once OAuth completes', async ({
    page,
    request,
  }) => {
    const csrf = await loginApi(request)
    const models = (await apiGetJson(request, `${API_BASE}/api/models`)) as IdRow[]
    const model = models.find(isSeededScriptedModel)
    if (!model) throw new Error('Scripted model is not seeded')
    const agent = (await apiPostJson(request, `${API_BASE}/api/agents`, csrf, {
      name: `E2E OAuth 카드 ${Date.now()}`,
      model_id: model.id,
      system_prompt: 'Post to Slack.',
    })) as IdRow
    const conversation = (await apiPostJson(
      request,
      `${API_BASE}/api/agents/${agent.id}/conversations`,
      csrf,
      { title: 'oauth card' },
    )) as IdRow
    try {
      const submissions = await installAuthPause(page, conversation.id, INTERRUPT)
      await page.route(`**/api/oauth2-credential/auth/${CREDENTIAL_ID}`, (route) =>
        route.fulfill({
          json: { authorization_url: 'https://oauth.example.test/authorize', state: 's' },
        }),
      )
      await page.route('https://oauth.example.test/**', (route) =>
        route.fulfill({ contentType: 'text/html', body: '<p>provider</p>' }),
      )

      const url = `/agents/${agent.id}/conversations/${conversation.id}`
      await page.goto(url)
      await expect(page.getByText('연결이 필요합니다')).toBeVisible({ timeout: 20_000 })
      await page.reload()
      await expect(page.getByText('연결이 필요합니다')).toBeVisible({ timeout: 20_000 })
      await expect(page.getByText('아직 연결되지 않았어요', { exact: false })).toBeVisible()

      expect(submissions).toHaveLength(0)

      const popupPromise = page.waitForEvent('popup')
      await page.getByRole('button', { name: 'Slack 연결하기' }).click()
      const popup = await popupPromise
      await expect(page.getByText('팝업에서 연결을 마치면 다시 시도해요')).toBeVisible()

      await page.evaluate((credentialId) => {
        window.postMessage({ type: 'moldy.oauth.completed', credentialId }, window.location.origin)
      }, CREDENTIAL_ID)
      await popup.close()
      await expect.poll(() => submissions.length).toBe(1)
      await expect(page.getByText('연결이 필요합니다')).toHaveCount(0)
      expect(submissions).toHaveLength(1)
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${agent.id}`, csrf)
    }
  })
})
