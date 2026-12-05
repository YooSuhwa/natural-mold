import assert from 'node:assert/strict'
import { performance } from 'node:perf_hooks'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { chromium, expect, loginOfficeContext } from './office_live_session.mjs'

const [source, app_url, output] = process.argv.slice(2)
if (!output)
  throw new Error(
    'Usage: node office_thread_history_retry.mjs <file-version fixture> <gateway> <output>',
  )
const fixture = { ...JSON.parse(await readFile(source, 'utf8')), app_url }
const root = '/api/rooms/' + fixture.room_id
const timing = { timeout: 30_000 }
const browser = await chromium.launch()

async function withUser(role, visit) {
  const context = await loginOfficeContext(browser, fixture, role, { reducedMotion: 'reduce' })
  try {
    return await visit(context)
  } finally {
    await context.close()
  }
}

async function readSource() {
  return withUser('requester', async (context) => {
    const detail = await context.request.get(
      root + '/assignments/' + fixture.public_assignment_id + '/snapshot',
    )
    assert.equal(detail.status(), 200)
    const snapshot = await detail.json()
    const assignment = snapshot.assignments.find((a) => a.id === fixture.public_assignment_id)
    const msg = snapshot.messages.find((m) => m.id === assignment.messageId)
    assert.ok(msg.body && msg.threadId && msg.id)
    const params = new URLSearchParams({
      thread: msg.threadId,
      around: msg.id,
      bidirectional: 'true',
    })
    const api = root + '/history?' + params
    const res = await context.request.get(api)
    assert.equal(res.status(), 200)
    const { messages } = await res.json()
    assert.equal(messages.find((m) => m.id === msg.id)?.body, msg.body)
    return { thread: msg.threadId, id: msg.id, text: msg.body, api }
  })
}

// Keep session, room access, initial timeline and the successful message response on the real API.
async function trial(target, mode, forbidden) {
  return withUser('requester', async (context) => {
    const page = await context.newPage()
    const projectsPath = '/projects/' + fixture.room_id
    const url = new URL(projectsPath, app_url)
    url.search = new URLSearchParams({ thread: target.thread, msg: target.id }).toString()
    const panel = page.getByRole('complementary', { name: '스레드', exact: true })
    const row = panel.locator('[data-moldy-message-id="' + target.id + '"]')
    const events = []
    const reads = []
    let mainDocuments = 0
    const isThread = (url) =>
      url.origin === new URL(app_url).origin &&
      url.pathname === root + '/history' &&
      url.searchParams.get('thread') === target.thread &&
      !url.searchParams.has('read_evidence')
    const isAnchor = (url) => isThread(url) && url.searchParams.get('around') === target.id
    page.on('request', (req) => {
      if (req.isNavigationRequest() && req.frame() === page.mainFrame()) mainDocuments++
    })
    page.on('response', (res) => {
      const url = new URL(res.url())
      if (url.pathname.startsWith(root))
        reads.push([url.pathname, [...url.searchParams.keys()], res.status()])
    })
    const welcome = page.getByRole('dialog', { name: 'Moldy에 오신 것을 환영합니다', exact: true })
    await page.addLocatorHandler(welcome, () =>
      welcome.getByRole('button', { name: '나중에', exact: true }).click(),
    )
    await page.route(isThread, async (route) => {
      const params = new URL(route.request().url())
      const t = performance.now()
      if (mode === 'deny' && events.length) {
        events.push({ status: 404, t, selected: isAnchor(params) })
        return route.fulfill({ status: 404, contentType: 'application/json', body: forbidden })
      }
      if (!isAnchor(params)) return route.continue()
      const status =
        events.length === 0 ? 429 : mode === 'recover' && events.length === 1 ? 503 : 200
      events.push({ status, t, selected: true })
      if (status === 200) return route.continue()
      return route.fulfill({
        status,
        headers: {
          'Retry-After': '1',
          'Content-Type': 'application/json',
          'Cache-Control': 'no-store',
        },
        body: '{}',
      })
    })
    const receipt = page.waitForResponse(
      (res) => isAnchor(new URL(res.url())) && res.status() === 429,
      timing,
    )
    const success =
      mode === 'recover'
        ? page.waitForResponse(
            (res) => isAnchor(new URL(res.url())) && res.status() === 200,
            timing,
          )
        : null
    await page.goto(url.href, { waitUntil: 'domcontentloaded' })
    try {
      await receipt
    } catch (error) {
      await writeFile(
        path.join(output, 'thread-' + mode + '-failure.json'),
        JSON.stringify({ reads, path: new URL(page.url()).pathname, panels: await panel.count() }, null, 2),
      )
      throw error
    }
    await expect(panel.getByText('잠시 후 스레드를 다시 불러옵니다.', { exact: true })).toBeVisible(
      timing,
    )
    await expect(row).toHaveCount(0)
    if (mode === 'leave') {
      await panel.getByRole('button', { name: '룸 대화로 돌아가기', exact: true }).click(timing)
      await expect(page).toHaveURL(new URL(projectsPath, app_url).href, timing)
      await expect(panel).toHaveCount(0)
      // After the server's one-second admission interval, the closed panel must still be idle.
      const next = await page
        .waitForRequest((req) => isThread(new URL(req.url())), { timeout: 2_000 })
        .catch((error) => {
          if (error.name !== 'TimeoutError') throw error
        })
      assert.equal(next, undefined, 'Closed thread retried its history request')
      assert.deepEqual(
        events.map((e) => e.status),
        [429],
      )
    } else if (mode === 'deny') {
      await expect(panel.getByText('이 스레드를 열 수 없습니다.', { exact: true })).toBeVisible(
        timing,
      )
      assert.ok(
        events[1]?.status === 404 && events[1].selected,
        'Retry did not reach the denied source',
      )
      await expect(row).toHaveCount(0)
      await expect(panel.getByText(target.text, { exact: true })).toHaveCount(0)
    } else {
      const response = await success
      const data = await response.json()
      assert.equal(data.messages.find((m) => m.id === target.id)?.body, target.text)
      await expect(row).toContainText(target.text, timing)
      await expect(panel.getByText('이 스레드를 열 수 없습니다.', { exact: true })).toHaveCount(0)
      assert.deepEqual(
        events.slice(0, 3).map((e) => e.status),
        [429, 503, 200],
      )
      assert.ok(events[1].t - events[0].t >= 950, '429 Retry-After interval was skipped')
      assert.ok(events[2].t - events[1].t >= 950, '503 Retry-After interval was skipped')
      assert.equal(mainDocuments, 1, 'The URL reloaded while awaiting the original message')
      await panel.screenshot({ path: path.join(output, 'authorized-thread.png') })
    }
    return {
      statuses: events.map((e) => e.status),
      intervalsMs: events.slice(1).map((e, i) => Math.round(e.t - events[i].t)),
      mainDocuments,
    }
  })
}
try {
  await mkdir(output, { recursive: true })
  const target = await readSource()
  const forbidden = await withUser('outsider', async (context) => {
    const response = await context.request.get(target.api)
    assert.equal(response.status(), 404)
    const body = await response.text()
    assert.ok(!body.includes(target.text))
    return body
  })
  const evidence = {
    origin: app_url,
    source:
      'real Room snapshot and authorized history; controlled transient statuses; real outsider denial body',
    realStatuses: { requester: 200, outsider: 404 },
  }
  for (const mode of ['recover', 'deny', 'leave'])
    evidence[mode] = await trial(target, mode, forbidden)
  await writeFile(
    path.join(output, 'office-thread-history-retry.json'),
    JSON.stringify(evidence, null, 2),
  )
} finally {
  await browser.close()
}
