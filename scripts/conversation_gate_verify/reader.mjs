import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { writeFile } from 'node:fs/promises'
import path from 'node:path'

import { dbProof } from './db-proof.mjs'
import { publishPolicy, request } from './fault-support.mjs'

const fixtureStart = 'Gate stream started.'
const fixtureEnd = 'Gate stream complete.'
const inputEmail = 'reader.input@example.invalid'
const outputEmail = 'fixture.output@example.invalid'

async function newMember(admin, browser, org) {
  const email = `reader-${randomUUID()}@moldy.dev`
  const invitation = await admin.api.post(`/api/orgs/${org.id}/invitations`, { email, role: 'member' })
  const context = await browser.newContext({ baseURL: admin.appUrl, locale: 'ko-KR' })
  try {
    const registered = await context.request.post(`${admin.apiUrl}/api/auth/register`, {
      data: { email, password: `Verify-${randomUUID()}!`, name: 'Reader verification', invitation_token: invitation.token },
    })
    assert.equal(registered.status(), 201, 'register the conversation owner in the test organization')
    const { user, csrf_token: csrfToken } = await registered.json()
    await context.addInitScript(() => sessionStorage.setItem('moldy.onboarding_dismissed', '1'))
    return { context, user, csrfToken, page: await context.newPage() }
  } catch (error) {
    await context.close()
    throw error
  }
}

async function createChat(admin, owner, label) {
  const post = async (path, data) => {
    const res = await owner.context.request.post(admin.apiUrl + path, {
      headers: { 'X-CSRF-Token': owner.csrfToken }, data,
    })
    assert.equal(res.ok(), true, `prepare ${path}: HTTP ${res.status()}`)
    return res.json()
  }
  const agent = await post('/api/agents', {
    name: `Gate reader ${label} ${randomUUID().slice(0, 8)}`,
    model_id: await admin.scriptedModelId(), system_prompt: 'Reply briefly.',
  })
  const chat = await post(`/api/agents/${agent.id}/conversations`, {})
  const callsBefore = dbProof(admin.state, chat.id).fixtureCalls
  await owner.page.goto(`/agents/${agent.id}/conversations/${chat.id}`)
  await admin.expect(owner.page.getByRole('main').getByRole('heading', { name: agent.name }).first())
    .toBeVisible({ timeout: 90000 })
  const composer = owner.page.locator('textarea[data-moldy-composer-input="true"]').last()
  await admin.expect(composer).toBeEnabled({ timeout: 60000 })
  await composer.fill(`E2E_CONVERSATION_GATE ${label} ${inputEmail}`)
  const runPath = `/api/conversations/${chat.id}/ag-ui/runs`
  const [response] = await Promise.all([
    owner.page.waitForResponse(res => res.request().method() === 'POST' && new URL(res.url()).pathname === runPath,
      { timeout: 60000 }),
    owner.page.getByRole('button', { name: '전송', exact: true }).last().click(),
  ])
  assert.equal(response.status(), 200, 'normal composer send returned an SSE stream')
  const runId = response.request().postDataJSON().runId
  assert.ok(runId, 'the browser used a public run ID')
  return { id: chat.id, runId, path: `/api/conversations/${chat.id}/ag-ui`, callsBefore }
}

async function holdAfterFirstText(reader, chat) {
  // Chromium reads an actual streaming fetch, then deliberately stops consuming after the first text.
  // The fixture holds its later model chunks so there are also bytes the API has not sent yet.
  await reader.evaluate(({ path, runId, start }) => {
    const capture = { frames: [], held: false, cursor: null, done: false, failure: null }
    window.gateCapture = capture
    const hold = new Promise(resolve => { window.resumeGateCapture = resolve })
    const url = path + '/stream?runId=' + encodeURIComponent(runId)
    async function consume() {
      const response = await fetch(url, {credentials: 'include', cache: 'no-store'})
      if (!response.ok) throw new Error('second browser stream HTTP ' + response.status)
      const body = response.body.pipeThrough(new TextDecoderStream()).getReader()
      let buffer = ''
      let prefix = ''
      for (;;) {
        const { value, done } = await body.read()
        if (done) break
        buffer += value
        let separator
        while ((separator = buffer.indexOf('\n\n')) !== -1) {
          const block = buffer.slice(0, separator)
          buffer = buffer.slice(separator + 2)
          const lines = block.split('\n')
          const data = lines.find(line => line.startsWith('data: '))
          if (!data) continue
          const event = JSON.parse(data.slice(6))
          const id = lines.find(line => line.startsWith('id: '))?.slice(4)
          capture.frames.push(event)
          if (event.type === 'TEXT_MESSAGE_CONTENT') prefix += event.delta
          if (!capture.held && id && prefix.includes(start)) {
            capture.held = true
            capture.cursor = id
            capture.boundary = capture.frames.length
            await hold
          }
        }
      }
      capture.done = true
    }
    consume().catch(error => { capture.failure = String(error); capture.done = true })
  }, { ...chat, start: fixtureStart })
  await reader.waitForFunction(() => window.gateCapture.held || window.gateCapture.done, null, {timeout: 30000})
  const result = await reader.evaluate(() => ({
    cursor: window.gateCapture.cursor, failure: window.gateCapture.failure,
  }))
  assert.equal(result.failure, null)
  assert.ok(result.cursor, 'second browser received a committed first assistant text frame')
  return result.cursor
}

async function expectEnd(reader, code) {
  await reader.evaluate(() => window.resumeGateCapture())
  await reader.waitForFunction(() => window.gateCapture.done, null, {timeout: 45000})
  const {frames, boundary, failure} = await reader.evaluate(() => window.gateCapture)
  assert.equal(failure, null)
  assert.equal(frames.at(-1)?.type, 'RUN_ERROR', 'server terminated the open SSE connection')
  assert.equal(frames.at(-1)?.code, code)
  const suffix = frames.slice(boundary).filter(frame => frame.type === 'TEXT_MESSAGE_CONTENT')
  assert.equal(suffix.length, 0, 'no unconsumed assistant body was released under the old authority')
  return { code, framesBeforeHold: boundary, framesAfterHold: frames.length - boundary }
}

async function read(reader, path, stream = false) {
  return reader.evaluate(async ({path, stream}) => {
    const response = await fetch(path, {credentials: 'include', cache: 'no-store'})
    const data = stream && response.ok ? await response.text() : await response.json()
    return {status: response.status, data, outputPolicy: response.headers.get('X-Moldy-Output-Policy-Version')}
  }, {path, stream})
}

async function checkPolicy(admin, owner, reader) {
  const before = await publishPolicy(admin, {web_mode: 'off', prohibit_original: false, on_detection: 'redact', required_detector: 'common'})
  const chat = await createChat(admin, owner, 'policy')
  const cursor = await holdAfterFirstText(reader, chat)
  const userBubble = owner.page.locator('[data-moldy-message-role="user"] [data-chat-quote-text]')
  const assistantBody = owner.page.locator('[data-moldy-message-role="assistant"] .prose-chat')
  await admin.expect(userBubble).toContainText(inputEmail)
  await admin.expect(assistantBody).toContainText(fixtureStart)
  const ownerReads = []
  owner.page.on('request', req => {
    const pathname = new URL(req.url()).pathname
    if (req.method() === 'GET' && pathname.startsWith(chat.path + '/')) {
      ownerReads.push(pathname.slice(chat.path.length + 1))
    }
  })
  const after = await publishPolicy(admin, {web_mode: 'enforce', prohibit_original: true, on_detection: 'redact', required_detector: 'common'})
  assert.equal(after.effective.web_output, 'enforce')
  assert.notEqual(after.policy_version, before.policy_version)
  const termination = await expectEnd(reader, 'AG_UI_SNAPSHOT_REQUIRED')
  const query = '?runId=' + encodeURIComponent(chat.runId)
  for (const endpoint of ['/events', '/stream']) {
    const stale = await read(reader, chat.path + endpoint + query + '&after=' + encodeURIComponent(cursor), endpoint === '/stream')
    assert.equal(stale.status, 409, 'stale cursor ' + endpoint)
    assert.equal(stale.data.error.code, 'AG_UI_SNAPSHOT_REQUIRED')
  }
  await admin.expect.poll(() => dbProof(admin.state, chat.id).runs.map(run => run.status), {timeout: 90000}).toEqual(['completed'])
  const settled = dbProof(admin.state, chat.id, [inputEmail])
  assert.ok(settled.hits.conversation_run_inputs?.includes(0),
    'the off-policy historical input is present in its queue row before reauthorized replay')
  assert.ok(settled.counts.calls > 0)
  assert.equal(settled.fixtureCalls - chat.callsBefore, 1, 'the original send called the model once')
  const additional = {}
  const events = []
  let next = ''
  do {
    const page = await read(reader, chat.path + '/events' + query + '&limit=128' + (next ? '&after=' + encodeURIComponent(next) : ''))
    assert.equal(page.status, 200, 'reauthorized event list')
    events.push(...page.data.frames.map(frame => frame.event))
    if (!page.data.hasMore) break
    assert.ok(page.data.cursor && page.data.cursor !== next)
    next = page.data.cursor
  } while (true)
  const projected = events.filter(event => event.type === 'TEXT_MESSAGE_CONTENT').map(event => event.delta).join('')
  additional.events = [JSON.stringify(events), projected]
  const snapshot = await read(reader, chat.path + '/snapshot' + query + '&display=true')
  assert.equal(snapshot.status, 200, 'snapshot under current policy returned ' + (snapshot.data?.error?.code ?? snapshot.status))
  assert.equal(snapshot.data.outputPolicyVersion, after.policy_version)
  const userMessage = snapshot.data.messages.find(message => message.role === 'user')
  assert.equal(userMessage?.content, 'E2E_CONVERSATION_GATE policy [이메일]')
  additional.snapshot = [JSON.stringify(snapshot.data)]
  const replay = await read(reader, chat.path + '/stream' + query, true)
  assert.equal(replay.status, 200)
  assert.equal(replay.outputPolicy, after.policy_version)
  const replayText = replay.data.split('\n').filter(line => line.startsWith('data: '))
    .map(line => JSON.parse(line.slice(6))).filter(event => event.type === 'TEXT_MESSAGE_CONTENT').map(event => event.delta).join('')
  additional.stream = [replay.data, replayText]
  for (const [source, strings] of Object.entries(additional)) {
    const text = strings.join('\n')
    assert.ok(text.includes(fixtureEnd), `reauthorized ${source} contains the safe tail`)
    assert.ok(text.includes('[이메일]'), `reauthorized ${source} contains the redacted contact`)
    assert.ok(!text.includes(outputEmail) && !text.includes(inputEmail), `reauthorized ${source} masks both sentinels`)
  }
  // This is the original, still-mounted chat. Its own subscription and snapshot
  // must reconcile both bubbles when the policy changes mid-response.
  await admin.expect(userBubble).toHaveCount(1)
  await admin.expect(userBubble).toHaveText(userMessage.content, { timeout: 45000 })
  await admin.expect(assistantBody).toHaveCount(1)
  await admin.expect(assistantBody).toHaveText(projected, { timeout: 45000 })
  assert.ok(ownerReads.includes('snapshot') || ownerReads.includes('history-page'),
    'the open chat must read an authorized snapshot automatically after reset')
  await owner.page.screenshot({path: path.join(admin.outDir, 'mounted-policy-reset.png')})
  await writeFile(path.join(admin.outDir, 'mounted-policy-reset.aria.yml'),
    await owner.page.locator('body').ariaSnapshot())
  const final = dbProof(admin.state, chat.id)
  assert.equal(final.fixtureCalls, settled.fixtureCalls)
  assert.equal(final.counts.calls, settled.counts.calls)
  assert.equal(final.counts.runs, settled.counts.runs)
  return {
    conversationId: chat.id, runId: chat.runId, termination,
    oldPolicy: before.policy_version, currentPolicy: after.policy_version,
    historicalQueueContainsOriginal: true, staleEventsAndStream: 409, replayedFrames: events.length,
    redactedSurfaces: [...Object.keys(additional), 'mountedChat'], mountedChatReads: ownerReads,
    readModelCalls: final.fixtureCalls - settled.fixtureCalls,
  }
}

async function checkRevocation(admin, orgId, owner, reader) {
  const chat = await createChat(admin, owner, 'membership')
  const cursor = await holdAfterFirstText(reader, chat)
  const org = await request(admin, 'GET', '/api/orgs/' + orgId)
  assert.equal(org.status(), 200)
  const changed = await request(admin, 'PATCH', `/api/orgs/${orgId}/members/${owner.user.id}`, {status: 'suspended'}, {'If-Match': org.headers().etag})
  assert.equal(changed.status(), 200, 'company operator suspended this organization membership')
  const termination = await expectEnd(reader, 'AG_UI_READ_DENIED')
  const statuses = {}
  const query = '?runId=' + encodeURIComponent(chat.runId)
  for (const endpoint of ['/events', '/stream', '/snapshot']) {
    const path = chat.path + endpoint + query + (endpoint === '/snapshot' ? '' : '&after=' + encodeURIComponent(cursor))
    const denied = await read(reader, path, endpoint === '/stream')
    assert.ok([401,403,404].includes(denied.status), 'revoked read ' + endpoint + ' HTTP ' + denied.status)
    statuses[endpoint] = denied.status
  }
  const modelCalls = dbProof(admin.state, chat.id).fixtureCalls - chat.callsBefore
  assert.equal(modelCalls, 1, 'revoked reads never invoke the model again')
  return {conversationId: chat.id, runId: chat.runId, termination, statuses, modelCalls}
}

export default async function run(admin) {
  const org = (await admin.api.get('/api/me/organizations')).find(row => row.is_active)
  const policy = '/api/tenants/' + org.tenant_id + '/guardrails/conversation-gate'
  const original = await admin.api.get(policy)
  const browser = admin.context.browser()
  const owner = await newMember(admin, browser, org)
  let second
  try {
    second = await browser.newContext({storageState: await owner.context.storageState()})
    const reader = await second.newPage()
    await reader.goto(admin.apiUrl + '/api/health')
    const results = {}
    const failures = []
    for (const [name, test] of [
      ['policy-reset', () => checkPolicy(admin, owner, reader)],
      ['membership-revocation', async () => {
        await publishPolicy(admin, {web_mode: 'enforce', prohibit_original: true, on_detection: 'redact', required_detector: 'common'})
        return checkRevocation(admin, org.id, owner, reader)
      }],
    ]) {
      try {
        results[name] = await test()
      } catch (error) {
        failures.push(name + ': ' + String(error))
        results[name] = {error: String(error)}
      }
      await writeFile(path.join(admin.outDir, name + '.json'), JSON.stringify(results[name], null, 2))
    }
    assert.deepEqual(failures, [])
    return results
  } finally {
    await second?.close()
    await owner.context.close()
    await publishPolicy(admin, original.configured)
  }
}
