import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { join } from 'node:path'
import { buffer } from 'node:stream/consumers'
import { expect } from './office_live_session.mjs'

const timing = { timeout: 45_000 }

// The caller follows the result link. Inspect the original Rooms preview without
// navigating again, so an incorrect Office link cannot be masked by this check.
export async function verifyOpenedRoomFile(page, { roomId, version, origin, output, captureName }) {
  const number = version.number ?? version.version
  assert.ok(Number.isSafeInteger(number) && number > 0)
  assert.match(version.sha256, /^[a-f0-9]{64}$/)
  const destination = new URL('/projects/' + roomId, origin)
  const panel = 'file:' + version.id
  await page.waitForURL(url =>
    url.origin === destination.origin && url.pathname === destination.pathname &&
    url.searchParams.get('panel') === panel, timing)

  const dialog = page.getByRole('dialog', { name: '미리보기', exact: true })
  const preview = dialog.locator('[data-moldy-preview-version-id]')
  await expect(preview).toBeVisible(timing)
  await expect(preview).toHaveAttribute('data-moldy-preview-version-id', version.id, timing)
  const text = await preview.textContent()
  if (version.text !== undefined) assert.equal(text, version.text, 'Original file preview text')
  if (captureName) {
    const filename = captureName.endsWith('.png') ? captureName : captureName + '.png'
    await dialog.screenshot({ path: join(output, filename), animations: 'disabled' })
  }

  const path = '/api/rooms/' + roomId + '/files/' + version.id + '/download'
  const [response, download] = await Promise.all([
    page.waitForResponse(reply => {
      const url = new URL(reply.url())
      return url.origin === destination.origin && url.pathname === path &&
        reply.request().method() === 'GET'
    }, timing),
    page.waitForEvent('download', timing),
    dialog.getByRole('button', { name: '다운로드', exact: true }).click(),
  ])
  assert.equal(response.status(), 200, 'Original version download')
  const filename = download.suggestedFilename()
  if (version.name !== undefined) assert.equal(filename, version.name, 'Original filename')
  await expect(dialog).toHaveAccessibleDescription(filename + ' · 버전 ' + number, timing)
  const stream = await download.createReadStream()
  assert.ok(stream, 'The browser must deliver a file')
  const bytes = await buffer(stream)
  const sha256 = createHash('sha256').update(bytes).digest('hex')
  assert.equal(sha256, version.sha256, 'Bytes delivered to the browser for this version')
  const downloadedText = new TextDecoder('utf-8', { fatal: true }).decode(bytes)
  assert.equal(downloadedText, text, 'Visible preview must match the downloaded text')
  return { versionId: version.id, number, filename, bytes: bytes.length, sha256 }
}
