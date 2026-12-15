import { createHash } from 'node:crypto'

export function imageEvidence(svg) {
  const images = []
  for (const [tag] of svg.matchAll(/<image\b[^>]*>/g)) {
    if (!/\s(?:xlink:)?href="data:image\/[\w.+-]+;base64,[A-Za-z0-9+/]+=*"/.test(tag)) {
      throw Error('Unverifiable image')
    }
    images.push(createHash('sha256').update(tag).digest('hex'))
  }
  return images
}
