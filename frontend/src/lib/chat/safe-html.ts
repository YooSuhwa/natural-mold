import { parse, serialize, type DefaultTreeAdapterMap } from 'parse5'

type Node = DefaultTreeAdapterMap['parentNode']
const removed = new Set([
  'script',
  'base',
  'link',
  'meta',
  'object',
  'embed',
  'iframe',
  'frame',
  'frameset',
  'portal',
  'noscript',
  'template',
  'applet',
  'audio',
  'video',
  'source',
  'track',
  'foreignObject',
  'animate',
  'animateMotion',
  'animateTransform',
  'set',
  'use',
])
const attributes = new Set([
  'href',
  'xlink:href',
  'src',
  'srcset',
  'action',
  'formaction',
  'ping',
  'target',
  'srcdoc',
  'background',
  'poster',
  'autofocus',
  'download',
  'integrity',
  'nonce',
  'is',
  'contenteditable',
  'autoplay',
  'autofill',
  'accesskey',
])
const image = /^data:image\/(?:png|jpeg|webp|gif);base64,[a-z0-9+/=]+$/i

// Parse without a browsing context. In particular, parsing should never fetch an image.
export function safeHtml(
  source: string,
  interactive = false,
  images: ReadonlyMap<string, string> = new Map(),
) {
  const root = parse(source)
  let missing = 0
  let controls = 0
  const stack: Node[] = [root]
  while (stack.length) {
    const parent = stack.pop()
    if (!parent) break
    parent.childNodes = parent.childNodes.filter((node) => {
      if (!('tagName' in node)) return node.nodeName !== '#comment'
      if (removed.has(node.tagName)) return false
      const src = node.attrs.find((a) => a.name === 'src')?.value
      node.attrs = node.attrs.filter((a) => !a.name.startsWith('on') && !attributes.has(a.name))
      if (node.tagName === 'img' && src) {
        const url = images.get(src) ?? src
        if (image.test(url)) node.attrs.push({ name: 'src', value: url })
        else missing++
      }
      if (node.tagName === 'button' && node.attrs.some((a) => a.name === 'data-moldy-toggle'))
        controls++
      stack.push(node)
      return true
    })
  }
  const nonce = interactive ? crypto.randomUUID().replaceAll('-', '') : ''
  const policy =
    "default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-src 'none'; script-src " +
    (interactive ? "'nonce-" + nonce + "'" : "'none'")
  const head =
    '<meta http-equiv="Content-Security-Policy" content="' +
    policy +
    '"><meta name="referrer" content="no-referrer">'
  const controlsScript = interactive
    ? '<script nonce="' +
      nonce +
      '">' +
      'document.addEventListener("click",e=>{const b=e.target.closest("button[data-moldy-toggle]");if(!b)return;e.preventDefault();const n=document.getElementById(b.getAttribute("data-moldy-toggle"));if(n){n.hidden=!n.hidden;b.setAttribute("aria-expanded",String(!n.hidden))}})</script>'
    : ''
  return { html: head + serialize(root) + controlsScript, missing, controls }
}
