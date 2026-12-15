import { openPptx } from '../packages/pptx-engine/src/index.ts'
import { assertZipInflatesWithinLimits } from '../packages/zip-gate/src/index.ts'
import {
  buildRenderSlide,
  HeuristicMetrics,
  imageSizeFromBytes,
} from '../packages/pptx-render/src/index.ts'
import { collectSlideImageUrls } from '../apps/slides/src/renderer/slide-image-urls.ts'
import { renderSlidesToPngBase64 } from '../apps/slides/src/renderer/export-render.tsx'

import { displayFontFamily, konvaBaselineDrop } from '../apps/slides/src/renderer/konva-adapter.ts'
import { browserMetrics } from './slide-text.mjs'

async function open(data) {
  if (!(data instanceof ArrayBuffer) || !data.byteLength || data.byteLength > 4 * 1024 ** 2)
    throw Error()
  const bytes = new Uint8Array(data)
  await assertZipInflatesWithinLimits(bytes, {
    maxParts: 1024,
    maxPartBytes: 4 * 1024 ** 2,
    maxTotalBytes: 24 * 1024 ** 2,
  })
  const { archive, deck } = await openPptx(bytes)
  const count = deck.slides.length
  const aspect = deck.size.cx / deck.size.cy
  if (!count || count > 30 || !(aspect >= 0.67 && aspect <= 3)) throw Error()
  const metrics = browserMetrics(
    new HeuristicMetrics(),
    document.createElement('canvas').getContext('2d'),
    displayFontFamily,
    konvaBaselineDrop,
  )
  return async function render(index) {
    if (!Number.isInteger(index) || index < 0 || index >= count) throw Error()
    let pixels = 0
    const media = (ref) => {
      if (!/\.(png|jpe?g)$/i.test(ref)) throw Error()
      const blob = archive.readBytes(ref)
      const size = imageSizeFromBytes(blob)
      if (!size || (pixels += size.w * size.h) > 12000000) throw Error()
      return (
        'data:image/' +
        (/png$/i.test(ref) ? 'png' : 'jpeg') +
        ';base64,' +
        Buffer.from(blob).toString('base64')
      )
    }
    const slide = buildRenderSlide(deck.slides[index], deck.size, {
      fitWidthPx: 1024,
      media,
      metrics,
      slideNo: index + 1,
    })
    if (!(slide.widthPx <= 1025 && slide.heightPx <= 1530) || slide.nodes.length > 512)
      throw Error()
    const images = new Map()
    for (const url of collectSlideImageUrls([slide])) {
      if (!/^data:image\/(png|jpeg);base64,/.test(url)) throw Error()
      const img = new Image()
      img.src = url
      await img.decode()
      images.set(url, img)
    }
    const ratio = slide.widthPx <= 1024 && slide.heightPx <= 680 ? 1.5 : 1
    const [encoded] = await renderSlidesToPngBase64([slide], images, ratio)
    const bitmap = await createImageBitmap(
      new Blob([Buffer.from(encoded, 'base64')], { type: 'image/png' }),
    )
    return { index, count, bitmap }
  }
}

window.addEventListener('message', async function receive(event) {
  if (event.source !== parent || event.ports.length !== 1) return
  window.removeEventListener('message', receive)
  const port = event.ports[0]
  try {
    const render = await open(event.data)
    port.onmessage = async ({ data }) => {
      try {
        const page = await render(data)
        port.postMessage(page, [page.bitmap])
      } catch {
        port.postMessage(null)
      }
    }
  } catch {
    port.postMessage(null)
  }
})
