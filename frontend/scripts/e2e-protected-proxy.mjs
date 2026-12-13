import { readFileSync } from 'node:fs'
import { request } from 'node:http'
import { createServer } from 'node:https'
import { join } from 'node:path'

const cert = (name) => readFileSync(join(process.env.MOLDY_TEST_RUN_ROOT, 'tls', name))
const server = createServer({ key: cert('server.key'), cert: cert('server.crt') }, (req, res) => {
  if (req.headers.host !== '127.0.0.1:8443' || !req.url.startsWith('/')) {
    res.writeHead(400).end()
    return
  }
  const api = /^\/(api|auth\/callback|\.well-known|v1)([/?]|$)/.test(req.url)
  const upstream = request(
    {
      hostname: '127.0.0.1',
      port: api ? Number(process.env.E2E_BACKEND_PORT) : Number(process.env.E2E_FRONTEND_PORT),
      method: req.method,
      path: req.url,
      headers: {
        ...req.headers,
        'x-forwarded-proto': 'https',
        'x-forwarded-host': req.headers.host,
      },
    },
    (response) => {
      res.writeHead(response.statusCode, response.headers)
      response.on('error', () => res.destroy())
      response.pipe(res)
    },
  )
  res.on('close', () => upstream.destroy())
  upstream.on('error', () => {
    if (!res.headersSent) res.writeHead(502)
    res.end()
  })
  req.pipe(upstream)
})
server.listen(8443, '127.0.0.1')
