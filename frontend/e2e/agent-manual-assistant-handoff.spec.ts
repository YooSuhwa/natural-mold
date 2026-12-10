import { z } from 'zod'
import { API_BASE, apiGetJson, expect, loginApi, test } from './fixtures'
import { readAgUiRunInput, waitForAgUiStart } from './helpers/ag-ui-run-receipt'

const responseSchema = z.object({
  agent_id: z.string().uuid(),
  conversation_id: z.string().uuid(),
})

test('recovers a lost manual creation response and sends the first Assistant turn once', async ({
  page,
  request,
}) => {
  test.setTimeout(90_000)
  await loginApi(request)
  const agentName = 'E2E manual creation with lost response'
  const text = 'Help refine the visitor welcome message.'
  const attempts: string[] = []
  const resultIds: string[] = []
  const started: string[] = []
  const oldPaths: string[] = []
  page.on('request', (outgoing) => {
    const input = readAgUiRunInput(outgoing)
    if (input?.messages.length) started.push(input.runId)
    if (/\/assistant\/message(?:\/resume)?$/.test(new URL(outgoing.url()).pathname))
      oldPaths.push(outgoing.url())
  })
  await page.route('**/api/agents/manual-handoff', async (route) => {
    const body = z.object({ client_request_id: z.string().uuid() }).parse(route.request().postDataJSON())
    attempts.push(body.client_request_id)
    const response = await route.fetch()
    expect(response.status()).toBe(201)
    const result = responseSchema.parse(await response.json())
    resultIds.push(result.agent_id)
    if (attempts.length === 1) await route.abort('failed')
    else await route.fulfill({ response })
  })

  await page.goto('/agents/new/manual')
  await page.getByPlaceholder('에이전트 이름').fill(agentName)
  const tab = page.getByRole('tabpanel', { name: 'Fix 에이전트' })
  await tab.locator('textarea[data-moldy-composer-input="true"]').fill(text)
  await tab.getByRole('button', { name: '전송' }).click()
  await expect(page.getByRole('button', { name: '다시 시도', exact: true })).toBeVisible()
  expect(attempts).toHaveLength(1)
  const accepted = await waitForAgUiStart(page, async () => {
    await page.reload()
  })
  await expect(page).toHaveURL(/\/agents\/[\da-f-]+\/settings/)
  await expect(page.getByText(text, { exact: true })).toBeVisible()
  expect(started).toEqual([`assistant-initial:${accepted.conversationId}`])
  await page.reload()
  await expect(page.getByText(text, { exact: true })).toHaveCount(1)
  expect(attempts).toEqual([attempts[0], attempts[0]])
  expect(resultIds).toEqual([resultIds[0], resultIds[0]])
  expect(new URL(page.url()).pathname).toBe(`/agents/${resultIds[0]}/settings`)
  expect(started).toEqual([expect.stringMatching(/^assistant-initial:/)])
  expect(oldPaths).toEqual([])
  const agents = z.array(z.object({ id: z.string(), name: z.string() })).parse(
    await apiGetJson(request, `${API_BASE}/api/agents`),
  )
  expect(agents.filter((agent) => agent.name === agentName)).toEqual([
    { id: resultIds[0], name: agentName },
  ])
})
