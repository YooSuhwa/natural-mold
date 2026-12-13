import { test, expect } from './fixtures'

const FAKE_DEFINITIONS = [
  {
    key: 'openai',
    display_name: 'OpenAI',
    icon_id: 'openai',
    documentation_url: null,
    category: 'llm',
    extends: [],
    properties: [
      {
        name: 'api_key',
        display_name: 'API key',
        kind: 'password',
        required: true,
        type_options: { password: true },
        display_options: {},
        options: [],
      },
    ],
    has_test: true,
    has_oauth: false,
  },
]

test.describe('Credentials page', () => {
  test('user can create a credential through the catalog modal', async ({ page }) => {
    let credentials: Array<Record<string, unknown>> = []

    await page.route('**/api/credential-types', (route) =>
      route.fulfill({ json: FAKE_DEFINITIONS }),
    )
    await page.route('**/api/credentials', (route) => {
      if (route.request().method() === 'POST') {
        const body = route.request().postDataJSON() as Record<string, unknown>
        const created = {
          id: 'cred-1',
          user_id: 'user-1',
          definition_key: body.definition_key,
          name: body.name,
          field_keys: ['api_key'],
          is_shared: false,
          status: 'active',
          key_id: 'k1',
          last_used_at: null,
          last_tested_at: null,
          last_test_result: null,
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
        }
        credentials = [created]
        return route.fulfill({ status: 201, json: created })
      }
      return route.fulfill({ json: credentials })
    })

    await page.goto('/credentials')

    const add = page.getByRole('button', { name: '자격증명 추가', exact: true })
    await expect(add).toBeVisible()
    await expect(page.getByRole('button', { name: '새 자격증명', exact: true })).toHaveCount(0)
    await add.click()

    await expect(page.getByText('카탈로그에서 자격증명 종류를 선택하세요.')).toBeVisible()
    await page.getByText('OpenAI').click()

    await expect(page.getByRole('heading', { name: '새 OpenAI 자격증명' })).toBeVisible()
    await page.getByLabel('이름').fill('Prod OpenAI')
    await page.getByLabel(/api key/i).fill('sk-test-1234')

    await page.getByRole('button', { name: '자격증명 저장' }).click()

    await expect(page.getByText('자격증명이 저장되었습니다')).toBeVisible()
    await expect(page.getByText('Prod OpenAI')).toBeVisible()
  })
})
