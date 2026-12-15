import { afterEach, expect, it, vi } from 'vitest'
import { fitsSlideBitmap, slideFrame, startSlideViewer } from '../slide-preview'
import pin from '../slides-engine.json'
import word from '../word-engine.json'
import { viewerFrame } from '../document-viewer'

afterEach(() => vi.unstubAllGlobals())

it('accepts high density landscape slides within the existing pixel budget', () => {
  expect(fitsSlideBitmap(1536, 864)).toBe(true)
  expect(fitsSlideBitmap(1536, 1020)).toBe(true)
  expect(fitsSlideBitmap(1025, 1530)).toBe(true)
  expect(fitsSlideBitmap(1537, 864)).toBe(false)
  expect(fitsSlideBitmap(1536, 1021)).toBe(false)
  expect(fitsSlideBitmap(1025, 1531)).toBe(false)
  expect(fitsSlideBitmap(0, 800)).toBe(false)
  expect(fitsSlideBitmap(1024, NaN)).toBe(false)
})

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
    signal: expect.any(AbortSignal),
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

it('requires an independently pinned Word package', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(new Response('changed Word code'))
  vi.stubGlobal('fetch', fetch)
  const signal = new AbortController().signal
  await expect(viewerFrame('word', signal)).rejects.toThrow('mismatch')
  expect(fetch).toHaveBeenCalledWith('/document-engines/' + word.build + '/word.js', {
    credentials: 'same-origin',
    signal: expect.any(AbortSignal),
    redirect: 'error',
  })
})

it('keeps the shared renderer request alive when one document closes', async () => {
  const fetch = vi.fn().mockResolvedValue(new Response('wrong renderer'))
  vi.stubGlobal('fetch', fetch)
  const first = new AbortController()
  const closed = viewerFrame('word', first.signal)
  first.abort()
  const second = viewerFrame('word', new AbortController().signal)
  const results = await Promise.allSettled([closed, second])
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(results[0]).toMatchObject({ status: 'rejected', reason: { name: 'AbortError' } })
  expect(results[1]).toMatchObject({ status: 'rejected', reason: { message: 'Viewer mismatch' } })
})

it.each([
  [8, 6],
  [4, 3],
  [1, 0],
])('only paints the bookmarked page after refreshing a %i slide deck', async (count, wanted) => {
  const renderer = await import('../document-viewer')
  const source = vi.spyOn(renderer, 'viewerFrame').mockResolvedValue('<html></html>')
  class Bitmap {
    width = 100
    height = 60
    close = vi.fn()
    constructor(readonly index: number) {}
  }
  const port = {
    close: vi.fn(),
    onmessage: null as ((e: unknown) => void) | null,
    postMessage(index: number) {
      queueMicrotask(() => port.onmessage?.({ data: { index, count, bitmap: new Bitmap(index) } }))
    },
  }
  vi.stubGlobal(
    'MessageChannel',
    class {
      port1 = port
      port2 = { close: vi.fn() }
    },
  )
  vi.stubGlobal('ImageBitmap', Bitmap)
  const canvas = document.createElement('canvas')
  const painted: number[] = []
  Object.defineProperty(canvas, 'getContext', {
    value: () => ({ drawImage: (img: Bitmap) => painted.push(img.index) }),
  })
  const viewer = startSlideViewer(document.createElement('iframe'), new ArrayBuffer(2), canvas)
  try {
    await expect(viewer.load(6)).resolves.toBe(count)
    expect(painted).toEqual([wanted])
  } finally {
    viewer.destroy()
    source.mockRestore()
  }
})
