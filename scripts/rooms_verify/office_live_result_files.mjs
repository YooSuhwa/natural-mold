import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { observeOfficeObjects, pickOfficeObject } from './office_collaboration_pick.mjs'
import { verifyOpenedRoomFile } from './office_file_original.mjs'
import { enterOffice, expect, loginOfficeContext } from './office_live_session.mjs'

const timing = { timeout: 45_000 }

function expectedVersions(versions) {
  const { earlierVersionId, laterVersionId, laterVersion } = versions.publicFileVersions
  assert.equal(laterVersion, 2)
  assert.notEqual(earlierVersionId, laterVersionId)
  assert.notEqual(versions.results[0].sha256, versions.results[1].sha256)
  return [
    { id: earlierVersionId, number: 1, sha256: versions.results[0].sha256 },
    { id: laterVersionId, number: 2, sha256: versions.results[1].sha256 },
  ]
}

async function openPublishedVersion(context, fixture, version, mode, output) {
  const roomId = fixture.rooms.version
  const page = await context.newPage()
  const object = { kind: 'published', id: 'file:' + version.id }
  const isOriginal = url => url.origin === fixture.app_url &&
    url.pathname === '/projects/' + roomId &&
    url.searchParams.getAll('panel').length === 1 && url.searchParams.get('panel') === object.id
  const row = page.locator(`[data-office-collaboration-kind="published"][data-office-collaboration-id="${object.id}"]`)
  let pointer
  const failedReads = new Set()
  page.on('response', response => {
    const path = new URL(response.url()).pathname
    if (response.status() >= 400 && path.startsWith('/api/rooms/' + roomId)) {
      failedReads.add(response.status() + ' ' + path)
    }
  })
  try {
    if (mode === 'scene') await observeOfficeObjects(page)
    await enterOffice(page, roomId)
    if (mode === 'text') {
      await page.getByRole('link', { name: '명단만 보기', exact: true }).click()
      await expect(page).toHaveURL(url => url.searchParams.get('view') === 'list', timing)
      await expect(page.locator('.real-room-canvas canvas')).toHaveCount(0)
      await expect(row).toContainText('버전 ' + version.number, timing)
      await row.click()
    } else {
      await expect(page.locator('.real-room-canvas canvas')).toBeVisible(timing)
      await page.getByRole('button', { name: '서가 보기', exact: true }).click()
      pointer = await pickOfficeObject(page, object, () =>
        expect(row).toHaveAttribute('aria-expanded', 'true', { timeout: 300 }).then(() => true, () => false))
    }
    const original = page.locator('[data-office-collaboration-open]')
    await expect(original).toBeVisible(timing)
    await expect(original).toHaveAccessibleName('파일 버전 열기', timing)
    await expect(page.locator('.office-collaboration-panel')).toContainText('버전 ' + version.number, timing)
    const shelfLabel = await row.innerText()
    if (mode === 'scene' && version.number === 1) {
      await page.screenshot({ path: join(output, 'office-file-shelf-detail.png') })
    }
    await original.click()
    await expect(page).toHaveURL(isOriginal, timing)
    const href = new URL(page.url())
    const originalFile = await verifyOpenedRoomFile(page, {
      roomId, version, origin: fixture.app_url, output,
      captureName: mode === 'scene' && version.number === 1 ? 'office-file-original-v1' : undefined,
    })
    assert.ok(shelfLabel.includes(originalFile.bytes.toLocaleString('ko-KR') + '바이트'), 'Shelf size must describe the original bytes')
    return { start: mode, pointer, shelfLabel, sourceHref: href.pathname + href.search, ...originalFile }
  } catch (error) {
    const detail = [...failedReads].join(', ')
    throw new Error(`Could not open public file v${version.number} from the ${mode} view at ${new URL(page.url()).pathname}. Failed room reads: ${detail || 'none'}`, { cause: error })
  } finally {
    await page.close()
  }
}

async function checkOutsideRoom(browser, fixture, sourceHref) {
  const context = await loginOfficeContext(browser, fixture, 'outsider')
  const base = '/api/rooms/' + fixture.rooms.version
  try {
    const page = await context.newPage()
    async function openUnavailable(path) {
      const denied = page.waitForResponse(response => {
        const pathname = new URL(response.url()).pathname
        return (pathname === base || pathname.startsWith(base + '/')) && response.status() === 404
      }, timing)
      await Promise.all([denied, page.goto(path)])
      await expect(page.locator('[data-moldy-preview-version-id], [data-office-collaboration-open]')).toHaveCount(0)
    }
    await openUnavailable('/office/rooms/' + fixture.rooms.version + '?view=list')
    await openUnavailable(sourceHref)
    return { office: 404, savedOriginal: 404, previewOpened: false }
  } finally {
    await context.close()
  }
}

export async function run({ fixture, base, output, browser }) {
  const authorized = { ...fixture, app_url: new URL(base).origin }
  const versions = expectedVersions(fixture.versions)
  const checked = {}
  await mkdir(output, { recursive: true })
  for (const [role, mode] of [['requester', 'scene'], ['manager', 'text']]) {
    const context = await loginOfficeContext(browser, authorized, role)
    try {
      checked[role] = []
      for (const version of versions) {
        checked[role].push(await openPublishedVersion(context, authorized, version, mode, output))
      }
    } finally {
      await context.close()
    }
  }
  checked.outsider = await checkOutsideRoom(browser, authorized, checked.requester[0].sourceHref)
  return checked
}
