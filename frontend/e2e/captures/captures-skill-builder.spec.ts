import { test, expect, loginApi } from '../fixtures'
import { capture, DESKTOP_VIEWPORT, settle, warmUpChatRoute } from './_capture-helpers'


const WAVE = 'skill-builder-chat'

test.describe('스킬 빌더 챗 — 전 화면 캡처 투어', () => {
  test.skip(process.env.E2E_CAPTURE_TOUR !== '1', 'Set E2E_CAPTURE_TOUR=1 to run the capture tour')
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(300_000)
    await warmUpChatRoute(browser)
  })

  test('진입 → 편집 → 검증 → 동의 → finalize → 개선 전체 투어', async ({ page, request }) => {
    test.setTimeout(600_000)
    await page.setViewportSize(DESKTOP_VIEWPORT)
    await loginApi(request)

    const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()

    const sendMessage = async (text: string) => {
      await composer.fill(text)
      await composer.press('Enter')
      await expect(composer).toHaveValue('', { timeout: 10_000 })
    }
    const approve = async () => {
      await page.getByTestId('approval-approve-button').last().click()
      await expect(
        page.getByText('승인 응답을 전송하지 못했습니다. 다시 시도하세요.'),
      ).toHaveCount(0)
    }

    await page.goto('/skills', { waitUntil: 'domcontentloaded', timeout: 120_000 })
    await expect(page.getByRole('button', { name: '대화로 만들기' }).first()).toBeVisible({
      timeout: 60_000,
    })
    await settle(page)
    await capture(page, WAVE, '01-skills-entry.png')

    await page.getByRole('button', { name: '대화로 만들기' }).first().click()
    const requestBox = page.locator('#skill-chat-request')
    await expect(requestBox).toBeVisible({ timeout: 15_000 })
    await requestBox.fill('회의록에서 담당자, 할 일, 마감일을 표로 정리하는 스킬을 만들어줘')
    await settle(page, 300)
    await capture(page, WAVE, '02-create-dialog-chat.png')

    await page.getByRole('button', { name: '대화 시작' }).click()
    await page.waitForURL(/\/skills\/builder\/[0-9a-f-]{36}/, { timeout: 120_000 })
    const sessionId = new URL(page.url()).pathname.split('/').pop() as string
    await expect(page.getByTestId('skill-builder-rail')).toBeVisible({ timeout: 60_000 })
    await expect(composer).toBeVisible({ timeout: 60_000 })
    await expect(page.getByText('E2E scripted document model is ready.').last()).toBeVisible({
      timeout: 60_000,
    })
    await settle(page)
    await capture(page, WAVE, '03-builder-entry.png')

    await page.getByTestId('builder-try-hint').click()
    await expect(composer).not.toHaveValue('')
    await settle(page, 300)
    await capture(page, WAVE, '03b-try-hint-prefill.png')

    await sendMessage(`E2E_SKILL_BUILDER_WRITE /skill-drafts/${sessionId}`)
    await expect(page.getByText('드래프트 파일을 작성했습니다').last()).toBeVisible({
      timeout: 45_000,
    })
    await settle(page)
    await capture(page, WAVE, '04-draft-written.png')

    await sendMessage('E2E_SKILL_BUILDER_VALIDATE')
    await expect(page.getByText('드래프트 검증을 실행했습니다').last()).toBeVisible({
      timeout: 45_000,
    })
    const rail = page.getByTestId('skill-builder-rail')
    await expect(rail.getByTestId('builder-draft-files')).toBeVisible({ timeout: 30_000 })
    await expect(rail.getByTestId('builder-status-rows')).toBeVisible({ timeout: 15_000 })
    await expect(rail.getByTestId('builder-runtime-chips')).toBeVisible({ timeout: 15_000 })
    await settle(page)
    await capture(page, WAVE, '05-validate-rail.png')

    await page.getByTestId('builder-open-source').click()
    await expect(rail.getByTestId('builder-source-pane')).toBeVisible({ timeout: 15_000 })
    await expect(rail.getByTestId('builder-source-viewer')).toContainText('e2e-notes', {
      timeout: 30_000,
    })
    await settle(page)
    await capture(page, WAVE, '05b-source-pane.png')
    await page.getByTestId('builder-open-source').click()
    await expect(rail.getByTestId('builder-status-rows')).toBeVisible({ timeout: 15_000 })

    await sendMessage('E2E_SKILL_BUILDER_TEST run=1')
    await expect(page.getByText('승인이 필요합니다').last()).toBeVisible({ timeout: 45_000 })
    const consent = page.getByTestId('approval-session-consent').last()
    await expect(consent).toBeVisible()
    await consent.check()
    await settle(page, 300)
    await capture(page, WAVE, '06-test-approval-consent.png')

    await approve()
    await expect(page.getByText('드래프트 시험 실행이 끝났습니다').last()).toBeVisible({
      timeout: 60_000,
    })
    await settle(page)
    await capture(page, WAVE, '07-test-executed.png')

    await sendMessage('E2E_SKILL_BUILDER_RETEST run=2')
    await expect(page.getByText('드래프트 시험 실행이 끝났습니다').nth(1)).toBeVisible({
      timeout: 60_000,
    })
    await expect(page.getByText('승인이 필요합니다')).toHaveCount(0)
    await settle(page)
    await capture(page, WAVE, '08-retest-no-card.png')

    await sendMessage('E2E_SKILL_BUILDER_FINALIZE')
    await expect(page.getByText('finalize_skill').last()).toBeVisible({ timeout: 45_000 })
    await expect(page.getByTestId('approval-session-consent')).toHaveCount(0)
    await settle(page, 300)
    await capture(page, WAVE, '09-finalize-card.png')

    await approve()
    await expect(page.getByText('스킬을 저장했습니다').last()).toBeVisible({ timeout: 60_000 })
    await expect(page.getByTestId('builder-completed-banner')).toBeVisible({ timeout: 30_000 })
    await settle(page)
    await capture(page, WAVE, '10-finalized-completed.png')

    await page.reload({ waitUntil: 'domcontentloaded' })
    await expect(page.getByTestId('skill-builder-rail')).toBeVisible({ timeout: 60_000 })
    await expect(page.getByTestId('builder-draft-files')).toBeVisible({ timeout: 30_000 })
    await expect(page.getByTestId('builder-completed-banner')).toBeVisible({ timeout: 30_000 })
    await settle(page)
    await capture(page, WAVE, '11-reload-replay.png')

    await page.getByRole('link', { name: '스킬 열기' }).click()
    await page.waitForURL(/\/skills\/[^/]+\/source/, { timeout: 60_000 })
    await expect(page.getByRole('button', { name: '대화로 개선' })).toBeVisible({
      timeout: 30_000,
    })
    await settle(page)
    await capture(page, WAVE, '12-created-skill-detail.png')

    await page.getByRole('button', { name: '대화로 개선' }).click()
    await page.waitForURL(/\/skills\/builder\/[0-9a-f-]{36}/, { timeout: 120_000 })
    await expect(page.getByTestId('skill-builder-rail')).toBeVisible({ timeout: 60_000 })
    await expect(page.getByText('개선', { exact: true }).first()).toBeVisible({ timeout: 15_000 })
    await expect(page.getByText('E2E scripted document model is ready.').last()).toBeVisible({
      timeout: 60_000,
    })
    await settle(page)
    await capture(page, WAVE, '13-improve-entry.png')

    await sendMessage('E2E_SKILL_BUILDER_VALIDATE')
    await expect(page.getByText('드래프트 검증을 실행했습니다').last()).toBeVisible({
      timeout: 45_000,
    })
    await expect(
      page.getByTestId('skill-builder-rail').getByTestId('builder-draft-files'),
    ).toBeVisible({ timeout: 30_000 })
    await settle(page)
    await capture(page, WAVE, '14-improve-seeded-rail.png')

    await page.goto('/skills/builder/00000000-0000-4000-8000-000000000000', {
      waitUntil: 'domcontentloaded',
    })
    await expect(page.getByText('빌더 세션을 열 수 없습니다')).toBeVisible({ timeout: 30_000 })
    await settle(page)
    await capture(page, WAVE, '15-session-unavailable.png')
  })
})
