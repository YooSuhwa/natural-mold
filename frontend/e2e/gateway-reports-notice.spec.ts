import { buffer } from 'node:stream/consumers'
import type { Page } from '@playwright/test'
import { parse } from 'csv-parse/sync'
import { z } from 'zod'

import ko from '../messages/ko.json'
import { API_BASE, apiDeleteOk, apiGetJson } from './fixtures'
import { createMemberAgent, expect, reportPrompt, test } from './helpers/gateway-reports'
import { SEEDED_SCRIPTED_MODEL_NAME } from './helpers/scripted-model'
import {
  expectSavedScriptedReply,
  sendMessageForRun,
  waitForRunStatus,
} from './langgraph-v3-helpers'
import { userMessageBubble } from './message-bubble'

const mobile = { width: 390, height: 844 }
const desktop = { width: 1440, height: 960 }
const question = 'E2E_TOKEN_USAGE_STREAM 회의에서 정한 안건을 정리해 주세요.'
const answer = 'E2E token usage isolated conversation response.'

async function notice(page: Page) {
  const text = ko.chat.page.aiAnswerNotice
  const label = page.locator('p').filter({ hasText: text })
  await expect(label).toHaveText(text, { timeout: 30_000 })
  await expect(label).toBeVisible()
  await label.scrollIntoViewIfNeeded()
  await expect(label).toBeInViewport()
  await expect(label.locator('a')).toHaveCount(0)
}

async function share(page: Page) {
  await page.getByRole('main').getByRole('button', { name: ko.chat.page.menu, exact: true }).click()
  await page
    .getByRole('menuitem', { name: ko.sidebar.agents.conversationActions.menu.share, exact: true })
    .click()
  const dialog = page.getByRole('dialog', { name: ko.share.title })
  await dialog.getByRole('button', { name: ko.share.create }).click()
  const input = dialog.getByRole('textbox', { name: ko.share.linkLabel })
  await expect(input).toBeVisible()
  const link = new URL(await input.inputValue())
  expect(link.origin).toBe(new URL(page.url()).origin)
  expect(link.pathname.startsWith('/shared/')).toBe(true)
  return link.href
}

async function revoke(page: Page, visitor: Page) {
  const dialog = page.getByRole('dialog', { name: ko.share.title })
  await dialog.getByRole('button', { name: ko.share.revoke }).click()
  await expect(dialog.getByRole('button', { name: ko.share.create })).toBeEnabled()
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await visitor.reload()
  await expect(visitor.getByText(ko.sharedConversation.error.title)).toBeVisible()
  await expect(visitor.locator('[data-slot="moldy-shared-transcript"]')).toHaveCount(0)
}

test('새 대화와 공유 화면에서 AI 안내를 확인하고 공유 해제 뒤 새 답변을 다시 공유한다', async ({
  browser,
  page,
  reports,
  request,
}) => {
  test.setTimeout(180_000)
  const { conversationId, chatPath, csrf } = reports
  await page.setViewportSize(desktop)
  await page.goto('/')
  await notice(page)
  await page.goto(chatPath)
  await expect(page.getByText(ko.chat.page.emptyState)).toBeVisible()
  await notice(page)
  const guest = await browser.newContext({
    storageState: { cookies: [], origins: [] },
    viewport: mobile,
  })
  const visitor = await guest.newPage()
  const transcript = visitor.locator('[data-slot="moldy-shared-transcript"]')
  const summary = visitor.locator('[data-slot="share-hero-summary"]')
  try {
    const empty = await share(page)
    await visitor.goto(empty)
    await expect(visitor.getByText(ko.sharedConversation.empty)).toBeVisible({ timeout: 30_000 })
    await notice(visitor)
    await expect(summary).toBeVisible()
    await expect(summary).not.toContainText(/분 (읽기|이내)/)
    await expect(transcript).toHaveCount(0)
    await revoke(page, visitor)

    const run = await sendMessageForRun(page, conversationId, question)
    await waitForRunStatus(request, conversationId, run, 'completed')
    await expectSavedScriptedReply(page, request, conversationId, run, answer)
    const model = ko.chat.activity.modelUsed.replace('{name}', SEEDED_SCRIPTED_MODEL_NAME)
    const runSummary = page.getByTestId('run-summary')
    await expect(runSummary).toHaveAttribute('data-run-id', run)
    await expect(runSummary).toContainText(model)
    await notice(page)
    await page.setViewportSize(mobile)
    await page.reload()
    await expect(userMessageBubble(page, question)).toBeVisible({ timeout: 30_000 })
    await expect(runSummary).toContainText(model)
    await notice(page)
    await page.setViewportSize(desktop)

    const published = await share(page)
    expect(published === empty).toBe(false)
    await visitor.reload()
    await expect(visitor.getByText(ko.sharedConversation.error.title)).toBeVisible()
    await visitor.goto(published)
    await expect(transcript).toContainText(question, { timeout: 30_000 })
    await expect(transcript).toContainText(answer)
    await expect(summary).toContainText(ko.sharedConversation.readingTime.underOneMinute)
    await expect(visitor.getByRole('textbox')).toHaveCount(0)
    await notice(visitor)
    await visitor.setViewportSize(desktop)
    await visitor.reload()
    await expect(transcript).toContainText(answer)
    await notice(visitor)
    await revoke(page, visitor)
    await expect(visitor.getByText(answer)).toHaveCount(0)
  } finally {
    await guest.close()
    await apiDeleteOk(request, API_BASE + '/api/conversations/' + conversationId + '/share', csrf)
  }
})

const registerRow = z.object({
  '에이전트 ID': z.string().uuid(),
  '에이전트 이름': z.string(),
  '조직 ID': z.string().uuid(),
  '소유자 ID': z.string().uuid(),
  '연결 계정': z.string(),
  권한: z.string(),
  '최고 위험 등급': z.string().regex(/^[0-3]$/),
  '마지막 실행 (UTC)': z.string(),
  '모델 (출처·버전)': z.string(),
  '도구 (출처·버전·등급)': z.string(),
  '스킬 (출처·버전)': z.string(),
})

async function downloadRegister(page: Page, endpoint: string) {
  const button = page.getByRole('button', { name: ko.appSettings.audit.downloadAgentRegister })
  await expect(button).toBeEnabled()
  const [file, response] = await Promise.all([
    page.waitForEvent('download'),
    page.waitForResponse((r) => new URL(r.url()).pathname === endpoint),
    button.click(),
  ])
  expect(response.status()).toBe(200)
  expect(response.headers()['content-type']).toMatch(/^text\/csv\b/)
  expect(response.headers()['content-disposition']).toContain('attachment')
  expect(file.suggestedFilename()).toBe('agent-register.csv')
  const bytes = await buffer(await file.createReadStream())
  expect(await file.failure()).toBeNull()
  expect(bytes.subarray(0, 3).toString('hex')).toBe('efbbbf')
  const csv = bytes.toString('utf8')
  for (const privateText of [reportPrompt, question, answer]) {
    expect(csv.includes(privateText), '대장에 대화 본문이나 시스템 지시가 포함됐습니다.').toBe(
      false,
    )
  }
  return registerRow.array().parse(parse(csv, { columns: true, bom: true }))
}

test('회사의 활성 에이전트 대장을 내려받아 소유자, 모델, 마지막 실행과 보관 반영을 확인한다', async ({
  page,
  request,
  reports,
  member,
}) => {
  test.setTimeout(150_000)
  const { org, actorId, agent, conversationId, chatPath, modelId } = reports
  const endpoint = '/api/tenants/' + org.tenant_id + '/agent-register'
  expect((await member.page.request.get(API_BASE + endpoint)).status()).toBe(403)
  await page.goto(chatPath)
  const run = await sendMessageForRun(page, conversationId, question)
  await waitForRunStatus(request, conversationId, run, 'completed')
  const saved = await apiGetJson(
    request,
    API_BASE + '/api/conversations/' + conversationId + '/runs/' + run,
  )
  expect(saved).toMatchObject({ id: run, model_name: SEEDED_SCRIPTED_MODEL_NAME })
  const startedAt = z.object({ started_at: z.string() }).parse(saved).started_at
  const second = await createMemberAgent(member, modelId)
  try {
    await page.goto('/settings/company/audit')
    const rows = await downloadRegister(page, endpoint)
    const used = rows.find((row) => row['에이전트 ID'] === agent.id)
    if (!used) throw new Error('회사 대장에서 실행한 에이전트를 찾을 수 없습니다.')
    expect(used).toMatchObject({
      '에이전트 이름': agent.name,
      '조직 ID': org.id,
      '소유자 ID': actorId,
    })
    expect(used['마지막 실행 (UTC)']).toMatch(/(Z|\+00:00)$/)
    expect(Number.isFinite(Date.parse(startedAt))).toBe(true)
    expect(Date.parse(used['마지막 실행 (UTC)'])).toBe(Date.parse(startedAt))
    const model = used['모델 (출처·버전)']
    expect(model).toContain('e2e_scripted')
    expect(model).toContain(SEEDED_SCRIPTED_MODEL_NAME)
    expect(model).toContain(modelId)
    expect(model).toMatch(/버전 \S+/)
    expect(rows.find((row) => row['에이전트 ID'] === second.id)).toMatchObject({
      '에이전트 이름': second.name,
      '소유자 ID': member.userId,
      '마지막 실행 (UTC)': '',
    })
  } finally {
    await apiDeleteOk(member.page.request, API_BASE + '/api/agents/' + second.id, member.csrf)
  }
  await page.setViewportSize(mobile)
  await page.reload()
  const updated = await downloadRegister(page, endpoint)
  expect(updated.some((row) => row['에이전트 ID'] === second.id)).toBe(false)
  expect(updated.find((row) => row['에이전트 ID'] === agent.id)).toMatchObject({
    '에이전트 이름': agent.name,
    '소유자 ID': actorId,
  })
})
