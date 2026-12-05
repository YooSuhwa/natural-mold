/** Profile the shipping, subscribed room on the same gateway used by its original room page. */
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import os from 'node:os'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium, enterOffice, expect, loginOfficeContext } from './office_live_session.mjs'

const screenSizes = {
  desktop: { width: 1440, height: 900 },
  touch: { width: 390, height: 844 },
}

// CDP without Playwright's foreground emulation lets Chrome hide the original tab natively.
async function usingChrome(run) {
  const profile = await mkdtemp(join(os.tmpdir(), 'moldy-live-room-perf-'))
  const executable =
    process.env.CHROME_BIN ||
    (process.platform === 'darwin'
      ? '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
      : chromium.executablePath())
  const child = spawn(
    executable,
    [
      '--remote-debugging-port=0',
      '--remote-debugging-address=127.0.0.1',
      '--no-first-run',
      '--no-default-browser-check',
      '--disable-backgrounding-occluded-windows',
      '--user-data-dir=' + profile,
      'about:blank',
    ],
    { stdio: 'ignore' },
  )
  const stopped = once(child, 'exit').catch(() => {})
  let browser
  try {
    const portFile = join(profile, 'DevToolsActivePort')
    let port
    await expect
      .poll(
        async () => {
          port = (await readFile(portFile, 'utf8').catch(() => '')).split('\n')[0]
          return Boolean(port)
        },
        { timeout: 15_000 },
      )
      .toBe(true)
    browser = await chromium.connectOverCDP('http://127.0.0.1:' + port, {
      noDefaults: true,
    })
    return await run(browser)
  } finally {
    try {
      await browser?.close()
    } finally {
      child.kill()
      await stopped
      await rm(profile, { recursive: true, force: true })
    }
  }
}

// Three publishes the live scene and renderer to its standard devtools observer at construction.
function installRenderObserver() {
  if (!location.pathname.startsWith('/office/rooms/')) return
  // Chrome can omit Network.loadingFailed on a back/forward-cache transition.
  // Track each successful live response and the AbortSignal owned by that exact request.
  const streamKey = 'moldy-office-perf-' + crypto.randomUUID()
  const pending = new Set()
  let sequence = 0
  let rendererGeneration = 0
  let restored = false
  let firstWebGLFrameMs
  let firstSubscribedMs
  const fetch = window.fetch
  window.fetch = function (input, options) {
    const url = new URL(input instanceof Request ? input.url : input, location.href)
    const signal = options?.signal ?? (input instanceof Request ? input.signal : undefined)
    const result = fetch.call(this, input, options)
    if (
      url.origin === location.origin &&
      url.pathname === '/api' + location.pathname.replace('/office', '') + '/ag-ui' &&
      (options?.method ?? (input instanceof Request ? input.method : 'GET')).toUpperCase() === 'GET' &&
      signal &&
      !signal.aborted
    ) {
      const id = ++sequence
      result.then(
        (response) => {
          if (
            response.status === 200 &&
            response.headers.get('Content-Type')?.startsWith('text/event-stream') &&
            !signal.aborted
          ) {
            pending.add(id)
            firstSubscribedMs ??= performance.now()
          }
        },
        () => {},
      )
      signal.addEventListener(
        'abort',
        () => {
          pending.delete(id)
          const previous = JSON.parse(sessionStorage.getItem(streamKey) || '[]')
          sessionStorage.setItem(streamKey, JSON.stringify([...previous, id]))
        },
        { once: true },
      )
    }
    return result
  }
  const hook = new EventTarget()
  window.__THREE_DEVTOOLS__ = hook
  let sceneRef,
    rendererRef,
    measuring = false,
    previousFrame,
    previousTime,
    samples
  let hiddenInWindow = false
  const allIntervals = []
  hook.addEventListener('observe', ({ detail }) => {
    if (detail.isWebGLRenderer) {
      rendererRef = new WeakRef(detail)
      const generation = ++rendererGeneration
      const dispose = detail.dispose
      detail.dispose = function (...args) {
        const result = dispose.apply(this, args)
        sessionStorage.setItem(streamKey + ':disposed', String(generation))
        return result
      }
    }
    if (detail.isScene) sceneRef = new WeakRef(detail)
  })
  document.addEventListener('visibilitychange', () => {
    if (measuring && document.hidden) hiddenInWindow = true
  })
  window.addEventListener('pageshow', (event) => {
    restored = event.persisted
  })
  function sample(time) {
    const renderer = rendererRef?.deref()
    if (renderer?.info.render.frame > 0) firstWebGLFrameMs ??= time
    if (measuring && !document.hidden && renderer && renderer.info.render.frame !== previousFrame) {
      if (previousTime !== undefined) {
        const interval = time - previousTime
        samples.push(interval)
        allIntervals.push(interval)
      }
      previousFrame = renderer.info.render.frame
      previousTime = time
    }
    requestAnimationFrame(sample)
  }
  requestAnimationFrame(sample)
  window.officeRoomPerf = {
    frameCount: () => rendererRef?.deref()?.info.render.frame ?? 0,
    lifecycle: () => ({ key: streamKey, ids: [...pending], restored, rendererGeneration }),
    readiness: () => ({ firstWebGLFrameMs, firstSubscribedMs }),
    prepareToLeave() {
      // Register after the running room has installed its native lifecycle handlers.
      // At initialization, a window-level observer can see the state before React cleans up.
      const previous = rendererRef
      window.addEventListener(
        'pagehide',
        (event) => {
          const renderer = previous.deref()
          sessionStorage.setItem(
            streamKey + ':exit',
            JSON.stringify({
              cached: event.persisted,
              rendererGeneration,
              canvasConnected: renderer?.domElement.isConnected,
              contextLost: renderer?.getContext().isContextLost(),
            }),
          )
        },
        { once: true },
      )
      return this.lifecycle()
    },
    total() {
      const sorted = [...allIntervals].sort((a, b) => a - b)
      const elapsedMs = allIntervals.reduce((sum, ms) => sum + ms, 0)
      return {
        intervals: sorted.length,
        elapsedMs,
        fps: (1000 * sorted.length) / elapsedMs,
        p95Ms: sorted[Math.ceil(sorted.length * 0.95) - 1],
        over50Ms: sorted.filter((ms) => ms > 50).length,
      }
    },
    actors: () => {
      const ids = []
      sceneRef?.deref()?.traverseVisible((object) => {
        if (object.userData.employeeId) ids.push(object.userData.employeeId)
      })
      return ids.sort()
    },
    snapshot() {
      const renderer = rendererRef.deref()
      const gl = renderer.getContext()
      const gpu = gl.getExtension('WEBGL_debug_renderer_info')
      return {
        pixels: [renderer.domElement.width, renderer.domElement.height],
        ...renderer.info.memory,
        frames: renderer.info.render.frame,
        drawCalls: renderer.info.render.calls,
        gpu: gl.getParameter(gpu ? gpu.UNMASKED_RENDERER_WEBGL : gl.RENDERER),
        contextLost: gl.isContextLost(),
        visible: !document.hidden,
      }
    },
    start() {
      previousFrame = rendererRef.deref().info.render.frame
      previousTime = undefined
      hiddenInWindow = false
      samples = []
      measuring = true
    },
    finish() {
      measuring = false
      const sorted = [...samples].sort((a, b) => a - b)
      const duration = samples.reduce((sum, ms) => sum + ms, 0)
      const p = (q) => sorted[Math.ceil(q * sorted.length) - 1]
      return {
        renderedIntervals: samples.length,
        sampledMs: duration,
        fps: (1000 * samples.length) / duration,
        p50Ms: p(0.5),
        p95Ms: p(0.95),
        p99Ms: p(0.99),
        maxMs: sorted.at(-1),
        over50Ms: samples.filter((ms) => ms > 50).length,
        hiddenInWindow,
      }
    },
  }
}

async function measureMemory(page, cdp) {
  await cdp.send('HeapProfiler.collectGarbage')
  const { metrics } = await cdp.send('Performance.getMetrics')
  const values = Object.fromEntries(metrics.map((m) => [m.name, m.value]))
  return {
    heapMiB: values.JSHeapUsedSize / 2 ** 20,
    domNodes: values.Nodes,
    documents: values.Documents,
    residentFrames: values.Frames,
    ...(await page.evaluate(() => window.officeRoomPerf.snapshot())),
  }
}

async function hideAndReturn(page, browser) {
  const raw = await browser.newBrowserCDPSession()
  const { targetId } = await raw.send('Target.createTarget', {
    url: 'about:blank',
    background: false,
  })
  try {
    await expect.poll(() => page.evaluate(() => document.hidden)).toBe(true)
    await delay(300)
    const before = await page.evaluate(() => window.officeRoomPerf.frameCount())
    await delay(1300)
    const after = await page.evaluate(() => window.officeRoomPerf.frameCount())
    assert.equal(after, before, 'Hidden scene continued to render')
    await raw.send('Target.closeTarget', { targetId })
    await page.bringToFront()
    await page.waitForFunction((n) => !document.hidden && window.officeRoomPerf.frameCount() > n + 2, after)
    return { hiddenFrames: after - before, resumed: true }
  } finally {
    await raw.send('Target.closeTarget', { targetId }).catch(() => {})
    await raw.detach()
  }
}

async function verifySize({
  context,
  browser,
  fixture,
  roomId,
  count,
  device,
  output,
  secondsPerCase,
  historyRepetitions,
}) {
  const page = context.pages()[0]
  const cdp = await context.newCDPSession(page)
  const viewport = screenSizes[device]
  await cdp.send('Performance.enable')
  await cdp.send('Emulation.setDeviceMetricsOverride', {
    ...viewport,
    deviceScaleFactor: 1,
    mobile: device === 'touch',
    screenWidth: viewport.width,
    screenHeight: viewport.height,
  })
  await cdp.send('Emulation.setTouchEmulationEnabled', {
    enabled: device === 'touch',
    maxTouchPoints: device === 'touch' ? 5 : 1,
  })
  const errors = []
  const onError = (error) => errors.push(error.message)
  const onConsole = (message) => {
    if (message.type() === 'error' && /WebGL|shader|GPU/i.test(message.text())) errors.push(message.text())
  }
  page.on('pageerror', onError)
  page.on('console', onConsole)
  let expected
  const isRoster = (res) =>
    res.status() === 200 && new URL(res.url()).pathname === '/api/rooms/' + roomId + '/office-roster'
  async function subscribedCast() {
    await expect
      .poll(() => page.evaluate(() => window.officeRoomPerf?.actors()), { timeout: 45_000 })
      .toEqual(expected)
    await expect
      .poll(() => page.evaluate(() => window.officeRoomPerf.lifecycle().ids.length), { timeout: 30_000 })
      .toBe(1)
    await expect.poll(() => page.evaluate(() => window.officeRoomPerf.frameCount())).toBeGreaterThan(3)
  }
  async function entry() {
    const begin = Date.now()
    const [response] = await Promise.all([
      page.waitForResponse(isRoster),
      enterOffice(page, roomId, fixture.app_url),
    ])
    const roster = await response.json()
    assert.equal(roster.appearances.length, count)
    const authorizedOrder = roster.participants.filter((row) => row.kind === 'agent').map((row) => row.id)
    assert.deepEqual([...authorizedOrder].sort(), [...fixture.placements_by_count[count]].sort())
    expected = authorizedOrder.slice(0, 6).sort()
    await subscribedCast()
    const assets = await page.evaluate(() =>
      performance
        .getEntriesByType('resource')
        .map((entry) => new URL(entry.name).pathname)
        .filter((path) => path.startsWith('/office/assets/') && path.endsWith('.js'))
        .sort(),
    )
    const officeDocumentToReadyMs = await page.evaluate(() => performance.now())
    const readiness = await page.evaluate(() => window.officeRoomPerf.readiness())
    assert.ok(readiness.firstWebGLFrameMs > 0 && readiness.firstSubscribedMs > 0)
    return {
      fromOriginalRoomMs: Date.now() - begin,
      officeDocumentToReadyMs,
      ...readiness,
      visibleStaff: expected.length,
      savedOutfits: roster.appearances.filter((row) => row.appearance).length,
      screen: await page.evaluate(() => ({
        width: innerWidth,
        height: innerHeight,
        devicePixelRatio,
        maxTouchPoints: navigator.maxTouchPoints,
      })),
      assets,
    }
  }
  try {
    const initial = await entry()
    assert.equal(initial.screen.width, viewport.width)
    assert.equal(initial.screen.height, viewport.height)
    assert.equal(initial.screen.maxTouchPoints > 0, device === 'touch')
    const memoryBefore = await measureMemory(page, cdp)
    const visibility = await hideAndReturn(page, browser)
    await subscribedCast()
    await cdp.send('Emulation.setDeviceMetricsOverride', {
      ...viewport,
      deviceScaleFactor: 1,
      mobile: device === 'touch',
      screenWidth: viewport.width,
      screenHeight: viewport.height,
    })
    const windows = []
    const actions = ['전체 보기', '접수대', '밤', '전체 보기', '회의석', '점심']
    const environment = page.locator('details.real-office-environment')
    async function activate(button) {
      if (device !== 'touch') return button.click()
      await button.scrollIntoViewIfNeeded()
      const box = await button.boundingBox()
      assert.ok(box)
      await cdp.send('Input.dispatchTouchEvent', {
        type: 'touchStart',
        touchPoints: [{ x: box.x + box.width / 2, y: box.y + box.height / 2 }],
      })
      await cdp.send('Input.dispatchTouchEvent', {
        type: 'touchEnd',
        touchPoints: [],
      })
    }
    for (const name of actions) {
      const lighting = name === '밤' || name === '점심'
      if (lighting) await activate(environment.locator('summary'))
      const button = page.getByRole('button', { name, exact: true })
      await expect(button).toBeEnabled()
      await page.evaluate(() => window.officeRoomPerf.start())
      await activate(button)
      if (lighting) {
        await expect(button).toHaveAttribute('aria-pressed', 'true')
        await activate(environment.locator('summary'))
      }
      await delay((1000 * secondsPerCase) / actions.length)
      const sample = await page.evaluate(() => window.officeRoomPerf.finish())
      assert.ok(
        sample.renderedIntervals > 0 && sample.p95Ms > 0 && !sample.hiddenInWindow,
        'Missing foreground render sample',
      )
      await subscribedCast()
      windows.push({ action: name, ...sample })
    }
    const performance = await page.evaluate(() => window.officeRoomPerf.total())
    const memoryAfter = await measureMemory(page, cdp)
    assert.equal(memoryAfter.contextLost, false)
    // Capture through CDP to preserve native foreground and touch emulation.
    const { data } = await cdp.send('Page.captureScreenshot', {
      format: 'png',
      fromSurface: true,
    })
    await writeFile(join(output, 'live-perf-' + device + '-' + count + '.png'), Buffer.from(data, 'base64'))
    await subscribedCast()
    async function leaveRoom() {
      const source = await page.evaluate(() => window.officeRoomPerf.prepareToLeave())
      assert.equal(source.ids.length, 1, 'One live subscription must own the leaving room')
      const link = page.locator('header a[href="/office/rooms"]')
      await Promise.all([
        page.waitForURL((url) => url.pathname === '/office/rooms', { waitUntil: 'domcontentloaded' }),
        activate(link),
      ])
      const receipt = await page.evaluate(({ key, ids, rendererGeneration }) => {
        const closed = JSON.parse(sessionStorage.getItem(key) || '[]')
        const exit = JSON.parse(sessionStorage.getItem(key + ':exit') || 'null')
        if (!exit) throw Error('Missing native pagehide event for the 3D scene')
        const result = {
          ...exit,
          rendererDisposed: Number(sessionStorage.getItem(key + ':disposed')) === rendererGeneration,
          streamAborted: ids.every((id) => closed.includes(id)),
        }
        for (const suffix of ['', ':disposed', ':exit']) sessionStorage.removeItem(key + suffix)
        return result
      }, source)
      assert.ok(receipt.streamAborted, 'Leaving the room must abort its live subscription')
      if (receipt.cached) {
        assert.equal(receipt.rendererGeneration, source.rendererGeneration)
        assert.ok(
          receipt.rendererDisposed,
          'Cached room retained its old Three renderer: ' + JSON.stringify(receipt),
        )
        assert.equal(
          receipt.canvasConnected,
          false,
          'Cached room retained its original canvas: ' + JSON.stringify(receipt),
        )
        assert.equal(receipt.contextLost, true, 'Cached room retained its old GL context')
      }
      return { source, receipt }
    }
    const { receipt: departure } = await leaveRoom()
    const reopened = await entry()
    const memoryReopened = await measureMemory(page, cdp)
    assert.equal(memoryReopened.contextLost, false)
    assert.ok(memoryBefore.geometries > 0 && memoryReopened.geometries > 0)
    assert.deepEqual(initial.assets, reopened.assets, 'Re-entry must use the same office build')
    const historyCycles = []
    if (device === 'desktop' && count === 6) {
      for (let i = 0; i < historyRepetitions; i++) {
        const { source, receipt } = await leaveRoom()
        // Each history restoration checks current authorization before constructing the new room.
        await Promise.all([page.waitForResponse(isRoster), page.goBack({ waitUntil: 'commit' })])
        await expect(page).toHaveURL(new URL('/office/rooms/' + roomId, fixture.app_url).href)
        await subscribedCast()
        const live = await page.evaluate(() => window.officeRoomPerf.lifecycle())
        if (live.restored) {
          assert.ok(
            receipt.cached && live.key === source.key && live.rendererGeneration > source.rendererGeneration,
            'Back must construct a new renderer in the restored document',
          )
        }
        const memory = await measureMemory(page, cdp)
        assert.equal(memory.contextLost, false)
        assert.equal(memory.geometries, memoryReopened.geometries, 'Re-entry changed the geometry count')
        assert.equal(memory.textures, memoryReopened.textures, 'Re-entry changed the texture count')
        historyCycles.push({ departure: receipt, restoredFromCache: live.restored, memory })
      }
      assert.ok(
        historyCycles.some((cycle) => cycle.restoredFromCache),
        'Chrome did not exercise native back/forward cache',
      )
    }
    assert.deepEqual(errors, [], 'JavaScript or renderer error during the sample')
    return {
      staff: count,
      viewport,
      initial,
      visibility,
      windows,
      performance,
      memoryBefore,
      memoryAfter,
      memoryReopened,
      streamAbortedOnLeave: true,
      historyCycles,
      departure,
      newStreamOnReentry: true,
      reopened,
    }
  } finally {
    page.off('pageerror', onError)
    page.off('console', onConsole)
    await cdp.detach()
  }
}

export async function runPerformance({
  fixture,
  origin,
  output,
  device,
  secondsPerCase = 30,
  historyRepetitions = 10,
}) {
  assert.ok(screenSizes[device] && Number.isFinite(secondsPerCase) && secondsPerCase > 0)
  assert.ok(Number.isInteger(historyRepetitions) && historyRepetitions >= 1)
  await mkdir(output, { recursive: true })
  fixture = { ...fixture, app_url: origin }
  return usingChrome(async (browser) => {
    const context = browser.contexts()[0]
    const login = await loginOfficeContext(browser, fixture, 'manager')
    try {
      await context.addCookies(await login.cookies())
    } finally {
      await login.close()
    }
    await context.addInitScript(installRenderObserver)
    const report = {
      device,
      origin,
      secondsPerCase,
      browser: browser.version(),
      cpu: os.cpus()[0].model,
      os: os.platform() + ' ' + os.release(),
      ramGiB: Math.round(os.totalmem() / 2 ** 30),
      rooms: [],
    }
    const file = join(output, 'live-perf-' + device + '.json')
    try {
      for (const count of [1, 6, 8]) {
        report.rooms.push(
          await verifySize({
            context,
            browser,
            fixture,
            roomId: fixture.room_ids_by_count[count],
            count,
            device,
            output,
            secondsPerCase,
            historyRepetitions,
          }),
        )
        await writeFile(file, JSON.stringify(report, null, 2))
      }
      report.complete = true
      return report
    } catch (error) {
      report.failure = String(error)
      throw error
    } finally {
      await writeFile(file, JSON.stringify(report, null, 2))
    }
  })
}

export async function runOfficeLivePerformance(_browser, fixture, output) {
  const results = {}
  for (const device of ['desktop', 'touch'])
    results[device] = await runPerformance({
      fixture,
      origin: fixture.app_url,
      output,
      device,
    })
  for (const result of Object.values(results)) {
    for (const room of result.rooms)
      assert.ok(
        room.initial.assets.some((path) => /-[a-zA-Z0-9_-]+\.js$/.test(path)),
        'Immutable office assets are required for release measurements',
      )
  }
  return results
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [fixturePath, origin, output, device, seconds, history] = process.argv.slice(2)
  if (!fixturePath || !origin || !output || !device)
    throw Error(
      'Usage: node office_live_perf.mjs <fixture.json> <origin> <output> desktop|touch [seconds per room] [six-person desktop history cycles]',
    )
  await runPerformance({
    fixture: JSON.parse(await readFile(fixturePath, 'utf8')),
    origin,
    output,
    device,
    secondsPerCase: seconds === undefined ? 30 : Number(seconds),
    historyRepetitions: history === undefined ? 10 : Number(history),
  })
}
