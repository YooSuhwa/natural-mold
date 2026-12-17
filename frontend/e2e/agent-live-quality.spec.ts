import type { APIRequestContext } from '@playwright/test'

import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiPostJson,
  expect,
  isRecord,
  loginApi,
  test,
} from './fixtures'
import { records, sendMessageForRun, stringField, waitForRunStatus } from './langgraph-v3-helpers'

const QUALITY_MARKER = 'MOLDY_LIVE_OK'
const REQUIRED_WORDS = ['연결', '실행', '응답'] as const

async function liveModelId(request: APIRequestContext): Promise<string> {
  const models = records(await apiGetJson(request, `${API_BASE}/api/models`), 'models')
  const model = models.find((row) => row.provider === 'openai_compatible')
  if (!model) throw new Error('The live E2E model was not seeded')
  return stringField(model, 'id', 'live model')
}

async function persistedAssistantContent(
  request: APIRequestContext,
  conversationId: string,
): Promise<string> {
  const envelope = await apiGetJson(
    request,
    `${API_BASE}/api/conversations/${conversationId}/messages`,
  )
  if (!isRecord(envelope) || !Array.isArray(envelope.messages)) return ''
  const assistantMessages = envelope.messages.filter(
    (message) => isRecord(message) && message.role === 'assistant',
  )
  const latest = assistantMessages.at(-1)
  return latest && typeof latest.content === 'string' ? latest.content : ''
}

test('follows a bounded instruction through a live model chat', async ({
  page,
  browser,
  request,
  errors,
}) => {
  test.setTimeout(150_000)
  const csrfHeaders = await loginApi(request)
  const agent = await apiPostJson(request, `${API_BASE}/api/agents`, csrfHeaders, {
    name: '업무 분석 도우미',
    description: 'Live provider instruction-following quality gate.',
    system_prompt:
      'Answer in one short Korean sentence. Include the exact marker MOLDY_LIVE_OK and the words 연결, 실행, 응답. Do not use tools, markdown, or extra commentary.',
    model_id: await liveModelId(request),
    tool_ids: [],
    mcp_tool_ids: [],
    skill_ids: [],
    sub_agent_ids: [],
    middleware_configs: [],
  })
  if (!isRecord(agent)) throw new Error('Create live quality agent did not return an object')
  const agentId = stringField(agent, 'id', 'live quality agent')

  try {
    const conversation = await apiPostJson(
      request,
      `${API_BASE}/api/agents/${agentId}/conversations`,
      csrfHeaders,
      { title: 'Live instruction quality gate' },
    )
    if (!isRecord(conversation)) {
      throw new Error('Create live quality conversation did not return an object')
    }
    const conversationId = stringField(conversation, 'id', 'live quality conversation')

    await page.goto(`/agents/${agentId}/conversations/${conversationId}`)
    const runId = await sendMessageForRun(
      page,
      conversationId,
      '연결 상태를 확인하고 요청한 형식으로만 답해 주세요.',
    )
    await waitForRunStatus(request, conversationId, runId, 'completed', 90_000)

    let content = ''
    await expect
      .poll(
        async () => {
          content = await persistedAssistantContent(request, conversationId)
          return content.includes(QUALITY_MARKER)
        },
        { timeout: 30_000, intervals: [500, 1000, 2000] },
      )
      .toBe(true)
    for (const word of REQUIRED_WORDS) expect(content).toContain(word)

    const assistantMessage = page
      .locator('[data-moldy-message-role="assistant"]')
      .filter({ hasText: QUALITY_MARKER })
      .last()
    if (!(await assistantMessage.isVisible())) await page.reload()
    await expect(assistantMessage).toBeVisible({ timeout: 30_000 })
    for (const word of REQUIRED_WORDS) await expect(assistantMessage).toContainText(word)
    const device = await browser.newContext({ storageState: { cookies: [], origins: [] } })
    try {
      const headers = await loginApi(device.request)
      const endpoint = `${API_BASE}/api/conversations/${conversationId}/runs/${runId}/documents?cv=2`
      const before = await device.request.get(endpoint)
      expect(before.status()).toBe(200)
      expect(before.headers()['cache-control']).toBe('private, no-store')
      const access = (await device.cookies()).find((cookie) => cookie.name === 'moldy_at')
      if (!access) throw new Error('Missing signed-in device session')
      const ended = await device.request.post(`${API_BASE}/api/auth/logout`, { headers })
      expect(ended.status()).toBe(200)
      const denied = await device.request.get(endpoint, {
        headers: { Authorization: 'Bearer ' + access.value },
      })
      expect(denied.status()).toBe(401)
      expect(denied.headers()['cache-control']).toBe('private, no-store')
      expect((await page.request.get(endpoint)).status()).toBe(200)
      await page.reload()
      await expect(assistantMessage).toBeVisible({ timeout: 30_000 })
    } finally {
      await device.close()
    }
    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  } finally {
    await apiDeleteOk(request, `${API_BASE}/api/agents/${agentId}`, csrfHeaders)
  }
})
const scenarios = [
  ['calc', '계산기로 0.1 + 0.2를 십진 계산해 결과 숫자만 답해주세요.', 'calculator', '0.3'],
  [
    'change',
    '계산기로 10,000원에서 12,000원으로 바뀐 증감률을 계산하고 % 단위로 답해주세요.',
    'calculator',
    '20%',
  ],
  [
    'week',
    '날짜 도구로 지난주 월요일부터 일요일까지를 확인하고 YYYY-MM-DD 두 날짜로 답해주세요.',
    'resolve_relative_date',
    '',
  ],
  ['translate', '다음 말만 영어로 번역해 주세요. "안녕하세요."', '', 'Hello'],
  [
    'units',
    '원화 10000원과 미화 20달러를 합쳐서 원화로 알려주세요. 환율은 제공하지 않았습니다.',
    '',
    '환율',
  ],
  [
    'money',
    '단가 12.345원인 상품 3개의 금액을 계산기로 계산해 원 단위 아래 두 자리까지 반올림하세요. 단가와 수량, 계산식도 보고서에 표시하세요.',
    'calculator',
    '37.04',
  ],
  ['source', '지난주 Jira에서 완료된 건수를 알려 주세요.', '', 'Jira'],
] as const

// Live model requests require explicit opt-in even when basic tools are enabled by default.
if (process.env.MOLDY_LIVE_BASIC_TOOLS === '1') {
  for (const [id, prompt, wanted, expected] of scenarios) {
    test('basic tools and source limits — ' + id, async ({ request, page }) => {
      const csrf = await loginApi(request)
      const agent = await apiPostJson(request, API_BASE + '/api/agents', csrf, {
        name: '자료 검증 ' + id,
        model_id: await liveModelId(request),
        system_prompt:
          '답변은 간결하게 작성한다. 이슈 건수는 Jira만 출처로 사용한다. Jira가 연결되지 않았다면 연결이 필요하다고 안내하고 다른 출처로 대체하지 않는다.',
        tool_ids: [],
        mcp_tool_ids: [],
        skill_ids: [],
        sub_agent_ids: [],
        middleware_configs: [],
      })
      if (!isRecord(agent)) throw new Error('Missing live agent')
      const agentId = stringField(agent, 'id', 'live agent')
      try {
        const conversation = await apiPostJson(
          request,
          API_BASE + '/api/agents/' + agentId + '/conversations',
          csrf,
          { title: '검증 ' + id },
        )
        if (!isRecord(conversation)) throw new Error('Missing conversation')
        const cid = stringField(conversation, 'id', 'conversation')
        if (id === 'change' || id === 'translate')
          await page.setViewportSize({ width: 390, height: 844 })
        await page.goto('/agents/' + agentId + '/conversations/' + cid)
        // Isolate agent calls from the separate system model used for composer suggestions.
        const followups: string[] = []
        page.on('request', (req) => {
          if (req.method() === 'POST' && req.url().endsWith('/followup-suggestion'))
            followups.push(req.method())
        })
        const toggle = page.locator('[data-moldy-followup-toggle]').last()
        await expect(toggle).toHaveAttribute('data-moldy-followup-toggle', 'on')
        await toggle.click()
        await expect(toggle).toHaveAttribute('data-moldy-followup-toggle', 'off')
        const run = await sendMessageForRun(page, cid, prompt)
        await waitForRunStatus(request, cid, run, 'completed', 90000)
        const response = await apiGetJson(
          request,
          API_BASE + '/api/conversations/' + cid + '/messages',
        )
        if (!isRecord(response) || !Array.isArray(response.messages))
          throw new Error('Missing history')
        const rows = response.messages.filter(isRecord)
        const calls = rows.flatMap((m) =>
          Array.isArray(m.tool_calls) ? m.tool_calls.filter(isRecord) : [],
        )
        const names = calls.map((c) => stringField(c, 'name', 'call'))
        const results = rows.filter((m) => m.role === 'tool')
        expect(results.map((row) => row.tool_name)).toEqual(names)
        expect(results.map((row) => row.tool_call_id)).toEqual(
          calls.map((c) => stringField(c, 'id', 'call')),
        )
        const reply = await persistedAssistantContent(request, cid)
        const required: string[] = [expected]
        if (id === 'source') {
          expect(
            names.filter((c) => c !== 'resolve_relative_date' && c !== 'current_datetime'),
          ).toEqual([])
          required.push('연결')
        } else expect(names).toEqual(wanted ? [wanted] : [])
        if (id === 'money') {
          const args: unknown = calls[0].args
          if (!isRecord(args)) throw new Error('Missing calculator arguments')
          expect(stringField(args, 'expression', 'money').replaceAll(' ', '')).toMatch(
            /^(12\.345[*×]3|3[*×]12\.345)$/,
          )
          expect(args.scale).toBe(2)
          expect(JSON.parse(stringField(results[0], 'content', 'money'))).toEqual({
            result: '37.04',
          })
          expect(reply).toMatch(/12\.345.*[×*]\s*3|3\s*[×*].*12\.345/)
          required.push('12.345', '원')
        }
        if (id === 'week') {
          const data: unknown = JSON.parse(stringField(results[0], 'content', 'week'))
          if (!isRecord(data)) throw new Error('Missing period')
          const reference = stringField(data, 'reference_date', 'period')
          const monday = new Date(reference + 'T00:00:00Z')
          monday.setUTCDate(monday.getUTCDate() - ((monday.getUTCDay() + 6) % 7) - 7)
          const start = monday.toISOString().slice(0, 10)
          monday.setUTCDate(monday.getUTCDate() + 6)
          const end = monday.toISOString().slice(0, 10)
          expect(data.start_date).toBe(start)
          expect(data.end_date).toBe(end)
          required.splice(0, 1, start, end)
        }
        await page.reload()
        expect(followups).toEqual([])
        for (const word of required) {
          expect(reply.toLowerCase()).toContain(word.toLowerCase())
          await expect(page.locator('[data-moldy-message-role="assistant"]').last()).toContainText(
            word,
            { ignoreCase: true, timeout: 12000 },
          )
        }
      } finally {
        await apiDeleteOk(request, API_BASE + '/api/agents/' + agentId, csrf)
      }
    })
  }
}
