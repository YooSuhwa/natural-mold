import { randomUUID } from 'node:crypto'
import type { Page } from '@playwright/test'
import { z } from 'zod'
import { installCompletedAgUiResponseObserver } from './helpers/ag-ui-complete-response'
import { API_BASE, apiGetJson, apiPostJson, expect, loginApi, test } from './fixtures'

const snapshot = z.object({
  threadId: z.string(),
  runStatus: z.string().nullable(),
  interrupts: z.array(z.object({ id: z.string(), reason: z.string() }).passthrough()),
})

async function dressUpWithCrown(page: Page) {
  await page.getByRole('button', { name: '꾸미기', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: /꾸미기$/ })
  await dialog.getByRole('tab', { name: /^모자,/ }).click()
  await dialog.getByRole('radio', { name: '왕관', exact: true }).click()
  await expect(dialog.getByRole('tab', { name: '모자, 왕관' })).toBeVisible()
  await dialog.getByRole('button', { name: '이 모습으로 확정', exact: true }).click()
}

for (const failures of [1, 3]) {
  const dressesUp = failures === 1
  test(`restores the builder and opens the saved agent after ${failures} failed status lookup(s)`, async ({
    page,
    request,
  }) => {
    test.setTimeout(240_000)
    await loginApi(request)
    const streams = await installCompletedAgUiResponseObserver(page, API_BASE)
    page.once('close', () => streams.dispose())
    const prompt = 'Create a Korean assistant called Visitor Guide.'
    const started: string[] = []
    const resumed: string[] = []
    const legacy: string[] = []
    page.on('request', (outgoing) => {
      if (outgoing.method() !== 'POST') return
      const path = new URL(outgoing.url()).pathname
      if (path.endsWith('/ag-ui/runs')) {
        const body = z
          .object({ resume: z.array(z.unknown()).optional() })
          .parse(outgoing.postDataJSON())
        if (body.resume?.length) resumed.push(path)
        else started.push(path)
      }
      if (/^\/api\/builder\/[^/]+\/messages/.test(path)) legacy.push(path)
    })
    const params = new URLSearchParams({ initialMessage: prompt, requestId: randomUUID() })
    await page.goto('/agents/new/conversational?' + params)
    await expect(page).toHaveURL(/[?]sessionId=/)
    const sessionId = new URL(page.url()).searchParams.get('sessionId')
    expect(sessionId).toBeTruthy()
    const url = `${API_BASE}/api/conversations/${sessionId}/ag-ui/snapshot?display=true`
    await expect
      .poll(async () => snapshot.parse(await apiGetJson(request, url)).runStatus)
      .toBe('interrupted')
    await expect(
      page.locator('form').filter({ has: page.locator('textarea[data-moldy-composer-input]') }),
    ).toBeInViewport({ ratio: 1 })
    await expect(page.getByRole('main').getByText(prompt, { exact: true })).toBeVisible()
    const checkProgress = async () => {
      const progress = page.locator('details[data-builder-progress]')
      await expect(progress).toHaveCount(1)
      const summary = progress.locator('summary')
      await expect(summary).toContainText('사용자 의도 분석')
      await summary.click()
      const steps = progress.getByRole('list', { name: '진행 상황' })
      await expect(steps.getByRole('listitem')).toHaveCount(8)
      await expect(steps.locator('[aria-current=step]')).toContainText('사용자 의도 분석')
      await summary.click()
    }
    await checkProgress()
    await page.reload()
    await expect(page.getByRole('main').getByText(prompt, { exact: true })).toHaveCount(1)
    await checkProgress()
    const options = page.getByRole('listbox')
    await options.getByRole('option').first().click()
    await page.getByRole('button', { name: '다음', exact: true }).click()
    await options.getByRole('option', { name: '전문적으로' }).click()
    await page.getByRole('button', { name: '다음', exact: true }).click()
    await options.getByRole('option', { name: '자세한 설명' }).click()
    const [answered] = await Promise.all([
      page.waitForResponse(
        (response) =>
          response.request().method() === 'POST' &&
          new URL(response.url()).pathname === `/api/conversations/${sessionId}/ag-ui/runs`,
      ),
      page.getByRole('button', { name: '완료', exact: true }).click(),
    ])
    expect(answered.ok()).toBe(true)
    expect(answered.headers()['content-type']).toContain('text/event-stream')
    const review = page.locator('[data-variant]').filter({ hasText: '· 검토 필요' })
    await review.getByText('도구 추천', { exact: true }).waitFor({ state: 'visible' })
    await expect
      .poll(() => streams.hasCompleted(answered.request()), { timeout: 30_000 })
      .toBe(true)
    const firstReview = snapshot.parse(await apiGetJson(request, url))
    expect(firstReview.runStatus).toBe('interrupted')
    expect(firstReview.interrupts).toMatchObject([
      {
        metadata: { moldy: { action_requests: [{ name: 'builder_review', args: { phase: 3 } }] } },
      },
    ])
    await page.reload()
    const phases = ['도구 추천', '실행 보조 기능 추천', '시스템 프롬프트']
    for (const [index, title] of phases.entries()) {
      await expect(review.getByText(title, { exact: true })).toBeVisible()
      const current = snapshot.parse(await apiGetJson(request, url))
      expect(current.runStatus).toBe('interrupted')
      expect(current.interrupts).toHaveLength(1)
      const [resume] = await Promise.all([
        page.waitForResponse(
          (r) =>
            r.request().method() === 'POST' &&
            new URL(r.url()).pathname === `/api/conversations/${sessionId}/ag-ui/runs`,
        ),
        page.getByRole('button', { name: '승인하고 진행', exact: true }).click(),
      ])
      expect(resume.ok()).toBe(true)
      expect(resume.headers()['content-type']).toContain('text/event-stream')
      const nextTitle = phases[index + 1]
      const nextReview = nextTitle
        ? review.getByText(nextTitle, { exact: true })
        : review.getByText('아바타 만들기', { exact: true })
      await nextReview.waitFor({ state: 'visible' })
      await expect
        .poll(() => streams.hasCompleted(resume.request()), {
          message: `${title} approval EOF`,
          timeout: 30_000,
        })
        .toBe(true)
      const saved = snapshot.parse(await apiGetJson(request, url))
      expect(saved.runStatus).toBe('interrupted')
      expect(saved.interrupts).toHaveLength(1)
      expect(saved.interrupts[0].id).not.toBe(current.interrupts[0].id)
      expect(saved.interrupts[0].reason).toBe('moldy.tool_approval')
    }
    const avatar = snapshot.parse(await apiGetJson(request, url))
    expect(avatar.interrupts).toMatchObject([
      {
        metadata: {
          moldy: {
            action_requests: [
              { name: 'avatar_proposal', args: { phase: 6, card_id: expect.any(String) } },
            ],
          },
        },
      },
    ])
    const [avatarAnswer] = await Promise.all([
      page.waitForResponse(
        (r) =>
          r.request().method() === 'POST' &&
          new URL(r.url()).pathname === `/api/conversations/${sessionId}/ag-ui/runs`,
      ),
      dressesUp
        ? dressUpWithCrown(page)
        : page.getByRole('button', { name: '넘어가기', exact: true }).click(),
    ])
    expect(avatarAnswer.ok()).toBe(true)
    await page.getByRole('button', { name: '최종 승인', exact: true }).waitFor({ state: 'visible' })
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect
      .poll(() => streams.hasCompleted(avatarAnswer.request()), { timeout: 30_000 })
      .toBe(true)
    let completedReads = 0
    await page.route(`**/api/builder/${sessionId}`, async (route) => {
      const response = await route.fetch()
      if (route.request().method() === 'GET' && (await response.json()).status === 'completed') {
        if (++completedReads <= failures) {
          await route.fulfill({ status: 503, json: { detail: 'Temporary status lookup failure' } })
          return
        }
      }
      await route.fulfill({ response })
    })
    const [finalResume, failedLookup] = await Promise.all([
      page.waitForResponse(
        (response) =>
          response.request().method() === 'POST' &&
          new URL(response.url()).pathname === `/api/conversations/${sessionId}/ag-ui/runs`,
      ),
      page.waitForResponse(
        (response) =>
          response.request().method() === 'GET' &&
          new URL(response.url()).pathname === `/api/builder/${sessionId}` &&
          response.status() === 503,
      ),
      page.getByRole('button', { name: '최종 승인', exact: true }).click(),
    ])
    expect(finalResume.ok()).toBe(true)
    expect(finalResume.headers()['content-type']).toContain('text/event-stream')
    expect(await failedLookup.json()).toEqual({ detail: 'Temporary status lookup failure' })
    await expect
      .poll(() => streams.hasCompleted(finalResume.request()), { timeout: 30_000 })
      .toBe(true)
    if (failures === 3) {
      const retry = page.getByRole('alert').getByRole('button', { name: '다시 시도', exact: true })
      await expect(retry).toBeVisible({ timeout: 15_000 })
      expect(completedReads).toBe(3)
      await retry.click()
    }
    const completed = z.object({ status: z.literal('completed'), agent_id: z.string().uuid() })
    const resource = `${API_BASE}/api/builder/${sessionId}`
    await expect
      .poll(async () => completed.safeParse(await apiGetJson(request, resource)).success, {
        timeout: 30_000,
      })
      .toBe(true)
    const agent = completed.parse(await apiGetJson(request, resource))
    if (dressesUp)
      expect(
        await apiGetJson(request, `${API_BASE}/api/agents/${agent.agent_id}/appearance`),
      ).toMatchObject({ version: 1, appearance: { head: 'crown' } })
    await expect(page).toHaveURL(/\/agents\/[\da-f-]+\/conversations\/new/, { timeout: 15_000 })
    expect(new URL(page.url()).pathname).toBe(`/agents/${agent.agent_id}/conversations/new`)
    expect(completedReads).toBe(failures + 1)
    await expect(
      page.locator(`[data-sidebar="sidebar"] a[href="/agents/${agent.agent_id}"]`),
    ).toBeVisible()
    const path = `/api/conversations/${sessionId}/ag-ui/runs`
    expect(started).toEqual([path])
    expect(resumed).toEqual(Array<string>(6).fill(path))
    expect(legacy).toEqual([])
  })
}

test('runs the conversational builder through AG-UI and resumes its saved questions and reviews', async ({
  request,
}) => {
  test.setTimeout(90_000)
  const csrf = await loginApi(request)
  const prompt = 'Create a Korean assistant that greets new visitors.'
  const response = await apiPostJson(request, `${API_BASE}/api/builder`, csrf, {
    user_request: prompt,
    client_request_id: randomUUID(),
  })
  const { id: sessionId } = z.object({ id: z.string().uuid() }).parse(response)
  const bound = await request.put(`${API_BASE}/api/builder/${sessionId}/conversation`, {
    headers: csrf,
  })
  expect(bound.status()).toBe(200)
  expect((await bound.json()).conversation_id).toBe(sessionId)
  const chat = `${API_BASE}/api/conversations/${sessionId}/ag-ui`

  function input(
    messages: readonly object[],
    resume?: readonly { interruptId: string; status: string; payload: object }[],
    runId: string = randomUUID(),
  ) {
    return {
      threadId: sessionId,
      runId,
      state: {},
      messages,
      tools: [],
      context: [],
      forwardedProps: {},
      ...(resume ? { resume } : {}),
    }
  }

  async function run(
    messages: readonly object[],
    resume?: readonly { interruptId: string; status: string; payload: object }[],
    runId: string = randomUUID(),
  ) {
    const result = await request.post(chat + '/runs', {
      headers: csrf,
      data: input(messages, resume, runId),
    })
    const wire = await result.text()
    expect(result.ok(), wire).toBeTruthy()
    expect(wire).toContain('"type":"RUN_STARTED"')
    if (!wire.includes('"type":"RUN_FINISHED"')) {
      const recovery = await request.get(chat + '/snapshot?display=true')
      const decoded = snapshot.safeParse(await recovery.json())
      const state = decoded.success
        ? {
            status: decoded.data.runStatus,
            interrupts: decoded.data.interrupts.map((i) => i.reason),
          }
        : { status: recovery.status() }
      expect(wire, `Saved recovery state: ${JSON.stringify(state)}`).toContain(
        '"type":"RUN_FINISHED"',
      )
    }
    return wire
  }

  const firstRunId = `agent-builder-initial:${sessionId}`
  const initial = [{ id: firstRunId, role: 'user', content: prompt }]
  await run(initial, undefined, firstRunId)
  await run(initial, undefined, firstRunId)
  const question = snapshot.parse(await apiGetJson(request, chat + '/snapshot?display=true'))
  expect(question).toMatchObject({
    threadId: sessionId,
    runStatus: 'interrupted',
    interrupts: [{ id: expect.any(String), reason: 'moldy.ask_user' }],
  })
  const pick = (id: string, type: string, message?: string) => ({
    interruptId: id,
    status: 'resolved',
    payload: { decisions: [{ type, ...(message ? { message } : {}) }] },
  })
  await run([], [pick(question.interrupts[0].id, 'respond', 'Greet Builder')])

  const review = snapshot.parse(await apiGetJson(request, chat + '/snapshot?display=true'))
  expect(review).toMatchObject({
    runStatus: 'interrupted',
    interrupts: [
      {
        id: expect.any(String),
        reason: 'moldy.tool_approval',
        metadata: { moldy: { action_requests: [{ name: 'builder_review', args: { phase: 3 } }] } },
      },
    ],
  })
  expect(review.interrupts[0].id).not.toBe(question.interrupts[0].id)
  const stale = await request.post(chat + '/runs', {
    headers: csrf,
    data: input([], [pick(question.interrupts[0].id, 'respond', 'Stale answer')]),
  })
  expect(stale.status()).toBe(409)
  await run([], [pick(review.interrupts[0].id, 'approve')])

  const nextReview = snapshot.parse(await apiGetJson(request, chat + '/snapshot?display=true'))
  expect(nextReview.interrupts[0]).toMatchObject({
    metadata: { moldy: { action_requests: [{ args: { phase: 4 } }] } },
  })
  expect(nextReview.interrupts[0].id).not.toBe(review.interrupts[0].id)
  await run([], [pick(nextReview.interrupts[0].id, 'approve')])

  async function openReview() {
    const saved = snapshot.parse(await apiGetJson(request, chat + '/snapshot?display=true'))
    expect(saved.runStatus).toBe('interrupted')
    return z
      .object({
        id: z.string(),
        metadata: z.object({
          moldy: z.object({
            action_requests: z.tuple([
              z.object({
                args: z.object({ phase: z.number(), card_id: z.string().optional() }).passthrough(),
              }),
            ]),
          }),
        }),
      })
      .parse(saved.interrupts[0])
  }
  const promptReview = await openReview()
  expect(promptReview.metadata.moldy.action_requests[0].args.phase).toBe(5)
  await run([], [pick(promptReview.id, 'approve')])
  const avatarReview = await openReview()
  const card = avatarReview.metadata.moldy.action_requests[0].args
  expect(card).toMatchObject({ phase: 6, card_id: expect.any(String) })
  const staleSkip = JSON.stringify({ choice: 'skip', card_id: randomUUID() })
  const rejected = await request.post(chat + '/runs', {
    headers: csrf,
    data: input([], [pick(avatarReview.id, 'respond', staleSkip)]),
  })
  expect(rejected.status()).toBe(409)
  const skip = JSON.stringify({ choice: 'skip', card_id: card.card_id })
  await run([], [pick(avatarReview.id, 'respond', skip)])
  const finalReview = await openReview()
  expect(finalReview.metadata.moldy.action_requests[0].args.phase).toBe(8)
  const finalRunId = randomUUID()
  const finalAnswer = [pick(finalReview.id, 'approve')]
  await run([], finalAnswer, finalRunId)
  const completed = z
    .object({ status: z.literal('completed'), agent_id: z.string().uuid() })
    .parse(await apiGetJson(request, `${API_BASE}/api/builder/${sessionId}`))
  await run([], finalAnswer, finalRunId)
  expect(await apiGetJson(request, `${API_BASE}/api/builder/${sessionId}`)).toMatchObject(completed)
  expect((await request.get(`${API_BASE}/api/agents/${completed.agent_id}`)).status()).toBe(200)
})
