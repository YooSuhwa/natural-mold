import { sha256 } from './document-session'
import pin from './slides-engine.json'

export async function slideFrame(signal: AbortSignal) {
  const response = await fetch('/document-engines/' + pin.build + '/slides.js', {
    signal,
    redirect: 'error',
    credentials: 'same-origin',
  })
  if (!response.ok) throw Error('Slides unavailable')
  const data = await response.arrayBuffer()
  if ((await sha256(data)) !== pin.script) throw Error('Slides mismatch')
  const script = new TextDecoder().decode(data)
  if (/<\/script/i.test(script)) throw Error('Invalid bundle')
  return `<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'"><body><script>${script}</script>`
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
  function render(index: number) {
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
            !bitmap.width ||
            !bitmap.height ||
            bitmap.width > 1025 ||
            bitmap.height > 1530
          )
            return fail()
          total = data.count
          canvas.width = bitmap.width
          canvas.height = bitmap.height
          context.drawImage(bitmap, 0, 0)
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
  async function load() {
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
    return render(0)
  }
  return { load, goToSlide: render, destroy }
}
