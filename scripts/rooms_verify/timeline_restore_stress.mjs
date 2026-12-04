import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { setTimeout as delay } from 'node:timers/promises'
import { createRequire } from 'node:module'
import { roomPath, roomRegion, roomRow } from './timeline_browser_session.mjs'

const { expect } = createRequire(new URL('../../frontend/package.json', import.meta.url))(
  '@playwright/test',
)

async function postDuringReconnect(session, state, index) {
  const id = randomUUID()
  const res = await session.context.request.post(
    state.second_api_url + '/api/rooms/' + state.room + '/commands',
    {
      headers: session.headers,
      data: {
        protocolVersion: '1.0',
        threadId: state.room,
        runId: 'mctl1:room_post:' + id,
        messages: [],
        state: {},
        tools: [],
        context: [],
        forwardedProps: {
          moldy: {
            operation: 'room_post',
            clientRequestId: id,
            text: '재접속 중 기록 ' + index,
            audience: 'humans',
            recipientIds: [],
          },
        },
      },
    },
  )
  assert.equal(res.status(), 200)
  const frames = (await res.text())
    .split('\n')
    .filter((l) => l.startsWith('data:'))
    .map((l) => JSON.parse(l.slice(5)))
  const receipt = frames.find((e) => e.name === 'moldy.command_receipt')?.value
  assert.equal(receipt?.clientRequestId, id)
  assert.ok(receipt?.messageId)
  return receipt.messageId
}

export async function checkRestoreChanges(session, state, width) {
  const { page, wire } = session
  const target = state.ids[Math.floor(state.ids.length / 2)]
  const row = roomRow(page, target)
  const region = roomRegion(page)
  const offset = () =>
    row.evaluate(
      (el) =>
        el.getBoundingClientRect().top -
        el.closest('[data-room-read-viewport]').getBoundingClientRect().top,
    )
  await page.setViewportSize({ width, height: 900 })
  let releaseImage, firstImage
  const images = new Promise((r) => {
    releaseImage = r
  })
  const requested = new Promise((r) => {
    firstImage = r
  })
  const imageRoute = (u) =>
    u.pathname.startsWith('/api/rooms/' + state.room + '/authors/') &&
    u.pathname.endsWith('/avatar')
  await page.route(imageRoute, async (route) => {
    firstImage()
    await images
    await route.continue()
  })
  // Abort just this browser's real stream and hold the following connection at the network boundary.
  await page.addInitScript(() => {
    const fetch = window.fetch.bind(window)
    window.fetch = (input, init) => {
      if (
        !new URL(input instanceof Request ? input.url : input, location.href).pathname.endsWith(
          '/ag-ui',
        )
      )
        return fetch(input, init)
      const link = new AbortController()
      window.interruptRoomTestStream = () => link.abort()
      const sending = init?.signal ?? (input instanceof Request ? input.signal : null)
      return fetch(input, {
        ...init,
        signal: sending ? AbortSignal.any([link.signal, sending]) : link.signal,
      })
    }
  })
  try {
    await page.goto(roomPath(state.room) + '?msg=' + target, { waitUntil: 'domcontentloaded' })
    await expect.poll(async () => Math.abs(await offset())).toBeLessThanOrEqual(4)
    await expect(region.locator('[data-room-assignment-status]').first()).toBeAttached()
    await Promise.race([
      requested,
      delay(15000, null, { ref: false }).then(() => {
        throw Error('No delayed room avatar request')
      }),
    ])
    releaseImage()
    await expect
      .poll(() =>
        region
          .locator('img')
          .evaluateAll((images) => images.filter((i) => i.complete && i.naturalWidth > 0).length),
      )
      .toBeGreaterThan(0)
    await expect.poll(async () => Math.abs(await offset())).toBeLessThanOrEqual(4)
  } finally {
    releaseImage()
    await page.unroute(imageRoute)
  }
  await row.hover()
  await page.mouse.wheel(0, 65)
  await expect.poll(offset).toBeLessThan(-20)
  await page.waitForTimeout(400)
  const userOffset = await offset()
  // Grow the visible row after user input without editing its stored message.
  // Browser scroll anchoring stays enabled; a stale application correction would return the reader to zero.
  await row.evaluate((el) => {
    el.style.paddingBottom = '67px'
  })
  await page.waitForTimeout(550)
  const afterResize = await offset()
  assert.ok(afterResize < -10, 'A late correction overrode the reader scroll')
  const anchorBeforeReconnect = afterResize
  let releaseReconnect, observedReconnect
  const gate = new Promise((r) => {
    releaseReconnect = r
  })
  const reconnect = new Promise((r) => {
    observedReconnect = r
  })
  const streamRoute = (u) => u.pathname === '/api/rooms/' + state.room + '/ag-ui'
  await page.route(streamRoute, async (route) => {
    observedReconnect()
    await gate
    await route.continue()
  })
  const ids = []
  let matched
  try {
    await page.evaluate(() => window.interruptRoomTestStream())
    await Promise.race([
      reconnect,
      delay(20000, null, { ref: false }).then(() => {
        throw Error('No resumed observation request')
      }),
    ])
    for (let i = 0; i < 20; i++) ids.push(await postDuringReconnect(session, state, i))
    matched = wire.watchMessages(ids)
    releaseReconnect()
    await expect.poll(() => matched.size, { timeout: 30000 }).toBe(20)
  } finally {
    releaseReconnect()
    await page.unroute(streamRoute)
  }
  const drift = Math.abs((await offset()) - anchorBeforeReconnect)
  assert.ok(drift <= 4, 'New messages displaced the active reader by ' + drift + 'px')
  const older = region.getByTestId('chat-load-older-messages')
  const mounted = region.locator('article[data-moldy-message-id]')
  let maximum = await mounted.count()
  const oldest = () => mounted.first().getAttribute('data-moldy-message-id')
  for (let i = 0; i < 5; i++) {
    const before = await oldest()
    await older.click()
    await expect.poll(oldest).not.toBe(before)
    const count = await mounted.count()
    assert.ok(count <= 200)
    maximum = Math.max(maximum, count)
  }
  assert.equal(maximum, 200)
  return {
    width,
    lateAvatar: true,
    workCard: true,
    userOffset,
    afterResize,
    recovered: matched.size,
    reconnectOffsetError: drift,
    maximumMounted: maximum,
  }
}
