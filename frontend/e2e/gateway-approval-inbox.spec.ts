import type { APIRequestContext, Page } from '@playwright/test'
import { z } from 'zod'
import ko from '../messages/ko.json'
import { API_BASE, apiGetJson, apiJson, expect, loginApi } from './fixtures'
import { readAgUiRunInput } from './helpers/ag-ui-run-receipt'
import { companyPolicyUrl, usePublishedWebProtection } from './helpers/company-guardrails'
import { button, send, slow, waitIdle, type Chat, type Resources } from './helpers/gateway-approval'
import {
  brief,
  finished,
  firstAnswer,
  fixtureValue,
  test,
  verifyHistory,
  type Directory,
} from './helpers/gateway-approval-history'
import {
  approveDirectory,
  localDirectory,
  registerDirectory,
  reviewDirectory,
} from './helpers/gateway-approval-mcp'

const inbox = ko.approvals
const labels = ko.chat.approval
const north = '북쪽 지점'
const west = '서쪽 지점'
const entry = z.object({
  id: z.string(),
  conversation_id: z.string().nullable(),
  status: z.string(),
  expires_at: z.string(),
  actions: z.array(z.object({ name: z.string(), args: z.unknown() })),
})
const directoryEntry = entry.extend({
  actions: z.tuple([
    z.object({
      name: z.literal('naver_search_local'),
      args: z.object({ query: z.string(), access_token: z.literal('<redacted>') }),
    }),
  ]),
})
type Review = z.infer<typeof directoryEntry>
test.setTimeout(210_000)

async function list(request: APIRequestContext, chat: Chat, status = 'pending') {
  const body = await apiGetJson(request, API_BASE + '/api/approvals?status=' + status)
  const rows = z
    .object({ items: z.array(entry) })
    .parse(body)
    .items.filter((item) => item.conversation_id === chat.id)
  expect(JSON.stringify(rows)).not.toContain(fixtureValue)
  return rows.map((item) => directoryEntry.parse(item))
}

async function openPair(
  page: Page,
  request: APIRequestContext,
  resources: Resources,
  directory: Directory,
  earlierAnswer = false,
) {
  const config = await approveDirectory(request, resources, directory.origin)
  const first = await resources.agent('북쪽 지점 조사원', config)
  const second = await resources.agent('서쪽 지점 조사원', config)
  const parent = await resources.agent('두 지점 현황 비교', {
    sub_agent_ids: [first.id, second.id],
  })
  const chat = await resources.conversation(parent, '지점 현황')
  const prompt = 'E2E_GATEWAY_PAIR ' + first.runtime_name + ' ' + second.runtime_name
  directory.traffic.length = 0
  await page.goto(chat.path)
  if (earlierAnswer) {
    await send(page, brief)
    await expect(page.getByText(firstAnswer, { exact: true })).toBeVisible(slow)
    await waitIdle(request, chat)
  }
  await send(page, prompt)
  await expect
    .poll(
      async () => (await list(request, chat)).map((row) => row.actions[0].args.query).sort(),
      slow,
    )
    .toEqual([north, west])
  await expect(page.getByTestId('approval-approve-button').first()).toBeAttached(slow)
  const rows = await list(request, chat)
  expect(rows[0].id).not.toBe(rows[1].id)
  expect(directory.traffic).toEqual([])
  await expect(page.locator('body')).not.toContainText(fixtureValue)
  return { chat, prompt, rows }
}

function inboxCards(page: Page, chat: Chat) {
  return page
    .getByRole('main')
    .getByRole('listitem')
    .filter({
      has: page.locator('a[href="' + chat.path + '"]'),
    })
}

async function decide(
  page: Page,
  chat: Chat,
  row: Review,
  choice: 'approve' | 'edit' | 'reject',
  conflict?: 'approval_busy' | 'approval_in_chat',
) {
  const query = row.actions[0].args.query
  const card = inboxCards(page, chat).filter({ hasText: query })
  await expect(card).toBeVisible(slow)
  await expect(card).not.toContainText(fixtureValue)
  let submit = button(card, inbox.decision[choice])
  if (choice === 'edit') {
    await submit.click()
    const editor = inboxCards(page, chat).filter({ has: page.getByRole('textbox') })
    const input = editor.getByRole('textbox')
    await expect(input).toHaveValue(query, slow)
    submit = button(editor, labels.editAndApprove)
    await expect(submit).toBeDisabled()
    await input.fill(query + ' 별관')
    await expect(submit).toBeEnabled()
  } else if (choice === 'reject') {
    await submit.click()
    const dialog = page.getByRole('alertdialog')
    await dialog.getByRole('textbox').fill('이번에는 조회하지 않습니다.')
    submit = button(dialog, labels.rejectConfirm)
  }
  const [response] = await Promise.all([
    page.waitForResponse(
      (r) =>
        r.url() === API_BASE + '/api/approvals/' + row.id + '/decision' &&
        r.request().method() === 'POST',
      slow,
    ),
    submit.click(),
  ])
  expect(response.request().postData()).not.toContain(fixtureValue)
  if (conflict) {
    expect(response.status()).toBe(409)
    expect(await response.json()).toMatchObject({ error: { code: conflict } })
    await expect(page.getByText(inbox.errors[conflict]).first()).toBeVisible(slow)
    return
  }
  const status = { approve: 'approved', edit: 'edited', reject: 'rejected' }[choice]
  expect(await apiJson(response, '승인함 결정')).toMatchObject({ id: row.id, status })
  const remaining = inboxCards(page, chat)
  await expect(choice === 'edit' ? remaining : remaining.filter({ hasText: query })).toHaveCount(
    0,
    slow,
  )
}

test.describe('일반 대화의 승인함', () => {
  let restore: ((request: APIRequestContext) => Promise<void>) | undefined
  test.beforeAll(async ({ request }) => {
    if (!process.env.MOLDY_TEST_RUN_ROOT || process.env.E2E_LANE !== 'scripted')
      throw new Error('격리 E2E 전용 승인 정책입니다.')
    const csrf = await loginApi(request)
    const url = (await companyPolicyUrl(request)) + '/conversation-gate'
    const saved = await request.get(url)
    const { configured, effective } = z
      .object({
        configured: z.record(z.string(), z.unknown()),
        effective: z.object({ web_output: z.string() }),
      })
      .parse(await apiJson(saved, '대화 보호 설정'))
    if (['off', 'not_applied'].includes(effective.web_output)) return
    const changed = await request.put(url, {
      headers: { ...csrf, 'If-Match': saved.headers().etag },
      data: { ...configured, web_mode: 'off', prohibit_original: false },
    })
    restore = async (admin) => {
      const headers = await loginApi(admin)
      const current = await admin.get(url)
      const restored = await admin.put(url, {
        headers: { ...headers, 'If-Match': current.headers().etag },
        data: configured,
      })
      expect(await apiJson(restored, '대화 보호 설정 복구')).toMatchObject({
        configured,
        effective,
      })
    }
    expect(await apiJson(changed, '일반 재개 설정')).toMatchObject({
      effective: { web_output: 'off' },
    })
  })
  test.afterAll(async ({ request }) => {
    await restore?.(request)
  })

  for (const [first, second] of [
    [north, west],
    [west, north],
  ]) {
    test(
      first + '부터 승인하고 남은 요청을 수정해도 각 조사원에게 자기 값만 전달된다',
      async ({ page, request, resources, directory }) => {
        const { chat, rows, prompt } = await openPair(page, request, resources, directory, true)
        const earlier = await verifyHistory(page, request, resources, chat, prompt)
        const one = rows.find((row) => row.actions[0].args.query === first)
        const two = rows.find((row) => row.actions[0].args.query === second)
        if (!one || !two) throw new Error('두 지점의 승인 요청을 찾을 수 없습니다.')
        await page.goto('/approvals')
        await expect(inboxCards(page, chat)).toHaveCount(2, slow)
        const delivered = [{ area: first === north ? 'north' : 'west', query: first }]
        const release = first === north ? directory.holdNext() : undefined
        try {
          await decide(page, chat, one, 'approve')
          await expect.poll(() => directory.delivered, slow).toEqual(delivered)
          if (release) {
            await decide(page, chat, two, 'approve', 'approval_busy')
            expect(await list(request, chat)).toEqual([two])
          }
        } finally {
          release?.()
        }
        await expect
          .poll(async () => apiGetJson(request, chat.api + '/ag-ui/snapshot'), slow)
          .toMatchObject({
            runStatus: 'interrupted',
            interrupts: [expect.objectContaining({ reason: 'moldy.tool_approval' })],
          })
        expect(await list(request, chat)).toEqual([two])
        await page.reload()
        await expect(inboxCards(page, chat)).toHaveCount(1, slow)
        await decide(page, chat, two, 'edit')
        await waitIdle(request, chat)
        expect(await list(request, chat)).toEqual([])
        const done = await list(request, chat, 'done')
        expect(done.find((item) => item.id === one.id)?.status).toBe('approved')
        expect(done.find((item) => item.id === two.id)?.status).toBe('edited')
        await page.goto(chat.path)
        await expect(page.getByText(finished, { exact: true }).last()).toBeVisible(slow)
        await page.reload()
        await expect(page.getByText(finished, { exact: true }).last()).toBeVisible(slow)
        await page.getByText(firstAnswer, { exact: true }).hover()
        const [feedback] = await Promise.all([
          page.waitForResponse(
            (res) =>
              res.url() === API_BASE + '/api/messages/' + earlier.id + '/feedback' &&
              res.request().method() === 'POST',
            slow,
          ),
          button(page, ko.chat.message.feedbackUp).first().click(),
        ])
        expect(await apiJson(feedback, '앞선 답변 평가')).toMatchObject({
          message_id: earlier.id,
          rating: 'up',
        })
        expect(await verifyHistory(page, request, resources, chat, prompt, finished)).toMatchObject(
          {
            id: earlier.id,
            feedback: { rating: 'up' },
          },
        )
        expect(directory.delivered).toEqual([
          ...delivered,
          { area: second === north ? 'north' : 'west', query: second + ' 별관' },
        ])
      },
    )
  }
})

test.describe('보호된 웹 대화', () => {
  usePublishedWebProtection()

  test('함께 기다리는 두 건은 승인함에서 보류하고 대화에서 함께 승인한다', async ({
    page,
    request,
    resources,
    directory,
  }) => {
    const { chat, rows } = await openPair(page, request, resources, directory)
    await page.goto('/approvals')
    await decide(page, chat, rows[0], 'approve', 'approval_in_chat')
    expect(await list(request, chat)).toEqual(rows)
    expect(directory.delivered).toEqual([])
    await inboxCards(page, chat).first().getByRole('link', { name: inbox.openConversation }).click()
    await expect(page).toHaveURL(chat.path, slow)
    const cards = page.getByRole('group', { name: labels.approvalRequired, exact: true })
    await expect(cards).toHaveCount(2, slow)
    const first = cards.filter({ hasText: north }).getByTestId('approval-approve-button')
    const second = cards.filter({ hasText: west }).getByTestId('approval-approve-button')
    await expect(first).toBeEnabled(slow)
    await expect(second).toBeEnabled(slow)
    await first.click()
    await expect(first).toHaveCount(0, slow)
    expect(await list(request, chat)).toEqual(rows)
    expect(directory.delivered).toEqual([])
    const [response] = await Promise.all([
      page.waitForResponse(
        (r) => Boolean(readAgUiRunInput(r.request(), chat.id)?.resume?.length),
        slow,
      ),
      second.click(),
    ])
    expect(response.status()).toBe(200)
    const answers = readAgUiRunInput(response.request(), chat.id)?.resume
    expect(answers).toHaveLength(2)
    expect(new Set(answers?.map((answer) => answer.interruptId)).size).toBe(2)
    for (const answer of answers ?? []) {
      expect(answer).toMatchObject({
        status: 'resolved',
        payload: { decisions: [{ type: 'approve' }] },
      })
    }
    await expect(page.getByText(finished, { exact: true }).last()).toBeVisible(slow)
    await waitIdle(request, chat)
    await page.reload()
    await expect(page.getByText(finished, { exact: true }).last()).toBeVisible(slow)
    expect(await list(request, chat)).toEqual([])
    expect([...directory.delivered].sort((a, b) => a.area.localeCompare(b.area))).toEqual([
      { area: 'north', query: north },
      { area: 'west', query: west },
    ])
  })

  test('단일 요청을 거절하면 전송하지 않고 다음 승인으로 한 번만 실행한다', async ({
    page,
    request,
    resources,
    directory,
  }) => {
    const config = await approveDirectory(request, resources, directory.origin)
    const agent = await resources.agent('남쪽 지점 조사원', config)
    const chat = await resources.conversation(agent, '남쪽 지점 재확인')
    await page.goto(chat.path)
    for (const decision of ['reject', 'approve'] as const) {
      await send(page, 'E2E_GATEWAY_LOOKUP south ' + decision)
      await expect(page.getByTestId('approval-approve-button').last()).toBeEnabled(slow)
      await expect.poll(async () => (await list(request, chat)).length, slow).toBe(1)
      const [row] = await list(request, chat)
      await page.goto('/approvals')
      await decide(page, chat, row, decision)
      await waitIdle(request, chat)
      expect(await list(request, chat)).toEqual([])
      await page.goto('/approvals?tab=done')
      const status = decision === 'reject' ? inbox.status.rejected : inbox.status.approved
      await expect(inboxCards(page, chat).getByText(status, { exact: true })).toBeVisible(slow)
      await page.goto(chat.path)
      const answer = decision === 'reject' ? '조회하지 않았습니다.' : '남쪽 조사 완료'
      await expect(page.getByText(answer, { exact: true }).last()).toBeVisible(slow)
      await page.reload()
      await expect(page.getByText(answer, { exact: true }).last()).toBeVisible(slow)
      expect(directory.delivered).toEqual(
        decision === 'reject' ? [] : [{ area: 'south', query: '남쪽 지점' }],
      )
    }
  })
})

test('승인을 기다리던 MCP 도구의 주소가 바뀌면 새 주소와 이유를 확인한 뒤에만 실행한다', async ({
  page,
  request,
  resources,
  directory,
}) => {
  const { base, config } = await registerDirectory(request, resources, directory.origin)
  const agent = await resources.agent('자료실 주소 확인', config)
  const chat = await resources.conversation(agent, '새 자료실 조회')
  await page.goto(chat.path)
  await send(page, 'E2E_GATEWAY_LOOKUP south')
  const cards = page.getByRole('group', { name: labels.approvalRequired, exact: true })
  const original = cards.filter({ hasText: directory.origin })
  await expect(original.getByTestId('approval-approve-button')).toBeEnabled(slow)
  await expect.poll(async () => (await list(request, chat)).length, slow).toBe(1)
  const [first] = await list(request, chat)
  const replacement = await localDirectory()
  try {
    const change = await request.patch(base, {
      headers: resources.csrf,
      data: { url: replacement.origin + '/mcp' },
    })
    expect(await apiJson(change, 'MCP 주소 변경')).toMatchObject({ registration_state: 'approved' })
    const reviewed = await reviewDirectory(request, resources, base, config.mcp_tool_ids[0])
    expect(reviewed.mcp_tool_ids).toEqual(config.mcp_tool_ids)
    await original.getByTestId('approval-approve-button').click()
    const fresh = cards.filter({ hasText: replacement.origin })
    await expect(fresh).toContainText(labels.changedDestination, slow)
    await expect(fresh.getByTestId('approval-approve-button')).toBeEnabled(slow)
    await expect
      .poll(async () => (await list(request, chat)).map((row) => row.id), slow)
      .toEqual([expect.not.stringMatching(first.id)])
    expect(directory.delivered).toEqual([])
    expect(replacement.delivered).toEqual([])
    await page.reload()
    await expect(fresh).toContainText(labels.changedDestination, slow)
    await fresh.getByTestId('approval-approve-button').click()
    await expect(page.getByText('남쪽 조사 완료', { exact: true }).last()).toBeVisible(slow)
    await waitIdle(request, chat)
    expect(await list(request, chat)).toEqual([])
    expect(directory.delivered).toEqual([])
    expect(replacement.delivered).toEqual([{ area: 'south', query: '남쪽 지점' }])
  } finally {
    await replacement.close()
  }
})
