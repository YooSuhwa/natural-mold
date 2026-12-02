import assert from 'node:assert/strict'
import { dbProof } from './db-proof.mjs'
import { openChat, publishPolicy, request } from './fault-support.mjs'

const PRIVATE_INPUT = 'fault.original@example.invalid'
const CONFLICT_INPUT = 'fault.changed@example.invalid'
const UNAVAILABLE_INPUT = 'fault.detector@example.invalid'
const BLOCKED_INPUT = 'fault.blocked@example.invalid'
const STRICT = {
  web_mode: 'enforce', prohibit_original: true, on_detection: 'redact', required_detector: 'common',
}

function acceptedCounts(proof) {
  const { receipts, inputs, runs, jobs, calls } = proof.counts
  return { receipts, inputs, runs, jobs, calls }
}

function assertAbsent(proof) {
  assert.deepEqual(Object.keys(proof.hits), [], 'tables containing synthetic originals')
}

async function loseCommittedResponse(ctx, composer, id) {
  const endpoint = '/api/conversations/' + id + '/ag-ui/runs'
  const url = ctx.apiUrl + endpoint
  const cdp = await ctx.context.newCDPSession(ctx.page)
  await cdp.send('Fetch.enable', { patterns: [{ urlPattern: url, requestStage: 'Response' }] })
  const committed = new Promise((resolve, reject) => {
    cdp.on('Fetch.requestPaused', async event => {
      try {
        if (event.request.method !== 'POST') {
          await cdp.send('Fetch.continueRequest', { requestId: event.requestId })
          return
        }
        assert.equal(event.responseStatusCode, 200, 'backend accepted the browser command')
        const proof = dbProof(ctx.state, id, [PRIVATE_INPUT])
        assert.equal(proof.counts.receipts, 1, 'receipt visible from an independent DB connection')
        assert.equal(proof.counts.inputs, 1)
        const receipt = proof.receipts[0]
        assert.equal(receipt.inputId, proof.inputs[0].id, 'receipt binds the committed Inbox input')
        assert.match(receipt.digestVersion, /^tenant-hmac-v1:.+$/)
        assert.match(receipt.digest, /^[a-f0-9]{64}$/)
        assertAbsent(proof)
        await cdp.send('Fetch.failRequest', { requestId: event.requestId, errorReason: 'ConnectionReset' })
        resolve({ counts: acceptedCounts(proof), receipt })
      } catch (error) {
        await cdp.send('Fetch.continueRequest', { requestId: event.requestId }).catch(() => {})
        reject(error)
      }
    })
  })
  try {
    const isSubmit = req => req.method() === 'POST' && req.url() === url
    const captured = ctx.page.waitForRequest(isSubmit, { timeout: 60_000 })
    const failed = ctx.page.waitForEvent('requestfailed', { predicate: isSubmit, timeout: 60_000 })
    await composer.fill(PRIVATE_INPUT + ' E2E_CONVERSATION_GATE')
    const [server, original, reset] = await Promise.all([
      committed, captured, failed, composer.press('Enter'),
    ])
    assert.match(reset.failure().errorText, /CONNECTION_RESET/)
    const wire = original.postData()
    assert.ok(wire?.includes(PRIVATE_INPUT), 'the replay uses the browser’s original wire envelope')
    return { endpoint, wire, server }
  } finally {
    await cdp.detach()
  }
}

async function refusedInput(ctx, { name, marker, preferences, status, code }) {
  // Keep an already-open chat while the operator changes the policy. A fresh page also gates
  // its history reads, so a detector outage there can prevent the composer from mounting.
  await publishPolicy(ctx, STRICT)
  const { conversation, composer } = await openChat(ctx, name)
  await publishPolicy(ctx, { ...STRICT, ...preferences })
  const previousCalls = dbProof(ctx.state, conversation.id).fixtureCalls
  const path = '/api/conversations/' + conversation.id + '/ag-ui/runs'
  const attempted = ctx.page.waitForResponse(response =>
    response.request().method() === 'POST' && response.url() === ctx.apiUrl + path, { timeout: 60_000 })
  await composer.fill(marker + ' E2E_CONVERSATION_GATE')
  await composer.press('Enter')
  const response = await attempted
  assert.equal(response.status(), status)
  const error = (await response.json()).error
  assert.equal(error.code, code)
  assert.equal(error.details.retryable, status === 503)
  assert.ok(!JSON.stringify(error).includes(marker))
  const proof = dbProof(ctx.state, conversation.id, [marker])
  const counts = acceptedCounts(proof)
  assert.deepEqual(counts, { receipts: 0, inputs: 0, runs: 0, jobs: 0, calls: 0 })
  assert.deepEqual(proof.decisions, [{ reason: code, outcome: status === 503 ? 'failure' : 'denied' }])
  assert.equal(proof.fixtureCalls, previousCalls, 'rejected input never invoked the model')
  assertAbsent(proof)
  return { conversationId: conversation.id, status, code, retryable: error.details.retryable,
    counts, decisions: proof.decisions, actualModelCalls: proof.fixtureCalls - previousCalls }
}

export default async function faults(ctx) {
  const detectorOutage = await refusedInput(ctx, {
    name: 'Gate unavailable detector', marker: UNAVAILABLE_INPUT, preferences: { required_detector: 'kr_model' },
    status: 503, code: 'CONVERSATION_GATE_DETECTOR_UNAVAILABLE',
  })
  await ctx.step('required-detector-outage', 'retryable 503; zero inputs, receipts, jobs, runs and model calls')
  const policyRefusal = await refusedInput(ctx, {
    name: 'Gate blocked input', marker: BLOCKED_INPUT, preferences: { on_detection: 'block' },
    status: 422, code: 'CONVERSATION_GATE_POLICY_BLOCKED',
  })
  await ctx.step('policy-blocked', 'policy rejection 422; zero durable inputs and executions')
  const policy = await publishPolicy(ctx, STRICT)
  assert.equal(policy.effective.web_ingress, 'enforce')
  const { conversation, composer } = await openChat(ctx, 'Gate receipt recovery')
  const id = conversation.id
  const before = dbProof(ctx.state, id)
  const initialCalls = before.fixtureCalls
  const { endpoint, wire, server } = await loseCommittedResponse(ctx, composer, id)
  const headers = { 'Content-Type': 'application/json' }
  const replay = await request(ctx, 'POST', endpoint, wire, headers)
  assert.equal(replay.status(), 200, 'an identical lost-ack retry reattaches to the original run')
  const stream = await replay.text()
  const frames = stream.split(/\r?\n/).filter(line => line.startsWith('data: '))
    .map(line => JSON.parse(line.slice(6)))
  const errors = frames.filter(frame => frame.type === 'RUN_ERROR').map(frame => frame.code)
  assert.deepEqual(errors, [], 'the reattached stream completed without a terminal error')
  assert.ok(frames.some(frame => frame.type === 'RUN_FINISHED'))
  const text = frames.filter(frame => frame.type === 'TEXT_MESSAGE_CONTENT').map(frame => frame.delta).join('')
  assert.ok(text.includes('Gate stream complete.'), 'the reattached stream delivered the safe tail')
  for (const marker of [PRIVATE_INPUT, 'fixture.output@example.invalid']) {
    assert.ok(!stream.includes(marker) && !text.includes(marker))
  }

  const different = wire.replace(PRIVATE_INPUT, CONFLICT_INPUT)
  assert.notEqual(different, wire)
  const conflict = await request(ctx, 'POST', endpoint, different, headers)
  assert.equal(conflict.status(), 409)
  assert.equal((await conflict.json()).error.code, 'AG_UI_RUN_ID_CONFLICT')
  await ctx.expect.poll(() => dbProof(ctx.state, id).counts.calls, { timeout: 60_000 }).toBe(1)
  const afterRetry = dbProof(ctx.state, id, [PRIVATE_INPUT, CONFLICT_INPUT, 'fixture.output@example.invalid'])
  assert.deepEqual(acceptedCounts(afterRetry), { receipts: 1, inputs: 1, runs: 1, jobs: 1, calls: 1 })
  assert.equal(afterRetry.runs[0].status, 'completed')
  assert.equal(afterRetry.receipts[0].digest, server.receipt.digest, 'a conflict preserves the first receipt')
  assert.equal(afterRetry.receipts[0].inputId, server.receipt.inputId)
  assert.equal(afterRetry.jobs[0].runId, afterRetry.runs[0].id, 'the job executes the bound turn')
  assert.equal(afterRetry.fixtureCalls - initialCalls, 1, 'retry caused exactly one actual model invocation in total')
  const modelProcess = Object.keys(afterRetry.fixtureCallsByProcess).filter(name =>
    afterRetry.fixtureCallsByProcess[name] > before.fixtureCallsByProcess[name])
  assert.equal(modelProcess.length, 1)
  assert.match(modelProcess[0], /^worker-\d+\.log$/, 'a separate worker ran the turn')
  assertAbsent(afterRetry)
  await ctx.page.reload()
  await ctx.expect(ctx.page.locator('[data-moldy-message-role="assistant"]').filter({
    hasText: 'Gate stream complete.',
  })).toHaveCount(1, { timeout: 60_000 })
  await ctx.step('lost-ack-reloaded', 'same canonical request recovered one durable turn')

  return {
    lostAck: { conversationId: id, networkError: 'CONNECTION_RESET', atCommit: server.counts,
      digestVersion: server.receipt.digestVersion, inputId: server.receipt.inputId,
      replayStatus: replay.status(), conflictStatus: conflict.status(), afterRetry: acceptedCounts(afterRetry),
      actualModelCalls: afterRetry.fixtureCalls - initialCalls, modelProcess: modelProcess[0] },
    detectorOutage,
    policyRefusal,
  }
}
