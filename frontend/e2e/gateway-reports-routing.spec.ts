import { z } from 'zod'
import ko from '../messages/ko.json'
import { API_BASE, apiGetJson } from './fixtures'
import { expect, test } from './helpers/gateway-reports'
import {
  expectSavedScriptedReply,
  sendMessageForRun,
  waitForRunStatus,
} from './langgraph-v3-helpers'
import { userMessageBubble } from './message-bubble'

const tools = z.object({
  items: z.array(
    z.object({
      resource_key: z.string().nullable(),
      name: z.string(),
      success: z.number(),
      refused: z.number(),
      unknown: z.number(),
    }),
  ),
})

const searchName = 'tavily_search'
const searchKey = 'builtin:' + searchName
const search = (data: unknown) =>
  tools.parse(data).items.find((row) => row.resource_key === searchKey)

test('모델 오류 뒤 같은 대화에서 검색을 마치고 저장된 답변과 조직 도구 사용량을 확인한다', async ({
  page,
  request,
  reports,
}) => {
  test.setTimeout(150_000)
  const { org, conversationId, chatPath } = reports
  const usage = '/api/orgs/' + org.id + '/usage/tools'
  const before = search(await apiGetJson(request, API_BASE + usage))
  await page.goto(chatPath)
  const failure = await sendMessageForRun(
    page,
    conversationId,
    'E2E_ERROR 회의 자료를 찾아 주세요.',
  )
  await waitForRunStatus(request, conversationId, failure, 'failed')
  await expect(page.getByRole('button', { name: '다시 시도', exact: true })).toBeVisible({
    timeout: 30_000,
  })

  const prompt = 'E2E_SEARCH_GROUP 자료를 다시 검색해 출처를 정리해 주세요.'
  const answer = 'E2E search group rendering complete.'
  const recovered = await sendMessageForRun(page, conversationId, prompt)
  expect(recovered).not.toBe(failure)
  await waitForRunStatus(request, conversationId, recovered, 'completed')
  const reply = await expectSavedScriptedReply(page, request, conversationId, recovered, answer)
  await expect(reply.getByTestId('run-summary')).toHaveAttribute('data-run-id', recovered)
  const searchResults = page.locator('.moldy-tool-pill').filter({ hasText: '웹 검색' })
  await expect(searchResults).toBeVisible()
  await expect(searchResults).toContainText('출처 9개')
  await page.reload()
  await expect(userMessageBubble(page, prompt)).toBeVisible({ timeout: 30_000 })
  await expectSavedScriptedReply(page, request, conversationId, recovered, answer)
  await waitForRunStatus(request, conversationId, failure, 'failed')
  await page.goto('/settings/usage')
  const [response] = await Promise.all([
    page.waitForResponse((r) => new URL(r.url()).pathname === usage),
    page.getByRole('tab', { name: ko.usage.activity.tabs.tools, exact: true }).click(),
  ])
  expect(response.status()).toBe(200)
  const after = search(await response.json())
  if (!after) throw new Error(`검색 후 조직 도구 사용량에 ${searchKey} 기록이 없습니다.`)
  expect(after.name).toBe(searchName)
  expect(after.success).toBeGreaterThan(before?.success ?? 0)
  expect(after.refused).toBe(before?.refused ?? 0)
  expect(after.unknown).toBe(before?.unknown ?? 0)
  const row = page.getByRole('row').filter({ hasText: searchKey })
  await expect(row).toContainText(after.name)
  await expect(row.getByRole('cell').nth(2)).toHaveText(after.success.toLocaleString('ko-KR'))
})
