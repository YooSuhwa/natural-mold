import { API_BASE, apiPostJson, expect, isRecord, test } from './fixtures'
import { text as streamText } from 'node:stream/consumers'
import { expectPlainScriptedReply, sendMessageForRun, setupLangGraphV3Agent, waitForRunStatus } from './langgraph-v3-helpers'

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
    if (!isRecord(convo) || typeof convo.id !== 'string')
      throw new Error('conversation create failed')
    const conversationId = convo.id

    await page.goto(`/agents/${agentId}/conversations/${conversationId}`, {
      waitUntil: 'domcontentloaded',
      timeout: 180_000,
    })
    await page
      .locator('textarea[data-moldy-composer-input="true"]')
      .last()
      .waitFor({ state: 'visible', timeout: 90_000 })

    const prompts = ['E2E 회의 내용을 정리해줘', 'E2E 회의 안건도 알려줘']
    for (const text of prompts) {
      const runId = await sendMessageForRun(page, conversationId, text)
      await waitForRunStatus(request, conversationId, runId, 'completed')
      await expectPlainScriptedReply(page, request, conversationId, runId)
    }

    const row = page.locator(
      `[data-chat-session-href="/agents/${agentId}/conversations/${conversationId}"]`,
    )
    await row.getByRole('button', { name: '대화 메뉴' }).click()
    await page.getByRole('menuitem', { name: '내보내기' }).click()
    const downloadPromise = page.waitForEvent('download')
    await page.getByRole('button', { name: 'Markdown (.md)' }).click()
    const download = await downloadPromise
    expect(download.suggestedFilename()).toMatch(/^conversation-.*\.md$/)

    const markdown = await streamText(await download.createReadStream())
    for (const prompt of prompts) expect(markdown).toContain(prompt)
    expect(markdown.match(/E2E scripted document model is ready\./g)).toHaveLength(2)

    await page.locator('textarea[data-moldy-composer-input="true"]').last().click()
    await page.keyboard.press('ControlOrMeta+f')
    const overlay = page.getByRole('search')
    await expect(overlay).toBeVisible({ timeout: 10_000 })
    await overlay.getByRole('textbox').fill('회의')
    await expect(overlay.getByText('1/2', { exact: true })).toBeVisible({ timeout: 10_000 })
  })
})
