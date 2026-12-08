import { API_BASE, apiPostJson, expect, isRecord, test } from './fixtures'
import { sendMessage, setupLangGraphV3Agent } from './langgraph-v3-helpers'

test.describe('Chat export + in-conversation search (G5/G6)', () => {
  test('export downloads a markdown file and search finds a match', async ({ page, request }) => {
    test.setTimeout(180_000)
    const setup = await setupLangGraphV3Agent(request)
    const { parentAgentId: agentId, csrfHeaders } = setup

    const convo = await apiPostJson(
      request,
      `${API_BASE}/api/agents/${agentId}/conversations`,
      csrfHeaders,
      { title: 'export-search' },
    )
    if (!isRecord(convo) || typeof convo.id !== 'string') throw new Error('conversation create failed')
    const conversationId = convo.id

    await page.goto(`/agents/${agentId}/conversations/${conversationId}`, {
      waitUntil: 'domcontentloaded',
      timeout: 180_000,
    })
    await page
      .locator('textarea[data-moldy-composer-input="true"]')
      .last()
      .waitFor({ state: 'visible', timeout: 90_000 })

    for (const text of ['E2E 회의 내용을 정리해줘', 'E2E 회의 안건도 알려줘']) {
      await sendMessage(page, text)
      const stop = page.locator('[data-moldy-stop-button="true"]:visible').last()
      await stop.waitFor({ state: 'visible', timeout: 10_000 }).catch(() => {})
      await stop.waitFor({ state: 'hidden', timeout: 90_000 }).catch(() => {})
    }

    await page.getByRole('button', { name: '대화 메뉴' }).first().click()
    await page.getByRole('menuitem', { name: '내보내기' }).click()
    const downloadPromise = page.waitForEvent('download')
    await page.getByRole('button', { name: 'Markdown (.md)' }).click()
    const download = await downloadPromise
    expect(download.suggestedFilename()).toMatch(/^conversation-.*\.md$/)

    await page.locator('textarea[data-moldy-composer-input="true"]').last().click()
    await page.keyboard.press('ControlOrMeta+f')
    const overlay = page.getByRole('search')
    await expect(overlay).toBeVisible({ timeout: 10_000 })
    await overlay.getByRole('textbox').fill('E2E')
    await expect(overlay.getByText(/^\d+\/[2-9]\d*$/)).toBeVisible({ timeout: 10_000 })
  })
})
