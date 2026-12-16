import { randomUUID } from 'node:crypto'
import type { Page } from '@playwright/test'
import { RunAgentInputSchema } from '@ag-ui/core/schemas'
import { expect } from '../fixtures'
import { agUiRunsRoute } from './ag-ui-stream-acceptance'

interface AuthPause {
  id: string
  value: { type: string; reason: string; attempt: number; items: unknown[] }
}

export async function installAuthPause(page: Page, threadId: string, pause: AuthPause) {
  const base = `**/api/conversations/${threadId}/ag-ui`
  const issuer = randomUUID()
  const physicalIssuer = randomUUID()
  const checkpoint = randomUUID()
  const { type, reason, attempt, items } = pause.value
  const slot = {
    id: pause.id,
    reason: 'moldy.auth_required',
    message: 'Slack 계정 연결을 확인하고 계속할 방법을 선택해주세요.',
    metadata: { moldy: { type, reason, attempt, items } },
    responseSchema: {
      $schema: 'https://json-schema.org/draft/2020-12/schema',
      type: 'object',
      required: ['decisions'],
      additionalProperties: false,
      properties: {
        decisions: {
          type: 'array',
          minItems: 1,
          maxItems: 1,
          items: false,
          prefixItems: [
            {
              type: 'object',
              additionalProperties: false,
              required: ['type', 'message', 'attempt'],
              properties: {
                type: { const: 'respond' },
                message: { enum: ['retry', 'skip', 'cancel'] },
                attempt: { type: 'integer', const: attempt },
              },
            },
          ],
        },
      },
    },
  }
  const submissions: string[] = []
  const physicalResume = randomUUID()
  const completedCheckpoint = randomUUID()
  for (const endpoint of ['snapshot', 'history-page'] as const) {
    await page.route(`${base}/${endpoint}**`, async (route) => {
      const real = await route.fetch()
      if (!real.ok()) return route.fulfill({ response: real })
      const body = await real.json()
      const resumed = submissions.at(-1)
      const physical = resumed ? physicalResume : physicalIssuer
      const snapshot = {
        ...(endpoint === 'snapshot' ? body : body.history),
        runId: resumed ?? issuer,
        physicalRunId: null,
        selectedPhysicalRunId: physical,
        latestPhysicalRunId: physical,
        checkpointId: resumed ? completedCheckpoint : checkpoint,
        runStatus: resumed ? 'completed' : 'interrupted',
        activeRunId: null,
        interruptRunId: resumed ? null : issuer,
        physicalInterruptRunId: resumed ? null : physicalIssuer,
        interrupts: resumed ? [] : [slot],
      }
      await route.fulfill({
        response: real,
        json: endpoint === 'snapshot' ? snapshot : { ...body, history: snapshot },
      })
    })
  }
  await page.route(agUiRunsRoute(threadId), async (route) => {
    const input = RunAgentInputSchema.parse(route.request().postDataJSON())
    expect(input.threadId).toBe(threadId)
    expect(input.runId).not.toBe(issuer)
    expect(input.messages).toEqual([])
    expect(input.resume).toEqual([
      {
        interruptId: pause.id,
        status: 'resolved',
        payload: { decisions: [{ type: 'respond', message: 'retry', attempt }] },
      },
    ])
    submissions.push(input.runId)
    const ids = { threadId, runId: input.runId }
    const events = [
      { type: 'RUN_STARTED', protocolVersion: '1.0', ...ids },
      { type: 'RUN_FINISHED', ...ids, outcome: { type: 'success' } },
    ]
    await route.fulfill({
      contentType: 'text/event-stream',
      headers: { 'x-run-id': input.runId, 'x-moldy-run-id': physicalResume },
      body: events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''),
    })
  })
  return submissions
}
