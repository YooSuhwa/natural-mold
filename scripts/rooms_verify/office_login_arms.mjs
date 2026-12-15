import assert from 'node:assert/strict'
import { chromium, expect } from './office_live_session.mjs'

function traceLoginArms() {
  const proto = WebGL2RenderingContext.prototype
  const locations = new WeakMap(), frame = {}
  window.armFrames = []
  for (const key of ['getUniformLocation', 'uniform3fv', 'uniform4fv', 'drawArrays']) {
    const original = proto[key]
    proto[key] = function (...args) {
      const result = original.apply(this, args)
      if (key === 'getUniformLocation' && result) locations.set(result, args[1])
      const name = locations.get(args[0])
      if (/^u(Shoulder|LoginArc|Palm)[LR]$/.test(name)) frame[name] = Array.from(args[1])
      if (key === 'drawArrays' && frame.uLoginArcL) window.armFrames.push({ ...frame })
      return result
    }
  }
}

const origin = process.argv[2]
assert.ok(origin, 'Usage: office_login_arms.mjs FRONTEND_ORIGIN')
const browser = await chromium.launch({ channel: 'chromium' })
try {
  const fallback = await browser.newPage({ baseURL: origin, reducedMotion: 'no-preference' })
  await fallback.route('**/api/**', route => route.fulfill({ status: 401, json: {} }))
  await fallback.addInitScript(() => {
    const getContext = HTMLCanvasElement.prototype.getContext
    HTMLCanvasElement.prototype.getContext = function (type, options) {
      if (type === 'webgl2' && location.pathname === '/moldy-login-renderer/index.html') {
        parent.document.body.dataset.loginCaveat = String(options?.failIfMajorPerformanceCaveat)
        return null
      }
      return getContext.call(this, type, options)
    }
  })
  await fallback.goto('/login')
  await expect(fallback.locator('body')).toHaveAttribute('data-login-caveat', 'true')
  await expect(fallback.locator('.auth-login-renderer iframe')).toHaveCount(0)
  await fallback.locator('#login-password').fill('sample')
  const portrait = fallback.locator('[data-office-sprout]')
  await expect(portrait).toBeVisible()
  await expect(portrait).toHaveAttribute('data-pose', 'covered')
  await fallback.locator('[data-login-password-toggle]').click()
  await expect(portrait).toHaveAttribute('data-pose', 'revealed')
  await fallback.close()
  console.log('performance fallback verified')

  for (const mobile of [false, true]) {
    const page = await browser.newPage({
      baseURL: origin,
      viewport: mobile ? { width: 390, height: 844 } : { width: 1320, height: 880 },
      reducedMotion: 'no-preference',
    })
    await page.addInitScript(traceLoginArms)
    await page.route('**/api/**', route => route.fulfill({ status: 401, json: {} }))
    await page.goto(mobile ? '/login?callbackUrl=%2Foffice%2F' : '/login')
    await page.locator('[data-renderer=webgl2]').waitFor()
    const frame = page.frames().find(f => f.url().includes('/moldy-login-renderer/'))
    assert.ok(frame)
    const toggle = page.locator('[data-login-password-toggle]')
    const password = page.locator('#login-password')
    const waitForEyes = (peek) => frame.waitForFunction(revealed => {
      const draw = window.armFrames.at(-1)
      if (!draw) return false
      return [['L', -0.196], ['R', 0.236]].every(([side, eye]) => {
        const [x, y, z] = draw['uPalm' + side]
        const gap = Math.hypot(x - eye, y - 0.584, z - 0.705)
        return side === 'R' && revealed ? gap > 0.30 : gap < 1e-4
      })
    }, peek, { timeout: 6000 })
    await page.locator('#login-email').fill('test@example.invalid')
    await password.fill('sample')
    await waitForEyes(false)
    await toggle.click()
    await waitForEyes(true)
    await toggle.click()
    await waitForEyes(false)
    const draws = await frame.evaluate(() => window.armFrames)
    for (const draw of draws) {
      for (const side of ['L', 'R']) {
        const shoulder = draw['uShoulder' + side]
        assert.deepEqual(shoulder, draws[0]['uShoulder' + side])
        const palm = draw['uPalm' + side]
        const chord = Math.hypot(...shoulder.map((v, i) => v - palm[i]))
        const [x, y, z, height] = draw['uLoginArc' + side]
        const length = 2 * Math.hypot(x, y, z) * Math.atan2(chord / 2, height)
        assert.ok(Math.abs(length - 0.765) < 1e-5, 'Unexpected login arm length ' + length)
      }
    }
    console.log(mobile ? 'office' : 'ordinary', draws.length, 'draws verified')
    await page.close()
  }
} finally {
  await browser.close()
}
