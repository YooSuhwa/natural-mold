import { API_BASE, apiDeleteOk, apiGetJson, apiPostJson, isRecord, loginApi, test } from '../fixtures'
import { capture, DESKTOP_VIEWPORT, settle } from './_capture-helpers'
import { expect, type APIRequestContext, type Page } from '@playwright/test'
import type { CsrfHeaders } from '../fixtures'


const WAVE = 'skill-studio-phase3'

const SKILL_SLUG = 'phase3-meeting-actions'
const SKILL_BODY_V1 =
  '---\nname: phase3-meeting-actions\ndescription: "Use when extracting action items from meeting notes."\n---\n\n회의록에서 액션 아이템을 추출해 표로 정리한다.\n'
const SKILL_BODY_V2 = `${SKILL_BODY_V1}마감일이 없으면 "미정"으로 표기한다.\n`

async function shot(page: Page, file: string): Promise<void> {
  await settle(page)
  await capture(page, WAVE, file)
}

async function createEvaluationRunAndWait(
  request: APIRequestContext,
  csrfHeaders: CsrfHeaders,
  skillId: string,
  setId: string,
): Promise<void> {
  const run = await apiPostJson(
    request,
    `${API_BASE}/api/skills/${skillId}/evaluations/${setId}/runs`,
    csrfHeaders,
    {},
  )
  if (!isRecord(run) || typeof run.id !== 'string') {
    throw new Error('evaluation run create failed')
  }
  await expect
    .poll(
      async () => {
        const runs = (await apiGetJson(
          request,
          `${API_BASE}/api/skills/${skillId}/evaluations/${setId}/runs`,
        )) as Array<Record<string, unknown>>
        const row = runs.find((item) => item.id === run.id)
        return typeof row?.status === 'string' ? row.status : 'missing'
      },
      { timeout: 120_000, intervals: [1_000] },
    )
    .toBe('completed')
}

test.describe('Skill studio phase 3 captures', () => {
  test.skip(process.env.E2E_CAPTURE_TOUR !== '1', 'Set E2E_CAPTURE_TOUR=1 to run the capture tour')

  test.beforeEach(async ({ page }) => {
    await page.setViewportSize(DESKTOP_VIEWPORT)
  })

  test('measured evaluation metrics verification tour', async ({ page, request }) => {
    test.setTimeout(480_000)
    const csrfHeaders = await loginApi(request)
    const skillIds: string[] = []

    const existingSkills = (await apiGetJson(request, `${API_BASE}/api/skills`)) as Array<
      Record<string, unknown>
    >
    for (const stale of existingSkills.filter((s) => s.slug === SKILL_SLUG)) {
      await apiDeleteOk(request, `${API_BASE}/api/skills/${stale.id}`, csrfHeaders)
    }

    try {
      const created = await apiPostJson(request, `${API_BASE}/api/skills`, csrfHeaders, {
        name: 'Phase3 회의록 액션',
        slug: SKILL_SLUG,
        description: '회의록에서 담당자와 마감일을 정리합니다.',
        content: SKILL_BODY_V1,
        version: '1.0.0',
      })
      if (!isRecord(created) || typeof created.id !== 'string') throw new Error('seed failed')
      const skillId = created.id
      skillIds.push(skillId)

      const evalSet = await apiPostJson(
        request,
        `${API_BASE}/api/skills/${skillId}/evaluations`,
        csrfHeaders,
        {
          name: '실측 A/B 스모크',
          description: '스킬 유/무 실측 비교',
          evals: [
            { input: '회의록에서 담당자와 마감일을 뽑아줘', expected: '담당자/마감일 표' },
            { input: '이번 주 액션 아이템을 정리해줘', expected: '액션 아이템 표' },
          ],
        },
      )
      if (!isRecord(evalSet) || typeof evalSet.id !== 'string') throw new Error('set seed failed')
      const setId = evalSet.id

      await createEvaluationRunAndWait(request, csrfHeaders, skillId, setId)

      const contentUpdated = await request.put(`${API_BASE}/api/skills/${skillId}/content`, {
        headers: csrfHeaders,
        data: { content: SKILL_BODY_V2 },
      })
      expect(contentUpdated.ok()).toBeTruthy()
      const versionBumped = await request.patch(`${API_BASE}/api/skills/${skillId}`, {
        headers: csrfHeaders,
        data: { version: '1.1.0' },
      })
      expect(versionBumped.ok()).toBeTruthy()
      await createEvaluationRunAndWait(request, csrfHeaders, skillId, setId)

      await page.goto(`/skills/${skillId}/evaluation`, {
        waitUntil: 'domcontentloaded',
        timeout: 90_000,
      })
      const usageCard = page.getByTestId('skill-usage-summary-card')
      await expect(usageCard).toBeVisible({ timeout: 30_000 })
      await expect(usageCard).toContainText('평가 실행', { timeout: 15_000 })
      await expect(usageCard).toContainText('2')
      await expect(page.getByTestId('skill-feedback-card')).toBeVisible()
      await shot(page, '01-evaluation-overview.png')

      const versionPanel = page.getByTestId('skill-version-pass-rate-panel')
      await expect(versionPanel).toContainText('1.0.0', { timeout: 15_000 })
      await expect(versionPanel).toContainText('1.1.0')
      await expect(versionPanel.getByTestId('skill-metric-bar')).toHaveCount(2)
      await shot(page, '02-version-pass-rates.png')

      const benchmark = page.getByTestId('skill-benchmark-panel')
      await expect(benchmark.getByTestId('benchmark-measured')).toBeVisible({ timeout: 15_000 })
      await expect(benchmark).toContainText('스킬 사용')
      await expect(benchmark).toContainText('스킬 없이')
      await expect(benchmark).toContainText('통과율 차이')
      await shot(page, '03-ab-benchmark.png')

      const usageLine = page.getByTestId('run-usage-line')
      await expect(usageLine).toContainText('모델 콜', { timeout: 15_000 })
      await expect(usageLine).toContainText('토큰')
      await shot(page, '04-run-measured-usage.png')

      const disagree = page.getByTestId('case-feedback-disagree-0')
      await disagree.scrollIntoViewIfNeeded()
      await disagree.click()
      await expect
        .poll(
          async () => {
            const runs = (await apiGetJson(
              request,
              `${API_BASE}/api/skills/${skillId}/evaluations/${setId}/runs`,
            )) as Array<Record<string, unknown>>
            const latest = runs.find((row) => row.status === 'completed')
            if (!latest) return []
            const rows = (await apiGetJson(
              request,
              `${API_BASE}/api/skills/${skillId}/evaluations/${setId}/runs/${latest.id}/case-feedback`,
            )) as Array<Record<string, unknown>>
            return rows.map((row) => `${row.case_index}:${row.verdict}`)
          },
          { timeout: 20_000 },
        )
        .toContain('0:disagree')
      await shot(page, '05-case-feedback.png')

      const upButton = page.getByTestId('skill-feedback-up')
      await upButton.scrollIntoViewIfNeeded()
      await upButton.click()
      await expect(upButton).toContainText('1', { timeout: 15_000 })
      await shot(page, '06-skill-feedback.png')

      await page
        .getByRole('button', { name: /다시 실행/ })
        .first()
        .click()
      await expect(page.getByTestId('estimate-cost')).toBeVisible({ timeout: 20_000 })
      await shot(page, '07-estimate-dialog.png')
      await page.keyboard.press('Escape')

      await page.getByTestId('studio-tab-versions').click()
      await page.waitForURL(new RegExp(`/skills/${skillId}/versions`), { timeout: 30_000 })
      await expect(page.getByTestId('revision-pass-rate').first()).toBeVisible({
        timeout: 20_000,
      })
      await shot(page, '08-history-pass-rate-badges.png')
    } finally {
      for (const id of skillIds) {
        await apiDeleteOk(request, `${API_BASE}/api/skills/${id}`, csrfHeaders)
      }
    }
  })
})
