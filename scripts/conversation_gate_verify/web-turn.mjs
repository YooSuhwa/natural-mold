import assert from 'node:assert/strict'
import { writeFile } from 'node:fs/promises'
import path from 'node:path'
import { dbProof } from './db-proof.mjs'
import { publishPolicy, request as httpRequest } from './fault-support.mjs'

const INPUT_EMAIL = 'fixture.input@example.invalid'
const OUTPUT_EMAIL = 'fixture.output@example.invalid'
const markdown = process.env.GATE_VERIFY_FORMAT === 'markdown'
const QUERY = INPUT_EMAIL + (markdown ? ' E2E_CONVERSATION_GATE_MARKDOWN' : ' E2E_CONVERSATION_GATE')
const PREFIX = markdown ? '요약:' : 'Gate stream started.'
const SUFFIX = markdown ? 'End of the report.' : 'Gate stream complete.'
const REPLY = (markdown
  ? '## 요약:\n\n' + 'I/O and build_version. 설명을 계속합니다. '.repeat(16) +
    '다음 설명입니다. '.repeat(24) + '\n\n'
  : PREFIX + ' ' + 'This sentence is safe to display. '.repeat(16)) +
  'Contact: ' + OUTPUT_EMAIL + '. ' + 'The last part is safe. '.repeat(16) + SUFFIX
const MASK = '[이메일]'
const TIMEOUT = 90_000

async function observeDisplay(send) {
  // Use the browser monotonic clock at the actual click and the first rendering of this answer.
  // Accumulate only timestamps and booleans, never the submitted value.
  await send.evaluate((button, markers) => {
    const sample = { clicked: null, firstSafe: null, final: null, partial: false, exposed: false,
      userExposed: false, partialBodyLengths: [] }
    window.moldyGateTiming = sample
    const measure = () => {
      if (sample.clicked === null) return
      const users = document.querySelectorAll('[data-moldy-message-role="user"] [data-chat-quote-text]')
      for (const user of users) {
        if (user.getClientRects().length && user.innerText.includes(markers.inputEmail)) sample.userExposed = true
      }
      const bodies = document.querySelectorAll('[data-moldy-message-role="assistant"] .prose-chat')
      for (const body of bodies) {
        if (!body.getClientRects().length) continue
        const shown = body.innerText.trim()
        if (shown.includes(markers.outputEmail)) sample.exposed = true
        if (!shown || !(shown.startsWith(markers.prefix) || markers.prefix.startsWith(shown))) continue
        const now = performance.now()
        sample.firstSafe ??= now
        if (shown.includes(markers.suffix)) sample.final ??= now
        else {
          sample.partial = true
          if (sample.partialBodyLengths.at(-1) !== shown.length) sample.partialBodyLengths.push(shown.length)
        }
      }
    }
    button.addEventListener('click', () => { sample.clicked = performance.now() }, { capture: true, once: true })
    new MutationObserver(measure).observe(document.body, { subtree: true, childList: true, characterData: true })
  }, { prefix: PREFIX, suffix: SUFFIX, outputEmail: OUTPUT_EMAIL, inputEmail: INPUT_EMAIL })
}

async function observeResponse(page, target, mode) {
  const binding = 'moldyObserveWire_' + mode
  const captured = Promise.withResolvers()
  await page.exposeFunction(binding, captured.resolve)
  await page.evaluate(({ target, binding }) => {
    const fetch = window.fetch
    window.fetch = function (input, init) {
      const url = input instanceof Request ? input.url : String(input)
      const method = init?.method ?? (input instanceof Request ? input.method : 'GET')
      if (method.toUpperCase() !== 'POST' || new URL(url, location.href).href !== target) {
        return fetch.call(this, input, init)
      }
      window.fetch = fetch
      return fetch.call(this, input, init).then(response => {
        // Let the application consume the original stream with its own reader.
        void response.clone().text().then(
          text => window[binding]({ text }),
          () => window[binding]({ error: true }),
        )
        return response
      })
    }
  }, { target, binding })
  return { wire: captured.promise }
}

async function readWire(response, captured) {
  try {
    return { wire: (await response.body()).toString('utf8'), method: 'browser-response' }
  } catch {
    // Chromium can evict a completed fetch from its Network.getResponseBody cache.
    // The clone captures the same POST and body, with no second network call.
    let timeout
    try {
      const copy = await Promise.race([captured, new Promise((_, reject) => {
        timeout = setTimeout(() => reject(new Error('original web POST body capture timed out')), TIMEOUT)
      })])
      assert.ok(typeof copy.text === 'string', 'original web POST body capture failed')
      return { wire: copy.text, method: 'browser-fetch-clone' }
    } finally {
      clearTimeout(timeout)
    }
  }
}

function parseSse(wire) {
  return wire.split(/\r?\n\r?\n/).flatMap(block => {
    const lines = block.split(/\r?\n/)
    const data = lines.filter(line => line.startsWith('data:')).map(line => line.slice(5).trimStart()).join('\n')
    if (!data) return []
    const id = lines.find(line => line.startsWith('id:'))?.slice(3).trim()
    return [{ id, event: JSON.parse(data) }]
  })
}

function textParts(frames) {
  return frames.filter(({ event }) => event.type === 'TEXT_MESSAGE_CONTENT').map(({ event }) => event.delta)
}

function assertNoOriginal(value) {
  const serialized = typeof value === 'string' ? value : JSON.stringify(value)
  assert.ok(!serialized.includes(INPUT_EMAIL), 'input email survived current display policy')
  assert.ok(!serialized.includes(OUTPUT_EMAIL), 'output email survived current display policy')
}

function assertDatabase(db, before, enforced, version, site) {
  assert.equal(db.counts.inputs, 1)
  assert.equal(db.counts.runs, 1)
  assert.equal(db.counts.receipts, 1)
  assert.equal(db.counts.calls, 1)
  assert.ok(db.counts.checkpoints > 0 && db.decoded.checkpoint_writes > 0)
  assert.equal(db.counts.orphan_checkpoint_writes, 0, 'task writes reference missing checkpoints')
  assert.equal(db.fixtureCalls, before.fixtureCalls + 1, 'replaying a turn must not invoke its model')
  const apiCalls = db.fixtureCallsByProcess['backend.log'] - before.fixtureCallsByProcess['backend.log']
  if (site === 'worker') {
    assert.equal(apiCalls, 0)
    assert.ok(db.runs[0].worker)
    assert.deepEqual(db.jobs, [{
      type: enforced ? 'conversation.run@v2' : 'conversation.run',
      state: 'succeeded', attempts: 1, runId: db.runs[0].id,
    }])
  } else {
    assert.equal(apiCalls, 1)
  }
  assert.equal(db.runs[0].status, 'completed')
  assert.equal(db.inputs[0].id, db.receipts[0].inputId)
  if (enforced) {
    assert.deepEqual(db.hits, {}, 'a sensitive marker reached durable storage')
    assert.equal(db.inputs[0].inspection, 'complete')
    assert.ok(db.inputs[0].detectorVersion)
    assert.equal(db.inputs[0].policyVersion, version)
    assert.match(db.receipts[0].digestVersion, /^tenant-hmac-v1:/)
  } else {
    assert.equal(db.inputs[0].inspection, 'not_required')
    assert.equal(db.receipts[0].digestVersion, 'sha256-v1')
    assert.deepEqual(db.hits.conversations, [0])
    assert.deepEqual(db.hits.conversation_run_inputs, [0])
    assert.deepEqual(db.hits['message_event_chunks.joined'], [1])
    assert.deepEqual(db.hits.checkpoint_writes, [0, 1])
  }
  assert.equal(db.metrics.length, 1)
  const metric = db.metrics[0]
  assert.equal(metric.usageComplete, true)
  assert.equal(metric.promptTokens, 30)
  assert.equal(metric.completionTokens, 12)
  // This first-turn fixture has a long explicit pause after its first delta.
  // The existing server content predicate fires on the final values event.
  assert.ok(metric.ttftMs >= 4500 && metric.ttftMs <= metric.elapsedMs,
    'server TTFT no longer tracks first observed model content')
}

function replayEvidence(frames) {
  return frames.flatMap(({event}) => {
    if (event.type === 'TEXT_MESSAGE_CONTENT') return [[event.type, event.messageId, event.delta]]
    if (event.type === 'RUN_FINISHED') return [[event.type, event.runId, event.usage]]
    if (event.activityType === 'moldy.usage') return [[event.activityType, event.messageId, event.content]]
    return []
  })
}

async function expectVisibleAnswer(expect, assistant, answer) {
  if (!markdown) {
    await expect(assistant).toContainText(answer)
    return
  }
  const body = assistant.locator('.prose-chat')
  // The chat renderer uses a bold paragraph for Markdown headings.
  await expect(body.locator('p').first()).toHaveClass(/font-bold/)
  await expect(body.locator('p')).toHaveText([PREFIX, ...answer.split('\n\n').slice(1)])
}

async function runSample(ctx, agent, mode) {
  const { api, page, expect, step, outDir, state } = ctx
  const enforced = mode === 'enforce'
  const settings = await publishPolicy(ctx, { web_mode: mode, prohibit_original: enforced,
    on_detection: 'redact', required_detector: 'common' })
  if (enforced) {
    assert.equal(settings.effective.web_ingress, 'enforce')
    assert.equal(settings.effective.web_output, 'enforce')
  }
  const answer = enforced ? REPLY.replace(OUTPUT_EMAIL, MASK) : REPLY
  const sent = enforced ? QUERY.replace(INPUT_EMAIL, MASK) : QUERY
  const conversation = await api.post('/api/agents/' + agent.id + '/conversations', {})
  const base = '/api/conversations/' + conversation.id
  const before = dbProof(state, conversation.id)
  const runPath = base + '/ag-ui/runs'
  await page.goto('/agents/' + agent.id + '/conversations/' + conversation.id)
  await expect(page.getByRole('main').getByRole('heading', { name: agent.name }).first())
    .toBeVisible({ timeout: TIMEOUT })
  const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
  await expect(composer).toBeEnabled({ timeout: TIMEOUT })
  const assistant = page.locator('[data-moldy-message-role="assistant"]').filter({ hasText: SUFFIX })
  await expect(page.locator('[data-moldy-message-role]')).toHaveCount(0)
  await step(mode + '-empty')
  await composer.fill(QUERY)
  const send = page.getByRole('button', { name: '전송', exact: true }).last()
  await observeDisplay(send)
  const captured = await observeResponse(page, new URL(runPath, ctx.apiUrl).href, mode)
  const request = page.waitForResponse(res =>
    new URL(res.url()).pathname === runPath && res.request().method() === 'POST', { timeout: TIMEOUT })
  await send.click()
  const response = await request
  assert.equal(response.status(), 200, 'ordinary web send failed')
  assert.match(response.headers()['content-type'], /text\/event-stream/)
  const publicId = response.request().postDataJSON().runId
  assert.ok(publicId)
  let workerAtFirstParagraph
  if (markdown) {
    const visible = page.locator('[data-moldy-message-role="assistant"] .prose-chat')
    await expect(visible).toContainText('I/O and build_version.', { timeout: TIMEOUT })
    const during = dbProof(state, conversation.id)
    workerAtFirstParagraph = { run: during.runs[0]?.status, job: during.jobs[0]?.state }
    assert.equal(workerAtFirstParagraph.run, 'running', 'formatted prose must be visible before the run ends')
    if (process.env.GATE_VERIFY_SITE !== 'api') assert.equal(workerAtFirstParagraph.job, 'running')
    await step(mode + '-partial-markdown')
  }
  const { wire, method } = await readWire(response, captured.wire)
  const frames = parseSse(wire)
  await writeFile(path.join(outDir, mode + '-sse.txt'), wire)
  const deltas = textParts(frames)
  assert.equal(deltas.join(''), answer, 'safe live delta sequence must reproduce the exact answer')
  assert.ok(deltas.length > 1, 'long, safe answer did not stream progressively')
  const terminal = frames.filter(({ event }) => event.type === 'RUN_FINISHED')
  assert.equal(terminal.length, 1)
  const totals = terminal[0].event.usage ?? []
  assert.deepEqual(totals.map(entry => [entry.inputTokens, entry.outputTokens, entry.totalTokens]),
    [[30, 12, 42]], 'run total double counted or dropped a model call')
  assert.equal(frames.filter(({ event }) => event.type === 'RUN_ERROR').length, 0)
  if (enforced) assertNoOriginal(wire)
  await expect(assistant).toHaveCount(1, { timeout: TIMEOUT })
  await expectVisibleAnswer(expect, assistant, answer)
  const user = page.locator('[data-moldy-message-role="user"] [data-chat-quote-text]')
  await expect(user).toHaveText(sent, { timeout: TIMEOUT })
  const timing = await page.evaluate(() => window.moldyGateTiming)
  assert.ok(timing.clicked !== null && timing.firstSafe !== null && timing.final !== null)
  assert.ok(timing.partial && timing.final > timing.firstSafe, 'first body and final text appeared together')
  if (markdown) assert.ok(timing.partialBodyLengths.length > 1, 'formatted answer did not progress before completion')
  assert.equal(timing.exposed, !enforced)
  const usageFrames = frames.map(entry => entry.event)
    .filter(event => event.activityType === 'moldy.usage')
  assert.equal(new Set(usageFrames.map(event => event.messageId)).size, 1,
    'usage updates must coalesce on one card for this call')
  const usage = usageFrames.at(-1)?.content
  assert.equal(usage?.prompt_tokens, 30, 'missing measured model usage on the wire')
  assert.equal(usage.completion_tokens, 12)
  assert.ok(usage.ttft_ms >= 4500, 'final usage update lost the observed model TTFT')
  const usageBadge = assistant.getByRole('button', { name: '토큰 사용량 보기' })
  await expect(usageBadge).toBeVisible({ timeout: TIMEOUT })
  await expect(usageBadge).toContainText('42')
  await step(mode + '-received')

  const replay = await api.get(base + '/ag-ui/events?limit=256&runId=' + encodeURIComponent(publicId))
  assert.equal(replay.hasMore, false)
  assert.equal(replay.terminal, true)
  assert.deepEqual(replayEvidence(replay.frames), replayEvidence(frames))
  const firstPart = replay.frames.find(({event}) => event.type === 'TEXT_MESSAGE_CONTENT')
  const resumed = await api.get(base + '/ag-ui/events?limit=256&runId=' +
    encodeURIComponent(publicId) + '&after=' + encodeURIComponent(firstPart.id))
  const suffix = replay.frames.slice(replay.frames.indexOf(firstPart) + 1)
  assert.deepEqual(replayEvidence(resumed.frames), replayEvidence(suffix))
  const reconnect = await httpRequest(ctx, 'GET', base + '/ag-ui/stream?runId=' +
    encodeURIComponent(publicId), undefined, { 'Last-Event-ID': firstPart.id })
  assert.equal(reconnect.status(), 200)
  const reconnectWire = await reconnect.text()
  await writeFile(path.join(outDir, mode + '-reconnected-sse.txt'), reconnectWire)
  // A socket reconnect validates its cursor and replays a full SDK sequence starting
  // with RUN_STARTED. The paginated events API above returns just the suffix.
  const reconnected = parseSse(reconnectWire)
  assert.equal(reconnected[0].event.type, 'RUN_STARTED')
  assert.deepEqual(replayEvidence(reconnected), replayEvidence(frames))
  if (enforced) {
    assertNoOriginal(replay)
    assertNoOriginal(resumed)
    assertNoOriginal(reconnectWire)
  }

  await page.reload()
  await expect(assistant).toHaveCount(1, { timeout: TIMEOUT })
  await expectVisibleAnswer(expect, assistant, answer)
  await expect(usageBadge).toContainText('42')
  await expect(user).toHaveText(sent)
  const snapshot = await api.get(base + '/ag-ui/snapshot?display=true&runId=' + encodeURIComponent(publicId))
  const history = await api.get(base + '/ag-ui/history-page')
  const title = (await api.get(base)).title
  assert.ok(title.includes(enforced ? MASK : INPUT_EMAIL), 'auto title not derived from expected input')
  assert.ok(snapshot.messages.some(message => message.role === 'assistant' && message.content === answer))
  if (enforced) { assertNoOriginal(title); assertNoOriginal(snapshot); assertNoOriginal(history) }
  await step(mode + '-replayed')
  const db = dbProof(state, conversation.id, [INPUT_EMAIL, OUTPUT_EMAIL])
  await writeFile(path.join(outDir, mode + '-db.json'), JSON.stringify(db, null, 2))
  assertDatabase(db, before, enforced, settings.policy_version, process.env.GATE_VERIFY_SITE ?? 'worker')
  const summary = { conversationId: conversation.id, publicId, version: settings.policy_version,
    wireCapture: method,
    physicalRunId: snapshot.physicalRunId, tokenUsage: usage, terminalUsage: totals,
    serverRunTtftMs: db.metrics[0].ttftMs, serverMessageTtftMs: usage.ttft_ms ?? null,
    firstVisibleBodyMs: timing.firstSafe - timing.clicked, completeBodyMs: timing.final - timing.clicked,
    originalUserBubbleSeen: timing.userExposed, originalAssistantBodySeen: timing.exposed,
    distinctDeltas: deltas.length, partialBodyLengths: timing.partialBodyLengths, workerAtFirstParagraph,
    replayedDeltas: textParts(resumed.frames).length }
  await writeFile(path.join(outDir, mode + '-metrics.json'), JSON.stringify(summary, null, 2))
  assert.equal(timing.userExposed, !enforced, 'an unapproved optimistic user bubble became visible')
  return { ...summary, db }
}

export default async function (ctx) {
  const mode = process.env.GATE_VERIFY_MODE ?? 'both'
  assert.ok(['both', 'off', 'enforce'].includes(mode))
  const agent = await ctx.api.post('/api/agents', { name: 'Web PII ' + Date.now(),
    system_prompt: 'Respond to the request.', model_id: await ctx.scriptedModelId() })
  const samples = {}
  let differenceMs
  for (const choice of mode === 'both' ? ['off', 'enforce'] : [mode]) {
    samples[choice] = await runSample(ctx, agent, choice)
  }
  if (mode === 'both') {
    assert.equal(samples.off.tokenUsage.prompt_tokens, samples.enforce.tokenUsage.prompt_tokens)
    assert.equal(samples.off.tokenUsage.completion_tokens, samples.enforce.tokenUsage.completion_tokens)
    assert.equal(samples.off.terminalUsage.length, samples.enforce.terminalUsage.length)
    assert.equal(samples.off.serverMessageTtftMs === null, samples.enforce.serverMessageTtftMs === null,
      'current model-content TTFT availability changed under output protection')
    differenceMs = {
      serverRunTtft: samples.enforce.serverRunTtftMs - samples.off.serverRunTtftMs,
      firstVisibleBody: samples.enforce.firstVisibleBodyMs - samples.off.firstVisibleBodyMs,
    }
  }
  return { agentId: agent.id, samples, differenceMs }
}
