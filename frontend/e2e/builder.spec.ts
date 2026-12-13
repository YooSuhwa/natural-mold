import { userMessageBubble } from './message-bubble'
import { test, expect } from './fixtures'

test.describe('Conversational builder', () => {
  test.skip(
    process.env.PW_SKIP_BACKEND === '1',
    'Requires the FastAPI backend and a real System LLM',
  )

  test('starts a session and runs the build pipeline from an initial message', async ({ page }) => {
    test.setTimeout(90_000)
    const prompt = 'Create an agent named GreetBot that greets users warmly.'
    await page.goto(`/agents/new/conversational?initialMessage=${encodeURIComponent(prompt)}`)

    await expect(page).toHaveURL(/[?&]sessionId=[\da-f-]+/i, { timeout: 30_000 })

    await expect(userMessageBubble(page, prompt).first()).toBeVisible()

    const progress = page.locator('details[data-builder-progress]')
    await expect(progress).toHaveCount(1, { timeout: 60_000 })
    await progress.locator('summary').click()
    const list = progress.getByRole('list', { name: '진행 상황' })
    await expect(list.getByRole('listitem')).toHaveCount(8)
    await expect(list.getByText('프로젝트 초기화', { exact: true })).toBeVisible()
  })
})
