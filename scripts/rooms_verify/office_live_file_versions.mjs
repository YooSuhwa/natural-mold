import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { pathToFileURL } from 'node:url'
import { chromium, expect, loginOfficeContext } from './office_live_session.mjs'
import { verifyOpenedRoomFile } from './office_file_original.mjs'

const timing = { timeout: 45_000 }

function originalPath(roomId, versionId) {
  return '/projects/' + roomId + '?' + new URLSearchParams({ panel: 'file:' + versionId })
}

function watchFileRequests(page, roomId) {
  const prefix = '/api/rooms/' + roomId + '/files/'
  const calls = { content: [], changes: [] }
  page.on('request', (request) => {
    const { pathname } = new URL(request.url())
    if (!pathname.startsWith(prefix) && pathname !== prefix.slice(0, -1)) return
    if (request.method() !== 'GET') calls.changes.push([request.method(), pathname])
    if (pathname.endsWith('/preview') || pathname.endsWith('/download'))
      calls.content.push(pathname.slice(prefix.length))
  })
  return calls
}

async function withFileReader(browser, fixture, role, visit) {
  const context = await loginOfficeContext(browser, fixture, role, { reducedMotion: 'reduce' })
  const page = await context.newPage()
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  try {
    const onboarding = page.getByRole('dialog', { name: 'Moldy에 오신 것을 환영합니다' })
    await page.addLocatorHandler(onboarding, () =>
      onboarding.getByRole('button', { name: '나중에', exact: true }).click(),
    )
    return await visit({ page, context, calls: watchFileRequests(page, fixture.room_id) })
  } catch (error) {
    console.error(
      'Room file check failed',
      role,
      new URL(page.url()).pathname,
      await page
        .evaluate(() => ({
          ready: document.readyState,
          visibility: document.visibilityState,
          focus: document.hasFocus(),
          rootChildren: document.querySelector('#root')?.childElementCount,
          covered: document.querySelector('.office-scope')?.hidden,
          overlay: !!document.querySelector('vite-error-overlay'),
        }))
        .catch(() => null),
      errors,
    )
    throw error
  } finally {
    await context.close()
  }
}

async function openPublic(browser, fixture, output, key, role) {
  const version = fixture.versions[key]
  const office = '/office/rooms/' + fixture.room_id + '?view=list'
  return withFileReader(browser, fixture, role, async ({ page, calls }) => {
    await page.goto(office)
    await expect(page.getByRole('link', { name: '룸 바꾸기', exact: true })).toBeVisible(timing)
    await page.goto(originalPath(fixture.room_id, version.id))
    const result = await verifyOpenedRoomFile(page, {
      origin: new URL(fixture.app_url).origin,
      roomId: fixture.room_id,
      version: { ...version, number: version.version },
      output,
      captureName: 'office-original-' + key,
    })
    await expect(page.locator('[data-moldy-preview-version-id="' + version.id + '"]')).toHaveText(
      version.text,
      { useInnerText: false },
    )
    assert.ok(calls.content.includes(version.id + '/preview'))
    assert.ok(calls.content.includes(version.id + '/download'))
    assert.ok(
      calls.content.every((pathname) =>
        [version.id + '/preview', version.id + '/download'].includes(pathname),
      ),
      'The original must fetch only the selected version',
    )
    const dialog = page.getByRole('dialog', { name: '미리보기', exact: true })
    await dialog.getByRole('button', { name: '닫기', exact: true }).click()
    await expect(dialog).toHaveCount(0)
    await expect(page).toHaveURL(
      new URL('/projects/' + fixture.room_id, fixture.app_url).href,
      timing,
    )
    await page.goBack()
    await expect(page).toHaveURL(new URL(office, fixture.app_url).href, timing)
    await expect(page.getByRole('link', { name: '룸 바꾸기', exact: true })).toBeVisible(timing)
    assert.deepEqual(calls.changes, [])
    return { ...result, role, version: version.version, closedToRoom: true, backToOffice: true }
  })
}

async function openUnavailable(page, fixture, key, id, calls) {
  calls.content.length = 0
  await page.goto(originalPath(fixture.room_id, id))
  const dialog = page.getByRole('dialog', { name: '미리보기', exact: true })
  await expect(dialog.getByText('파일을 열 수 없습니다.', { exact: true })).toBeVisible(timing)
  await expect(dialog.locator('[data-moldy-preview-version-id]')).toHaveCount(0)
  await expect(dialog.getByRole('button', { name: '다운로드', exact: true })).toHaveCount(0)
  const version = fixture.versions[key]
  if (version) {
    await expect(dialog.getByText(version.name, { exact: true })).toHaveCount(0)
    await expect(dialog.getByText(version.text.trim(), { exact: true })).toHaveCount(0)
  }
  assert.deepEqual(
    calls.content,
    [],
    'Unavailable links must not fall back to another version or a private candidate',
  )
}

async function deniedLinks(browser, fixture, output) {
  const { v1, candidate, revoked } = fixture.versions
  const base = '/api/rooms/' + fixture.room_id + '/files/'
  await withFileReader(browser, fixture, 'requester', async ({ context, page, calls }) => {
    const allowed = await context.request.get(base + 'candidates/' + candidate.id + '/preview')
    assert.equal(allowed.status(), 200, 'The requester owns a real unpublished candidate')
    await openUnavailable(page, fixture, 'candidate', candidate.id, calls)
    assert.deepEqual(calls.changes, [])
  })
  await withFileReader(browser, fixture, 'observer', async ({ context, page, calls }) => {
    const privatePreview = await context.request.get(
      base + 'candidates/' + candidate.id + '/preview',
    )
    assert.equal(privatePreview.status(), 404)
    const missing = randomUUID()
    for (const [key, id] of [
      ['candidate', candidate.id],
      ['revoked', revoked.id],
      ['absent', missing],
    ]) {
      const res = await context.request.get(base + id + '/preview')
      assert.equal(res.status(), 404)
      await openUnavailable(page, fixture, key, id, calls)
    }
    await openUnavailable(page, fixture, 'malformed', 'not-a-version-id', calls)
    await page.screenshot({ path: path.join(output, 'office-original-unavailable.png') })
    assert.deepEqual(calls.changes, [])
  })
  await withFileReader(browser, fixture, 'outsider', async ({ context, page, calls }) => {
    const res = await context.request.get(base + v1.id + '/preview')
    assert.equal(res.status(), 404)
    await page.goto(originalPath(fixture.room_id, v1.id))
    await expect(page.getByText('룸을 열 수 없습니다', { exact: true })).toBeVisible(timing)
    assert.deepEqual(calls.content, [])
    assert.deepEqual(calls.changes, [])
    await expect(page.getByText(v1.text.trim(), { exact: true })).toHaveCount(0)
  })
  return {
    privateCandidatePublicLink: 'unavailable',
    requesterCandidateStatus: 200,
    observerCandidateStatus: 404,
    revoked: 404,
    missing: 404,
    malformed: 'unavailable',
    outsider: 404,
    visibleFallbackFiles: 0,
    fileMutations: 0,
  }
}

export async function runOfficeLiveFileVersions(browser, fixture, output) {
  await mkdir(output, { recursive: true })
  const { v1, v2 } = fixture.versions
  assert.equal(v1.file_id, v2.file_id)
  assert.notEqual(v1.id, v2.id)
  assert.notEqual(v1.sha256, v2.sha256)
  assert.deepEqual([v1.version, v2.version], [1, 2])
  return {
    v1: await openPublic(browser, fixture, output, 'v1', 'observer'),
    v2: await openPublic(browser, fixture, output, 'v2', 'requester'),
    denied: await deniedLinks(browser, fixture, output),
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  const [source, app_url, output] = process.argv.slice(2)
  if (!output)
    throw new Error(
      'Usage: node office_live_file_versions.mjs <private fixture> <gateway URL> <output>',
    )
  const fixture = JSON.parse(await readFile(source, 'utf8'))
  const browser = await chromium.launch()
  try {
    const result = await runOfficeLiveFileVersions(browser, { ...fixture, app_url }, output)
    await writeFile(
      path.join(output, 'office-live-file-versions.json'),
      JSON.stringify(result, null, 2),
    )
  } finally {
    await browser.close()
  }
}
