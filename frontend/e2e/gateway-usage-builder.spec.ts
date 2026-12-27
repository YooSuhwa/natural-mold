import { randomUUID } from 'node:crypto'
import { z } from 'zod'

import { API_BASE, apiGetJson } from './fixtures'
import { acceptedPhysicalRun, readAgUiRunInput } from './helpers/ag-ui-run-receipt'
import { expect, memberOptions } from './helpers/gateway-usage'
import { test } from './helpers/gateway-usage-service'
import { scriptedModelId } from './helpers/scripted-model'
import { expectStoredTurnReply, sendMessageForRun, waitForRunStatus } from './langgraph-v3-helpers'

test.use(memberOptions)

test('대화형 빌더가 잘못된 JSON을 다시 요청하고 저장한 이름과 검토 단계를 복원한다', async ({
  page,
  member,
}) => {
  test.setTimeout(180_000)
  await member.setMonth('40')
  const prompt = '문서를 읽고 한 문장으로 요약해 주는 에이전트를 만들어 주세요.'
  const repaired = '한 문장 요약 도우미'
  member.model.respondWith((input) => {
    if (input.includes('이름 후보'))
      return JSON.stringify(['초안 도우미', '문서 도우미', '간단 요약'])
    if (input.includes('이전 응답이 유효한 JSON')) {
      return JSON.stringify({
        agent_name: 'Brief Summary',
        agent_name_ko: repaired,
        agent_description: '문서를 한 문장으로 요약합니다.',
        primary_task_type: '문서 요약',
        use_cases: ['요청받은 문서의 요약문 작성'],
      })
    }
    if (input.includes('사용 가능한 카탈로그')) return '[]'
    return '응답 형식 오류'
  })
  await page.goto(
    '/agents/new/conversational?' +
      new URLSearchParams({
        initialMessage: prompt,
        requestId: randomUUID(),
      }),
  )
  await expect(page).toHaveURL(/[?&]sessionId=/, { timeout: 30_000 })
  const name = page.getByRole('option', { name: repaired })
  await expect(name).toBeVisible({ timeout: 60_000 })
  const initial = {
    periods: [{ held: 0, used: 0.36, remaining: 39.64 }],
    month_totals: { request_count: 3, total_tokens: 132, cost_usd: 0.36 },
  }
  await expect.poll(member.readBudget).toMatchObject(initial)
  await page.reload()
  await expect(name).toBeVisible()
  expect(await member.readBudget()).toMatchObject(initial)
  await name.click()
  const next = page.getByRole('button', { name: '다음', exact: true })
  await next.click()
  await page.getByRole('option', { name: '전문적으로' }).click()
  await next.click()
  await page.getByRole('option', { name: '자세한 설명' }).click()
  await page.getByRole('button', { name: '완료', exact: true }).click()
  const review = page
    .locator('[data-variant]')
    .filter({ hasText: '· 검토 필요' })
    .getByText('도구 추천', { exact: true })
  await expect(review).toBeVisible({ timeout: 45_000 })
  await page.reload()
  await expect(review).toBeVisible()
  await expect.poll(member.readBudget).toMatchObject({
    periods: [{ held: 0, used: 0.48, remaining: 39.52 }],
    month_totals: { request_count: 4, total_tokens: 176, cost_usd: 0.48 },
  })
})

test('스킬 빌더는 작성 중인 세션을 복원하고 이어 보낸 메시지의 비용만 더한다', async ({
  page,
  member,
}) => {
  test.setTimeout(150_000)
  await member.setMonth('40')
  const first = '회의록 정리 스킬을 만들고 싶어요.'
  const reply = '회의록에서 담당자와 마감일을 찾는 스킬을 준비하겠습니다.'
  member.model.respondWith(reply)
  const session = z
    .object({ id: z.uuid(), conversation_id: z.uuid() })
    .parse(await member.post('/api/skill-builder', { mode: 'create', user_request: first }))
  await page.goto('/skills/builder/' + session.id)
  await expect(page.getByTestId('skill-builder-rail')).toBeVisible()
  await expect(page.getByText(reply, { exact: true })).toBeVisible({ timeout: 45_000 })
  await expect.poll(member.readBudget).toMatchObject({
    periods: [{ held: 0, used: 0.12, remaining: 39.88 }],
    month_totals: { request_count: 1, total_tokens: 44, cost_usd: 0.12 },
  })
  await page.reload()
  await expect(page.getByText(reply, { exact: true })).toBeVisible()
  const next = '결정 사항까지 포함하도록 준비하겠습니다.'
  member.model.respondWith(next)
  const id = session.conversation_id
  const run = await sendMessageForRun(page, id, '결정 사항도 정리해 주세요.')
  await waitForRunStatus(page.request, id, run, 'completed')
  await expectStoredTurnReply(page, page.request, id, run, next)
  await expect.poll(member.readBudget).toMatchObject({
    periods: [{ held: 0, used: 0.24, remaining: 39.76 }],
    month_totals: { request_count: 2, total_tokens: 88, cost_usd: 0.24 },
  })
})

test('AI Assistant는 대상 에이전트와 다른 회사 기본 모델을 쓰고 대화와 비용을 보존한다', async ({
  page,
  member,
  request,
}) => {
  test.setTimeout(120_000)
  await member.setMonth('40')
  const agent = z.object({ id: z.uuid() }).parse(
    await member.post('/api/agents', {
      name: '메모 정리 도우미',
      system_prompt: '요청받은 메모를 정리해 주세요.',
      model_id: await scriptedModelId(request),
    }),
  )
  const url = '/agents/' + agent.id + '/settings'
  await page.goto(url)
  const open = page.getByRole('button', { name: 'AI Assistant' })
  const [response] = await Promise.all([
    page.waitForResponse((r) =>
      r.url().endsWith('/api/agents/' + agent.id + '/assistant/conversation/global'),
    ),
    open.click(),
  ])
  expect(response.ok()).toBe(true)
  const { conversation_id: id } = z
    .object({ conversation_id: z.uuid() })
    .parse(await response.json())
  const panel = page.getByTestId('assistant-side-chat')
  const prompt = '이 에이전트의 역할을 설명해 주세요.'
  const reply = '입력한 메모를 정리하는 역할입니다.'
  member.model.respondWith(reply)
  await panel.locator('textarea[data-moldy-composer-input]').fill(prompt)
  const [submitted] = await Promise.all([
    page.waitForResponse((r) => !!readAgUiRunInput(r.request(), id)),
    panel.getByRole('button', { name: '전송', exact: true }).click(),
  ])
  const run = await acceptedPhysicalRun(page.request, submitted)
  await waitForRunStatus(page.request, id, run, 'completed')
  await expect(panel.getByText(reply, { exact: true })).toBeVisible()
  expect(member.model.received(prompt)).toBe(true)
  await panel.getByRole('button', { name: '닫기' }).click()
  await page.reload()
  await open.click()
  await expect(panel.getByText(reply, { exact: true })).toBeVisible()
  await expect.poll(member.readBudget).toMatchObject({
    periods: [{ held: 0, used: 0.12, remaining: 39.88 }],
    month_totals: { request_count: 1, total_tokens: 44, cost_usd: 0.12 },
  })
  expect(
    await apiGetJson(page.request, API_BASE + '/api/me/usage/daily?target_kind=user&group_by=date'),
  ).toMatchObject([{ request_count: 1, total_tokens_out: 12, total_cost_usd: 0.12 }])
})

test('워크플로 AI의 질문과 제안을 복원해 적용하고 게시한 워크플로의 모델 사용량을 정산한다', async ({
  page,
  member,
}) => {
  test.setTimeout(150_000)
  await member.setMonth('40')
  const question = '어떤 문구를 결과로 남길까요?'
  member.model.respondWith({
    tool: 'WorkflowEdit',
    args: { kind: 'question', message: question },
  })
  await page.goto('/workflows')
  await page.getByRole('button', { name: '새 워크플로' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('이름').fill(member.displayName)
  await dialog.getByRole('button', { name: '만들기' }).click()
  await expect(page).toHaveURL(/\/workflows\/[0-9a-f-]{36}$/, { timeout: 30_000 })
  await page.getByRole('tab', { name: 'AI' }).click()
  async function ask(prompt: string) {
    await page.getByLabel('AI에게 요청').fill(prompt)
    await page.getByRole('button', { name: '보내기' }).click()
  }
  await ask('마지막에 회의 결과를 보여 주세요.')
  await expect(page.getByRole('region', { name: 'AI와 나눈 대화' })).toContainText(question)
  await expect.poll(member.readBudget).toMatchObject({
    periods: [{ held: 0, used: 0.12, remaining: 39.88 }],
    month_totals: { request_count: 1, total_tokens: 44, cost_usd: 0.12 },
  })
  const plan = '회의 결과를 요약하는 단계 추가'
  const label = '검토 확인 결과'
  member.model.respondWith({
    tool: 'WorkflowEdit',
    args: {
      kind: 'edit',
      message: '회의 결과를 요약한 다음 보여 드리겠습니다.',
      plan: [plan],
      commands: [
        {
          op: 'set_inputs',
          inputs: [{ name: 'notes', type: 'string', label: '검토할 회의록', required: true }],
        },
        {
          op: 'add_node',
          node: {
            id: 'review',
            type: 'llm',
            label: '결정 사항 정리',
            prompt: [
              { text: '결정 사항을 요약해 주세요.' },
              { ref: { node: 'input', path: '/notes' } },
            ],
            output_schema: {
              type: 'object',
              properties: { summary: { type: 'string' } },
              required: ['summary'],
            },
          },
        },
        {
          op: 'add_node',
          node: {
            id: 'done',
            type: 'output',
            label,
            fields: { result: [{ ref: { node: 'review', path: '/summary' } }] },
          },
        },
        { op: 'connect', from: 'start', to: 'review' },
        { op: 'connect', from: 'review', to: 'done' },
      ],
    },
  })
  await ask('입력한 회의록에서 결정 사항만 요약해 주세요.')
  const proposal = page.getByRole('region', { name: '이렇게 바꿀게요' })
  await expect(proposal).toContainText(plan, { timeout: 45_000 })
  await page.reload()
  await page.getByRole('tab', { name: 'AI' }).click()
  await expect(page.getByRole('region', { name: 'AI와 나눈 대화' })).toContainText(question)
  await expect(proposal).toContainText(plan)
  await proposal.getByRole('button', { name: '바뀌는 점 보기' }).click()
  await page
    .getByRole('region', { name: 'AI 제안 검토' })
    .getByRole('button', { name: '모두 적용' })
    .click()
  await expect(page.getByText('저장됨')).toBeVisible()
  await page.reload()
  await expect(page.locator('.react-flow__node').filter({ hasText: label })).toBeVisible()
  await expect.poll(member.readBudget).toMatchObject({
    periods: [{ held: 0, used: 0.24, remaining: 39.76 }],
    month_totals: { request_count: 2, total_tokens: 88, cost_usd: 0.24 },
  })
  const summary = '회의 시작 시각을 오전 열 시로 변경합니다.'
  member.model.respondWith({ tool: 'WorkflowOutput', args: { summary } })
  await page.getByRole('button', { name: '게시', exact: true }).click()
  await expect(page.getByText('v1으로 게시했어요')).toBeVisible()
  await page.getByRole('button', { name: '시험 실행' }).click()
  const notes = '내일부터 회의를 오전 열 시에 시작하기로 결정했습니다.'
  await dialog.getByLabel(/검토할 회의록/).fill(notes)
  await dialog.getByRole('button', { name: '실행', exact: true }).click()
  await expect(page).toHaveURL(/\/runs\/[0-9a-f-]{36}$/)
  const output = page
    .locator('section')
    .filter({ has: page.getByRole('heading', { name: '최종 출력' }) })
  await expect(output).toContainText(summary, { timeout: 45_000 })
  expect(member.model.received(notes)).toBe(true)
  await page.reload()
  await expect(output).toContainText(summary)
  await expect.poll(member.readBudget).toMatchObject({
    periods: [{ held: 0, used: 0.36, remaining: 39.64 }],
    month_totals: { request_count: 3, total_tokens: 132, cost_usd: 0.36 },
  })
})
