import { request } from 'node:http'

export function upstreamPort(url) {
  const api = /^\/(api|auth\/callback|\.well-known|v1|hooks)([/?]|$)/.test(url)
  return api ? Number(process.env.E2E_BACKEND_PORT) : Number(process.env.E2E_FRONTEND_PORT)
}

export const forwardRequest = (host) => (req, res) => {
  if (req.headers.host !== host || !req.url.startsWith('/')) {
    res.writeHead(400).end()
    return
  }
  const upstream = request(
    {
      hostname: '127.0.0.1',
      port: upstreamPort(req.url),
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
}
