import { viewerFrame } from './document-viewer'

export function slideFrame(signal: AbortSignal) {
  return viewerFrame('slides', signal)
}

export function fitsSlideBitmap(width: number, height: number) {
  return (
    Number.isInteger(width) &&
    Number.isInteger(height) &&
    width > 0 &&
    height > 0 &&
    ((width <= 1025 && height <= 1530) || (width <= 1536 && height <= 1020))
  )
}

export function startSlideViewer(
  frame: HTMLIFrameElement,
  bytes: ArrayBuffer,
  canvas: HTMLCanvasElement,
) {
  const channel = new MessageChannel()
  const port = channel.port1
  const abort = new AbortController()
  let total = 0
  let cancel: (() => void) | undefined
  function destroy() {
    abort.abort()
    cancel?.()
    port.close()
    channel.port2.close()
    frame.removeAttribute('srcdoc')
  }
  function render(index: number, requested = index) {
    return new Promise<number>((resolve, reject) => {
      if (abort.signal.aborted || cancel) return reject(Error('Unavailable'))
      const done = () => {
        clearTimeout(timer)
        cancel = undefined
        port.onmessage = null
      }
      const fail = () => {
        done()
        reject(Error('Slide unavailable'))
      }
      const timer = setTimeout(fail, 15000)
      cancel = fail
      port.onmessage = ({ data }) => {
        const bitmap: unknown = data?.bitmap
        if (!(bitmap instanceof ImageBitmap)) return fail()
        try {
          const context = canvas.getContext('2d')
          if (
            !context ||
            data.index !== index ||
            !Number.isInteger(data.count) ||
            data.count <= index ||
            data.count > 30 ||
            (total && total !== data.count) ||
            !fitsSlideBitmap(bitmap.width, bitmap.height)
          )
            return fail()
          total = data.count
          if (index === Math.min(requested, total - 1)) {
            canvas.width = bitmap.width
            canvas.height = bitmap.height
            context.drawImage(bitmap, 0, 0)
          }
          done()
          resolve(total)
        } catch {
          fail()
        } finally {
          bitmap.close()
        }
      }
      port.postMessage(index)
    })
  }
  async function load(openingSlide = 0) {
    if (!bytes.byteLength || bytes.byteLength > 4 * 1024 ** 2) throw Error('Invalid deck')
    const html = await slideFrame(abort.signal)
    abort.signal.throwIfAborted()
    frame.addEventListener(
      'load',
      () => {
        const copy = bytes.slice(0)
        frame.contentWindow?.postMessage(copy, '*', [copy, channel.port2])
      },
      { once: true, signal: abort.signal },
    )
    frame.srcdoc = html
    const count = await render(0, openingSlide)
    const target = Math.min(openingSlide, count - 1)
    return target > 0 ? render(target) : count
  }
  return { load, goToSlide: (index: number) => render(index), destroy }
}
