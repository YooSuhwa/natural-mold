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

    await expect(page.getByText(/세션 #/)).toBeVisible({ timeout: 30_000 })

    await expect(userMessageBubble(page, prompt).first()).toBeVisible()

    await expect(page.getByText('진행 상황').first()).toBeVisible({ timeout: 60_000 })
    await expect(page.getByText('프로젝트 초기화').first()).toBeVisible()
  })
})
