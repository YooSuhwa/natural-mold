import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { browserFailureSite, browserSession, openRoom, roomForm, roomRegion } from './timeline_browser_session.mjs'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = frontend('@playwright/test')
const config = JSON.parse(await readFile(process.argv[2], 'utf8'))
const timing = { timeout: 60_000 }
const viewport = { width: 1280, height: 900 }
const preview = '[data-room-progress-id][data-room-progress-version]'
for (const origin of [config.app_url, config.api_url, config.second_api_url]) {
  assert.equal(new URL(origin).hostname, '127.0.0.1')
}

async function watch(actor, isRequester) {
  // Capture every committed DOM mutation, including short-lived exposure between assertions.
  await actor.page.evaluate(({ isRequester, expected, sensitivePart, preview }) => {
    const observations = { versions: [], unsafe: false, wrongScope: false, duplicate: false, invalidPrefix: false }
    let firstId
    let previousText = ''
    function sample() {
      const rows = document.querySelectorAll(preview)
      const summary = document.querySelector('[aria-label="룸 대화"]')
      const summaryText = summary?.textContent ?? ''
      const outputOpening = expected.slice(0, 32)
      observations.unsafe ||= (document.body.textContent ?? '').includes(sensitivePart)
      // Only a complete, published final may appear in either authorized member's timeline.
      observations.wrongScope ||= Boolean(summary?.querySelector(preview)) ||
        (summaryText.includes(outputOpening) && ![...summary.querySelectorAll(
          '[data-moldy-author-kind="agent"][data-room-assignment-id] p',
        )].some((node) => node.textContent === expected))
      observations.duplicate ||= rows.length > 1
      for (const row of rows) {
        const text = row.querySelector('[data-room-progress-body]')?.textContent ?? ''
        const version = Number(row.getAttribute('data-room-progress-version'))
        const id = row.getAttribute('data-room-progress-id')
        observations.wrongScope ||= !isRequester || !row.closest('[role="dialog"]')
        firstId ??= id
        const previous = observations.versions.at(-1)
        observations.invalidPrefix ||= !id || id !== firstId || !Number.isSafeInteger(version) || version < 1 ||
          !text || !expected.startsWith(text) || !text.startsWith(previousText)
        if (previous && previous.version === version && previousText === text) continue
        observations.invalidPrefix ||= Boolean(previous && (version <= previous.version || text.length <= previous.length))
        observations.versions.push({ version, length: text.length })
        previousText = text
      }
    }
    sample()
    new MutationObserver(sample).observe(document.body, {
      attributes: true, childList: true, subtree: true, characterData: true,
    })
    window.roomProgressObservation = observations
  }, { isRequester, expected: config.expected, sensitivePart: config.synthetic_email.split('@')[0], preview })
}

async function post(actor) {
  const form = roomForm(actor.page)
  await form.getByRole('textbox', { name: '룸에 보낼 메시지' }).fill(config.marker)
  await form.getByRole('button', { name: '참여자 멘션' }).click()
  await actor.page.locator(`[role=option][data-moldy-participant-id="${config.agent_id}"]`).click()
  await expect(form.locator(`[data-moldy-recipient-id="${config.agent_id}"]`)).toBeVisible(timing)
  const [response] = await Promise.all([
    actor.page.waitForResponse((r) => r.request().method() === 'POST' &&
      new URL(r.url()).pathname === `/api/rooms/${config.room_id}/commands`, timing),
    form.getByRole('button', { name: '보내기', exact: true }).click(),
  ])
  assert.equal(response.status(), 200)
  const frames = (await response.text()).split(/\r?\n/).filter((line) => line.startsWith('data:'))
    .map((line) => JSON.parse(line.slice(5)))
  assert.deepEqual(frames.map((f) => f.type), ['RUN_STARTED', 'CUSTOM', 'RUN_FINISHED'])
  assert.equal(frames[1].name, 'moldy.command_receipt')
  const receipt = frames[1].value
  assert.equal(receipt.operation, 'room_post')
  assert.equal(receipt.status, 'accepted')
  assert.equal(receipt.assignmentIds.length, 1)
  return receipt.assignmentIds[0]
}

const browser = await chromium.launch()
const sessions = []
let phase = 'sign_in'
try {
  const [requester, peer] = await Promise.all([
    browserSession(browser, config, config.requester, config.api_url, viewport),
    browserSession(browser, config, config.manager, config.second_api_url, viewport),
  ])
  sessions.push(requester, peer)
  await Promise.all(sessions.map((actor) => openRoom(actor, config.room_id)))
  await Promise.all([watch(requester, true), watch(peer, false)])
  phase = 'post_and_open_detail'
  const assignment = await post(requester)
  assert.match(assignment, /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i)
  const card = `article[data-room-assignment-id="${assignment}"]`
  const open = '[data-room-action="open-assignment"]'
  const ownerCard = roomRegion(requester.page).locator(card)
  await ownerCard.locator(open).click()
  const detail = requester.page.getByRole('dialog', { name: '배정 상세', exact: true })
  await expect(detail).toBeVisible(timing)
  phase = 'live_revisions'
  await expect.poll(() => requester.page.evaluate(() => window.roomProgressObservation.versions.length), timing)
    .toBeGreaterThanOrEqual(2)
  const basePath = `/api/rooms/${config.room_id}`
  const detailPath = basePath + `/assignments/${assignment}/snapshot`
  const [requesterSummary, peerSummary, peerDetail, runningDetail] = await Promise.all([
    requester.context.request.get(requester.base + basePath + '/snapshot'),
    peer.context.request.get(peer.base + basePath + '/snapshot'),
    peer.context.request.get(peer.base + detailPath),
    requester.context.request.get(requester.base + detailPath),
  ])
  assert.equal(peerDetail.status(), 404)
  assert.equal(runningDetail.status(), 200)
  const admitted = (await runningDetail.json()).progress
  assert.equal(admitted.length, 1)
  assert.equal(admitted[0].assignmentId, assignment)
  assert.ok(admitted[0].text && config.expected.startsWith(admitted[0].text))
  await expect(detail.locator(preview)).toHaveAttribute('data-room-progress-id', admitted[0].id, timing)
  for (const result of [requesterSummary, peerSummary]) {
    assert.equal(result.status(), 200)
    const snapshot = await result.json()
    assert.deepEqual(snapshot.progress, [])
    assert.equal(snapshot.assignments.find((item) => item.id === assignment)?.status, 'running')
  }
  const peerCard = roomRegion(peer.page).locator(card)
  await expect(peerCard).toBeVisible(timing)
  await expect(peerCard.locator(open)).toHaveCount(0)
  phase = 'final_replacement'
  await expect(peerCard).toHaveAttribute('data-room-assignment-status', 'completed', timing)
  await expect.poll(() => detail.locator('p').evaluateAll(
    (paragraphs, expected) => paragraphs.filter((p) => p.textContent === expected).length, config.expected,
  ), timing).toBe(1)
  await expect(detail.locator(preview)).toHaveCount(0, timing)
  await requester.page.keyboard.press('Escape')
  await expect(detail).toHaveCount(0, timing)
  // Reconcile each displayed final with a new snapshot from that same reader's API replica.
  for (const actor of sessions) {
    const finalRows = roomRegion(actor.page).locator(
      '[data-moldy-author-kind="agent"][data-room-assignment-id="' + assignment + '"]',
    )
    const snapshot = await actor.context.request.get(actor.base + basePath + '/snapshot')
    assert.equal(snapshot.status(), 200)
    const permitted = (await snapshot.json()).messages.filter((message) =>
      message.author.kind === 'agent' && message.assignmentId === assignment && message.body === config.expected)
    await expect(finalRows).toHaveCount(permitted.length, timing)
    for (const message of permitted) {
      const row = roomRegion(actor.page).locator('[data-moldy-message-id="' + message.id + '"]')
      await expect(row.getByText(config.expected, { exact: true })).toBeVisible(timing)
    }
  }
  const [own, other] = await Promise.all(sessions.map((actor) =>
    actor.page.evaluate(() => window.roomProgressObservation)))
  for (const observed of [own, other]) {
    assert.equal(observed.unsafe, false, 'An unchecked part of the split address appeared')
    assert.equal(observed.wrongScope, false, 'Progress appeared outside requester detail')
    assert.equal(observed.invalidPrefix, false, 'Revision did not extend an admitted prefix')
    assert.equal(observed.duplicate, false, 'Multiple progress rows appeared')
  }
  assert.ok(own.versions.length >= 2)
  assert.equal(other.versions.length, 0)
  assert.ok(sessions.every((actor) => actor.browserErrors.length === 0))
  const ownerWire = requester.wire.report()
  const peerWire = peer.wire.report()
  assert.equal(ownerWire.completedCommands, 1)
  assert.ok(ownerWire.startedDetails >= 1 && peerWire.startedObservations >= 1)
  assert.equal(peerWire.startedDetails, 0)
  await writeFile(config.evidence, JSON.stringify({
    status: 'passed', sessions: 2, revisions: own.versions, peer_revisions: 0,
    peer_detail_http: peerDetail.status(), running_summaries: 2, final_detail_copies: 1,
    final_progress_rows: 0, visible_unchecked_fragments: 0,
    started_detail_streams: ownerWire.startedDetails, peer_started_detail_streams: peerWire.startedDetails,
  }, null, 2) + '\n')
} catch (error) {
  const observations = await Promise.allSettled(sessions.map((actor) =>
    actor.page.evaluate(() => window.roomProgressObservation)))
  await writeFile(config.evidence, JSON.stringify({
    status: 'failed', phase, site: browserFailureSite(error), observations: observations.map((r) => r.status === 'fulfilled' ? r.value : undefined),
  }, null, 2) + '\n')
  throw new Error(`R11 browser progress failed during ${phase} (${error.name})`)
} finally {
  try {
    await Promise.all(sessions.map((actor) => actor.wire.close()))
  } finally {
    await browser.close()
  }
}
