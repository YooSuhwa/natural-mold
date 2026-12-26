import type { APIRequestContext } from '@playwright/test'
import { z } from 'zod'
import ko from '../messages/ko.json'
import { queueState } from './chat-message-queue-actions'
import { apiGetJson, expect } from './fixtures'
import { acceptedPhysicalRun, readAgUiRunInput } from './helpers/ag-ui-run-receipt'
import { send, slow, waitIdle, type Chat } from './helpers/gateway-approval'
import { brief, firstAnswer, test, verifyHistory } from './helpers/gateway-approval-history'
import { approveDirectory } from './helpers/gateway-approval-mcp'
import { sendMessageForRun, waitForRunStatus } from './langgraph-v3-helpers'

async function historyTask(request: APIRequestContext, chat: Chat, agentId: string) {
  const { items } = z
    .object({
      items: z.array(
        z.object({
          id: z.string(),
          child_agent_id: z.string(),
          status: z.string(),
          brief: z.string().nullable(),
        }),
      ),
    })
    .parse(await apiGetJson(request, chat.api + '/child-tasks'))
  return items.find((row) => row.child_agent_id === agentId)
}

for (const [outcome, title] of [
  ['failed', '조사원이 실패한 뒤'],
  ['canceled', '조사 중 대화를 중지한 뒤'],
] as const) {
  test(
    title + ' 채팅과 공유 기록에는 본문만 남고 같은 대화에서 다시 질문한다',
    async ({ page, request, resources, directory }) => {
      test.setTimeout(210_000)
      const config = await approveDirectory(request, resources, directory.origin)
      const child = await resources.agent('북쪽 지점 조사원', config)
      const parent = await resources.agent('지점 조사 안내', { sub_agent_ids: [child.id] })
      const chat = await resources.conversation(parent, '조사 기록')
      await page.goto(chat.path)
      await send(page, brief)
      await expect(page.getByText(firstAnswer, { exact: true })).toBeVisible(slow)
      await waitIdle(request, chat)

      const prompt = 'E2E_GATEWAY_HISTORY ' + outcome + ' ' + child.runtime_name
      await send(page, prompt)
      const approve = page.getByTestId('approval-approve-button')
      await expect(approve).toBeEnabled(slow)
      const task = () => historyTask(request, chat, child.id)
      await expect.poll(task, slow).toMatchObject({
        brief: 'E2E_GATEWAY_INTERNAL ' + outcome,
        status: 'awaiting_approval',
      })
      const pending = await task()
      if (!pending) throw new Error('승인을 기다리는 조사원 작업을 찾지 못했습니다.')
      await page.reload()
      await expect(approve).toBeEnabled(slow)
      await expect.poll(task, slow).toEqual(pending)
      const snapshot = z
        .object({
          runStatus: z.string(),
          messages: z.array(
            z.object({
              role: z.string(),
              subagentRunId: z.string().nullish(),
              content: z.unknown().optional(),
            }),
          ),
        })
        .parse(await apiGetJson(request, chat.api + '/ag-ui/snapshot'))
      expect(snapshot.runStatus).toBe('interrupted')
      expect(
        snapshot.messages
          .filter((item) => item.subagentRunId && item.role === 'assistant')
          .map((item) => item.content),
      ).toContain('북쪽 자료를 정리하고 있습니다.')
      const earlier = await verifyHistory(page, request, resources, chat, prompt)
      expect(directory.delivered).toEqual([])

      const release = outcome === 'canceled' ? directory.holdNext() : undefined
      let runId: string
      try {
        const [response] = await Promise.all([
          page.waitForResponse(
            (r) => Boolean(readAgUiRunInput(r.request(), chat.id)?.resume?.length),
            slow,
          ),
          approve.click(),
        ])
        runId = await acceptedPhysicalRun(request, response)
        await expect
          .poll(() => directory.delivered, slow)
          .toEqual([{ area: 'north', query: '북쪽 지점' }])
        if (outcome === 'canceled') {
          await expect.poll(task, slow).toMatchObject({ id: pending.id, status: 'running' })
          const [canceled] = await Promise.all([
            page.waitForResponse(
              (r) =>
                r.url() === chat.api + '/runs/' + runId + '/cancel' &&
                r.request().method() === 'POST',
              slow,
            ),
            page.locator('[data-moldy-stop-button="true"]').click(),
          ])
          expect(canceled.ok()).toBe(true)
        }
        await waitForRunStatus(request, chat.id, runId, outcome, slow.timeout)
      } finally {
        release?.()
      }
      await expect.poll(task, slow).toMatchObject({
        id: pending.id,
        status: outcome === 'failed' ? 'failed' : 'cancelled',
      })
      const notice =
        outcome === 'failed'
          ? ko.chat.page.recovery.recovery_effect_unconfirmed
          : ko.chat.page.canceled
      const expectStopped = async () => {
        await expect(page.getByText(notice, { exact: true })).toBeVisible(slow)
        if (outcome === 'failed') {
          await expect(page.getByRole('button', { name: '다시 시도', exact: true })).toHaveCount(0)
        }
      }
      await expectStopped()
      await page.reload()
      await expectStopped()
      expect(await verifyHistory(page, request, resources, chat, prompt)).toMatchObject({
        id: earlier.id,
      })

      if (outcome === 'canceled') {
        const state = await queueState(request, chat.id)
        expect(state.paused).toBe(true)
        expect(state.items.filter((item) => item.status === 'pending')).toEqual([])
        const queue = page.locator('[data-moldy-message-queue]')
        await expect(queue).toContainText(ko.chat.queue.paused, slow)
        await queue.getByRole('button', { name: ko.chat.queue.resume, exact: true }).click()
        await expect.poll(async () => (await queueState(request, chat.id)).paused, slow).toBe(false)
        await expect(queue).toBeHidden(slow)
        expect(directory.delivered).toEqual([{ area: 'north', query: '북쪽 지점' }])
      }
      const followup = 'E2E_GATEWAY_CONTINUE 조사 없이 대화를 이어 주세요.'
      const recovered = await sendMessageForRun(page, chat.id, followup)
      expect(recovered).not.toBe(runId)
      await waitForRunStatus(request, chat.id, recovered, 'completed', slow.timeout)
      const answer = '대화를 이어서 확인했습니다.'
      await expect(page.getByText(answer, { exact: true }).last()).toBeVisible(slow)
      await page.reload()
      expect(
        await verifyHistory(page, request, resources, chat, prompt, followup, answer),
      ).toMatchObject({ id: earlier.id })
      expect(directory.delivered).toEqual([{ area: 'north', query: '북쪽 지점' }])
    },
  )
}
