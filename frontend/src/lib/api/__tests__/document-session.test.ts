import { expect, it, vi } from 'vitest'
import { decodeSource, loadTextEngine, validImages } from '../document-session'

it('preserves UTF-8, BOM, references and line endings outside an edit', () => {
  for (const eol of ['\n', '\r\n']) {
    const text = ['# 한글 🤝', '[ref]: ../resources/img.png', '이름', ''].join(eol)
    for (const bom of ['', '\ufeff']) {
      const bytes = new TextEncoder().encode(bom + text)
      const source = decodeSource(bytes.buffer)
      expect(source.encode(source.text)).toEqual(bytes)
      expect(source.encode(source.text.replace('이름', '담당자'))).toEqual(
        new TextEncoder().encode(bom + text.replace('이름', '담당자')),
      )
    }
  }
})

it('does not open a lossy or ambiguous source', () => {
  for (const bytes of [
    new Uint8Array([0xff]),
    new Uint8Array([0]),
    new TextEncoder().encode('a\r\nb\nc'),
  ]) {
    expect(() => decodeSource(bytes.buffer)).toThrow()
  }
})

it('refuses a missing or substituted engine', async () => {
  const fake = vi
    .fn()
    .mockResolvedValueOnce(new Response('', { status: 404 }))
    .mockResolvedValueOnce(new Response('bad script'))
  vi.stubGlobal('fetch', fake)
  try {
    await expect(loadTextEngine(new AbortController().signal)).rejects.toThrow('unavailable')
    await expect(loadTextEngine(new AbortController().signal)).rejects.toThrow('mismatch')
  } finally {
    vi.unstubAllGlobals()
  }
})

it('accepts only bounded, unique image paths without changing a filename', () => {
  const file = new File(['png'], 'card.png', { type: 'image/png' })
  const good = { file, path: 'assets/card.png' }
  expect(validImages([good])).toBe(true)
  for (const path of [
    '../card.png',
    'https://x/card.png',
    '/card.png',
    'assets/%2e/card.png',
    'assets/other.png',
    'assets//card.png',
  ]) {
    expect(validImages([{ file, path }])).toBe(false)
  }
  expect(validImages([good, good])).toBe(false)
  expect(
    validImages([{ ...good, file: new File(['x'], 'card.png', { type: 'image/svg+xml' }) }]),
  ).toBe(false)
  expect(
    validImages([
      {
        ...good,
        file: new File([new ArrayBuffer(4 * 1024 * 1024 + 1)], 'card.png', { type: 'image/png' }),
      },
    ]),
  ).toBe(false)
})
