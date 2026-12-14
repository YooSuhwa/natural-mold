import { readFileSync } from 'node:fs'
import { createServer } from 'node:http'
import { connect } from 'node:net'
import { join } from 'node:path'
import { createProxyServer } from 'portless'
import { forwardRequest, upstreamPort } from '../frontend/scripts/e2e-proxy-handler.mjs'

const origin = new URL(process.env.E2E_BASE_URL)
if (origin.protocol !== 'https:' || !/^(e2e|verify)-[a-f0-9]{24}\.moldy\.localhost$/.test(origin.hostname) || !origin.port) {
  throw new Error('Expected a run-specific HTTPS origin')
}
const tlsFile = (name) => readFileSync(join(process.env.MOLDY_TEST_RUN_ROOT, 'tls', name))
const loopback = '127.0.0.1'
const gateway = createServer(forwardRequest(origin.host))
gateway.on('upgrade', (req, socket, head) => {
  if (req.headers.host !== origin.host || !req.url.startsWith('/')) return socket.destroy()
  const target = connect(upstreamPort(req.url), loopback, () => {
    const headers = req.rawHeaders.reduce((lines, item, i) =>
      lines + item + (i % 2 ? '\r\n' : ': '), '')
    target.write(`${req.method} ${req.url} HTTP/1.1\r\n${headers}\r\n`)
    target.write(head)
    socket.pipe(target).pipe(socket)
  })
  socket.on('error', () => target.destroy())
  socket.on('close', () => target.destroy())
  target.on('error', () => socket.destroy())
  target.on('close', () => socket.destroy())
})
gateway.listen(0, loopback, () => {
  const routes = [{ hostname: origin.hostname, port: gateway.address().port }]
  const proxy = createProxyServer({
    getRoutes: () => routes,
    proxyPort: Number(origin.port),
    strict: true,
    loopbackOnly: true,
    tls: { key: tlsFile('server.key'), cert: tlsFile('server.crt') },
  })
  proxy.listen(Number(origin.port), loopback, () => console.log('Portless ready', origin.origin))
})
