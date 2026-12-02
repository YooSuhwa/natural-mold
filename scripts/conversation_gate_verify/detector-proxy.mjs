import assert from 'node:assert/strict'
import { once } from 'node:events'
import { createServer } from 'node:http'

import { withStrictDetector } from './strict-member-support.mjs'

/** Forward the real detector contract, optionally rejecting a selected test request. */
export async function withDetectorProxy(upstreamUrl, shouldReject, test) {
  const upstream = new URL(upstreamUrl)
  assert.equal(upstream.protocol, 'http:')
  assert.equal(upstream.hostname, '127.0.0.1')
  assert.equal(upstream.href, upstream.origin + '/')
  const server = createServer(async (req, res) => {
    if (!['/healthz', '/detect'].includes(req.url)) {
      res.writeHead(404).end()
      return
    }
    try {
      const chunks = []
      for await (const chunk of req) chunks.push(chunk)
      const body = Buffer.concat(chunks)
      const fault = shouldReject(req.url, body)
      if (fault) {
        assert.ok(fault === 'busy' || fault === 'inference_failed')
        res.writeHead(503, {'content-type': 'application/json'}).end(JSON.stringify({error: fault}))
        return
      }
      const headers = {'accept-encoding': 'identity'}
      for (const name of ['content-type', 'authorization', 'x-moldy-required-detector']) {
        if (req.headers[name]) headers[name] = req.headers[name]
      }
      const result = await fetch(new URL(req.url, upstream), {
        method: req.method,
        headers,
        body: req.method === 'POST' ? body : undefined,
        signal: AbortSignal.timeout(10_000),
        redirect: 'error',
      })
      res.writeHead(result.status, {'content-type': result.headers.get('content-type') ?? 'application/json'})
        .end(Buffer.from(await result.arrayBuffer()))
    } catch {
      res.writeHead(503).end()
    }
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  try {
    return await test('http://127.0.0.1:' + server.address().port)
  } finally {
    const closed = new Promise(resolve => server.close(resolve))
    server.closeAllConnections()
    await closed
  }
}

/** Toggle the entire installation detector while the same company policy stays published. */
export async function withDetector(ctx, url, test) {
  let available = true
  return withDetectorProxy(url, () => available ? null : 'inference_failed', proxyUrl =>
    withStrictDetector(ctx, () => test(value => { available = value }), proxyUrl),
  )
}
