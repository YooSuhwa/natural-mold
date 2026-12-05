import { expect } from './office_live_session.mjs'

// Drop an established observation at the browser's receiving end. Every request, response
// status, body and cursor comes from the gateway. The barrier schedules a real reconnection.
export async function installStreamControl(page, roomId) {
  await page.addInitScript((id) => {
    if (location.pathname !== '/office/rooms/' + id) return
    const fetchNormally = window.fetch.bind(window)
    let active, barrier, releaseBarrier
    let connected = false
    let connections = 0
    const records = []
    window.fetch = async (input, init) => {
      const url = new URL(input instanceof Request ? input.url : input, location.href)
      if (url.origin !== location.origin || url.pathname !== `/api/rooms/${id}/ag-ui`) return fetchNormally(input, init)
      if (barrier) await barrier
      const source = init?.signal ?? (input instanceof Request ? input.signal : null)
      source?.throwIfAborted()
      const local = new AbortController()
      const signal = source ? AbortSignal.any([local.signal, source]) : local.signal
      const started = performance.now()
      active = local
      connected = false
      const response = await fetchNormally(input, { ...init, signal })
      records.push({ status: response.status, started, received: performance.now(), retryAfter: response.headers.get('Retry-After') })
      if (response.ok) {
        connected = true
        connections++
      }
      return response
    }
    window.officeAcceptanceStream = {
      state() { return { connected, connections, records } },
      cut(hold) {
        if (!active || !connected) throw new Error('No live room stream to disconnect')
        if (hold) barrier = new Promise(resolve => { releaseBarrier = resolve })
        connected = false
        active.abort()
      },
      release() { barrier = undefined; releaseBarrier?.(); releaseBarrier = undefined },
    }
  }, roomId)
  const state = () => page.evaluate(() => window.officeAcceptanceStream?.state())
  return {
    state,
    async waitConnected() { await expect.poll(async () => (await state())?.connected, { timeout: 45_000 }).toBe(true) },
    cut: ({ hold = false } = {}) => page.evaluate(hold => window.officeAcceptanceStream.cut(hold), hold),
    release: () => page.evaluate(() => window.officeAcceptanceStream.release()),
    close: () => page.evaluate(() => window.officeAcceptanceStream?.release()).catch(() => {}),
  }
}
