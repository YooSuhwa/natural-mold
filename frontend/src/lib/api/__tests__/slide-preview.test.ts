import { afterEach, expect, it, vi } from 'vitest'
import { slideFrame, startSlideViewer } from '../slide-preview'
import pin from '../slides-engine.json'

afterEach(() => vi.unstubAllGlobals())

it('refuses unavailable or substituted presentation code', async () => {
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(new Response('', { status: 404 }))
    .mockResolvedValueOnce(new Response('changed'))
  vi.stubGlobal('fetch', fetch)
  const signal = new AbortController().signal
  await expect(slideFrame(signal)).rejects.toThrow('unavailable')
  await expect(slideFrame(signal)).rejects.toThrow('mismatch')
  expect(fetch).toHaveBeenCalledWith('/document-engines/' + pin.build + '/slides.js', {
    credentials: 'same-origin',
    signal,
    redirect: 'error',
  })
})

it('rejects an oversized deck before loading the renderer', async () => {
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  const frame = document.createElement('iframe')
  const viewer = startSlideViewer(
    frame,
    new ArrayBuffer(4 * 1024 ** 2 + 1),
    document.createElement('canvas'),
  )
  try {
    await expect(viewer.load()).rejects.toThrow('Invalid deck')
    expect(fetch).not.toHaveBeenCalled()
    expect(frame.hasAttribute('srcdoc')).toBe(false)
  } finally {
    viewer.destroy()
  }
})
