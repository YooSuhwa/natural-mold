import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { createServer } from 'node:http'
import { z } from 'zod'

import { API_BASE, apiDeleteOk, apiJson, apiPostJson, expect, loginApi, test } from './fixtures'
import { acceptedPhysicalRun, readAgUiRunInput } from './helpers/ag-ui-run-receipt'
import {
  readAgUiSnapshot,
  resultsForStoredToolCall,
  snapshotToolCalls,
} from './helpers/chat-history-evidence'
import { createGatewayChat, expectAnswer, ready, send } from './helpers/gateway-basics'

const cases = [
  ['lost', '쓰기 요청을 받은 서버가 응답 전에 끊기면 처리 결과 확인을 안내하고 다시 보내지 않는다'],
  ['reject', '사용자가 거절한 쓰기 요청은 서버에 전달되지 않는다'],
  ['missing', '쓰기 서버가 404를 돌려주면 도구 오류를 남기고 대화를 이어 간다'],
  ['down', '쓰기 서버가 503으로 답하면 처리 가능성을 도구 결과에 남기고 대화를 이어 간다'],
  ['refused', '처음부터 연결하지 못한 쓰기 요청은 전송되지 않았다고 기록한다'],
] as const

for (const [outcome, title] of cases) {
  test(title, async ({ page, request }) => {
    test.setTimeout(150_000)
    const chat = await createGatewayChat(request, '신청서 전송 확인', {
      version: 1,
      tool_approval: { paths: { chat: 'ask_all' } },
    })
    const csrf = await loginApi(request)
    const name = 'gateway_write_' + randomUUID().slice(0, 8)
    const receipt = { application: name }
    const deliveries: string[] = []
    const inbox = createServer((req, res) => {
      let data = ''
      req.setEncoding('utf8')
      req.on('data', (part: string) => {
        data += part
      })
      req.on('end', () => {
        if (req.method !== 'POST' || req.url !== '/' + name) {
          res.writeHead(404).end()
          return
        }
        deliveries.push(data)
        if (outcome === 'lost') {
          res.destroy()
          return
        }
        res.writeHead(outcome === 'down' ? 503 : 404).end('fixture response')
      })
    })
    const close = async () => {
      if (!inbox.listening) return
      const closed = once(inbox, 'close')
      inbox.close()
      await closed
    }
    let resource: string | undefined
    try {
      inbox.listen(0, '127.0.0.1')
      await once(inbox, 'listening')
      const address = inbox.address()
      if (!address || typeof address === 'string')
        throw new Error('Missing local write fixture address')
      const endpoint = 'http://127.0.0.1:' + address.port + '/' + name
      const tool = z.object({ id: z.string().uuid() }).parse(
        await apiPostJson(request, API_BASE + '/api/tools', csrf, {
          name,
          definition_key: 'http_request',
          parameters: { method: 'POST', url: endpoint, json_body: receipt },
        }),
      )
      resource = API_BASE + '/api/tools/' + tool.id
      const attached = await request.put(API_BASE + '/api/agents/' + chat.agentId, {
        headers: csrf,
        data: { tool_ids: [tool.id] },
      })
      expect(await apiJson(attached, 'attach local write tool')).toMatchObject({
        tools: [{ id: tool.id }],
      })
      await page.goto(chat.path)
      const first = await send(page, chat.id, 'E2E_GATEWAY_WRITE ' + name)
      await expect(page.getByTestId('approval-action-0')).toBeVisible(ready)
      const pending = await readAgUiSnapshot(request, chat.id)
      expect(pending.raw).toMatchObject({
        runStatus: 'interrupted',
        physicalInterruptRunId: first.runId,
      })
      const call = snapshotToolCalls(pending.messages).find((entry) => entry.function.name === name)
      if (!call) throw new Error('The approval must refer to the synthetic application tool')
      expect(deliveries).toEqual([])
      if (outcome === 'refused') await close()
      if (outcome === 'reject') {
        await page.getByRole('button', { name: '거절', exact: true }).click()
        await page.getByRole('textbox', { name: '거절 사유' }).fill('신청서를 보내지 마세요.')
      }
      const [response] = await Promise.all([
        page.waitForResponse((r) =>
          Boolean(readAgUiRunInput(r.request(), chat.id)?.resume?.length),
        ),
        outcome === 'reject'
          ? page.getByRole('button', { name: '거절 확인' }).click()
          : page.getByTestId('approval-approve-button').click(),
      ])
      const child = await acceptedPhysicalRun(request, response)
      const expected = outcome === 'refused' || outcome === 'reject' ? [] : [receipt]
      const received = () => deliveries.map((body) => JSON.parse(body))
      const warning = page.getByText(
        /같은 요청을 다시 보내기 전에 해당 서비스에서 처리 결과를 확인/,
      )
      const retry = page.getByRole('button', { name: '다시 시도', exact: true })
      if (outcome === 'lost') {
        await expect
          .poll(() => chat.run(child), ready)
          .toMatchObject({
            status: 'failed',
            parent_run_id: first.runId,
            error_code: 'recovery_effect_unconfirmed',
          })
        expect(received()).toEqual(expected)
        await expect(warning).toBeVisible(ready)
        await expect(retry).toHaveCount(0)
        await page.reload()
        await expect(warning).toBeVisible(ready)
        await expect(retry).toHaveCount(0)
        const after = await readAgUiSnapshot(request, chat.id)
        expect(after.raw).toMatchObject({
          runStatus: 'failed',
          errorCode: 'recovery_effect_unconfirmed',
          failedPhysicalRunId: child,
          interrupts: [],
        })
      } else {
        await expectAnswer(page, chat, child, 'E2E scripted tool result received.')
        expect(received()).toEqual(expected)
        await page.reload()
        await expect(
          page.getByText('E2E scripted tool result received.', { exact: true }),
        ).toBeVisible(ready)
        await expect(warning).toHaveCount(0)
        if (outcome === 'reject') {
          await expect(page.getByText('거절됨').last()).toBeVisible(ready)
        } else {
          const after = await readAgUiSnapshot(request, chat.id)
          expect(after.raw.approvalDecisions).toContainEqual(
            expect.objectContaining({ toolCallId: call.id, decision: 'approve' }),
          )
          const stored = await chat.messages()
          const calls = z
            .array(z.object({ name: z.string(), id: z.string() }))
            .parse(
              stored.flatMap((message) =>
                Array.isArray(message.tool_calls) ? message.tool_calls : [],
              ),
            )
          const raw = calls.find((item) => item.name === name)
          if (!raw) throw new Error('The approved write is missing from the saved conversation')
          const results = resultsForStoredToolCall(stored, raw.id)
          const reason =
            outcome === 'refused'
              ? '서비스에 연결하지 못해 요청을 보내지 않았습니다.'
              : 'HTTP ' + (outcome === 'down' ? '503' : '404')
          expect(results).toContainEqual(expect.stringContaining(reason))
          expect(results.some((text) => text.includes('요청이 처리됐을 수 있습니다.'))).toBe(
            outcome === 'down',
          )
        }
      }
      const next = await send(page, chat.id, 'E2E_TOKEN_USAGE_STREAM')
      await expectAnswer(page, chat, next.runId, 'E2E token usage isolated conversation response.')
      await page.reload()
      await expect(
        page.getByText('E2E token usage isolated conversation response.', { exact: true }),
      ).toBeVisible(ready)
      expect(received()).toEqual(expected)
    } finally {
      await close()
      await chat.dispose()
      if (resource) await apiDeleteOk(request, resource, await loginApi(request))
    }
  })
}
