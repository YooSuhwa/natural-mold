/** Chromium half of the S14 acceptance gate. Only counts cross the private rendezvous. */
import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { access, readFile, rename, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import path from 'node:path'
import { setTimeout as wait } from 'node:timers/promises'
import { browserFailureSite, browserSession, openRoom, roomForm, roomRegion } from './timeline_browser_session.mjs'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = frontend('@playwright/test')
const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
const ui = { timeout: 90_000 }
const originals = ['홍길동', '010-0000-0000', 'strict.fixture@example.invalid', 'fixture.output@example.invalid']
const legacy = 'earlier.browser@example.invalid'
const masks = ['[이름]', '[전화번호]', '[이메일]']
const tag = randomUUID().slice(0, 8)
const base = '/api/rooms/' + state.room_id
const rows = (actor, label) => roomRegion(actor.page).locator('[data-moldy-message-id]').filter({ hasText: label })
const fixture = (label) => originals.slice(0, 3).join(' ') + ' ' + label

// Observe the rendered document including references in an unsubmitted quote. Only an
// editable draft can contain the text a user is currently typing. Never export captured text.
function watch(markers) {
  const counters = window.roomPolicyEvidence = { raw: 0, partial: 0 }
  const input = 'input,textarea,[contenteditable=true],script,style'
  const attributes = ['title', 'aria-label', 'alt']
  const attributesSelector = attributes.map((attribute) => `[${attribute}]`).join(',')
  const raw = (value) => typeof value === 'string' && markers.some((marker) => value.includes(marker))
  function inspect(node) {
    if (node.nodeType !== Node.ELEMENT_NODE && node.nodeType !== Node.TEXT_NODE) return
    const element = node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement
    if (element?.closest(input)) return
    if (node.nodeType === Node.TEXT_NODE) {
      if (raw(node.textContent)) counters.raw++
      return
    }
    for (const item of [element, ...element.querySelectorAll(attributesSelector)]) {
      if (!item.closest(input) && attributes.some((attribute) => raw(item.getAttribute(attribute)))) counters.raw++
    }
    const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT, {
      acceptNode(text) {
        return text.parentElement?.closest(input) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT
      },
    })
    const parts = []
    while (walker.nextNode()) parts.push(walker.currentNode.nodeValue)
    const text = parts.join('')
    if (raw(text)) counters.raw++
  }
  function measure(records = []) {
    for (const mutation of records) {
      const target = mutation.target.nodeType === Node.ELEMENT_NODE ? mutation.target : mutation.target.parentElement
      if (target?.closest(input)) continue
      if (raw(mutation.oldValue)) counters.raw++
      if (mutation.type === 'childList') {
        for (const node of mutation.addedNodes) inspect(node)
      }
    }
    if (!document.body) return
    inspect(document.body)
    for (const node of document.querySelectorAll('[data-moldy-author-kind="agent"] [data-room-message-body], [data-room-result-id] > p, [role=dialog] .prose-chat')) {
      const text = node.innerText
      if (text.includes('Gate stream started.') && !text.includes('Gate stream complete.')) counters.partial++
    }
  }
  new MutationObserver(measure).observe(document, {
    subtree: true, childList: true, characterData: true, characterDataOldValue: true,
    attributes: true, attributeFilter: attributes, attributeOldValue: true,
  })
  window.forbidRoomPolicyMarker = (value) => { markers.push(value); measure() }
  measure()
}

async function storageHits(page, forbidden) {
  return page.evaluate(async (markers) => {
    let hits = 0
    const inspect = (text) => { if (markers.some((marker) => text.includes(marker))) hits++ }
    for (const store of [localStorage, sessionStorage]) {
      for (let i = 0; i < store.length; i++) {
        const key = store.key(i)
        inspect(key)
        inspect(store.getItem(key) ?? '')
      }
    }
    for (const name of await caches.keys()) {
      const cache = await caches.open(name)
      for (const key of await cache.keys()) {
        inspect(key.url)
        const cached = await cache.match(key)
        if (!cached?.body || !/text|json/i.test(cached.headers.get('content-type') ?? '')) continue
        const tailSize = Math.max(...markers.map((marker) => marker.length)) - 1
        const reader = cached.body.pipeThrough(new TextDecoderStream()).getReader()
        let tail = ''
        for (let part = await reader.read(); !part.done; part = await reader.read()) {
          const text = tail + part.value
          inspect(text)
          tail = text.slice(-tailSize)
        }
      }
    }
    return hits
  }, forbidden)
}

let failedWriteStep

async function write(actor, text, { agent = false, delayFor } = {}) {
  const { page } = actor
  let writeStep = 'compose'
  let intercepted = false
  const form = roomForm(page)
  const matches = (url) => url.pathname === base + '/commands'
  const command = (req) => req.method() === 'POST' && matches(new URL(req.url()))
  const release = Promise.withResolvers()
  const held = Promise.withResolvers()
  const acknowledge = Promise.withResolvers()
  const gate = async (route) => {
    if (!command(route.request())) return route.fallback()
    intercepted = true
    await release.promise
    try {
      const response = await route.fetch({ timeout: ui.timeout })
      held.resolve(response.status())
      await acknowledge.promise
      try { await route.fulfill({ response }) } finally { await response.dispose() }
    } catch (error) {
      held.reject(error)
      await route.abort().catch(() => {})
    }
  }
  if (delayFor) await page.route(matches, gate)
  try {
    await form.getByRole('textbox', { name: '룸에 보낼 메시지' }).fill(text)
    if (agent) {
      await form.getByRole('button', { name: '참여자 멘션' }).click()
      await page.locator(`[role=option][data-moldy-participant-id="${state.agent_a}"]`).click()
    }
    const send = form.getByRole('button', { name: '보내기', exact: true })
    const commandResponse = (res) => command(res.request())
    if (!delayFor) {
      writeStep = 'command-response'
      const [delivered] = await Promise.all([
        page.waitForResponse(commandResponse, ui),
        send.click(),
      ])
      return delivered
    }
    writeStep = 'intercept-command'
    await Promise.all([page.waitForRequest(command, ui), send.click()])
    await expect.poll(() => intercepted, ui).toBe(true)
    // Hold the real outbound write while React processes local state updates.
    await wait(250)
    const label = text.split(' ').at(-1)
    assert.equal(await rows(actor, label).count(), 0, 'An unadmitted post appeared in a row')
    writeStep = 'server-admission'
    release.resolve()
    assert.equal(await held.promise, 200, 'Protected command failed before its acknowledgement')
    // The peer must show the admitted row while the sender still awaits its genuine receipt.
    writeStep = 'peer-delivery'
    await expect(rows(delayFor[1], label)).toBeVisible(ui)
    writeStep = 'protected-surfaces'
    await safeSurfaces(delayFor)
    writeStep = 'sender-acknowledgement'
    const delivered = page.waitForResponse(commandResponse, ui)
    acknowledge.resolve()
    return await delivered
  } catch (error) {
    failedWriteStep = writeStep
    throw error
  } finally {
    release.resolve()
    acknowledge.resolve()
    if (delayFor) await page.unroute(matches, gate)
  }
}

async function scrubbed(actors, label) {
  for (const actor of actors) {
    const row = rows(actor, label)
    await expect(row).toHaveCount(1, ui)
    for (const mask of masks) await expect(row).toContainText(mask, ui)
  }
}

async function safeSurfaces(actors, storageMarkers = originals) {
  for (const { page, openedAt } of actors) {
    const { raw, partial, timeOrigin } = await page.evaluate(() => ({
      ...window.roomPolicyEvidence, timeOrigin: performance.timeOrigin,
    }))
    assert.equal(timeOrigin, openedAt, 'A browser document was replaced during the live policy check')
    assert.equal(raw, 0, 'An original appeared outside the editable draft')
    assert.equal(partial, 0, 'Incomplete protected output appeared in a body')
    assert.equal(await storageHits(page, storageMarkers), 0, 'An original reached browser storage')
  }
}

async function afterSignal(step, run) {
  const file = path.join(state.control, step)
  const deadline = Date.now() + 180_000
  while (true) {
    try { await access(file + '.go'); break } catch (error) { if (error.code !== 'ENOENT') throw error }
    if (Date.now() >= deadline) throw new Error('No controller signal')
    await wait(75)
  }
  const result = await run()
  await writeFile(file + '.tmp', JSON.stringify(result) + '\n', { mode: 0o600, flag: 'wx' })
  await rename(file + '.tmp', file + '.done')
}

for (const value of [state.app_url, state.api_url, state.second_api_url]) assert.equal(new URL(value).hostname, '127.0.0.1')
assert.notEqual(state.api_url, state.second_api_url)
const browser = await chromium.launch()
let stage = 'login'
try {
  const actors = await Promise.all([
    browserSession(browser, state, state.requester, state.api_url, { width: 1280, height: 900 }),
    browserSession(browser, state, state.manager, state.second_api_url, { width: 390, height: 844 }),
  ])
  const [requester, peer] = actors
  for (const { page } of actors) await page.addInitScript(watch, originals)
  await Promise.all(actors.map((actor) => openRoom(actor, state.room_id)))
  for (const actor of actors) actor.openedAt = await actor.page.evaluate(() => performance.timeOrigin)
  const ordinary = (step) => 'ROOM' + tag + step
  const summaryStarts = (actor) => {
    const receipt = actor.wire.report()
    return receipt.startedObservations - receipt.startedDetails
  }
  let beforePolicyChange
  const markSubscriptions = () => { beforePolicyChange = actors.map(summaryStarts) }
  const awaitReplacement = () => Promise.all(actors.map(async (actor, index) => {
    await expect.poll(() => summaryStarts(actor), ui).toBeGreaterThan(beforePolicyChange[index])
    await expect(roomForm(actor.page)).toBeVisible(ui)
  }))
  await afterSignal(stage = 'redact', async () => {
    const label = ordinary('redact')
    const accepted = await write(requester, fixture('E2E_CONVERSATION_GATE ' + label), { agent: true, delayFor: actors })
    assert.ok(accepted.ok(), 'Redacted command was refused')
    await scrubbed(actors, label)
    const row = rows(requester, label)
    const card = row.locator('[data-room-assignment-id]').first()
    const open = card.locator('[data-room-action="open-assignment"]')
    await expect(open).toBeVisible(ui)
    const assignment = await card.getAttribute('data-room-assignment-id')
    assert.ok(assignment)
    const detail = base + '/assignments/' + assignment + '/snapshot'
    await expect(rows(peer, label).locator('[data-room-action="open-assignment"]')).toHaveCount(0)
    const denied = await peer.context.request.get(peer.base + detail)
    assert.equal(denied.status(), 404)
    const pending = requester.page.waitForResponse((res) => new URL(res.url()).pathname === detail, ui)
    await open.click()
    assert.equal((await pending).status(), 200)
    const panel = requester.page.getByRole('dialog', { name: '배정 상세' })
    await expect(panel).toBeVisible(ui)
    await expect(panel).toContainText('Gate stream complete.', ui)
    await expect(panel).toContainText('[이메일]', ui)
    await requester.page.keyboard.press('Escape')
    await expect(panel).toBeHidden(ui)
    await safeSurfaces(actors)
    markSubscriptions()
    return { replicas: 2, accepted: 1, preAdmissionRows: 0, realAckHeld: 1, heldAckRawHits: 0, redactedRows: 2, permittedDetails: 1, deniedDetails: 1 }
  })
  async function refused(response, label, status) {
    assert.equal(response.status(), status, 'Protected admission returned a different status')
    for (const actor of actors) assert.equal(await rows(actor, label).count(), 0)
    await safeSurfaces(actors)
    return { status, newVisibleRows: 0 }
  }
  await afterSignal(stage = 'block', async () => {
    await awaitReplacement()
    const label = ordinary('block')
    const result = await refused(await write(requester, fixture(label)), label, 422)
    markSubscriptions()
    return result
  })
  // Park the real signed request while the checked composer is still available.
  // An outage can also withhold the timeline snapshot and its composer.
  const outageLabel = ordinary('outage')
  const arrived = Promise.withResolvers()
  const sendDuringOutage = Promise.withResolvers()
  const commands = (url) => url.pathname === base + '/commands'
  const park = async (route) => {
    if (route.request().method() !== 'POST') return route.fallback()
    arrived.resolve()
    await sendDuringOutage.promise
    await route.fallback()
  }
  let pendingOutage
  await afterSignal(stage = 'prepare_outage', async () => {
    await awaitReplacement()
    await requester.page.route(commands, park)
    pendingOutage = write(requester, fixture(outageLabel))
    await Promise.race([arrived.promise, pendingOutage.then(() => { throw Error('Unparked outage command') })])
    return { parkedCommands: 1 }
  })
  await afterSignal(stage = 'outage', async () => {
    sendDuringOutage.resolve()
    try {
      return await refused(await pendingOutage, outageLabel, 503)
    } finally {
      await requester.page.unroute(commands, park)
    }
  })
  await afterSignal(stage = 'recover', async () => {
    const label = ordinary('recover')
    const response = await write(requester, fixture(label))
    assert.ok(response.ok(), 'Detector did not recover')
    await scrubbed(actors, label)
    await safeSurfaces(actors)
    markSubscriptions()
    return { status: response.status(), redactedRows: 2 }
  })
  const panel = peer.page.getByRole('complementary', { name: '스레드', exact: true })
  const panelRows = panel.getByRole('region', { name: '스레드 답글' })
  const cursors = []
  await afterSignal(stage = 'legacy', async () => {
    await awaitReplacement()
    const label = ordinary('legacy')
    assert.ok((await write(requester, legacy + ' ' + label)).ok())
    for (const actor of actors) {
      await expect(rows(actor, label)).toContainText(legacy, ui)
      const response = await actor.context.request.get(actor.base + base + '/snapshot')
      assert.equal(response.status(), 200)
      const { cursor } = await response.json()
      assert.ok(typeof cursor === 'string' && cursor)
      cursors.push(cursor)
    }
    await rows(peer, label).locator('[data-room-action="thread"]').click()
    await expect(panelRows).toContainText(legacy, ui)
    markSubscriptions()
    return { visibleBeforeTightening: 2, visibleThreadBeforeTightening: 1 }
  })
  await afterSignal(stage = 'tighten', async () => {
    for (const [i, actor] of actors.entries()) {
      // No navigation or reload. Each open replica must clear the old rendering itself.
      await expect.poll(() => actor.page.evaluate((text) => document.body.innerText.includes(text), legacy), ui).toBe(false)
      await actor.page.evaluate((text) => window.forbidRoomPolicyMarker(text), legacy)
      const recovery = await actor.context.request.get(actor.base + base + '/ag-ui', {
        params: { after: cursors[i] }, timeout: 8_000, headers: { Accept: 'text/event-stream' },
      })
      assert.equal(recovery.status(), 409)
    }
    // The mounted mobile panel must also clear, even though the operator did not navigate.
    await awaitReplacement()
    // A subscription reset briefly unmounts the panel. Wait for the authorized destination
    // to finish restoring before using its back button and testing the main mobile timeline.
    if (new URL(peer.page.url()).searchParams.has('thread')) {
      await expect(panel).toBeVisible(ui)
      await expect(panel).not.toContainText(legacy, ui)
      await panel.getByRole('button', { name: '룸 대화로 돌아가기' }).click()
    }
    await expect(peer.page).toHaveURL(url => !url.searchParams.has('thread'), ui)
    await expect(roomRegion(peer.page)).toBeVisible(ui)
    const label = ordinary('current')
    assert.ok((await write(requester, label)).ok())
    for (const actor of actors) await expect(rows(actor, label)).toBeVisible(ui)
    await safeSurfaces(actors, [...originals, legacy])
    return { clearedMountedViews: 2, clearedOpenThread: 1, rejectedPriorCursors: 2 }
  })
  await afterSignal(stage = 'close', async () => {
    const receipts = actors.map(({ wire }) => wire.report())
    assert.ok(receipts.every((receipt) => receipt.startedObservations > 0))
    assert.ok(receipts[0].completedCommands >= 4)
    for (const { wire } of actors) await wire.close()
    return { browserContexts: 2, rawDomHits: 0, rawStorageHits: 0, verifiedCommands: receipts[0].completedCommands }
  })
} catch (error) {
  await writeFile(state.failureReport, JSON.stringify({ stage, failedWriteStep, site: browserFailureSite(error) }) + '\n', { mode: 0o600 })
  // Playwright assertion details may contain fixture originals or cookies.
  console.error('Protected Room browser failed during ' + stage)
  process.exitCode = 1
} finally {
  await browser.close()
}
