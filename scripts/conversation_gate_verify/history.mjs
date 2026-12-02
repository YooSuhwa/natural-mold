import assert from 'node:assert/strict'
import { writeFile } from 'node:fs/promises'
import path from 'node:path'

import { dbProof } from './db-proof.mjs'
import { openChat, publishPolicy, request } from './fault-support.mjs'

const enforced = { web_mode: 'enforce', prohibit_original: true, on_detection: 'redact', required_detector: 'common' }
const off = { ...enforced, web_mode: 'off', prohibit_original: false }
const wait = { timeout: 90_000 }

async function send(ctx, chat, text, expected) {
  const endpoint = '/api/conversations/' + chat.conversation.id + '/ag-ui'
  await chat.composer.fill(text)
  const [accepted] = await Promise.all([
    ctx.page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === endpoint + '/runs', wait),
    ctx.page.getByRole('button', { name: '전송', exact: true }).last().click(),
  ])
  assert.equal(accepted.status(), 200, 'browser submission was accepted')
  const runId = accepted.request().postDataJSON().runId
  const replayPath = endpoint + '/events?limit=256&runId=' + encodeURIComponent(runId)
  await ctx.expect.poll(async () => (await ctx.api.get(replayPath)).terminal, wait).toBe(true)
  const replay = await ctx.api.get(replayPath)
  const events = replay.frames.map(frame => frame.event)
  assert.deepEqual(events.filter(e => e.type === 'RUN_ERROR').map(e => e.code), [])
  assert.equal(events.filter(e => e.type === 'RUN_FINISHED').length, 1)
  const assistant = ctx.page.locator('[data-moldy-message-role="assistant"]').filter({ hasText: expected })
  await ctx.expect(assistant).toHaveCount(1, wait)
  await ctx.expect(assistant).toBeVisible(wait)
  return { runId, events }
}

async function withToolHistory(ctx) {
  await publishPolicy(ctx, off)
  const chat = await openChat(ctx, 'Existing tool history')
  const trackerWarningStages = []
  let stage = 'previous-tool-turn'
  const observeTracker = message => {
    if (message.type() === 'warning' && message.text().includes('[ToolInvocationTracker]')) {
      trackerWarningStages.push(stage)
    }
  }
  ctx.page.on('console', observeTracker)
  await ctx.step('before-tool-turn')
  const initial = await send(ctx, chat, 'E2E_TOOL_GROUP', 'E2E tool group rendering complete.')
  const calls = initial.events.filter(e => e.type === 'TOOL_CALL_START')
  const callNames = calls.map(e => e.toolCallName).sort()
  assert.deepEqual(callNames, ['current_datetime', 'current_datetime', 'current_datetime', 'resolve_relative_date'])
  const finished = initial.events.filter(e => e.type === 'TOOL_CALL_RESULT')
  assert.deepEqual(finished.map(e => e.toolCallId).sort(), calls.map(e => e.toolCallId).sort())
  const prior = dbProof(ctx.state, chat.conversation.id)
  assert.equal(prior.counts.native_tool_starts, 4)
  await ctx.step('completed-historical-tools')

  stage = 'policy-publication'
  await publishPolicy(ctx, enforced)
  stage = 'protected-send'
  const marker = 'history.next@example.invalid'
  const current = await send(ctx, chat, 'E2E_CONVERSATION_GATE ' + marker, 'Gate stream complete.')
  assert.equal(current.events.filter(e => e.type.startsWith('TOOL_CALL')).length, 0)
  assert.equal(JSON.stringify(current.events).includes(marker), false)
  const result = dbProof(ctx.state, chat.conversation.id, [marker, 'fixture.output@example.invalid'])
  assert.deepEqual(result.hits, {})
  assert.equal(result.counts.native_tool_starts, 4)
  assert.equal(result.counts.runs, 2)
  assert.equal(result.counts.inputs, 2)
  assert.equal(result.counts.receipts, 2)
  assert.equal(result.fixtureCalls - prior.fixtureCalls, 1)
  assert.equal(result.counts.orphan_checkpoint_writes, 0)
  assert.ok(result.jobs.every(j => j.attempts === 1 && j.state === 'succeeded'))
  assert.ok(result.runs.every(r => r.worker && r.status === 'completed'))
  stage = 'reload'
  await ctx.page.reload()
  await ctx.expect(ctx.page.locator('[data-moldy-message-role="assistant"]').filter({hasText: 'Gate stream complete.'})).toBeVisible(wait)
  await ctx.step('protected-followup-on-existing-chat')
  ctx.page.off('console', observeTracker)
  assert.deepEqual(trackerWarningStages, [], 'replacing old tool arguments emitted a browser warning')
  return { conversationId: chat.conversation.id, previous: initial.runId, next: current.runId,
    toolStartsBefore: 4, toolStartsAfter: 4, newRuns: 1, newModelCalls: 1, trackerWarningStages }
}

async function withMemo(ctx) {
  await publishPolicy(ctx, enforced)
  const chat = await openChat(ctx, 'Agent with operating notes')
  const memoPath = '/api/agents/' + chat.agent.id + '/memo'
  const contact = 'memo.fixture@example.invalid'
  const note = 'Use concise sentences. Contact ' + contact + '.'
  const before = await ctx.api.get(memoPath)
  assert.equal(before.content, '')
  const save = await request(ctx, 'PUT', memoPath, {
    content: note, enabled: true, expected_revision: before.revision,
  })
  assert.equal(save.status(), 200)
  const saved = await ctx.api.get(memoPath)
  assert.equal(saved.content, note)
  assert.ok(saved.enabled)
  await ctx.step('before-turn-with-operating-note')
  const current = await send(ctx, chat, 'E2E_GATE_MEMORY_CONTEXT', 'Operating note available.')
  assert.equal(current.events.filter(e => e.type.startsWith('TOOL_CALL')).length, 0)
  const result = dbProof(ctx.state, chat.conversation.id, [contact])
  assert.deepEqual(result.hits, {})
  assert.equal(result.counts.inputs, 1)
  assert.equal(result.counts.runs, 1)
  assert.equal(result.counts.receipts, 1)
  assert.equal(result.counts.calls, 1)
  assert.equal(result.counts.native_tool_starts, 0)
  assert.equal(result.jobs[0].attempts, 1)
  assert.equal(result.jobs[0].state, 'succeeded')
  assert.ok(result.runs[0].worker)
  assert.equal(result.runs[0].status, 'completed')
  assert.equal(result.counts.orphan_checkpoint_writes, 0)
  await ctx.step('completed-with-operating-note')
  return { conversationId: chat.conversation.id, run: current.runId,
    redactedMemoAvailableToModel: true, modelCalls: result.counts.calls, toolStarts: 0 }
}

export default async function history(ctx) {
  const results = {}
  const errors = []
  for (const [name, check] of [['tools', withToolHistory], ['memo', withMemo]]) {
    try {
      results[name] = await check(ctx)
    } catch (error) {
      results[name] = { error: String(error) }
      errors.push(error)
    }
    await writeFile(path.join(ctx.outDir, name + '.json'), JSON.stringify(results[name], null, 2))
  }
  if (errors.length) throw errors[0]
  return results
}
