import { API_BASE, apiDeleteOk, apiGetJson, apiPostJson, expect, loginApi, test } from './fixtures'
import { installAuthPause } from './helpers/ag-ui-auth-card'
import { isSeededScriptedModel } from './helpers/scripted-model'


interface IdRow {
  id: string
  provider?: string
}

const CREDENTIAL_ID = '33333333-3333-4333-8333-333333333333'
const SERVER_ID = '33333333-3333-4333-8333-3333333333d1'
const SCOPE = 'chat:write'
const INTERRUPT = {
  id: 'intr-auth-oauth',
  value: {
    type: 'auth_required',
    reason: 'scope_upgrade',
    attempt: 2,
    allowed_decisions: ['respond'],
    items: [
      {
        resource_type: 'mcp_server',
        resource_name: 'Slack',
        tool_names: ['post_message'],
        credential_id: CREDENTIAL_ID,
        fixable_by: 'me',
        connect: { kind: 'oauth', scope: SCOPE },
        connection: {
          version: 1,
          reason: 'scope_upgrade',
          phase: 'in_run',
          required: true,
          resource: { type: 'mcp_server', id: SERVER_ID, name: 'Slack' },
          tool_names: ['post_message'],
          fixable_by: 'me',
          connect: {
            kind: 'oauth',
            credential_id: CREDENTIAL_ID,
            definition_key: null,
            scope: SCOPE,
            owner_notified: false,
            owner_has_credential: false,
          },
        },
      },
    ],
  },
}

test.describe('Auth card → OAuth popup → retry (G-05, 1-A12, 1-A26)', () => {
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
      const starts: unknown[] = []
      await page.route(`**/api/oauth2-credential/auth/${CREDENTIAL_ID}`, (route) => {
        starts.push(route.request().postDataJSON())
        return route.fulfill({
          json: { authorization_url: 'https://oauth.example.test/authorize', state: 's' },
        })
      })
      await page.route('https://oauth.example.test/**', (route) =>
        route.fulfill({ contentType: 'text/html', body: '<p>provider</p>' }),
      )

      const url = `/agents/${agent.id}/conversations/${conversation.id}`
      const title = page.getByRole('heading', { name: 'Slack 권한을 더 허용해 주세요' })
      await page.goto(url)
      await expect(title).toBeVisible({ timeout: 20_000 })
      // 1-A26: the reloaded card keeps connection and connect.scope.
      await page.reload()
      await expect(title).toBeVisible({ timeout: 20_000 })
      await expect(page.getByText('아직 연결되지 않았어요', { exact: false })).toBeVisible()

      expect(submissions).toHaveLength(0)

      const popupPromise = page.waitForEvent('popup')
      await page.getByRole('button', { name: '권한 허용하기' }).click()
      const popup = await popupPromise
      await expect(page.getByText('열린 창에서 연결을 마쳐 주세요.')).toBeVisible()
      // 1-A12: the widened scope reaches the OAuth start body.
      expect(starts).toEqual([{ scope: SCOPE }])

      await page.evaluate((credentialId) => {
        window.postMessage({ type: 'moldy.oauth.completed', credentialId }, window.location.origin)
      }, CREDENTIAL_ID)
      await popup.close()
      await expect.poll(() => submissions.length).toBe(1)
      await expect(title).toHaveCount(0)
      expect(submissions).toHaveLength(1)
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${agent.id}`, csrf)
    }
  })
})
