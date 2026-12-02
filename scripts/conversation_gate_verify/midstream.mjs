import assert from 'node:assert/strict'
import { dbProof } from './db-proof.mjs'
import { openChat, publishPolicy } from './fault-support.mjs'

const timeout = 90_000
const prefix = 'Gate stream started.'
const suffix = 'Gate stream complete.'
const expected = prefix + ' ' + 'This sentence is safe to display. '.repeat(16) +
  'Contact: [이메일]. ' + 'The last part is safe. '.repeat(16) + suffix

async function checkReconnect(ctx) {
  const { page, api, context, expect, step } = ctx
  const { conversation, composer } = await openChat(ctx, 'Same policy reconnect')
  const path = '/api/conversations/' + conversation.id + '/ag-ui/'
  const before = dbProof(ctx.state, conversation.id)
  const reader = await context.newPage()
  // Keep an independent authenticated tab on the API origin for Last-Event-ID.
  await reader.goto(ctx.apiUrl + '/api/health')
  const postRequest = req => req.method() === 'POST' && new URL(req.url()).pathname === path + 'runs'
  const aborts = []
  page.on('requestfailed', req => {
    if (postRequest(req)) aborts.push(req.failure()?.errorText)
  })
  await step('before-send')
  await composer.fill('E2E_CONVERSATION_GATE fixture.input@example.invalid')
  const [post] = await Promise.all([
    page.waitForResponse(res => postRequest(res.request()), {timeout}),
    page.getByRole('button', {name: '전송', exact: true}).last().click(),
  ])
  assert.equal(post.status(), 200)
  const runId = post.request().postDataJSON().runId
  const query = '?runId=' + encodeURIComponent(runId)
  const assistant = page.locator('[data-moldy-message-role="assistant"]')
  const body = assistant.locator('.prose-chat')
  await expect(body).toContainText(prefix, {timeout})
  const partial = (await body.innerText()).trim()
  assert.ok(expected.startsWith(partial) && !partial.includes(suffix))
  const prior = await api.get(path + 'events' + query + '&limit=256')
  const first = prior.frames.find(({event}) => event.type === 'TEXT_MESSAGE_CONTENT')
  assert.ok(first?.id && first.event.delta && partial.startsWith(first.event.delta.trim()))

  const reads = []
  page.on('request', req => {
    const pathname = new URL(req.url()).pathname
    if (req.method() === 'GET' && pathname.startsWith(path)) reads.push(pathname.slice(path.length))
  })
  await page.reload({waitUntil: 'commit', timeout})
  const status = await reader.evaluate(async ({path, cursor}) => {
    const response = await fetch(path, {credentials: 'include', headers: {'Last-Event-ID': cursor}})
    window.resumedBody = response.text()
    return response.status
  }, {path: path + 'stream' + query, cursor: first.id})
  assert.equal(status, 200)
  const during = dbProof(ctx.state, conversation.id)
  assert.equal(during.runs[0]?.status, 'running')
  assert.equal(during.jobs[0]?.state, 'running')
  const wire = await reader.evaluate(() => window.resumedBody)
  const frames = wire.split(/\r?\n\r?\n/).flatMap(block => {
    const lines = block.split(/\r?\n/)
    const data = lines.find(line => line.startsWith('data:'))
    return data ? [{id: lines.find(line => line.startsWith('id:'))?.slice(3).trim(),
      event: JSON.parse(data.slice(5).trim())}] : []
  })
  assert.equal(frames[0].event.type, 'RUN_STARTED')
  assert.equal(frames.at(-1).event.type, 'RUN_FINISHED')
  assert.equal(frames.filter(({event}) => event.type === 'RUN_FINISHED').length, 1)
  const content = frames.filter(({event}) => event.type === 'TEXT_MESSAGE_CONTENT')
  assert.ok(content.length > 1)
  assert.deepEqual(content[0], first)
  assert.deepEqual([...new Set(content.map(({event}) => event.messageId))], [first.event.messageId])
  assert.equal(content.map(({event}) => event.delta).join(''), expected)
  const replay = await api.get(path + 'events' + query + '&limit=256')
  assert.deepEqual(replay.frames.filter(({event}) => event.type === 'TEXT_MESSAGE_CONTENT'), content)
  const usageFrames = rows => rows.filter(({event}) => event.activityType === 'moldy.usage')
  const activity = usageFrames(frames)
  assert.ok(activity.length > 0)
  assert.deepEqual(usageFrames(replay.frames), activity, 'usage updates retained their message and model IDs')
  assert.equal(new Set(activity.map(({event}) => event.messageId)).size, 1)
  const sample = activity.at(-1).event.content
  assert.equal(sample.assistant_msg_id, first.event.messageId)
  assert.deepEqual([sample.prompt_tokens, sample.completion_tokens], [30, 12])
  const usage = frames.at(-1).event.usage.map(call => [call.inputTokens, call.outputTokens, call.totalTokens])
  assert.deepEqual(usage, [[30, 12, 42]])
  await expect(assistant).toHaveCount(1, {timeout})
  await expect(body).toHaveText(expected, {timeout})
  await expect(assistant.getByRole('button', {name: '토큰 사용량 보기'})).toContainText('42', {timeout})
  await step('after-reconnect')
  assert.deepEqual(aborts, ['net::ERR_ABORTED'])
  assert.ok(reads.includes('history-page') && reads.includes('stream'))
  const final = dbProof(ctx.state, conversation.id)
  assert.equal(final.fixtureCalls - before.fixtureCalls, 1)
  assert.equal(final.fixtureCallsByProcess['backend.log'], before.fixtureCallsByProcess['backend.log'])
  assert.deepEqual([final.counts.calls, final.counts.runs, final.counts.inputs, final.counts.receipts], [1, 1, 1, 1])
  assert.equal(final.jobs.length, 1)
  assert.equal(final.jobs[0].attempts, 1)
  assert.equal(final.jobs[0].state, 'succeeded')
  assert.equal(final.metrics.length, 1)
  assert.equal(final.metrics[0].usageComplete, true)
  assert.deepEqual([final.metrics[0].promptTokens, final.metrics[0].completionTokens], [30, 12])
  await reader.close()
  return {runId, firstShownCharacters: partial.length, resumeStatus: status, workerStatusAtResume: during.jobs[0].state,
    originalPostFailures: aborts, reloadedChatReads: reads, textFrames: content.length, modelCalls: final.fixtureCalls - before.fixtureCalls,
    attempts: final.jobs[0].attempts, modelMessageId: sample.assistant_msg_id, usage}
}

export default async function (ctx) {
  const orgs = await ctx.api.get('/api/me/organizations')
  const company = orgs.find(org => org.is_active) ?? orgs[0]
  const path = '/api/tenants/' + company.tenant_id + '/guardrails/conversation-gate'
  const original = await ctx.api.get(path)
  const policy = await publishPolicy(ctx, {
    web_mode: 'enforce', prohibit_original: true, on_detection: 'redact', required_detector: 'common',
  })
  try {
    assert.equal(policy.effective.web_output, 'enforce')
    const result = await checkReconnect(ctx)
    assert.equal((await ctx.api.get(path)).policy_version, policy.policy_version)
    return result
  } finally {
    await publishPolicy(ctx, original.configured)
  }
}
