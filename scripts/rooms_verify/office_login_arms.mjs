import assert from 'node:assert/strict'
import { chromium, expect } from './office_live_session.mjs'

function traceLoginArms() {
  window.armFrames = []
  window.__moldyLoginProbe = (moldy) => {
    const vector = () => moldy.root.position.clone()
    const arms = []
    moldy.root.traverse((node) => {
      if (node.isMesh && node.material?.userData?.palm) arms.push(node)
    })
    const rings = (arm) => {
      const points = arm.geometry.getAttribute('position')
      const sides = 16
      const rows = (points.count - 2) / sides
      const centers = []
      for (let row = 0; row < rows; row++) {
        const center = vector().set(0, 0, 0)
        for (let j = 0; j < sides; j++) center.add(vector().fromBufferAttribute(points, 1 + row * sides + j))
        centers.push(center.divideScalar(sides))
      }
      return centers
    }
    const eye = (side) => moldy.bodyPoint(vector().set(side * 0.12, 0.65, 0.485))
    const sample = () => {
      const draw = {}
      for (const [index, side] of ['L', 'R'].entries()) {
        const arm = arms[index]
        const centers = rings(arm)
        let length = 0
        for (let i = 1; i < centers.length; i++) length += centers[i].distanceTo(centers[i - 1])
        draw['shoulder' + side] = vector().setFromMatrixPosition(arm.matrix).toArray()
        draw['length' + side] = length
        draw['reach' + side] = vector().fromBufferAttribute(arm.geometry.getAttribute('position'), centers.length * 16 + 1).length()
        draw['rows' + side] = centers.length
        draw['gap' + side] = moldy.handPoint(index ? 'right' : 'left', vector()).distanceTo(eye(index ? 1 : -1))
      }
      window.armFrames.push(draw)
      requestAnimationFrame(sample)
    }
    requestAnimationFrame(sample)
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
      if (type === 'webgl2' && this.classList.contains('auth-login-renderer-canvas')) {
        document.documentElement.dataset.loginCaveat ??= String(options?.failIfMajorPerformanceCaveat)
        return null
      }
      return getContext.call(this, type, options)
    }
  })
  await fallback.goto('/login')
  await expect(fallback.locator('html')).toHaveAttribute('data-login-caveat', 'true')
  await expect(fallback.locator('.auth-login-renderer canvas')).toHaveCount(0)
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
    await expect(page.locator('.auth-login-renderer iframe')).toHaveCount(0)
    const toggle = page.locator('[data-login-password-toggle]')
    const password = page.locator('#login-password')
    const waitForEyes = (revealed) => page.waitForFunction(peek => {
      const draw = window.armFrames.at(-1)
      if (!draw) return false
      return draw.gapL < 0.03 && (peek ? draw.gapR > 0.2 : draw.gapR < 0.03)
    }, revealed, { timeout: 6000 })
    await page.locator('#login-email').fill('test@example.invalid')
    await password.fill('sample')
    await waitForEyes(false)
    await toggle.click()
    await waitForEyes(true)
    await toggle.click()
    await waitForEyes(false)
    const draws = await page.evaluate(() => window.armFrames)
    assert.ok(draws.length > 30, 'Too few login frames ' + draws.length)
    for (const draw of draws) {
      for (const side of ['L', 'R']) {
        const moved = Math.hypot(...draw['shoulder' + side].map((v, i) => v - draws[0]['shoulder' + side][i]))
        assert.ok(moved < 1e-9, 'Login shoulder moved ' + moved)
        const fitted = Math.min(0.70, Math.max(0.26, 1.1 * draw['reach' + side] + 0.03))
        const between = fitted * (draw['rows' + side] - 1) / (draw['rows' + side] + 1)
        assert.ok(Math.abs(draw['length' + side] - between) < 0.004,
          'Login arm length ' + draw['length' + side] + ' does not fit a reach of ' + draw['reach' + side])
      }
    }
    console.log(mobile ? 'office' : 'ordinary', draws.length, 'draws verified')
    await page.close()
  }
} finally {
  await browser.close()
}
