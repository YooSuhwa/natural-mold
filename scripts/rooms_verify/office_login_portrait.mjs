import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, expect } from './office_live_session.mjs'

const [origin, fixtureFile, output] = process.argv.slice(2)
assert.ok(origin && fixtureFile && output, 'Usage: office_login_portrait.mjs GATEWAY PRIVATE_FIXTURE OUTPUT')
const fixture = JSON.parse(await readFile(fixtureFile, 'utf8'))
const account = fixture.accounts.manager
const roomId = fixture.room_id ?? fixture.rooms?.approval
assert.ok(roomId && account?.email && account?.password, 'Expected a seeded room and manager account')
const target = '/office/rooms/' + roomId + '?view=list'
const loginPath = '/login?callbackUrl=' + encodeURIComponent(target)
const demoAddress = 'moldy-portrait-fixture@example.com'
const dummyPassword = 'sample'
await mkdir(output, { recursive: true })
const browser = await chromium.launch({ channel: 'chrome' })
const results = {}

async function runSession(options, run) {
  const context = await browser.newContext({
    baseURL: origin, viewport: { width: 1440, height: 900 }, locale: 'ko-KR',
    reducedMotion: 'reduce',
    ...options,
  })
  try {
    await context.addInitScript(() => {
      const getContext = HTMLCanvasElement.prototype.getContext
      window.loginWebGLCalls = 0
      HTMLCanvasElement.prototype.getContext = function (type, ...args) {
        if (type.includes('webgl')) window.loginWebGLCalls++
        return getContext.call(this, type, ...args)
      }
    })
    const page = await context.newPage()
    const officeAssets = []
    const poseImages = new Map()
    page.on('request', req => {
      const path = new URL(req.url()).pathname
      if (/^\/office\/assets\/|\.(?:glb|gltf|ktx2)$/i.test(path)) officeAssets.push(path)
    })
    page.on('response', res => {
      const path = new URL(res.url()).pathname
      if (path.startsWith('/moldy-login/')) poseImages.set(path, res.status())
    })
    const email = page.locator('#login-email'), password = page.locator('#login-password')
    const portrait = page.locator('[data-office-sprout]')
    const reveal = password.locator('..').locator('button[aria-pressed]')
    const form = email.locator('xpath=ancestor::form')
    const checkLoginResources = async () => {
      assert.equal(await page.evaluate(() => window.loginWebGLCalls), 0, 'Reduced-motion login created a WebGL context')
      assert.equal(officeAssets.length, 0, 'Login requested Office scene assets')
      if (new URL(page.url()).pathname !== '/login') return
      await expect(page.locator('.auth-login-renderer iframe')).toHaveCount(0)
      const mascot = await page.locator('.auth-login-renderer').boundingBox()
      const card = await page.locator('.auth-card').boundingBox()
      assert.ok(mascot && card && mascot.y < card.y)
      assert.ok(Math.abs(mascot.x + mascot.width / 2 - card.x - card.width / 2) < 1,
        'The mascot must be centered above the sign-in card')
      assert.ok(mascot.width >= card.width / 2, 'The mascot should span at least half the card on these viewports')
    }
    const shown = () => portrait.getAttribute('data-image')
    const checkPoseImages = async () => {
      await expect.poll(() => poseImages.size).toBe(13)
      assert.ok([...poseImages.values()].every(status => status === 200 || status === 304), 'Every pose image must load: ' + JSON.stringify([...poseImages]))
      const visible = await portrait.locator('img[data-shown]').evaluateAll(images =>
        images.map(image => [image.getAttribute('src'), image.complete && image.naturalWidth]))
      assert.equal(visible.length, 1, 'Exactly one pose image is shown')
      assert.equal(visible[0][1], 584)
      assert.equal(visible[0][0], '/moldy-login/' + await shown() + '.webp')
    }
    await run({ page, email, password, portrait, reveal, form, checkLoginResources, shown, checkPoseImages, poseImages })
  } finally {
    await context.close()
  }
}

async function capture(page, filename) {
  await page.screenshot({ path: join(output, filename + '.png'), animations: 'disabled' })
}

try {
  await runSession({}, async ({ page, email, portrait, checkLoginResources, shown, checkPoseImages, poseImages }) => {
    for (const path of ['/login', '/login?callbackUrl=%2Fprojects', '/login?callbackUrl=https%3A%2F%2Fexample.invalid%2Foffice%2F', '/login?callbackUrl=%2Foffice%2F..%2Fprojects']) {
      poseImages.clear()
      await page.goto(path)
      await expect(portrait).toBeVisible()
      await expect(email).toBeFocused()
      await expect.poll(shown).toMatch(/^look-/)
      await checkPoseImages()
      if (path === '/login') await capture(page, 'ordinary-login')
      await checkLoginResources()
    }
    for (const path of ['/register?callbackUrl=%2Foffice%2F', '/forgot-password']) {
      await page.goto(path)
      const mascot = page.locator('.auth-mascot img')
      await expect(mascot).toBeVisible()
      assert.match(await mascot.getAttribute('src'), /moldy-login%2Fidle\.webp|\/moldy-login\/idle\.webp/)
      assert.ok(await mascot.evaluate(image => image.complete && image.naturalWidth > 0), path + ' mascot image did not load')
      await expect(portrait).toHaveCount(0)
      await capture(page, path.slice(1).split('?')[0])
      await checkLoginResources()
    }
    results.ordinaryAndOtherDestinations = true
    results.poseImagesLoad = true
  })
  await runSession({}, async ({ page, email, password, reveal, form, portrait, checkLoginResources, shown, checkPoseImages }) => {
    await page.goto(loginPath)
    await expect(portrait).toBeVisible()
    await email.focus()
    await expect(portrait).toHaveAttribute('data-pose', 'email')
    const gaze = () => portrait.evaluate(el => [
      Number(el.getAttribute('data-gaze-x') ?? NaN), Number(el.getAttribute('data-gaze-y') ?? NaN),
    ])
    const initialGaze = await gaze()
    assert.ok(initialGaze.every(n => Number.isFinite(n) && Math.abs(n) <= 1), 'Expected normalized email gaze')
    await expect.poll(shown).toMatch(/^look-left-/)
    await email.press('a')
    await expect.poll(shown).toBe('typing')
    await expect.poll(shown, { timeout: 2000 }).toMatch(/^look-/)
    await email.fill(demoAddress)
    await expect.poll(gaze).not.toEqual(initialGaze)
    const endX = (await gaze())[0]
    await email.press('Home')
    await expect.poll(async () => (await gaze())[0]).toBeLessThan(endX)
    const homeX = (await gaze())[0]
    await expect.poll(shown).toMatch(/^look-left-/)
    await email.press('ArrowRight')
    await expect.poll(async () => (await gaze())[0]).toBeGreaterThan(homeX)
    await email.press('ArrowLeft')
    await expect.poll(async () => (await gaze())[0]).toBe(homeX)
    await email.press('End')
    await expect.poll(async () => (await gaze())[0]).toBe(endX)
    await expect.poll(shown).toMatch(/^look-right-/)
    await checkPoseImages()
    await capture(page, 'email')
    await password.focus()
    await expect(portrait).toHaveAttribute('data-pose', 'covered')
    await expect(reveal).toHaveAccessibleName('비밀번호 표시')
    await expect.poll(shown).toBe('covered')
    await capture(page, 'covered')
    await reveal.click()
    await expect(portrait).toHaveAttribute('data-pose', 'revealed')
    await expect.poll(shown).toBe('revealed')
    await capture(page, 'revealed')
    await reveal.click()
    await expect(password).toBeFocused()
    await password.press('Enter')
    await expect(password).toBeFocused()
    await expect(password).toHaveAttribute('aria-invalid', 'true')
    await expect(portrait).toHaveAttribute('data-pose', 'covered')
    await expect.poll(shown).toBe('covered')
    const covered = await portrait.evaluate(el => el.outerHTML)
    await password.fill(dummyPassword)
    await expect.poll(() => portrait.evaluate(el => el.outerHTML)).toBe(covered)
    await password.press('Tab')
    await expect(reveal).toBeFocused()
    await reveal.press('Space')
    await expect(password).toHaveAttribute('type', 'text')
    await expect(portrait).toHaveAttribute('data-pose', 'revealed')
    await expect(reveal).toHaveAccessibleName('비밀번호 숨김')
    await expect.poll(shown).toBe('revealed')
    assert.ok(!(await portrait.evaluate(el => el.outerHTML)).includes(dummyPassword))
    await checkPoseImages()
    await reveal.focus()
    await reveal.press('Enter')
    await expect(password).toHaveAttribute('type', 'password')
    await expect(portrait).toHaveAttribute('data-pose', 'covered')
    await reveal.press('Tab')
    await expect(portrait).toHaveAttribute('data-pose', 'idle')
    await expect.poll(shown).toBe('idle')
    await password.fill(dummyPassword)
    const rejected = page.waitForResponse(r => new URL(r.url()).pathname === '/api/auth/login' && r.request().method() === 'POST')
    await form.locator('button[type=submit]').click()
    assert.equal((await rejected).status(), 401)
    await expect(page).toHaveURL(new URL(loginPath, origin).href)
    await expect(email).toHaveValue(demoAddress)
    assert.ok(await password.evaluate(el => el.value.length > 0), 'Login failure cleared form')
    await checkLoginResources()
    await email.fill(account.email)
    await password.fill(account.password)
    await Promise.all([
      page.waitForURL(new URL(target, origin).href),
      form.locator('button[type=submit]').click(),
    ])
    await expect(page.locator('.real-office')).toBeVisible()
    assert.equal((await page.request.get('/api/rooms/' + roomId)).status(), 200)
    results.roomReturn = true
    results.keyboardRevealAndGaze = true
    results.passwordValueNeverInPortrait = true
    results.typingImageReturnsToGaze = true
    results.authenticationFailurePreservesForm = true
  })
  await runSession({ locale: 'en-US' }, async ({ page, email, portrait, password, reveal, checkLoginResources }) => {
    await page.context().addCookies([{ name: 'moldy_locale', value: 'en', url: origin }])
    await page.goto(loginPath)
    await email.fill(demoAddress)
    await password.focus()
    await expect(portrait).toHaveAttribute('data-pose', 'covered')
    await expect(reveal).toHaveAccessibleName('Show password')
    await reveal.click()
    await expect(reveal).toHaveAccessibleName('Hide password')
    await expect(portrait).toHaveAttribute('data-pose', 'revealed')
    await capture(page, 'english-revealed')
    await checkLoginResources()
    results.localizedKoreanEnglishLabels = true
  })
  await runSession({
    viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, reducedMotion: 'reduce',
  }, async ({ page, email, portrait, password, reveal, checkLoginResources }) => {
    await page.goto(loginPath)
    await email.focus()
    await expect(portrait).toBeInViewport()
    await expect(portrait).toHaveAttribute('data-pose', 'email')
    await email.fill(demoAddress)
    await password.tap()
    await expect(portrait).toHaveAttribute('data-pose', 'covered')
    await reveal.tap()
    await expect(portrait).toHaveAttribute('data-pose', 'revealed')
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    const running = await portrait.evaluate(el => el.getAnimations({ subtree: true }).some(a => a.playState === 'running'))
    assert.equal(running, false, 'Reduced motion portrait must settle immediately')
    await capture(page, 'narrow-reduced')
    await checkLoginResources()
    results.touchReducedMotion = true
  })
  results.noOfficeAssetsOrWebGLOnLogin = true
  await writeFile(join(output, 'login-portrait.json'), JSON.stringify(results, null, 2) + '\n')
  console.log(JSON.stringify(results))
} catch (error) {
  const safe = String(error?.stack ?? error)
    .replaceAll(account.email, '[fixture email]').replaceAll(account.password, '[fixture password]')
  process.stderr.write(safe + '\n')
  process.exitCode = 1
} finally {
  await browser.close()
}
