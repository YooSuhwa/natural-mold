import assert from 'node:assert/strict'
import { writeFile } from 'node:fs/promises'
import path from 'node:path'

import { dbProofAsync } from './db-proof.mjs'
import { withDetectorProxy } from './detector-proxy.mjs'
import { memberChatContext, newMember, openChat, publishPolicy, request } from './fault-support.mjs'
import {
  assertNoOriginal, observeOriginalBubbles, recordConversationErrors, strictInput, strictMarkers, strictMasks, strictPolicy,
  withStrictDetector,
} from './strict-member-support.mjs'
import { observeResponse, parseSse, readWire, textParts } from './web-turn-support.mjs'

const wait = {timeout: 90_000}
// This instruction is supplied by the agent, so its first required inspection is in the worker.
const workerInstruction = 'Use the blue notebook summary format.'
const answerEnd = 'Gate stream complete.'

async function capture(ctx, name) {
  await ctx.page.screenshot({path: path.join(ctx.outDir, name + '.png')})
  const aria = await ctx.page.locator('body').ariaSnapshot()
  await writeFile(path.join(ctx.outDir, name + '.aria.yml'), aria)
}

function clickCommand(ctx, button, endpoint) {
  return Promise.all([
    ctx.page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === endpoint, wait),
    button.click(wait),
  ]).then(([response]) => response)
}

function assertCounts(db, expected) {
  const {inputs, receipts, runs, jobs, calls, native_tool_starts: toolStarts} = db.counts
  assert.deepEqual({inputs, receipts, runs, jobs, calls, toolStarts}, {...expected, toolStarts: 0})
  assert.deepEqual(db.hits, {}, 'the original input or output reached durable storage')
  assert.equal(db.counts.orphan_checkpoint_writes, 0)
}

async function retryTurn(ctx, fault, policyVersion, evidence) {
  const {page, expect} = ctx
  await page.addInitScript(observeOriginalBubbles, strictMarkers)
  const {conversation, composer} = await openChat(ctx, 'Strict retry', workerInstruction)
  evidence.conversationId = conversation.id
  const base = '/api/conversations/' + conversation.id + '/ag-ui'
  const endpoint = base + '/runs'
  const before = await dbProofAsync(ctx.state, conversation.id)
  const db = () => dbProofAsync(ctx.state, conversation.id, strictMarkers)
  await composer.fill(strictInput)
  const captureWire = await observeResponse(page, ctx.apiUrl + endpoint, 'failure')
  const first = await clickCommand(ctx, page.getByRole('button', {name: '전송', exact: true}).last(), endpoint)
  if (first.status() !== 200) {
    const reason = (await first.json()).error?.code
    assert.fail('initial member send returned ' + first.status() + ' ' + reason + ' before worker fault')
  }
  const originalInput = first.headers()['x-moldy-input-id']
  const originalRun = first.request().postDataJSON().runId
  assert.ok(originalInput)
  const received = await readWire(first, captureWire.wire)
  assertNoOriginal(received.wire, 'failed run stream')
  const prior = parseSse(received.wire)
  await expect.poll(async () => (await db()).runs.map(r => r.status), wait).toEqual(['failed'])
  const failed = await db()
  assertCounts(failed, {inputs:1, receipts:1, runs:1, jobs:1, calls:0})
  assert.ok(failed.runs[0].worker)
  assert.equal(failed.inputs[0].policyVersion, policyVersion)
  assert.equal(failed.inputs[0].inspection, 'complete')
  assert.equal(failed.fixtureCalls, before.fixtureCalls)
  evidence.original = {publicRun:originalRun, physicalRun:failed.runs[0].id, inputId:originalInput,
    error:prior.at(-1).event.code, modelCalls:0, receipts:failed.counts.receipts, jobs:failed.counts.jobs}
  assert.ok(fault.rejected > 0, 'worker failed before the test fault with ' + evidence.original.error)
  assert.equal(evidence.original.error, 'CONVERSATION_GATE_DETECTOR_UNAVAILABLE')
  assert.deepEqual(textParts(prior), [])
  const button = page.getByRole('button', {name:'다시 시도', exact:true})
  await expect(button).toBeEnabled(wait)
  await capture(ctx, 'member-before-retry')
  assert.equal(await page.evaluate(() => window.strictOriginalVisible), false)

  fault.armed = false
  // Observe the real retry envelope before it reaches FastAPI. Only this opaque
  // public ID will be refused by the test detector, keeping display reads healthy.
  const observeRetryId = async route => {
    if (route.request().method() === 'POST') fault.retryId = route.request().postDataJSON().runId
    await route.continue()
  }
  await page.route(ctx.apiUrl + endpoint, observeRetryId)
  const refused = await clickCommand(ctx, button, endpoint)
  await page.unroute(ctx.apiUrl + endpoint, observeRetryId)
  assert.equal(refused.status(), 503)
  assert.equal((await refused.json()).error.code, 'CONVERSATION_GATE_DETECTOR_UNAVAILABLE')
  assert.ok(fault.retryRejected > 0)
  const refusedId = fault.retryId
  const refusedWire = refused.request().postDataJSON()
  assert.equal(refusedId, refusedWire.runId)
  assertNoOriginal(refusedWire, 'rejected retry request')
  assertCounts(await db(), {inputs:1, receipts:1, runs:1, jobs:1, calls:0})
  evidence.rejection = {publicRun:refusedId, status:refused.status(), receipts:1, modelCalls:0}
  await expect(button).toBeEnabled(wait)
  await capture(ctx, 'member-retry-preserved-after-503')
  fault.retryId = undefined
  const retried = await clickCommand(ctx, button, endpoint)
  const retryWire = retried.request().postDataJSON()
  assert.equal(retried.status(), 200, 'retry was rejected: HTTP ' + retried.status())
  assertNoOriginal(retryWire, 'admitted retry request')
  assert.deepEqual(retryWire.messages, [])
  assert.deepEqual(retryWire.forwardedProps.moldy, {operation:'retry', retryInputId:originalInput})
  assert.equal(retryWire.runId, refusedId, 'recover the unacknowledged retry with its original public ID')
  assert.notEqual(retryWire.runId, originalRun)
  const retryInput = retried.headers()['x-moldy-input-id']
  assert.ok(retryInput && retryInput !== originalInput, 'the retry binds a new admitted input')
  const answer = page.locator('[data-moldy-message-role="assistant"]').filter({hasText:answerEnd})
  await expect(answer).toHaveCount(1, wait)
  await expect(answer).toContainText('[이메일]', wait)
  const usage = answer.getByRole('button', {name:'토큰 사용량 보기'})
  await expect(usage).toContainText('42', wait)
  await expect.poll(async () => {
    const current = await db()
    return {runs:current.runs.map(r => r.status).sort(), jobs:current.jobs.map(j => j.state)}
  }, wait).toEqual({runs:['completed','failed'], jobs:['succeeded','succeeded']})
  const completed = await db()
  assertCounts(completed, {inputs:2, receipts:2, runs:2, jobs:2, calls:1})
  assert.equal(completed.runs.find(r => r.status === 'failed').id, failed.runs[0].id)
  const successfulRun = completed.runs.find(r => r.status === 'completed')
  assert.ok(successfulRun.worker)
  assert.equal(completed.fixtureCalls - before.fixtureCalls, 1)
  assert.equal(completed.fixtureCallsByProcess['backend.log'], before.fixtureCallsByProcess['backend.log'])
  for (const [publicId, inputId, physicalId] of [
    [originalRun, originalInput, failed.runs[0].id], [retryWire.runId, retryInput, successfulRun.id],
  ]) {
    assert.equal(completed.receipts.find(r => r.publicRunId === publicId)?.inputId, inputId)
    assert.equal(completed.inputs.find(i => i.id === inputId)?.runId, physicalId)
    assert.ok(completed.jobs.some(j => j.runId === physicalId))
  }
  assert.ok(completed.receipts.every(r => r.digestVersion.startsWith('tenant-hmac-v1:')))
  assert.ok(completed.inputs.every(i => i.inspection === 'complete' && i.policyVersion === policyVersion))
  assert.ok(completed.jobs.every(j => j.type === 'conversation.run@v3' && j.attempts === 1 && j.state === 'succeeded'))
  assert.equal(await page.evaluate(() => window.strictOriginalVisible), false)

  // Repeat the exact accepted envelope to check receipt replay, without another UI click.
  const duplicate = await request(ctx, 'POST', endpoint, retryWire, {Accept:'text/event-stream'})
  assert.equal(duplicate.status(), 200)
  assert.equal(duplicate.headers()['x-moldy-input-id'], retryInput)
  const wire = await duplicate.text()
  assertNoOriginal(wire, 'duplicate retry delivery')
  const events = parseSse(wire)
  assert.equal(events.at(-1).event.type, 'RUN_FINISHED')
  const text = textParts(events).join('')
  assertNoOriginal(text, 'joined duplicate replay')
  assert.ok(text.includes('[이메일]') && text.includes(answerEnd))
  const snapshot = await ctx.api.get(base + '/snapshot?display=true&runId=' + encodeURIComponent(retryWire.runId))
  assert.equal(snapshot.runId, retryWire.runId)
  assert.equal(snapshot.selectedPhysicalRunId, successfulRun.id)
  assert.equal(snapshot.latestPhysicalRunId, successfulRun.id)
  assert.equal(snapshot.inputId, retryInput)
  assert.equal(snapshot.runStatus, 'completed')
  assert.equal(snapshot.activeRunId, null)
  assert.equal(snapshot.physicalRunId, null)
  assertNoOriginal(snapshot, 'retry snapshot')
  const restoredUser = snapshot.messages.find(m => m.role === 'user' && typeof m.content === 'string' &&
    strictMasks.every(mask => m.content.includes(mask)))
  assert.ok(restoredUser, 'retry uses the checked stored message')
  await page.reload()
  await expect(answer).toHaveCount(1, wait)
  await expect(usage).toContainText('42', wait)
  assert.equal(await page.evaluate(() => window.strictOriginalVisible), false)
  const final = await db()
  assertCounts(final, {inputs:2, receipts:2, runs:2, jobs:2, calls:1})
  assert.equal(final.fixtureCalls, completed.fixtureCalls)
  await capture(ctx, 'member-after-retry-and-reload')
  return {conversationId:conversation.id, policyVersion, faultedWorkerInspections:fault.rejected,
    original:evidence.original,
    retry:{publicRun:retryWire.runId, physicalRun:successfulRun.id, inputId:retryInput,
      requestMessages:retryWire.messages.length, rejectedClicks:1, rejectedStatus:refused.status(),
      acceptedClicks:1, modelCalls:1, duplicateStatus:duplicate.status()},
    receipts:final.counts.receipts, jobs:final.counts.jobs, toolStarts:final.counts.native_tool_starts, usageTokens:42}
}

export default async function strictRetry(admin) {
  const org = (await admin.api.get('/api/me/organizations')).find(o => o.is_active)
  const policyPath = '/api/tenants/' + org.tenant_id + '/guardrails/conversation-gate'
  const initial = (await admin.api.get(policyPath)).configured
  const member = await newMember(admin, admin.context.browser(), org)
  const ctx = memberChatContext(admin, member)
  const evidence = {memberIsSuperUser:member.user.is_super_user}
  const network = recordConversationErrors(ctx.page)
  const fault = {armed:true, rejected:0, retryRejected:0, retryId:undefined}
  function rejectWorkerInstruction(route, body) {
    if (route !== '/detect') return null
    const texts = JSON.parse(body).texts
    if (fault.retryId && texts.includes(fault.retryId)) {
      fault.retryRejected++
      return 'inference_failed'
    }
    if (fault.armed && texts.some(text => text.includes(workerInstruction))) {
      fault.rejected++
      return 'inference_failed'
    }
    return null
  }
  try {
    return await withDetectorProxy(process.env.GATE_VERIFY_DETECTOR_URL, rejectWorkerInstruction, proxyUrl =>
      withStrictDetector(admin, async () => {
        const policy = await publishPolicy(admin, strictPolicy)
        assert.equal(policy.required_detector_ready, true)
        try {
          const result = await retryTurn(ctx, fault, policy.policy_version, evidence)
          assert.equal((await admin.api.get(policyPath)).policy_version, policy.policy_version)
          return result
        } catch (error) {
          await capture(ctx, 'member-failure').catch(() => {})
          throw error
        } finally {
          await publishPolicy(admin, initial)
        }
      }, proxyUrl),
    )
  } finally {
    evidence.failedResponses = await network.stop()
    await writeFile(path.join(admin.outDir, 'member-turn.json'), JSON.stringify(evidence, null, 2))
    await member.context.close()
  }
}
