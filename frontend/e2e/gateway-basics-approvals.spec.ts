import type { APIRequestContext, Page } from '@playwright/test'
import { z } from 'zod'

import { API_BASE, apiGetJson, expect, test } from './fixtures'
import { sendMessage } from './langgraph-v3-helpers'
import {
  acceptedPhysicalRun,
  readAgUiRunInput,
  waitForAgUiStart,
} from './helpers/ag-ui-run-receipt'
import { readAgUiSnapshot, snapshotToolCalls } from './helpers/chat-history-evidence'
import { restoreCompanyPolicy, saveCompanyPolicy } from './helpers/company-guardrails'
import { createGatewayChat, ready, requireScriptedStack, send } from './helpers/gateway-basics'

const file = 'e2e-runtime-policy-artifact.md'
const prompt = 'E2E_APPROVED_GOAL_FILE'
const approval = z.object({
  runStatus: z.literal('interrupted'),
  physicalInterruptRunId: z.string(),
  interrupts: z.tuple([
    z.object({ id: z.string().min(1), reason: z.literal('moldy.tool_approval') }),
  ]),
})

async function relaxApprovals(page: Page, agentId: string) {
  await page.goto('/agents/' + agentId + '/settings')
  await page.getByRole('tab', { name: '설정', exact: true }).click()
  const panel = page.locator('section[aria-labelledby="tool-approval-title"]')
  const effective = panel.getByRole('list', { name: '파일 쓰기 실제 적용' })
  await expect(effective).toContainText('채팅 · 묻기', ready)
  await panel.getByLabel('채팅').selectOption('auto')
  const [updated] = await Promise.all([
    page.waitForResponse(
      (r) =>
        r.request().method() === 'PATCH' &&
        r.url() === API_BASE + '/api/agents/' + agentId + '/tool-approval',
    ),
    page.getByRole('button', { name: '승인 설정 저장', exact: true }).click(),
  ])
  expect(updated.ok()).toBe(true)
  await expect(effective).toContainText('채팅 · 자동', ready)
  await page.reload()
  await page.getByRole('tab', { name: '설정', exact: true }).click()
  await expect(effective).toContainText('채팅 · 자동', ready)
}

async function artifacts(request: APIRequestContext, api: string) {
  return z
    .array(z.object({ id: z.string(), display_name: z.string(), status: z.string() }))
    .parse(await apiGetJson(request, api + '/artifacts'))
}

async function verifyFile(request: APIRequestContext, api: string, filename: string) {
  const item = (await artifacts(request, api)).find((entry) => entry.display_name === filename)
  if (!item) throw new Error('Missing saved artifact ' + filename)
  expect(item.status).toBe('ready')
  expect(await apiGetJson(request, api + '/artifacts/' + item.id + '/content')).toMatchObject({
    text: 'E2E runtime artifact final content.\n',
  })
}

for (const decision of ['reject', 'approve'] as const) {
  const label = decision === 'reject' ? '거절' : '승인'
  test(
    '자동 실행으로 바꿔도 기존 파일 쓰기 요청에만 ' + label + ' 결정을 적용한다',
    async ({ page, request }) => {
      test.setTimeout(160_000)
      requireScriptedStack()
      const saved = await saveCompanyPolicy(request)
      const chat = await createGatewayChat(request, '문서 작성 확인 ' + label, {
        version: 1,
        filesystem: { mode: 'artifact_write' },
        todo: { enabled: true },
        summarization: { mode: 'auto' },
        tool_approval: { paths: { chat: 'ask_all' } },
      })
      try {
        const toolRisk = z.record(z.string(), z.string()).parse(saved.body.tool_risk)
        await restoreCompanyPolicy(request, {
          url: saved.url,
          body: { ...saved.body, tool_risk: { ...toolRisk, write_internal: 'approval_relaxable' } },
        })
        await page.goto(chat.path)
        const first = await send(page, chat.id, prompt)
        const card = page.getByTestId('approval-action-0')
        await expect(card).toContainText('파일 쓰기', ready)
        await expect(card).toContainText(file)
        const before = await readAgUiSnapshot(request, chat.id)
        const pending = approval.parse(before.raw)
        expect(pending.physicalInterruptRunId).toBe(first.runId)
        const call = snapshotToolCalls(before.messages).find(
          (entry) => entry.function.name === 'write_file',
        )
        if (!call) throw new Error('Missing file write on the approval card')
        expect(JSON.parse(call.function.arguments)).toMatchObject({
          file_path: '/conversations/' + chat.id + '/' + file,
        })
        expect(await artifacts(request, chat.api)).toEqual([])

        await relaxApprovals(page, chat.agentId)
        await page.goto(chat.path)
        await expect(card).toContainText(file, ready)
        if (decision === 'reject') {
          await page.getByRole('button', { name: '거절', exact: true }).click()
          await page.getByRole('textbox', { name: '거절 사유' }).fill('이 파일은 만들지 마세요.')
        }
        const [resumed] = await Promise.all([
          page.waitForResponse((response) =>
            Boolean(readAgUiRunInput(response.request(), chat.id)?.resume?.length),
          ),
          decision === 'reject'
            ? page.getByRole('button', { name: '거절 확인' }).click()
            : page.getByTestId('approval-approve-button').click(),
        ])
        const interruptId = pending.interrupts[0].id
        expect(readAgUiRunInput(resumed.request(), chat.id)?.resume).toMatchObject([
          { interruptId, status: 'resolved', payload: { decisions: [{ type: decision }] } },
        ])
        const child = await acceptedPhysicalRun(request, resumed)
        await expect
          .poll(() => chat.run(child), ready)
          .toMatchObject({
            status: 'completed',
            source: 'resume',
            parent_run_id: first.runId,
          })
        await page.reload()
        await expect(page.getByText(label + '됨').last()).toBeVisible(ready)
        const after = await readAgUiSnapshot(request, chat.id)
        expect(after.raw).toMatchObject({
          interrupts: [],
          approvalDecisions: [
            { toolCallId: call.id, physicalRunId: first.runId, interruptId, decision },
          ],
        })
        if (decision === 'reject') expect(await artifacts(request, chat.api)).toEqual([])
        else await verifyFile(request, chat.api, file)

        const next = await send(page, chat.id, prompt + ' SECOND')
        await expect(card).toContainText('second-result.md', ready)
        await expect
          .poll(() => chat.run(next.runId), ready)
          .toMatchObject({ status: 'interrupted' })
        const second = approval.parse((await readAgUiSnapshot(request, chat.id)).raw)
        expect(second.physicalInterruptRunId).toBe(next.runId)
        expect(second.interrupts[0].id).not.toBe(interruptId)
        expect(await artifacts(request, chat.api)).not.toContainEqual(
          expect.objectContaining({ display_name: 'second-result.md' }),
        )
        const [confirmed] = await Promise.all([
          page.waitForResponse((response) =>
            Boolean(readAgUiRunInput(response.request(), chat.id)?.resume?.length),
          ),
          page.getByTestId('approval-approve-button').click(),
        ])
        const approved = await acceptedPhysicalRun(request, confirmed)
        await expect
          .poll(() => chat.run(approved), ready)
          .toMatchObject({
            status: 'completed',
            parent_run_id: next.runId,
          })
        await verifyFile(request, chat.api, 'second-result.md')
        await page.reload()
        await expect(
          page.locator('[data-moldy-message-role="user"]').filter({ hasText: prompt + ' SECOND' }),
        ).toBeVisible(ready)
        await expect(page.getByTestId('approval-approve-button')).toHaveCount(0)
        if (decision === 'reject') {
          expect(
            (await artifacts(request, chat.api)).some((entry) => entry.display_name === file),
          ).toBe(false)
        }
        const [loaded] = await Promise.all([
          page.waitForResponse((response) => {
            const path = new URL(response.url()).pathname
            return (
              response.request().method() === 'GET' &&
              /^\/api\/conversations\/[a-f\d-]+\/ag-ui\/(snapshot|history-page)$/.test(path) &&
              !path.includes(chat.id)
            )
          }, ready),
          page.goto('/agents/' + chat.agentId + '/conversations/new'),
        ])
        expect(loaded.ok()).toBe(true)
        await loaded.finished()
        await expect(page.getByText('대화를 시작해보세요.')).toBeVisible(ready)
        const fresh = await waitForAgUiStart(page, () => sendMessage(page, prompt))
        expect(new URL(loaded.url()).pathname).toContain(
          '/conversations/' + fresh.conversationId + '/',
        )
        expect(fresh.conversationId).not.toBe(chat.id)
        const api = API_BASE + '/api/conversations/' + fresh.conversationId
        await expect
          .poll(() => apiGetJson(request, api + '/runs/' + fresh.runId), ready)
          .toMatchObject({
            status: 'completed',
          })
        await expect(page.getByTestId('approval-approve-button')).toHaveCount(0)
        await verifyFile(request, api, file)
      } finally {
        await restoreCompanyPolicy(request, saved)
        await chat.dispose()
      }
    },
  )
}
