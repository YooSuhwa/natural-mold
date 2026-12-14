import { createHash, X509Certificate } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

export function chromiumTrustArgs(runRoot) {
  const cert = new X509Certificate(readFileSync(join(runRoot, 'tls/server.crt')))
  const key = cert.publicKey.export({ type: 'spki', format: 'der' })
  const pin = createHash('sha256').update(key).digest('base64')
  return [`--ignore-certificate-errors-spki-list=${pin}`]
}
