import type { APIRequestContext, Page } from '@playwright/test'
import { z } from 'zod'

import { apiGetJson, apiJson, expect, loginApi, test } from './fixtures'
import { readAgUiRunInput } from './helpers/ag-ui-run-receipt'
import { readAgUiSnapshot } from './helpers/chat-history-evidence'
import {
  companyPolicyUrl,
  restoreCompanyPolicy,
  saveCompanyPolicy,
} from './helpers/company-guardrails'
import { composer, createGatewayChat, expectAnswer, ready, send } from './helpers/gateway-basics'
import { gateChoice } from './helpers/gateway-controls'

const gate = z.object({
  configured: z.record(z.string(), z.unknown()),
  effective: z.object({ web_ingress: z.string(), web_output: z.string() }),
})

async function restoreGate(
  request: APIRequestContext,
  url: string,
  original: z.infer<typeof gate>,
) {
  const headers = await loginApi(request)
  const current = await request.get(url)
  const data =
    original.effective.web_output === 'not_applied'
      ? { ...original.configured, web_mode: 'off', prohibit_original: false }
      : original.configured
  const response = await request.put(url, {
    headers: { ...headers, 'If-Match': current.headers().etag },
    data,
  })
  expect(gate.parse(await apiJson(response, 'restore chat protection')).configured).toEqual(data)
}

async function publish(page: Page, url: string, mode: 'observe' | 'enforce' | 'off') {
  const label = { observe: '관찰', enforce: '강제 적용', off: '사용 안 함' }[mode]
  await page.goto('/settings/company/guardrails')
  const selected = gateChoice(page, '진입 검사', label)
  await selected.click()
  if (mode === 'observe') {
    await gateChoice(page, '도구 카드, 공유 링크와 실행 기록', '민감한 내용 가리기').click()
  } else if (mode === 'enforce') {
    await gateChoice(page, '개인정보를 감지했을 때', '전체 차단').click()
    await page.getByRole('switch', { name: '원문 보관 금지' }).click()
  }
  const [saved] = await Promise.all([
    page.waitForResponse((r) => r.url() === url && r.request().method() === 'PUT'),
    page.getByRole('button', { name: '채팅 보호 설정 저장' }).click(),
  ])
  expect(saved.status()).toBe(200)
  expect(gate.parse(await saved.json())).toMatchObject({
    configured: {
      web_mode: mode,
      prohibit_original: mode === 'enforce',
      ...(mode === 'enforce' ? { on_detection: 'block' } : {}),
    },
    effective: { web_ingress: mode, web_output: mode },
  })
  await page.reload()
  await expect(selected).toHaveAttribute('aria-pressed', 'true', ready)
}

test('회사가 kr-minimum을 적용해도 일반 한국어 요청을 그대로 읽고 이어 쓴다', async ({
  page,
  request,
}) => {
  test.setTimeout(150_000)
  const chat = await createGatewayChat(request, '한국어 주문 기록')
  const previous = await saveCompanyPolicy(request)
  try {
    await page.goto('/settings/company/guardrails')
    await page.getByRole('button', { name: '강제', exact: true }).click()
    await page.getByLabel('기본 템플릿').click()
    await page.getByRole('option', { name: /kr-minimum/ }).click()
    await page.getByRole('button', { name: '정책 저장', exact: true }).click()
    await expect
      .poll(() => apiGetJson(request, previous.url), ready)
      .toMatchObject({
        mode: 'enforced',
        default_template: 'builtin:kr-minimum',
      })
    await page.goto('/agents/' + chat.agentId + '/settings')
    await page.getByRole('tab', { name: '설정', exact: true }).click()
    await expect(page.getByTestId('agent-guardrail-effective')).toContainText('kr-minimum', ready)
    await page.goto(chat.path)
    const prompt = '지난주 주문 내역을 확인하고 배송이 늦어진 상품을 알려 주세요.'
    const first = await send(page, chat.id, prompt)
    await expectAnswer(page, chat, first.runId, 'E2E scripted document model is ready.')
    await page.reload()
    await expect(page.locator('[data-moldy-message-role="user"]')).toContainText(prompt, ready)
    const followUp = '배송 예정일도 함께 알려 주세요.'
    const next = await send(page, chat.id, followUp)
    await expectAnswer(page, chat, next.runId, 'E2E scripted document model is ready.')
    expect(await chat.messages()).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ role: 'user', content: prompt }),
        expect.objectContaining({ role: 'user', content: followUp }),
      ]),
    )
  } finally {
    await restoreCompanyPolicy(request, previous)
    await chat.dispose()
  }
})

test('관찰 중 작성한 대화는 전체 차단 후에도 가려서 읽고 새 개인정보 입력만 거절한다', async ({
  page,
  request,
}) => {
  test.setTimeout(180_000)
  const chat = await createGatewayChat(request, '대화 보호 기록 확인')
  const url = (await companyPolicyUrl(request)) + '/conversation-gate'
  const original = gate.parse(await apiJson(await request.get(url), 'read chat protection'))
  const email = 'archive@example.com'
  const prompt = 'Archive contact ' + email
  const reply = 'E2E scripted document model is ready.'
  const masked = 'Archive contact [이메일]'
  const storedUser = page
    .locator('[data-moldy-message-role="user"]')
    .filter({ hasText: 'Archive contact' })
  try {
    await publish(page, url, 'observe')
    await page.goto(chat.path)
    const first = await send(page, chat.id, prompt)
    await expectAnswer(page, chat, first.runId, reply)
    await page.reload()
    await expect(storedUser).toContainText(prompt, ready)
    expect(await chat.messages()).toContainEqual(
      expect.objectContaining({ role: 'user', content: prompt }),
    )

    await publish(page, url, 'enforce')
    await page.goto(chat.path)
    await expect(storedUser).toContainText(masked, ready)
    await expect(page.locator('body')).not.toContainText(email)
    const snapshot = await readAgUiSnapshot(request, chat.id)
    expect(JSON.stringify(snapshot.raw)).not.toContain(email)
    expect(snapshot.messages).toContainEqual(
      expect.objectContaining({ role: 'user', content: masked }),
    )

    const denied = 'New contact current@example.com'
    await composer(page).fill(denied)
    const [blocked] = await Promise.all([
      page.waitForResponse(
        (response) =>
          readAgUiRunInput(response.request(), chat.id)?.messages.at(-1)?.content === denied,
      ),
      composer(page).press('Enter'),
    ])
    expect(blocked.status()).toBe(422)
    expect(await blocked.json()).toMatchObject({
      error: { code: 'CONVERSATION_GATE_POLICY_BLOCKED' },
    })
    await expect(
      page.getByText('개인정보 보호 정책에 따라 이 메시지를 처리할 수 없어요.').first(),
    ).toBeVisible(ready)
    expect(JSON.stringify(await chat.messages())).not.toContain('current@example.com')

    const next = await send(page, chat.id, 'E2E_TOKEN_USAGE_STREAM')
    const answer = 'E2E token usage isolated conversation response.'
    await expectAnswer(page, chat, next.runId, answer)
    await page.reload()
    await expect(page.getByText(answer, { exact: true })).toBeVisible(ready)
    await expect(storedUser).toContainText(masked, ready)
    const transcript = await chat.messages()
    expect(transcript).toContainEqual(expect.objectContaining({ role: 'user', content: masked }))
    expect(JSON.stringify(transcript)).not.toContain('example.com')

    await publish(page, url, 'off')
    await page.goto(chat.path)
    const afterOff = await send(page, chat.id, 'Contact allowed@example.com')
    await expectAnswer(page, chat, afterOff.runId, reply)
    await page.reload()
    await expect(page.getByText('Contact allowed@example.com', { exact: true })).toBeVisible(ready)
  } finally {
    await restoreGate(request, url, original)
    await chat.dispose()
  }
})
