import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { pathToFileURL } from 'node:url'
import { observeOfficeObjects, pickOfficeObject } from './office_collaboration_pick.mjs'
import { followOriginal } from './office_collaboration_versions.mjs'
import { withUser } from './office_live_probe.mjs'
import { chromium, enterOffice, expect } from './office_live_session.mjs'

const timing = { timeout: 60_000 }
const row = (page, target) => page.locator(
  `[data-office-collaboration-kind="${target.kind}"][data-office-collaboration-id="${target.id}"]`,
)
const meshCount = (page, target) => page.evaluate(selection => window.officeObjectCount(selection), target)

/** The caller supplies the specific consumer grant of a disposable, completed handoff. */
export async function run({ browser, base, fixture, output, consumerGrantId }) {
  const { roomId, handoff, publicFileVersions } = fixture.versions
  const targetAgent = handoff.toAgentId
  const room = '/api/rooms/' + roomId
  const grantPath = '/api/resources/agent/' + targetAgent + '/grants'
  const handoffObject = { kind: 'handoff', id: handoff.successorAssignmentId }
  const published = { kind: 'published', id: `result:${handoff.resultId}:${handoff.version}` }
  const session = { ...fixture, app_url: base }
  assert.ok(consumerGrantId, 'A dedicated successor consumer grant is required')
  assert.notEqual(handoff.expectedAssignmentId, handoff.successorAssignmentId)
  assert.equal(handoff.pinnedInputFileVersionId, publicFileVersions.earlierVersionId)
  assert.notEqual(publicFileVersions.earlierVersionId, publicFileVersions.laterVersionId)
  await mkdir(output, { recursive: true })
  return withUser(browser, session, 'manager', manager => withUser(browser, session, 'requester', async viewer => {
    const { page } = viewer
    const grants = await manager.api('GET', grantPath)
    assert.equal(grants.status(), 200)
    const grant = (await grants.json()).items.find(item => item.grant_id === consumerGrantId)
    assert.equal(grant?.principal.type, 'user')
    assert.equal(grant.principal.id, fixture.accounts.requester.id)
    assert.equal(grant.level, 'consumer')
    const authors = async () => {
      const response = await viewer.api('GET', room + '/authors')
      if ([429, 503].includes(response.status())) return null
      assert.equal(response.status(), 200)
      return (await response.json()).participants.some(author =>
        author.id === targetAgent && author.canRequest === true)
    }
    await expect.poll(authors, timing).toBe(true)

    await observeOfficeObjects(page)
    await enterOffice(page, roomId, base)
    const listLink = page.getByRole('link', { name: '명단만 보기', exact: true })
    await expect(listLink).toBeVisible(timing)
    const url = new URL(await listLink.getAttribute('href'), base)
    assert.equal(url.pathname, '/office/rooms/' + roomId)
    assert.equal(url.searchParams.get('view'), 'list')
    const list = await viewer.context.newPage()
    await list.goto(url.href, { waitUntil: 'domcontentloaded' })
    await expect(list.locator('canvas')).toHaveCount(0)
    for (const surface of [page, list]) {
      await surface.bringToFront()
      await expect(row(surface, handoffObject)).toBeVisible(timing)
      await expect(row(surface, published)).toBeAttached(timing)
    }
    await page.bringToFront()
    await page.getByRole('button', { name: '서가 보기', exact: true }).click()
    await expect.poll(() => meshCount(page, handoffObject), timing).toBeGreaterThan(0)
    const pointer = await pickOfficeObject(page, handoffObject, () =>
      expect(row(page, handoffObject)).toHaveAttribute('aria-expanded', 'true', { timeout: 350 })
        .then(() => true, () => false))
    await expect(page.locator('[data-office-collaboration-open]')).toHaveText('인계한 결과 열기', timing)
    const before = await meshCount(page, handoffObject)

    const revoked = await manager.api('DELETE', '/api/grants/' + consumerGrantId)
    assert.equal(revoked.status(), 204)
    console.log('Revoked the completed successor’s consumer grant after selecting its envelope')
    await expect.poll(authors, timing).toBe(false)
    for (const surface of [page, list]) {
      await surface.bringToFront()
      await expect(row(surface, handoffObject)).toHaveCount(0, timing)
      await expect(row(surface, published)).toBeVisible(timing)
      await expect(surface.getByRole('button', { name: '인계한 결과 열기', exact: true })).toHaveCount(0)
    }
    await page.bringToFront()
    await expect(row(page, published)).toBeVisible(timing)
    await expect.poll(() => meshCount(page, handoffObject), timing).toBe(0)
    await page.screenshot({ path: path.join(output, 'after-agent-revocation-shelf.png') })
    await list.bringToFront()
    await row(list, published).click()
    await expect(list.locator('[data-office-collaboration-open]')).toHaveText('결과 버전 열기', timing)
    const source = await followOriginal(list, roomId, handoff, output, 'after-agent-revocation')
    const receipt = {
      roomId, successorAssignmentId: handoff.successorAssignmentId, revokedAgentId: targetAgent,
      revokeStatus: revoked.status(), canRequest: [true, false],
      handoffMeshes: [before, 0], listRows: [1, 0], pointer, predecessor: source,
      pinnedInputFileVersionId: handoff.pinnedInputFileVersionId,
    }
    await writeFile(path.join(output, 'office-handoff-access.json'), JSON.stringify(receipt, null, 2))
    return receipt
  }))
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [file, base, output] = process.argv.slice(2)
  assert.ok(file && base && output, 'Usage: node office_collaboration_handoff_access.mjs <private fixture> <gateway> <output>')
  assert.equal(new URL(base).hostname, '127.0.0.1')
  const source = JSON.parse(await readFile(file, 'utf8'))
  const fixture = { ...source, versions: source.versions ?? source.version }
  assert.equal(fixture.room_id, fixture.versions.roomId)
  assert.equal(fixture.recipient, fixture.versions.handoff.toAgentId)
  const browser = await chromium.launch({
    channel: 'chromium', args: process.platform === 'darwin' ? ['--use-gl=angle', '--use-angle=metal'] : [],
  })
  try {
    await run({ browser, base, fixture, output, consumerGrantId: fixture.recipient_agent_grant_id })
  } finally { await browser.close() }
}
