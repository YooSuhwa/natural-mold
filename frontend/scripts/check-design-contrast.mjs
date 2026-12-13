import { chromium } from '@playwright/test'
import { checkDesignFixtures } from './check-design-fixtures.mjs'
import { readFile } from 'node:fs/promises'

const base = await readFile(
  new URL('../../packages/design-tokens/tokens.css', import.meta.url),
  'utf8',
)
const app = await readFile(new URL('../src/app/globals.css', import.meta.url), 'utf8')
const pilot = await readFile(
  new URL('../../packages/design-tokens/scoped.css', import.meta.url),
  'utf8',
)
const css =
  base +
  pilot +
  app.slice(app.indexOf('  .moldy-status-success {'), app.indexOf('  .moldy-field-status {')) +
  [...app.matchAll(/^(?::root|\.dark) \{[^}]+\}/gm)].map((m) => m[0]).join('\n')
const browser = await chromium.launch()
try {
  await checkDesignFixtures(browser)
  const page = await browser.newPage()
  await page.setContent('<style>' + css + '</style><div id="sample" data-moldy-pilot></div>')
  const results = await page.evaluate(() => {
    const sample = document.getElementById('sample')
    const ctx = document.createElement('canvas').getContext('2d', { willReadFrequently: true })
    function color(name) {
      if (
        !getComputedStyle(sample)
          .getPropertyValue('--' + name)
          .trim()
      )
        throw Error(name)
      sample.style.color = 'var(--' + name + ')'
      return getComputedStyle(sample).color
    }
    function luminance() {
      const [r, g, b] = Array.from(ctx.getImageData(0, 0, 1, 1).data, (byte) => {
        const n = byte / 255
        return n <= 0.04045 ? n / 12.92 : ((n + 0.055) / 1.055) ** 2.4
      })
      return 0.2126 * r + 0.7152 * g + 0.0722 * b
    }
    const results = []
    for (const mode of ['light', 'dark']) {
      document.documentElement.className = mode
      const paint = (name) => {
        ctx.fillStyle = color(name)
        ctx.fillRect(0, 0, 1, 1)
      }
      function test(foreground, background, limit) {
        ctx.clearRect(0, 0, 1, 1)
        paint('background')
        paint(background)
        const bg = luminance()
        paint(foreground)
        const fg = luminance()
        const ratio = (Math.max(bg, fg) + 0.05) / (Math.min(bg, fg) + 0.05)
        results.push({ mode, foreground, background, ratio, limit })
      }
      for (const bg of ['background', 'card', 'popover', 'muted', 'primary']) {
        test('ring', bg, 3)
        test('destructive', bg, 3)
        test('primary-strong-text', bg, 4.5)
      }
      for (const bg of ['background', 'card', 'muted']) test('control-border', bg, 3)
      for (const bg of ['background', 'card', 'popover', 'muted'])
        test('status-danger-text', bg, 4.5)
      for (const bg of ['sidebar', 'sidebar-primary', 'sidebar-accent']) test('sidebar-ring', bg, 3)
      test('primary-strong-foreground', 'primary-strong', 4.5)
      const action = document.createElement('button')
      sample.append(action)
      action.dataset.variant = 'solid'
      action.style.transition = 'none'
      for (const role of ['success', 'danger', 'info']) {
        action.className = 'moldy-action-pill moldy-status-' + role
        const style = getComputedStyle(action)
        sample.style.setProperty('--action-label', style.color)
        sample.style.setProperty('--action-' + role, style.backgroundColor)
        test('action-label', 'action-' + role, 4.5)
      }
      action.remove()
      for (const role of ['success', 'warn', 'danger', 'accent', 'info']) {
        test('status-' + role + '-text', 'status-' + role + '-bg', 4.5)
      }
    }
    return results
  })
  for (const result of results) {
    const { mode, foreground, background, ratio, limit } = result
    console.log(mode, foreground, background, ratio.toFixed(2), ratio < limit ? 'FAIL' : 'OK')
    if (ratio < limit) process.exitCode = 1
  }
} finally {
  await browser.close()
}
