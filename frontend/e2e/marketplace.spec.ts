import { z } from 'zod'
import { API_BASE, apiDeleteOk, apiGetJson, apiPostJson, expect, loginApi, test } from './fixtures'
import { registerOrgMember } from './helpers/member-session'

test.describe('Marketplace', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')

  test('browses the catalog and installs a skill into the account', async ({ page, request }) => {
    test.setTimeout(60_000)
    const member = await registerOrgMember(page, request, await loginApi(request))
    const headers = { 'X-CSRF-Token': member.csrf_token }
    const items = z
      .array(z.object({ id: z.string(), slug: z.string() }))
      .parse(
        await apiGetJson(page.request, `${API_BASE}/api/marketplace/items?source_kind=system_seed`),
      )
    const item = items.find((entry) => entry.slug === 'pptx-presentation')
    if (!item) throw new Error('Missing seeded PPTX skill')

    await page.goto('/marketplace')
    const card = page.getByRole('article').filter({
      has: page.locator(`a[href="/marketplace/${item.id}"]`),
    })
    await expect(card.getByText('프레젠테이션 만들기', { exact: true })).toBeVisible()
    await expect(card.getByRole('button', { name: '설치', exact: true })).toBeEnabled()

    const installation = z
      .object({ id: z.string(), installed_skill_id: z.string().min(1) })
      .parse(
        await apiPostJson(
          page.request,
          `${API_BASE}/api/marketplace/items/${item.id}/install`,
          headers,
          {},
        ),
      )
    try {
      await page.reload()
      await page.getByRole('tab', { name: '설치됨', exact: true }).click()
      await expect(card.getByText('프레젠테이션 만들기', { exact: true })).toBeVisible()
      await expect(card.getByRole('link', { name: '열기', exact: true })).toHaveAttribute(
        'href',
        `/skills/${installation.installed_skill_id}/source`,
      )
    } finally {
      await apiDeleteOk(
        page.request,
        `${API_BASE}/api/marketplace/installations/${installation.id}?delete_resource=true`,
        headers,
      )
    }
  })
})
