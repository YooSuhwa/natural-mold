import { apiJson, isRecord, test, expect } from './fixtures'
import { mockOwnerResourcePermissions } from './helpers/resource-permissions-mock'

test.describe('Skills page', () => {
  test.beforeEach(async ({ page }) => {
    await mockOwnerResourcePermissions(page)
  })

  test('user can create a text skill, open its source, and return to the table', async ({
    page,
    errors,
  }) => {
    const name = 'greeting-snippet-' + Date.now()
    const content = `---\nname: ${name}\ndescription: Write a greeting\n---\n# Hello\nThis is a snippet.`
    await page.goto('/skills')
    await page
      .getByRole('button', { name: /패키지 업로드|첫 스킬 만들기|새 스킬/ })
      .first()
      .click()

    await page.getByRole('tab', { name: '텍스트' }).click()
    await page.getByLabel(/이름/).fill(name)
    await page.getByLabel(/내용 \(마크다운\)/).fill(content)

    const submitted = page.waitForResponse(
      (r) => r.url().endsWith('/api/skill-intakes/text') && r.request().method() === 'POST',
    )
    await page
      .getByRole('tabpanel', { name: '텍스트' })
      .getByRole('button', { name: '검사 시작', exact: true })
      .click()
    const intake = await apiJson(await submitted, 'Submit text skill')
    if (!isRecord(intake)) throw new Error('Missing text intake')
    const section = page
      .locator('section')
      .filter({ has: page.getByText(name, { exact: true }) })
      .last()
    await expect(section.getByRole('status')).toContainText('검사 완료', { timeout: 30000 })
    const save = section.getByRole('button', { name: /^(이 버전 설치|확인 후 설치)$/ })
    await expect(save).toBeVisible()
    if (await section.getByRole('checkbox').count()) await section.getByRole('checkbox').check()
    const committed = page.waitForResponse(
      (r) =>
        r.url().endsWith('/api/skill-intakes/' + intake.id + '/commit') &&
        r.request().method() === 'POST',
    )
    await save.click()
    const result = await apiJson(await committed, 'Save text skill')
    if (!isRecord(result) || typeof result.skill_id !== 'string')
      throw new Error('Missing saved skill')
    await page
      .getByRole('row')
      .filter({ hasText: name })
      .getByRole('link', { name, exact: true })
      .click()
    await expect(page).toHaveURL(new RegExp('/skills/' + result.skill_id + '/source$'))
    await expect(page.getByTestId('studio-context-bar')).toContainText(name)
    await expect(page.getByRole('textbox', { name: '스킬 내용', exact: true })).toHaveValue(content)

    await page.getByRole('tab', { name: '목록', exact: true }).click()
    await expect(page).toHaveURL(/\/skills$/)
    await expect(page.getByRole('row').filter({ hasText: name })).toBeVisible()
    expect(errors.console).toEqual([])
    expect(errors.page).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('user can bulk-delete selected skills from the table', async ({ page }) => {
    const now = new Date().toISOString()
    function makeSkill(id: string, name: string, usedByCount: number) {
      return {
        id,
        name,
        slug: id,
        description: null,
        kind: 'text',
        version: null,
        storage_path: null,
        content_hash: 'abc',
        size_bytes: 10,
        used_by_count: usedByCount,
        package_metadata: null,
        health: null,
        latest_evaluation_summary: null,
        last_modified_at: now,
        created_at: now,
        updated_at: now,
      }
    }
    let skills = [
      makeSkill('skill-a', 'Bulk Target A', 1),
      makeSkill('skill-b', 'Bulk Target B', 0),
    ]
    const deleted: string[] = []

    await page.route(/\/api\/skills(\?.*)?$/, (route) => route.fulfill({ json: skills }))
    await page.route(/\/api\/skills\/skill-[ab]$/, (route) => {
      const id = new URL(route.request().url()).pathname.split('/').at(-1) ?? ''
      if (route.request().method() === 'DELETE') {
        deleted.push(id)
        skills = skills.filter((skill) => skill.id !== id)
        return route.fulfill({ status: 204, body: '' })
      }
      const match = skills.find((skill) => skill.id === id)
      return match
        ? route.fulfill({ json: match })
        : route.fulfill({ status: 404, json: { detail: 'not found' } })
    })

    await page.goto('/skills')
    await expect(page.getByText('Bulk Target A')).toBeVisible()

    for (const name of ['Bulk Target A', 'Bulk Target B']) {
      await page
        .getByRole('row')
        .filter({ hasText: name })
        .getByRole('checkbox', { name: `${name} 선택`, exact: true })
        .check()
    }
    await expect(page).toHaveURL(/\/skills$/)
    await expect(page.getByTestId('skill-bulk-bar')).toContainText('2개 선택됨')
    await page.getByTestId('skill-bulk-bar').getByRole('button', { name: '삭제' }).click()

    const dialog = page.getByRole('alertdialog')
    await expect(dialog).toContainText('스킬 2개 삭제')
    await expect(dialog).toContainText('Bulk Target A')
    await expect(dialog).toContainText('연결된 에이전트 1개')
    await dialog.getByRole('button', { name: '삭제' }).click()

    await expect.poll(() => deleted.length, { timeout: 15_000 }).toBe(2)
    await expect(page.getByText('스킬 2개를 삭제했습니다')).toBeVisible()
    await expect(page.getByText('Bulk Target A')).toBeHidden()
    await expect(page.getByTestId('skill-bulk-bar')).toBeHidden()
  })
})
