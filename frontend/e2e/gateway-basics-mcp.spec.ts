import { randomUUID } from 'node:crypto'
import type { Page } from '@playwright/test'
import { z } from 'zod'

import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiJson,
  apiPostJson,
  expect,
  loginApi,
  test,
} from './fixtures'
import { createGatewayChat, expectAnswer, ready, send } from './helpers/gateway-basics'
import { startMcpAppsFixture } from './helpers/mcp-apps-fixture'

const id = z.object({ id: z.string().uuid() })
const discovery = z.object({
  tools: z.array(
    id.extend({
      name: z.string(),
      pending_version: z.object({ fingerprint: z.string() }).nullable(),
    }),
  ),
})

async function saveLimit(page: Page, serverUrl: string, seconds: number | null) {
  const field = page.getByLabel('도구 응답 제한 시간(초)')
  const value = seconds === null ? '' : String(seconds)
  await field.fill(value)
  const [response] = await Promise.all([
    page.waitForResponse((r) => r.url() === serverUrl && r.request().method() === 'PATCH'),
    page.getByRole('button', { name: '응답 제한 시간 저장' }).click(),
  ])
  expect(await apiJson(response, 'save MCP timeout')).toMatchObject({
    call_timeout_seconds: seconds,
  })
  await page.reload()
  await expect(field).toHaveValue(value, ready)
}

test('MCP 응답 제한을 설정하고 서버가 오프라인이어도 이전 대화에서 일반 질문을 이어 간다', async ({
  page,
  request,
}) => {
  test.setTimeout(180_000)
  const chat = await createGatewayChat(request, '서버 장애 중 대화')
  const fixture = await startMcpAppsFixture()
  let stopped = false
  const resource = API_BASE + '/api/mcp-servers'
  const csrf = await loginApi(request)
  let url: string | undefined
  try {
    const server = id.parse(
      await apiPostJson(request, resource, csrf, {
        name: '날씨 조회 ' + randomUUID(),
        transport: 'streamable_http',
        url: fixture.url,
      }),
    )
    url = resource + '/' + server.id
    const discovered = discovery.parse(await apiPostJson(request, url + '/discover', csrf))
    const weather = discovered.tools.find((tool) => tool.name === 'weather')
    if (!weather?.pending_version) throw new Error('Missing local weather tool for review')
    await apiPostJson(request, url + '/tools/' + weather.id + '/review', csrf, {
      decision: 'approve',
      fingerprint: weather.pending_version.fingerprint,
    })
    const attached = await request.put(API_BASE + '/api/agents/' + chat.agentId, {
      headers: csrf,
      data: { mcp_tool_ids: [weather.id] },
    })
    expect(await apiJson(attached, 'attach local weather tool')).toMatchObject({
      mcp_tools: [{ id: weather.id }],
    })
    const details = '/mcp-servers?detailId=' + server.id
    await page.goto(details)
    const field = page.getByLabel('도구 응답 제한 시간(초)')
    await expect(field).toHaveValue('', ready)
    await page.goto(chat.path)
    const first = await send(page, chat.id, '문서 작업을 준비해 주세요.')
    await expectAnswer(page, chat, first.runId, 'E2E scripted document model is ready.')

    await page.goto(details)
    await saveLimit(page, url, 90)
    await fixture.stop()
    stopped = true
    const [testResult] = await Promise.all([
      page.waitForResponse((r) => r.url() === url + '/test' && r.request().method() === 'POST'),
      page.getByRole('dialog').getByRole('button', { name: '테스트', exact: true }).click(),
    ])
    const failure = z
      .object({
        success: z.literal(false),
        status: z.literal('unreachable'),
        error: z.string().nullable(),
      })
      .parse(await apiJson(testResult, 'report disconnected local MCP server'))
    await expect(
      page.getByText(failure.error ?? '연결에 실패했습니다', { exact: true }).first(),
    ).toBeVisible(ready)
    expect(await apiGetJson(request, url)).toMatchObject({
      call_timeout_seconds: 90,
      status: 'unreachable',
    })
    await page.goto(chat.path)
    const followUp = await send(page, chat.id, 'E2E_TOKEN_USAGE_STREAM')
    const answer = 'E2E token usage isolated conversation response.'
    await expectAnswer(page, chat, followUp.runId, answer)
    await page.reload()
    await expect(page.getByText(answer, { exact: true })).toBeVisible(ready)
    await page.goto(details)
    await expect(field).toHaveValue('90', ready)
    await saveLimit(page, url, null)
    expect(await apiGetJson(request, url)).toMatchObject({ call_timeout_seconds: null })
  } finally {
    if (!stopped) await fixture.stop()
    await chat.dispose()
    if (url) await apiDeleteOk(request, url, await loginApi(request))
  }
})
