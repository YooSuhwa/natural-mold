import { expect, it } from 'vitest'
import { safeHtml } from '../safe-html'

it('removes active content, navigation and unapproved media before rendering', () => {
  const html =
    '<meta http-equiv="refresh" content="0;url=https://example.invalid"><base href="https://example.invalid"><iframe srcdoc="go"></iframe><form action="./save"><input></form><img src="https://example.invalid"><a href="./save" target="_blank">링크</a><p onclick="bad()">확인</p><script>bad()</script>'
  const result = safeHtml(html)
  expect(result.missing).toBe(1)
  expect(result.html).toContain("default-src 'none'")
  expect(result.html).not.toMatch(/<script|onclick|bad\(|example.invalid|iframe|\.\/save|target=/i)
  expect(result.html).toContain('<p>확인</p>')
})
it('loads authorized inline image copies and only enables trusted card controls on request', () => {
  const source =
    '<button data-moldy-toggle="data">열기</button><div id="data" hidden>본문</div><img src="assets/figure.png">'
  const urls = new Map([['assets/figure.png', 'data:image/png;base64,QUJD']])
  const off = safeHtml(source, false, urls)
  const on = safeHtml(source, true, urls)
  expect(off.missing).toBe(0)
  expect(off.html).toContain('data:image/png;base64,QUJD')
  expect(off.html).not.toContain('<script')
  expect(on.controls).toBe(1)
  expect(on.html).toContain('<script nonce=')
  expect(on.html).not.toContain('allow-same-origin')
  expect(source).toContain('assets/figure.png')
})
