import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { pathToFileURL } from 'node:url'
import { browserFailureSite, browserSession, openRoom, roomRow } from './timeline_browser_session.mjs'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = frontend('@playwright/test')
const timing = { timeout: 45_000 }
const uuid = /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i
const tokenFormat = /^[\da-f]{64}$/

// Hold only this reader's real requests. A slower request arriving after another tab's
// successful command must be rejected by the server, even when both forms were actionable.
function gate() {
  let release
  const promise = new Promise((done) => { release = done })
  return { promise, release }
}

function commandResponse(page, path) {
  return page.waitForResponse((response) => new URL(response.url()).pathname === path &&
    response.request().method() === 'POST' &&
    response.request().postDataJSON()?.forwardedProps?.moldy?.operation === 'room_answer', timing)
}

function verifySent(response, state, token) {
  const envelope = response.request().postDataJSON()
  const command = envelope.forwardedProps.moldy
  assert.ok(command.operation === 'room_answer' && command.assignmentId === state.assignment_id &&
    command.waitId === state.wait_id && command.answerToken === token &&
    uuid.test(command.clientRequestId), 'Room answer did not correlate to the displayed wait')
  assert.equal(envelope.threadId, state.room_id)
  assert.equal(envelope.runId, 'mctl1:room_answer:' + command.clientRequestId)
  assert.ok(state.answer_kind === 'text'
    ? command.answer.kind === 'text' && command.answer.text === state.answer_text
    : command.answer.kind === 'option' && command.answer.optionIndex === state.target_index,
  'Room answer differed from the selected input')
  return command.clientRequestId
}

async function displayedAnswer(session, state, inline = false) {
  const base = '/api/rooms/' + state.room_id + '/assignments/' + state.assignment_id
  const card = roomRow(session.page, state.message_id)
    .locator('[data-room-assignment-id="' + state.assignment_id + '"]')
  const trigger = inline
    ? card.locator('[data-room-wait-id="' + state.wait_id + '"] [data-room-action="inline-room-decision"]')
    : card.locator('[data-room-action="open-assignment"]')
  const [snapshot] = await Promise.all([
    session.page.waitForResponse((r) => r.request().method() === 'GET' &&
      new URL(r.url()).pathname === base + '/snapshot', timing),
    trigger.click(),
  ])
  assert.equal(snapshot.status(), 200)
  const item = (await snapshot.json()).items.find(({ id }) => id === state.wait_id)
  assert.ok(item?.answer?.kind === state.answer_kind && item.answer.prompt === state.initial_prompt &&
    tokenFormat.test(item.answer.answerToken), 'No authorized native question in the detail')
  const dialog = session.page.getByRole('dialog', { name: '배정 상세', exact: true })
  const form = (inline ? card : dialog).getByRole('form', { name: state.initial_prompt, exact: true })
  await expect(form).toHaveAttribute('data-room-wait-id', state.wait_id, timing)
  await expect(form).toHaveAttribute('data-room-answer-kind', state.answer_kind, timing)
  assert.ok(!(await session.page.content()).includes(item.answer.answerToken), 'Wait token in DOM')
  if (state.answer_kind === 'text') {
    await form.getByRole('textbox', { name: '답변', exact: true }).fill(state.answer_text)
  } else {
    assert.ok(item.answer.options.some((option) =>
      option.index === state.target_index && option.label === state.target_label
    ), 'Selected option did not match its native index')
    await form.getByRole('radio', { name: state.target_label, exact: true }).check()
  }
  return { form, token: item.answer.answerToken, surface: inline ? 'timeline' : 'detail' }
}

async function otherReader(manager, state, token) {
  const root = '/api/rooms/' + state.room_id
  const [summary, privateDetail, page] = await Promise.all([
    manager.context.request.get(manager.base + root + '/snapshot'),
    manager.context.request.get(manager.base + root + '/assignments/' + state.assignment_id + '/snapshot'),
    manager.page.content(),
  ])
  assert.equal(summary.status(), 200)
  assert.equal(privateDetail.status(), 404)
  const payloads = [page, await summary.text(), await privateDetail.text()]
  const forbidden = [token, state.initial_prompt, state.wait_id]
  for (const payload of payloads) {
    assert.ok(forbidden.every((value) => !payload.includes(value)), 'Private wait visible to another member')
  }
  await expect(manager.page.locator('[data-room-answer-kind], [data-room-action="inline-room-decision"]')).toHaveCount(0, timing)
  return privateDetail.status()
}

export async function verifyBrowserAnswer(state) {
  assert.ok(['text', 'option'].includes(state.answer_kind))
  assert.ok(['detail', 'timeline'].includes(state.winner_surface ?? 'detail'))
  for (const base of [state.api_url, state.second_api_url, state.app_url]) {
    assert.equal(new URL(base).hostname, '127.0.0.1')
  }
  const browser = await chromium.launch()
  const sessions = []
  const delayedCommand = gate()
  const releaseCommand = gate()
  const releaseObservations = gate()
  let phase = 'signed-in requesters and other member'
  try {
    for (const [account, base] of [
      [state.requester, state.api_url], [state.requester, state.second_api_url],
      [state.manager, state.second_api_url],
    ]) {
      sessions.push(await browserSession(browser, state, account, base, { width: 1280, height: 900 }))
    }
    const [winner, stale, manager] = sessions
    const root = '/api/rooms/' + state.room_id
    const detailSnapshot = root + '/assignments/' + state.assignment_id + '/snapshot'
    const controlPath = root + '/commands'
    let parked = true
    await stale.page.route((url) => url.pathname.startsWith(root + '/') && url.pathname.endsWith('/ag-ui'),
      async (route) => {
        if (parked) await releaseObservations.promise
        await route.fallback()
      })
    await stale.page.route((url) => url.pathname === controlPath, async (route) => {
      const cmd = route.request().postDataJSON()?.forwardedProps?.moldy
      if (cmd?.operation === 'room_answer') {
        delayedCommand.release()
        await releaseCommand.promise
      }
      await route.fallback()
    })
    phase = 'authorized native question and other-member denial'
    await Promise.all(sessions.map((session) => openRoom(session, state.room_id)))
    const [first, late] = await Promise.all([displayedAnswer(winner, state, state.winner_surface === 'timeline'), displayedAnswer(stale, state)])
    assert.ok(first.token === late.token, 'Replicas projected different answer slots')
    const denied = await otherReader(manager, state, first.token)

    phase = 'two browser-originated decisions'
    const staleResponse = commandResponse(stale.page, controlPath)
    await Promise.all([
      late.form.getByRole('button', { name: '응답 보내기', exact: true }).click(),
      Promise.race([delayedCommand.promise, staleResponse.then(() => { throw Error('Unparked late decision') })]),
    ])
    const [accepted] = await Promise.all([
      commandResponse(winner.page, controlPath),
      first.form.getByRole('button', { name: '응답 보내기', exact: true }).click(),
    ])
    assert.equal(accepted.status(), 200)
    const key = verifySent(accepted, state, first.token)
    const frames = (await accepted.text()).split(/\r?\n/).filter((line) => line.startsWith('data:')).map((line) => JSON.parse(line.slice(5)))
    assert.deepEqual(frames.map((frame) => frame.type), ['RUN_STARTED', 'CUSTOM', 'RUN_FINISHED'])
    const receipt = frames[1].value
    assert.ok(frames[1].name === 'moldy.command_receipt' && receipt.status === 'accepted' &&
      receipt.operation === 'room_answer' && receipt.clientRequestId === key && receipt.waitId === state.wait_id &&
      receipt.assignmentId === state.assignment_id && uuid.test(receipt.receiptId), 'Response was not a matching answer receipt')
    assert.ok(!JSON.stringify(receipt).includes(first.token), 'Command receipt contained a private slot')
    phase = 'server rejects the stale tab and the tab fetches a new projection'
    // Read the error envelope before the product correctly cancels its unused body.
    // Only the stale tab's finite detail GET participates. Keep the real fetch and response.
    await stale.page.evaluate((detail) => {
      const fetchDetail = window.fetch
      window.roomAnswerDeferredReads = []
      window.fetch = async (...args) => {
        const response = await fetchDetail.apply(window, args)
        if ((response.status === 429 || response.status === 409) &&
            new URL(response.url).pathname === detail) {
          const envelope = await response.clone().json()
          window.roomAnswerDeferredReads.push({ status: response.status, code: envelope.error?.code })
        }
        return response
      }
    }, detailSnapshot)
    const deferredReads = []
    const freshSnapshot = stale.page.waitForResponse((response) => {
      if (response.request().method() !== 'GET' || new URL(response.url()).pathname !== detailSnapshot) return false
      if (response.status() !== 429 && response.status() !== 409) return true
      deferredReads.push(response)
      return false
    }, timing)
    releaseCommand.release()
    const conflict = await staleResponse
    assert.equal(conflict.status(), 409)
    const staleKey = verifySent(conflict, state, late.token)
    assert.notEqual(staleKey, key)
    parked = false
    releaseObservations.release()
    const fresh = await freshSnapshot
    phase = 'refresh response HTTP ' + fresh.status()
    assert.equal(fresh.status(), 200)
    const envelopes = await stale.page.evaluate(() => window.roomAnswerDeferredReads)
    assert.deepEqual(envelopes.map((read) => read.status), deferredReads.map((read) => read.status()))
    for (const [index, read] of deferredReads.entries()) {
      const { code } = envelopes[index]
      if (read.status() === 429) {
        assert.equal(code, 'ROOM_READ_BUSY')
        assert.equal(read.headers()['retry-after'], '1')
      } else {
        assert.equal(code, 'AG_UI_SNAPSHOT_REQUIRED')
      }
    }
    const freshData = await fresh.json()
    assert.ok(!freshData.items.some((item) => item.id === state.wait_id && item.answer), 'Fresh snapshot retained obsolete answer slot')
    await expect(stale.page.locator('form[data-room-wait-id="' + state.wait_id + '"]')).toHaveCount(0, timing)
    await expect(winner.page.locator('form[data-room-wait-id="' + state.wait_id + '"]')).toHaveCount(0, timing)
    assert.equal(await otherReader(manager, state, first.token), 404)
    await expect.poll(() => winner.wire.report().completedCommands, timing).toBe(1)
    assert.equal(stale.wire.report().completedCommands, 0)
    assert.equal(manager.wire.report().commands, 0)
    assert.ok(sessions.every((s) => s.browserErrors.length === 0), 'Unexpected browser page error')
    return { receipt: receipt.receiptId, command: key, stale_command: staleKey, accepted: 200, stale: 409,
      manager_detail: denied, manager_forms: 0, requester_posts: 2, refreshed: 1, winner_surface: first.surface }
  } catch (error) {
    // Keep the question, answer, slot and browser credentials out of captured logs.
    if (state.failure_site) await writeFile(state.failure_site, JSON.stringify({ phase, site: browserFailureSite(error) }) + '\n', { mode: 0o600 })
    throw Error('Room answer browser failed during ' + phase + ' at ' + browserFailureSite(error))
  } finally {
    releaseCommand.release()
    releaseObservations.release()
    await Promise.allSettled(sessions.map((session) => session.wire.close()))
    await browser.close()
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
  const result = await verifyBrowserAnswer(state)
  await writeFile(state.exchange, JSON.stringify(result), { mode: 0o600 })
}
