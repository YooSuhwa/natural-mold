// @vitest-environment node

import { createServer, request as requestHttp } from 'node:http'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'

import { runE2EEgressGuardCli } from './e2e-egress-guard-cli.mjs'
import { startE2EEgressGuard } from './e2e-egress-guard.mjs'
import { validateConfiguredBaseUrl } from './e2e-egress-policy.mjs'
import { server as mockServiceWorker } from '../tests/setup.ts'

const guards = []
const servers = []

beforeAll(() => mockServiceWorker.close())

async function listen(handler) {
  const server = createServer(handler)
  await new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  servers.push(server)
  return `http://127.0.0.1:${server.address().port}`
}

async function startGuard(upstreamOrigin, options = {}) {
  const guard = await startE2EEgressGuard({
    configuredBaseUrl: `${upstreamOrigin}/v1`,
    upstreamApiKey: 'upstream-key-not-for-client',
    proxyToken: 'run-scoped-client-token-that-is-long-enough',
    allowOwnedLoopback: true,
    ...options,
  })
  guards.push(guard)
  return guard
}

async function guardedFetch(guard, suffix = '/chat/completions', init = {}) {
  return fetch(`${guard.proxyBaseUrl.slice(0, -3)}${suffix}`, {
    method: 'POST',
    body: '{}',
    ...init,
    headers: {
      authorization: `Bearer ${guard.proxyToken}`,
      'content-type': 'application/json',
      ...init.headers,
    },
    redirect: 'manual',
  })
}

afterEach(async () => {
  await Promise.all(guards.splice(0).map((guard) => guard.close()))
  await Promise.all(
    servers.splice(0).map((server) => new Promise((resolve) => server.close(resolve))),
  )
})

describe('live E2E egress guard', () => {
  it('charges a failed attempt against the live request cap before sending another', async () => {
    let count = 0
    const upstream = await listen((request, response) => {
      count++
      request.resume()
      response.writeHead(503).end()
    })
    const guard = await startGuard(upstream, { maxCalls: 1 })
    expect((await guardedFetch(guard, '/v1/chat/completions')).status).toBe(503)
    expect((await guardedFetch(guard, '/v1/chat/completions')).status).toBe(403)
    expect(count).toBe(1)
    expect(guard.receipt().attempts).toBe(1)
    expect(guard.receipt().records.map(({ path_class, status }) => [path_class, status])).toEqual([
      ['call_limit_denied', 403],
      ['chat_completions', 503],
    ])
  })

  it('pauses and resumes an upstream response for a slow downstream consumer', async () => {
    const backpressure = []
    const upstream = await listen((_request, response) => {
      response.writeHead(200, { 'content-type': 'application/octet-stream' })
      for (let index = 0; index < 128; index += 1) response.write(Buffer.alloc(32_768, index))
      response.end()
    })
    let resolvePaused
    const paused = new Promise((resolve) => {
      resolvePaused = resolve
    })
    let resolveResumed
    const resumed = new Promise((resolve) => {
      resolveResumed = resolve
    })
    const guard = await startGuard(upstream, {
      onBackpressure: (event) => {
        backpressure.push(event)
        if (event === 'response_paused') resolvePaused()
        if (event === 'response_resumed') resolveResumed()
      },
    })

    const proxied = requestHttp(`${guard.proxyBaseUrl}/chat/completions`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${guard.proxyToken}`,
        'content-type': 'application/json',
      },
    })
    proxied.end('{}')
    const [response] = await once(proxied, 'response')
    let forwardedBytes = 0
    response.on('data', (chunk) => {
      forwardedBytes += chunk.length
    })
    response.pause()
    await Promise.race([
      paused,
      new Promise((_, reject) =>
        setTimeout(() => reject(new Error('response was not paused')), 2_000),
      ),
    ])
    response.resume()
    await Promise.race([
      resumed,
      new Promise((_, reject) =>
        setTimeout(() => reject(new Error('response was not resumed')), 2_000),
      ),
    ])
    await once(response, 'end')

    expect(backpressure).toContain('response_paused')
    expect(backpressure).toContain('response_resumed')
    expect(forwardedBytes).toBe(4_194_304)
  })

  it('pauses and resumes the client request for a slow upstream consumer', async () => {
    let receivedBytes = 0
    let resumeUpstream
    let resolveUpstreamReady
    const upstreamReady = new Promise((resolve) => {
      resolveUpstreamReady = resolve
    })
    const upstream = await listen((request, response) => {
      request.pause()
      resumeUpstream = () => request.resume()
      resolveUpstreamReady()
      request.on('data', (chunk) => {
        receivedBytes += chunk.length
      })
      request.on('end', () => response.end('{}'))
    })
    const backpressure = []
    let resolvePaused
    const paused = new Promise((resolve) => {
      resolvePaused = resolve
    })
    let resolveResumed
    const resumed = new Promise((resolve) => {
      resolveResumed = resolve
    })
    const guard = await startGuard(upstream, {
      limits: { requestBytes: 1_048_576 },
      onBackpressure: (event) => {
        backpressure.push(event)
        if (event === 'request_paused') resolvePaused()
        if (event === 'request_resumed') resolveResumed()
      },
    })

    const proxied = guardedFetch(guard, '/v1/chat/completions', {
      body: JSON.stringify({ prompt: 'x'.repeat(262_144) }),
    })
    await Promise.race([
      paused,
      new Promise((_, reject) =>
        setTimeout(() => reject(new Error('request was not paused')), 2_000),
      ),
    ])
    await upstreamReady
    resumeUpstream()
    await Promise.race([
      resumed,
      new Promise((_, reject) =>
        setTimeout(() => reject(new Error('request was not resumed')), 2_000),
      ),
    ])
    await (await proxied).text()

    expect(backpressure).toContain('request_paused')
    expect(backpressure).toContain('request_resumed')
    expect(receivedBytes).toBeGreaterThan(262_144)
  })

  it('enforces an absolute request deadline when an upstream slow-drips bytes', async () => {
    const upstream = await listen((_request, response) => {
      response.writeHead(200, { 'content-type': 'text/event-stream' })
      let count = 0
      const interval = setInterval(() => {
        response.write(`data: ${count}\n\n`)
        count += 1
        if (count === 8) {
          clearInterval(interval)
          response.end()
        }
      }, 20)
    })
    const guard = await startGuard(upstream, { limits: { timeoutMs: 75 } })

    const response = await guardedFetch(guard, '/v1/chat/completions')

    expect(response.status).toBe(200)
    await expect(response.text()).rejects.toThrow()
  })

  it('streams and forwards non-streaming inference only to the exact joined path', async () => {
    const observations = []
    const upstream = await listen((request, response) => {
      // prettier-ignore
      observations.push({ url: request.url, authorization: request.headers.authorization, accept: request.headers.accept, userAgent: request.headers['user-agent'], leaked: request.headers['x-external-key'] })
      if (observations.length === 1) {
        response.writeHead(200, { 'content-type': 'text/event-stream' })
        response.write('data: first\n\n')
        queueMicrotask(() => response.end('data: done\n\n'))
      } else {
        response.writeHead(200, { 'content-type': 'application/json' })
        response.end('{"mode":"ordinary"}')
      }
    })
    const guard = await startGuard(upstream)

    const streamed = await guardedFetch(guard, '/v1/chat/completions', {
      headers: { 'x-external-key': 'must-not-propagate' },
    })
    const ordinary = await guardedFetch(guard, '/v1/chat/completions')

    expect(await streamed.text()).toBe('data: first\n\ndata: done\n\n')
    expect(await ordinary.json()).toEqual({ mode: 'ordinary' })
    // prettier-ignore
    expect(observations).toEqual([
      { url: '/v1/chat/completions', authorization: 'Bearer upstream-key-not-for-client', accept: 'application/json, text/event-stream', userAgent: 'moldy-e2e-egress/1.0', leaked: undefined },
      { url: '/v1/chat/completions', authorization: 'Bearer upstream-key-not-for-client', accept: 'application/json, text/event-stream', userAgent: 'moldy-e2e-egress/1.0', leaked: undefined },
    ])
  })

  it.each([
    ['GET', '/v1/models'],
    ['POST', '/v1/responses'],
    ['POST', '/v1/embeddings'],
    ['POST', '/v1/images/generations'],
    ['POST', '/v1/chat/completions?probe=1'],
    ['POST', '/v1%2fchat/completions'],
    ['POST', '/v1%5cchat/completions'],
    ['POST', '/v1/%2e%2e/chat/completions'],
    ['PUT', '/v1/chat/completions'],
    ['POST', '/v1/chat/completions', { origin: 'https://other-origin.test' }],
  ])('denies %s %s without contacting upstream', async (method, suffix, extraHeaders = {}) => {
    let contacts = 0
    const upstream = await listen((_request, response) => {
      contacts += 1
      response.end('{}')
    })
    const guard = await startGuard(upstream)

    const response = await fetch(`${guard.proxyBaseUrl.slice(0, -3)}${suffix}`, {
      method,
      body: ['GET', 'HEAD'].includes(method) ? undefined : '{}',
      // prettier-ignore
      headers: { authorization: `Bearer ${guard.proxyToken}`, 'content-type': 'application/json', ...extraHeaders },
      redirect: 'manual',
    })

    expect(response.status).toBe(403)
    expect(contacts).toBe(0)
  })

  it('denies redirects instead of following a cross-host Location', async () => {
    let pivotContacts = 0
    const pivot = await listen((_request, response) => {
      pivotContacts += 1
      response.end('pivot')
    })
    const upstream = await listen((_request, response) => {
      response.writeHead(302, { location: `${pivot}/capture` })
      response.end()
    })
    const guard = await startGuard(upstream)

    const response = await guardedFetch(guard, '/v1/chat/completions')

    expect(response.status).toBe(502)
    expect(response.headers.get('location')).toBeNull()
    expect(pivotContacts).toBe(0)
  })

  it.each([
    'http://169.254.169.254/v1',
    'https://169.254.169.254/v1',
    'https://224.0.0.1/v1',
    'https://10.0.0.1/v1',
    'https://100.64.0.1/v1',
    'https://127.0.0.1/v1',
    'https://[::1]/v1',
    'https://[::ffff:127.0.0.1]/v1',
    'ftp://api.example.test/v1',
    'https://user@api.example.test/v1',
    'https://api.example.test:443/v1',
    'https://api.example.test/v1?query=1',
    'https://api.example.test/v1%2fadmin',
  ])('rejects unsafe or ambiguous configured upstream %s', (configuredBaseUrl) => {
    expect(() => validateConfiguredBaseUrl(configuredBaseUrl)).toThrow('egress policy rejected')
  })

  it('rejects a DNS answer that pivots an external origin to a private address', async () => {
    const dnsLookup = async () => [{ address: '169.254.169.254', family: 4 }]

    // prettier-ignore
    await expect(startE2EEgressGuard({
      configuredBaseUrl: 'https://api.example.test/v1', upstreamApiKey: 'upstream-only-key',
      proxyToken: 'run-scoped-client-token-that-is-long-enough', dnsLookup,
    })).rejects.toThrow('egress policy rejected')
  })

  it('bounds bodies and produces a stable secret-free aggregate receipt', async () => {
    const upstream = await listen((_request, response) => {
      response.writeHead(200, {
        'content-type': 'application/json',
        'x-upstream-secret': 'response-secret',
      })
      response.end('{"content":"body-secret"}')
    })
    const guard = await startGuard(upstream, { limits: { requestBytes: 64 } })

    const accepted = await guardedFetch(guard, '/v1/chat/completions', {
      body: '{"prompt":"request-body-secret"}',
    })
    expect(await accepted.text()).toContain('body-secret')
    const oversized = await guardedFetch(guard, '/v1/chat/completions', {
      body: JSON.stringify({ too: 'x'.repeat(100) }),
    })
    const firstReceipt = guard.receipt()

    expect(accepted.headers.get('x-upstream-secret')).toBeNull()
    expect(oversized.status).toBe(413)
    expect(guard.receipt()).toEqual(firstReceipt)
    const serialized = JSON.stringify(firstReceipt)
    expect(serialized).not.toMatch(
      /body-secret|response-secret|upstream-key|client-token|chat\/completions|authorization|x-upstream/i,
    )
    expect(firstReceipt.records).toEqual([
      { method: 'POST', path_class: 'chat_completions', status: 200, count: 1 },
      { method: 'POST', path_class: 'chat_completions', status: 413, count: 1 },
    ])
  })

  it('terminates an upstream response that exceeds the configured response body cap', async () => {
    const upstream = await listen((_request, response) => {
      response.writeHead(200, { 'content-type': 'application/json' })
      response.end('x'.repeat(128))
    })
    const guard = await startGuard(upstream, { limits: { responseBytes: 64 } })

    await expect(guardedFetch(guard, '/v1/chat/completions')).rejects.toThrow()
  })

  it('rejects concurrent requests beyond the configured per-guard limit', async () => {
    let releaseFirst
    let resolveFirstStarted
    const firstStarted = new Promise((resolve) => {
      resolveFirstStarted = resolve
    })
    const upstream = await listen((request, response) => {
      request.resume()
      request.once('end', () => {
        resolveFirstStarted()
        releaseFirst = () => response.end('{}')
      })
    })
    const guard = await startGuard(upstream, { limits: { concurrency: 1 } })

    const first = guardedFetch(guard, '/v1/chat/completions')
    await firstStarted
    const rejected = await guardedFetch(guard, '/v1/chat/completions')
    releaseFirst()
    await (await first).text()

    expect(rejected.status).toBe(429)
  })

  it('queues a bounded burst without exceeding the upstream concurrency limit', async () => {
    const opened = Promise.withResolvers()
    const queued = Promise.withResolvers()
    const ready = Promise.withResolvers()
    let calls = 0
    const upstream = await listen((request, response) => {
      calls++
      request.resume()
      if (calls === 1) {
        opened.resolve()
        ready.promise.then(() => response.end('{}'))
      } else response.end('{}')
    })
    const guard = await startGuard(upstream, {
      limits: { concurrency: 1, pending: 1 },
      onBackpressure: (event) => {
        if (event === 'request_queued') queued.resolve()
      },
    })
    const first = guardedFetch(guard, '/v1/chat/completions')
    await opened.promise
    const second = guardedFetch(guard, '/v1/chat/completions')
    try {
      expect(
        await Promise.race([queued.promise.then(() => 'queued'), second.then((r) => r.status)]),
      ).toBe('queued')
      expect((await guardedFetch(guard, '/v1/chat/completions')).status).toBe(429)
      expect(calls).toBe(1)
    } finally {
      ready.resolve()
      await (await first).text()
    }
    expect((await second).status).toBe(200)
    expect(calls).toBe(2)
  })

  it('never forwards a cancelled pending model call', async () => {
    const opened = Promise.withResolvers()
    const queued = Promise.withResolvers()
    const ready = Promise.withResolvers()
    let calls = 0
    const upstream = await listen((request, response) => {
      request.resume()
      calls++
      opened.resolve()
      ready.promise.then(() => response.end('{}'))
    })
    const guard = await startGuard(upstream, {
      limits: { concurrency: 1, pending: 1 },
      onBackpressure: (event) => {
        if (event === 'request_queued') queued.resolve()
      },
    })
    const first = guardedFetch(guard, '/v1/chat/completions')
    await opened.promise
    const controller = new AbortController()
    const waiting = guardedFetch(guard, '/v1/chat/completions', { signal: controller.signal })
    await queued.promise
    controller.abort()
    await expect(waiting).rejects.toThrow()
    await new Promise((resolve) => setTimeout(resolve, 30))
    ready.resolve()
    await (await first).text()
    await (await guardedFetch(guard, '/v1/chat/completions')).text()
    expect(calls).toBe(2)
  })

  it('closes held upstream requests when downstream clients disconnect before response headers', async () => {
    let activeUpstreams = 0
    let closedUpstreams = 0
    let maximumActiveUpstreams = 0
    let resolveOpened
    let resolveClosed
    const upstream = await listen((request) => {
      activeUpstreams += 1
      maximumActiveUpstreams = Math.max(maximumActiveUpstreams, activeUpstreams)
      resolveOpened()
      request.resume()
      request.socket.once('close', () => {
        activeUpstreams -= 1
        closedUpstreams += 1
        resolveClosed()
      })
    })
    const guard = await startGuard(upstream, { limits: { concurrency: 2 } })

    for (let index = 0; index < 5; index += 1) {
      const opened = new Promise((resolve) => {
        resolveOpened = resolve
      })
      const closed = new Promise((resolve) => {
        resolveClosed = resolve
      })
      const client = requestHttp(`${guard.proxyBaseUrl}/chat/completions`, {
        method: 'POST',
        headers: {
          authorization: `Bearer ${guard.proxyToken}`,
          'content-type': 'application/json',
        },
      })
      client.on('error', () => {})
      client.end('{}')
      await opened
      client.destroy()
      await closed
    }

    expect(closedUpstreams).toBe(5)
    expect(activeUpstreams).toBe(0)
    expect(maximumActiveUpstreams).toBeLessThanOrEqual(2)
  })

  it('waits two minutes for a live answer', async () => {
    const start = vi.fn().mockRejectedValue(new Error('not started'))
    const environment = {
      E2E_EGRESS_UPSTREAM_BASE_URL: 'https://llm.example.test/v1',
      E2E_EGRESS_UPSTREAM_API_KEY: 'key',
      E2E_EGRESS_PROXY_TOKEN: 'token',
      E2E_EGRESS_READY_FILE: 'ready.json',
      E2E_EGRESS_RECEIPT_FILE: 'receipt.json',
    }

    await expect(runE2EEgressGuardCli(start, environment)).rejects.toThrow('not started')
    expect(start.mock.calls[0][0].limits.timeoutMs).toBe(120_000)
  })

  it.each([
    ['SIGTERM', 143],
    ['SIGINT', 130],
  ])('runs as a silent CLI and handles %s without secrets', async (signal, expectedExitCode) => {
    const upstream = await listen((_request, response) => response.end('{}'))
    const runRoot = mkdtempSync(path.join(tmpdir(), 'moldy-egress-'))
    const readyFile = path.join(runRoot, 'ready.json')
    const receiptFile = path.join(runRoot, 'receipt.json')
    const child = spawn(process.execPath, [path.resolve('scripts/e2e-egress-guard.mjs')], {
      cwd: path.resolve('.'),
      env: {
        ...process.env,
        E2E_EGRESS_UPSTREAM_BASE_URL: `${upstream}/v1`,
        E2E_EGRESS_UPSTREAM_API_KEY: 'cli-upstream-secret',
        E2E_EGRESS_PROXY_TOKEN: 'cli-run-scoped-token-that-is-long-enough',
        E2E_EGRESS_READY_FILE: readyFile,
        E2E_EGRESS_RECEIPT_FILE: receiptFile,
        E2E_EGRESS_ALLOW_OWNED_LOOPBACK: '1',
        E2E_LLM_MAX_CALLS: '1',
      },
      stdio: 'ignore',
    })

    try {
      const ready = await vi.waitFor(() => JSON.parse(readFileSync(readyFile, 'utf8')), {
        interval: 25,
        timeout: 4_000,
      })
      const call = async () => {
        const response = await fetch(`${ready.proxyBaseUrl}/chat/completions`, {
          method: 'POST',
          headers: {
            authorization: 'Bearer cli-run-scoped-token-that-is-long-enough',
            'content-type': 'application/json',
          },
          body: '{}',
        })
        await response.text()
        return response.status
      }
      expect([await call(), await call()]).toEqual([200, 403])
      const exited = once(child, 'exit')
      child.kill(signal)
      const [exitCode, exitSignal] = await exited

      expect({ exitCode, signal: exitSignal }).toEqual({ exitCode: expectedExitCode, signal: null })
      expect(Object.keys(ready).sort()).toEqual(['pid', 'proxyBaseUrl', 'ready'])
      const receipt = JSON.parse(readFileSync(receiptFile, 'utf8'))
      expect(Object.keys(receipt.records[0]).sort()).toEqual([
        'count',
        'method',
        'path_class',
        'status',
      ])
      const published = `${JSON.stringify(ready)}${JSON.stringify(receipt)}`
      expect(published).not.toMatch(/cli-upstream-secret|cli-run-scoped-token/i)
      expect(published).not.toContain(new URL(upstream).host)
    } finally {
      if (child.exitCode === null && child.signalCode === null) child.kill()
    }
  })
})
