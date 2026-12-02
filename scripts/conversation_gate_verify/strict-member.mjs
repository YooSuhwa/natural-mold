import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { writeFile } from 'node:fs/promises'
import path from 'node:path'

import { dbProof } from './db-proof.mjs'
import { memberChatContext, newMember, openChat, publishPolicy, request } from './fault-support.mjs'
import {
  assertNoOriginal, observeOriginalBubbles, recordConversationErrors, strictInput, strictMarkers, strictMasks,
  strictPolicy, withStrictDetector,
} from './strict-member-support.mjs'
import { assertDatabase, observeResponse, parseSse, readWire, replayEvidence, textParts } from './web-turn-support.mjs'

const timeout = 90_000
const safeTitle = strictMasks.join(' ') + ' E2E_CONVERSATION_GATE'
const off = {...strictPolicy, web_mode: 'off', prohibit_original: false, required_detector: 'common'}

async function verifyTurn(admin, member, entry, site, number, proof) {
  const policy = await publishPolicy(admin, entry === 'fresh' ? strictPolicy : off)
  const {conversation, composer, path: chatPath} = await openChat(member, 'Strict member')
  proof.conversationId = conversation.id
  const active = entry === 'mounted' ? await publishPolicy(admin, strictPolicy) : policy
  assert.equal(active.required_detector_ready, true)
  assert.deepEqual([active.effective.web_ingress, active.effective.web_output], ['enforce', 'enforce'])
  proof.policyVersion = active.policy_version
  proof.outputHold = active.configured.output_hold
  const {page, expect, api, state} = member
  const base = '/api/conversations/' + conversation.id
  const target = member.apiUrl + base + '/ag-ui/runs'
  const before = dbProof(state, conversation.id)
  await page.screenshot({path: path.join(admin.outDir, number + '-member-empty.png')})
  const captured = await observeResponse(page, target, 'strict' + number)
  await composer.fill(strictInput)
  const [post] = await Promise.all([
    page.waitForResponse(res => res.url() === target && res.request().method() === 'POST', {timeout}),
    page.getByRole('button', {name: '전송', exact: true}).last().click(),
  ])
  proof.admissionStatus = post.status()
  const command = post.request().postDataJSON()
  if (!post.ok()) {
    const identifiers = {runId: command.runId, messageId: command.messages?.at(-1)?.id}
    proof.generatedIds = Object.fromEntries(Object.entries(identifiers)
      .filter(([, value]) => typeof value === 'string')
      .map(([key, value]) => [key, {length: value.length, sha256: createHash('sha256').update(value).digest('hex')}]))
    proof.admissionCode = (await post.json()).error?.code
    assert.fail('member send HTTP ' + post.status() + ' ' + proof.admissionCode)
  }
  assert.equal(post.status(), 200)
  assert.equal(post.headers()['x-moldy-output-policy-version'], active.policy_version)
  const {wire} = await readWire(post, captured.wire)
  assertNoOriginal(wire, 'live SSE')
  const live = parseSse(wire)
  proof.terminal = live.at(-1)?.event.type
  proof.terminalCode = live.find(({event}) => event.type === 'RUN_ERROR')?.event.code
  assert.equal(proof.terminal, 'RUN_FINISHED', 'strict terminal ' + (proof.terminalCode ?? proof.terminal))
  const answer = textParts(live).join('')
  assertNoOriginal(answer, 'joined assistant deltas')
  assert.ok(answer.includes('[이메일]') && answer.includes('Gate stream complete.'))
  const usage = live.at(-1).event.usage
  assert.deepEqual(usage.map(call => [call.inputTokens, call.outputTokens, call.totalTokens]), [[30, 12, 42]])
  const usageActivity = live.filter(({event}) => event.activityType === 'moldy.usage').at(-1)?.event.content
  const user = page.locator('[data-moldy-message-role="user"] [data-chat-quote-text]')
  const assistant = page.locator('[data-moldy-message-role="assistant"]')
  const confirmVisible = async () => {
    await expect(user).toHaveText(safeTitle, {timeout})
    await expect(assistant.locator('.prose-chat')).toHaveText(answer, {timeout})
    await expect(assistant.getByRole('button', {name: '토큰 사용량 보기'})).toContainText('42', {timeout})
    assert.equal(await page.evaluate(() => window.strictOriginalVisible), false, 'original in visible bubble')
  }
  await confirmVisible()
  proof.liveAssistantDisplay = await page.evaluate(() => window.strictAssistantDisplay)
  assert.ok(proof.liveAssistantDisplay.complete)
  assert.equal((await api.get(base)).title, safeTitle)
  const query = '?runId=' + encodeURIComponent(command.runId)
  const history = await api.get(base + '/ag-ui/events' + query + '&limit=256')
  assertNoOriginal(history, 'journal replay')
  assert.equal(history.hasMore, false)
  assert.deepEqual(replayEvidence(history.frames), replayEvidence(live))
  const cursor = live.find(({event}) => event.type === 'TEXT_MESSAGE_CONTENT').id
  const resumed = await request(member, 'GET', base + '/ag-ui/stream' + query, undefined, {'Last-Event-ID': cursor})
  assert.equal(resumed.status(), 200)
  const resumedWire = await resumed.text()
  assertNoOriginal(resumedWire, 'resumed SSE')
  assert.deepEqual(replayEvidence(parseSse(resumedWire)), replayEvidence(live))
  const snapshot = await api.get(base + '/ag-ui/snapshot' + query + '&display=true')
  assert.equal(snapshot.outputPolicyVersion, active.policy_version)
  assertNoOriginal(snapshot, 'current snapshot')
  await page.reload()
  await confirmVisible()
  await expect(page.locator(`a[href="${chatPath}"]`).filter({hasText: safeTitle}).first())
    .toBeVisible({timeout})
  await page.screenshot({path: path.join(admin.outDir, number + '-member-reloaded.png')})
  const final = dbProof(state, conversation.id, strictMarkers)
  assertDatabase(final, before, true, active.policy_version, site)
  if (site === 'api') assert.equal(final.jobs.length, 0)
  assert.match(final.inputs[0].detectorVersion, /schift-v7/)
  const positive = dbProof(state, conversation.id, strictMasks)
  for (const table of ['conversation_run_inputs', 'conversations']) assert.deepEqual(positive.hits[table], [0, 1, 2])
  return Object.assign(proof, {detectorVersion: final.inputs[0].detectorVersion, outputDeltas: textParts(live).length,
    serverRunTtftMs: final.metrics[0].ttftMs, serverMessageTtftMs: usageActivity?.ttft_ms ?? null,
    safeTitle, usage, modelCalls: final.fixtureCalls - before.fixtureCalls, jobs: final.jobs.length,
    checkpoints: final.counts.checkpoints, digestVersion: final.receipts[0].digestVersion})
}

export default async function strictMember(admin) {
  const site = process.env.GATE_VERIFY_SITE ?? 'worker'
  const entry = process.env.GATE_VERIFY_ENTRY ?? 'fresh'
  const repeat = Number(process.env.GATE_VERIFY_REPEAT ?? 1)
  assert.ok(['worker', 'api'].includes(site) && ['fresh', 'mounted'].includes(entry))
  assert.ok(Number.isSafeInteger(repeat) && repeat > 0)
  const org = (await admin.api.get('/api/me/organizations')).find(row => row.is_active)
  assert.ok(org, 'select an active organization')
  const original = await admin.api.get('/api/tenants/' + org.tenant_id + '/guardrails/conversation-gate')
  const actor = await newMember(admin, admin.context.browser(), org)
  const member = memberChatContext(admin, actor)
  const results = []
  try {
    await actor.context.addInitScript(observeOriginalBubbles, strictMarkers)
    await withStrictDetector(admin, async () => {
      try {
        for (let number = 1; number <= repeat; number++) {
          const proof = {site, entry, number, memberIsSuperUser: actor.user.is_super_user}
          const errors = recordConversationErrors(actor.page)
          try {
            results.push(await verifyTurn(admin, member, entry, site, number, proof))
            assert.deepEqual(await errors.stop(), [], 'member conversation requests must complete')
          } catch (error) {
            await actor.page.screenshot({path: path.join(admin.outDir, number + '-member-failure.png')})
            const aria = await actor.page.locator('body').ariaSnapshot()
            await writeFile(path.join(admin.outDir, number + '-member-failure.aria.yml'), aria)
            throw error
          } finally {
            proof.failedResponses = await errors.stop()
            await writeFile(path.join(admin.outDir, number + '-turn.json'), JSON.stringify(proof, null, 2))
          }
        }
      } finally {
        await publishPolicy(admin, original.configured)
      }
    })
  } finally {
    await actor.context.close()
  }
  return {site, entry, results}
}
