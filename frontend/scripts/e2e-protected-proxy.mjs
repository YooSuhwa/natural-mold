import { readFileSync } from 'node:fs'
import { forwardRequest } from './e2e-proxy-handler.mjs'
import { createServer } from 'node:https'
import { join } from 'node:path'

const cert = (name) => readFileSync(join(process.env.MOLDY_TEST_RUN_ROOT, 'tls', name))
const server = createServer({ key: cert('server.key'), cert: cert('server.crt') }, forwardRequest('127.0.0.1:8443'))
server.listen(8443, '127.0.0.1')
