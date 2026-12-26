import { z } from 'zod'
import { API_BASE, apiGetJson, dismissWelcomeDialogs, expect, loginApi, test } from './fixtures'
import {
  clickAndWait,
  gateChoice,
  saveGate,
  settingsPath,
  waitForApp,
} from './helpers/gateway-controls'
import {
  checkSharedContacts,
  createReviewChat,
  gateReviewItems,
  preparePreviousReviews,
  reviewPreference,
  reviewVersion,
  withReviewCompany,
} from './helpers/gateway-controls-reviews'
import { sendMessage, sendMessageForRun, waitForRunStatus } from './langgraph-v3-helpers'

const input = 'agenda@example.invalid'
const output = 'fixture.output@example.invalid'
const prompt = 'E2E_CONVERSATION_GATE 제품 회의 연락처 ' + input
const counts = z.object({
  items: z.array(z.object({ entity: z.string(), inputs: z.number(), outputs: z.number() })),
})

test('an administrator switches observation on, counts corrected reviews and applies protection only after save', async ({
  page,
  browser,
}) => {
  test.setTimeout(480_000)
  const request = page.request
  const headers = await loginApi(request)
  const get = (path: string) => apiGetJson(request, API_BASE + path)
  await withReviewCompany(request, headers, async (company, agentId) => {
    const gate = company + '/guardrails/conversation-gate'
    const summary = company + '/conversation-gate/summary'
    const observe = gateChoice(page, '진입 검사', '관찰')
    const enforce = gateChoice(page, '진입 검사', '강제 적용')
    const decision = page.getByRole('group', { name: '이메일 감지 1건' })
    const createChat = (title: string) => createReviewChat(request, headers, agentId, title)
    const chat = (id: string) => '/agents/' + agentId + '/conversations/' + id
    const user = page.locator('[data-moldy-message-role="user"]')
    const reply = page.locator('[data-moldy-message-role="assistant"]')
    const messages = (id: string) => get('/api/conversations/' + id + '/messages')
    const checkSummary = async (total: number, wrong: number, eligible: boolean) => {
      await page.goto(settingsPath)
      const result = await get(summary)
      expect(result).toMatchObject({
        days: 14,
        confirmed_count: total,
        incorrect_count: wrong,
        false_positive_rate: total ? wrong / total : null,
        can_enforce: eligible,
        review_required: true,
      })
      const serialized = JSON.stringify(result)
      for (const privateField of [input, output, 'audit_event_id', 'message_id']) {
        expect(serialized).not.toContain(privateField)
      }
      const rate = total
        ? new Intl.NumberFormat('ko', { style: 'percent', maximumFractionDigits: 2 }).format(
            wrong / total,
          )
        : '—'
      await expect(page.getByRole('heading', { name: '최근 14일간의 관찰 결과' })).toBeVisible(
        waitForApp,
      )
      await expect(
        page.getByText('확인 ' + total + '건 · 틀림 ' + wrong + '건 (' + rate + ')', {
          exact: true,
        }),
      ).toBeVisible(waitForApp)
      await expect(observe).toHaveAttribute('aria-pressed', 'true')
      await expect(
        gateChoice(page, '도구 카드, 공유 링크와 실행 기록', '그대로 표시'),
      ).toHaveAttribute('aria-pressed', 'true')
      if (eligible) await expect(enforce).toBeEnabled(waitForApp)
      else await expect(enforce).toBeDisabled(waitForApp)
      expect(await get(gate)).toMatchObject({
        configured: { web_mode: 'observe', display_restriction: 'none' },
        effective: { web_ingress: 'observe', web_output: 'observe' },
      })
    }

    const setReview = async (enabled: boolean) => {
      await page.goto('/settings/appearance')
      const toggle = page.getByRole('switch', { name: '검토에 참여하기', exact: true })
      await expect(toggle).toHaveAttribute('aria-checked', String(!enabled), waitForApp)
      await clickAndWait(toggle, 'PATCH', '/api/me/settings')
      await page.reload()
      await expect(toggle).toHaveAttribute('aria-checked', String(enabled), waitForApp)
      expect((await reviewPreference(request)).value).toBe(enabled)
    }

    const first = await createChat('제품 회의 안건')
    const reviews = '/api/conversations/' + first + '/gate-feedback'
    const vote = async (correct: boolean) => {
      const before = gateReviewItems
        .parse(await get(reviews))
        .items.find((item) => item.entity === 'EMAIL')
      if (!before) throw new Error('Missing reviewable contact on own message')
      expect(before).toMatchObject({ count: 1, correct: correct ? false : null })
      const button = decision.getByRole('button', { name: correct ? '맞음' : '틀림' })
      const response = await clickAndWait(button, 'POST', reviews, 204)
      expect(await response.request().headerValue('if-match')).toBe(
        reviewVersion(before.updated_at),
      )
      await expect(button).toHaveAttribute('aria-pressed', 'true', waitForApp)
      const saved = await get(reviews)
      expect(JSON.stringify(saved)).not.toContain(input)
      const after = gateReviewItems.parse(saved).items.find((item) => item.entity === 'EMAIL')
      if (!after) throw new Error('Missing stored review on own message')
      expect(after).toMatchObject({ audit_event_id: before.audit_event_id, correct, count: 1 })
      expect(await response.headerValue('etag')).toBe(reviewVersion(after.updated_at))
      await page.reload()
      await expect(button).toHaveAttribute('aria-pressed', 'true', waitForApp)
    }

    const sendAndRead = async (id: string, protectedChat: boolean) => {
      await page.goto(chat(id))
      const run = await sendMessageForRun(page, id, prompt)
      await waitForRunStatus(request, id, run, 'completed', 90_000)
      const check = async () => {
        await expect(user).toContainText(protectedChat ? '[이메일]' : input, waitForApp)
        await expect(reply).toContainText('Gate stream complete.', waitForApp)
        await expect(reply).toContainText(protectedChat ? '[이메일]' : output)
        if (protectedChat) {
          await expect(user).not.toContainText(input)
          await expect(reply).not.toContainText(output)
        }
      }
      await check()
      await page.reload()
      await check()
      const stored = JSON.stringify(await messages(id))
      if (protectedChat) {
        expect(stored).toContain('[이메일]')
        expect(stored).not.toContain(input)
        expect(stored).not.toContain(output)
      } else {
        expect(stored).toContain(input)
        expect(stored).toContain(output)
      }
    }

    await test.step('Observe the first user message and the assembled reply without changing either', async () => {
      await page.goto(settingsPath)
      await expect(gateChoice(page, '진입 검사', '사용 안 함')).toHaveAttribute(
        'aria-pressed',
        'true',
        waitForApp,
      )
      await observe.click()
      await saveGate(
        page,
        gate,
        gateChoice(page, '도구 카드, 공유 링크와 실행 기록', '그대로 표시'),
      )
      await checkSummary(0, 0, false)
      const emails = async () =>
        counts.parse(await get(summary)).items.filter((row) => row.entity === 'EMAIL')
      const baseline = await emails()
      await sendAndRead(first, false)
      await expect(decision).toHaveCount(0)
      expect(await get(reviews)).toEqual({ items: [] })
      const rows = await emails()
      for (const side of ['inputs', 'outputs'] as const) {
        const initial = baseline.reduce((total, row) => total + row[side], 0)
        expect(rows.reduce((total, row) => total + row[side], 0)).toBe(initial + 1)
      }
      await checkSummary(0, 0, false)
      await page.locator('summary').filter({ hasText: '날짜와 유형별 감지 건수' }).click()
      const table = page.getByRole('table', { name: '날짜와 유형별 감지 건수' })
      await expect(table.getByText('이메일', { exact: true }).first()).toBeVisible(waitForApp)
      await expect(table).not.toContainText(input)
      await expect(table).not.toContainText(output)
    })

    await setReview(true)
    const markFourIncorrect =
      await test.step('Prepare 199 prior reviews of scripted chat messages', () =>
        preparePreviousReviews(request, headers, agentId))
    await checkSummary(199, 0, false)
    await markFourIncorrect()
    await page.goto(chat(first))
    await vote(false)
    await checkSummary(200, 5, false)
    await page.goto(chat(first))
    await vote(true)
    await checkSummary(200, 4, true)
    await saveGate(page, gate, enforce)
    expect(await get(gate)).toMatchObject({
      configured: {
        web_mode: 'enforce',
        display_restriction: 'protected',
        on_detection: 'redact',
        entity_actions: { PERSON: 'observe', ADDRESS: 'observe' },
      },
      effective: { web_ingress: 'enforce', web_output: 'enforce' },
    })
    const masked = await createChat('강제 적용 후 연락처')
    await sendAndRead(masked, true)
    await test.step('Share the masked question and reply with a signed-out reader, then revoke access', () =>
      checkSharedContacts(page, browser, masked, { input, output }))
    await setReview(false)
    expect(await get(reviews)).toEqual({ items: [] })
    await page.goto(chat(first))
    await expect(reply).toContainText('Gate stream complete.', waitForApp)
    await expect(decision).toHaveCount(0)

    await page.goto(settingsPath)
    await saveGate(page, gate, gateChoice(page, '개인정보를 감지했을 때', '전체 차단'))
    const blocked = await createChat('발송 전 차단')
    await page.goto(chat(blocked))
    const [denied] = await Promise.all([
      page.waitForResponse(
        (response) =>
          response.request().method() === 'POST' &&
          new URL(response.url()).pathname === '/api/conversations/' + blocked + '/ag-ui/runs',
        waitForApp,
      ),
      sendMessage(page, prompt),
    ])
    expect(denied.status()).toBe(422)
    expect(await denied.json()).toMatchObject({
      error: { code: 'CONVERSATION_GATE_POLICY_BLOCKED' },
    })
    await expect(
      page.getByText('개인정보 보호 정책에 따라 이 메시지를 처리할 수 없어요.').first(),
    ).toBeVisible(waitForApp)
    expect(JSON.stringify(await messages(blocked))).not.toContain(input)
    const retry = await sendMessageForRun(page, blocked, '회의 순서를 정리해 주세요.')
    await waitForRunStatus(request, blocked, retry, 'completed')
    await expect(reply).toContainText('E2E scripted document model is ready.', waitForApp)

    await page.goto(settingsPath)
    await saveGate(page, gate, gateChoice(page, '진입 검사', '사용 안 함'))
    await sendAndRead(await createChat('보호 해제 후 연락처'), false)
    const saved = JSON.stringify(await messages(masked))
    expect(saved).toContain('[이메일]')
    expect(saved).not.toContain(input)
    expect(saved).not.toContain(output)
    expect(await get(gate)).toMatchObject({ configured: { web_mode: 'off' } })
  })
})

test('a missing required detector stops a message from an open chat and restoring the rules lets it through', async ({
  page,
}) => {
  test.setTimeout(180_000)
  const request = page.request
  const headers = await loginApi(request)
  await withReviewCompany(request, headers, async (company, agentId) => {
    const gate = company + '/guardrails/conversation-gate'
    const id = await createReviewChat(request, headers, agentId, '필수 검사기 확인')
    const path = '/api/conversations/' + id
    const question = '가을 행사 준비 일정을 정리해 주세요.'
    const settings = await page.context().newPage()
    try {
      await dismissWelcomeDialogs(settings)
      await page.goto('/agents/' + agentId + '/conversations/' + id)
      const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
      await expect(composer).toBeEnabled(waitForApp)
      await settings.goto(settingsPath)
      await saveGate(settings, gate, gateChoice(settings, '진입 검사', '관찰'))
      await saveGate(
        settings,
        gate,
        gateChoice(settings, '필수 검사기', '설치 내부의 한국어 모델로 검사'),
      )
      await expect(
        settings.getByText('필수 한국어 검사기를 사용할 수 없어 처리를 보류합니다.').first(),
      ).toBeVisible(waitForApp)
      expect(await apiGetJson(request, API_BASE + gate)).toMatchObject({
        configured: { required_detector: 'kr_model' },
        required_detector_ready: false,
        effective: { web_ingress: 'paused', web_output: 'paused' },
      })
      const [denied] = await Promise.all([
        page.waitForResponse(
          (response) =>
            response.request().method() === 'POST' &&
            new URL(response.url()).pathname === path + '/ag-ui/runs',
          waitForApp,
        ),
        sendMessage(page, question),
      ])
      expect(denied.status()).toBe(503)
      expect(await denied.json()).toMatchObject({
        error: { code: 'CONVERSATION_GATE_DETECTOR_UNAVAILABLE' },
      })
      await expect(page.getByText(/개인정보 보호 검사를 완료하지 못했어요/).first()).toBeVisible(
        waitForApp,
      )
      await saveGate(settings, gate, gateChoice(settings, '필수 검사기', '공통·한국어 규칙'))
      expect(await apiGetJson(request, API_BASE + gate)).toMatchObject({
        configured: { required_detector: 'common' },
        effective: { web_ingress: 'observe', web_output: 'observe' },
      })
      const messages = API_BASE + path + '/messages'
      expect(JSON.stringify(await apiGetJson(request, messages))).not.toContain(question)
      await page.reload()
      const run = await sendMessageForRun(page, id, question)
      await waitForRunStatus(request, id, run, 'completed')
      await page.reload()
      await expect(page.locator('[data-moldy-message-role="user"]')).toContainText(
        question,
        waitForApp,
      )
      await expect(page.locator('[data-moldy-message-role="assistant"]')).toContainText(
        'E2E scripted document model is ready.',
        waitForApp,
      )
    } finally {
      await settings.close()
    }
  })
})
