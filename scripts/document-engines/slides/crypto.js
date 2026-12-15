import { sha256 } from '@noble/hashes/sha2.js'
export function createHash(alg) {
  if (alg !== 'sha256') throw Error('Unsupported hash')
  return { update: (data) => ({ digest: (fmt) => Buffer.from(sha256(data)).toString(fmt) }) }
}
export const randomUUID = () => crypto.randomUUID()
