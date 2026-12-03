import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import path from 'node:path'
import { createInterface } from 'node:readline'

const requireFrontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = requireFrontend('@playwright/test')
const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
for (const origin of [state.api_url, state.app_url]) {
  assert.equal(new URL(origin).hostname, '127.0.0.1')
}
assert.notEqual(state.requester.id, state.reader.id)
const timing = { timeout: 45_000 }
const api = new URL(state.api_url)
const room = '/projects/' + state.room_id
const files = '/api/rooms/' + state.room_id + '/files'
const checks = {}
const versions = {}
const responses = {}
const browser = await chromium.launch()

function apiResponse(pathname, method = 'GET') {
  return (response) => {
    const url = new URL(response.url())
    return url.origin === api.origin && url.pathname === pathname && response.request().method() === method
  }
}

function row(page, id) {
  assert.match(id, /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i)
  return page.locator('[data-moldy-file-version-id="' + id + '"]')
}

function noStore(response) {
  assert.match(response.headers()['cache-control'] ?? '', /(?:^|,\s*)no-store(?:\s*,|$)/i)
}

async function login(account, role) {
  const context = await browser.newContext({
    baseURL: state.app_url, locale: 'ko-KR', viewport: { width: 1380, height: 900 },
  })
  const page = await context.newPage()
  page.on('response', (response) => {
    const url = new URL(response.url())
    if (url.origin !== api.origin || !url.pathname.startsWith('/api/rooms/' + state.room_id + '/')) return
    const endpoint = url.pathname.split('/').at(-1)
    if (!['ag-ui', 'snapshot', 'files', 'candidates', 'publish', 'preview', 'download'].includes(endpoint)) return
    const scope = url.pathname.includes('/assignments/') ? 'assignment' : 'room'
    const key = role + '/' + scope + '/' + endpoint + '/' + response.status()
    responses[key] = (responses[key] ?? 0) + 1
  })
  page.setDefaultTimeout(timing.timeout)
  const welcome = page.getByRole('dialog', { name: 'Moldy에 오신 것을 환영합니다', exact: true })
  await page.addLocatorHandler(welcome, () =>
    welcome.getByRole('button', { name: '나중에', exact: true }).click())
  await page.goto('/login')
  await page.getByLabel('이메일', { exact: true }).fill(account.email)
  await page.locator('#login-password').fill(account.password)
  const [response] = await Promise.all([
    page.waitForResponse(apiResponse('/api/auth/login', 'POST'), timing),
    page.waitForURL((url) => url.pathname === '/', timing),
    page.getByRole('button', { name: '로그인', exact: true }).click(),
  ])
  assert.equal(response.status(), 200)
  const { csrf_token, user } = await response.json()
  assert.equal(user.id, account.id)
  const selected = await context.request.post(new URL('/api/me/active-org', api).href, {
    data: { org_id: state.org_id }, headers: { 'X-CSRF-Token': csrf_token },
  })
  assert.equal(selected.status(), 200)
  assert.equal((await selected.json()).org_id, state.org_id)
  return { page, context }
}

async function readList(response) {
  assert.equal(response.status(), 200)
  noStore(response)
  return (await response.json()).items
}

async function openShelf({ page }) {
  await page.goto(room)
  const [response] = await Promise.all([
    page.waitForResponse(apiResponse(files), timing),
    page.getByRole('tab', { name: '파일', exact: true }).click(),
  ])
  return readList(response)
}

async function currentShelf({ context }) {
  return readList(await context.request.get(new URL(files, api).href))
}

async function privateDenied({ context }, candidate) {
  const response = await context.request.get(new URL(files + '/candidates/' + candidate.id + '/preview', api).href)
  assert.equal(response.status(), 404)
  assert.ok(!(await response.text()).includes(candidate.text.trim()))
}

async function preview({ page }, file, pathname) {
  const selected = row(page, file.id)
  await expect(selected).toBeVisible(timing)
  const [response] = await Promise.all([
    page.waitForResponse(apiResponse(pathname), timing),
    selected.getByRole('button', { name: '미리보기', exact: true }).click(),
  ])
  assert.equal(response.status(), 200)
  noStore(response)
  assert.equal(createHash('sha256').update(await response.body()).digest('hex'), file.sha256)
  const text = page.locator('[data-moldy-preview-version-id="' + file.id + '"]')
  await expect(text).toBeVisible(timing)
  assert.ok((await text.textContent()) === file.text, 'Displayed preview differs from the approved bytes')
  return text
}

async function privatePreview(requester, reader, message) {
  versions.v1 = message.v1
  const { page } = requester
  await page.goto(room)
  const action = page.locator('[data-room-assignment-id="' + message.assignment_id + '"]')
    .locator('button[data-room-action="open-assignment"]')
  await action.click()
  await preview(requester, versions.v1, files + '/candidates/' + versions.v1.id + '/preview')
  await expect(page.getByRole('button', { name: '이 버전 공개', exact: true })).toBeEnabled(timing)
  const items = await openShelf(reader)
  assert.ok(!items.some((file) => file.id === versions.v1.id || file.name === message.filename))
  await expect(row(reader.page, versions.v1.id)).toHaveCount(0)
  await expect(reader.page.getByText(versions.v1.text.trim(), { exact: true })).toHaveCount(0)
  await privateDenied(reader, versions.v1)
  return { requesterPreview: 'v1', cache: 'no-store', readerPrivateStatus: 404 }
}

async function clickPublication({ page }, status) {
  const button = page.getByRole('button', { name: '이 버전 공개', exact: true })
  await expect(button).toBeEnabled(timing)
  const pathname = files + '/candidates/' + versions.v1.id + '/publish'
  const [response] = await Promise.all([
    page.waitForResponse(apiResponse(pathname, 'POST'), timing),
    button.click(),
  ])
  assert.equal(response.status(), status)
  const body = response.request().postDataJSON()
  assert.match(body.client_request_id, /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i)
  assert.deepEqual(body, { client_request_id: body.client_request_id, sha256: versions.v1.sha256 })
  return { response, requestId: body.client_request_id }
}

async function unpublished(requester, reader, message) {
  versions.v2 = message.v2
  assert.notEqual(versions.v2.id, versions.v1.id)
  assert.notEqual(versions.v2.sha256, versions.v1.sha256)
  const selected = requester.page.locator('[data-moldy-preview-version-id="' + versions.v1.id + '"]')
  await expect(selected).toBeVisible(timing)
  assert.equal(await selected.textContent(), versions.v1.text)
  const { requestId } = await clickPublication(requester, 503)
  versions.requestId = requestId
  const items = await currentShelf(reader)
  assert.ok(!items.some((file) => file.name === versions.filename))
  for (const candidate of [versions.v1, versions.v2]) {
    await privateDenied(reader, candidate)
    await expect(row(reader.page, candidate.id)).toHaveCount(0)
    await expect(reader.page.getByText(candidate.text.trim(), { exact: true })).toHaveCount(0)
  }
  return { requestId, publishStatus: 503, v1SelectionPreserved: true, sharedCopiesAfterCopyFault: 0, privateVersionsDenied: 2 }
}

async function approve(requester) {
  const { response, requestId } = await clickPublication(requester, 201)
  assert.equal(requestId, versions.requestId)
  const file = await response.json()
  assert.notEqual(file.id, versions.v1.id)
  assert.equal(file.sha256, versions.v1.sha256)
  assert.equal(file.name, versions.filename)
  assert.equal(file.byte_size, Buffer.byteLength(versions.v1.text, 'utf8'))
  versions.approvedId = file.id
  return { public: file, requestId, publishStatus: 201 }
}

async function published(reader, message) {
  versions.shared = { ...message.public, text: versions.v1.text }
  const shared = versions.shared
  assert.equal(shared.id, versions.approvedId)
  assert.notEqual(shared.id, versions.v1.id)
  assert.equal(shared.sha256, versions.v1.sha256)
  // Keep the same shelf open through the copy failure and successful publication.
  const sharedRow = row(reader.page, shared.id)
  await expect(sharedRow).toBeVisible(timing)
  const copies = (await currentShelf(reader)).filter((item) => item.name === versions.filename)
  assert.equal(copies.length, 1)
  assert.equal(copies[0].id, shared.id)
  assert.equal(copies[0].sha256, shared.sha256)
  const [response, download] = await Promise.all([
    reader.page.waitForResponse(apiResponse(files + '/' + shared.id + '/download'), timing),
    reader.page.waitForEvent('download', timing),
    sharedRow.getByRole('button', { name: '다운로드', exact: true }).click(),
  ])
  assert.equal(response.status(), 200)
  noStore(response)
  assert.equal(download.suggestedFilename(), versions.filename)
  const bytes = await download.createReadStream()
  assert.ok(bytes)
  const digest = createHash('sha256')
  for await (const chunk of bytes) digest.update(chunk)
  assert.equal(digest.digest('hex'), shared.sha256)
  await preview(reader, shared, files + '/' + shared.id + '/preview')
  await reader.page.getByRole('dialog', { name: '미리보기', exact: true }).screenshot({
    path: path.join(state.output, 's17-shared-v1-preview.png'), animations: 'disabled',
  })
  await privateDenied(reader, versions.v2)
  await expect(reader.page.getByText(versions.v2.text.trim(), { exact: true })).toHaveCount(0)
  return { sharedVersions: 1, appearedOnOpenShelf: true, matchedApprovedBytes: true, previewAndDownloadCache: 'no-store' }
}

async function revoked(reader) {
  // The reader remains on the already-open preview when Python revokes the grant.
  await reader.page.bringToFront()
  await expect(reader.page.getByRole('heading', { name: '룸을 열 수 없습니다', exact: true })).toBeVisible(timing)
  await expect(reader.page.getByText(versions.shared.text.trim(), { exact: true })).toHaveCount(0, timing)
  await expect(row(reader.page, versions.shared.id)).toHaveCount(0, timing)
  for (const surface of ['preview', 'download']) {
    const response = await reader.context.request.get(new URL(files + '/' + versions.shared.id + '/' + surface, api).href)
    assert.equal(response.status(), 404)
    assert.ok(!(await response.text()).includes(versions.shared.text.trim()))
  }
  return { clearedOpenPreview: true, sharedPreviewStatus: 404, sharedDownloadStatus: 404 }
}

function acknowledge(step, observed) {
  checks[step] = observed
  process.stdout.write(JSON.stringify({ step, ok: true, observed }) + '\n')
}

async function recordAdditional(step, message, verify) {
  if (message.preparationError) {
    acknowledge(step, { status: 'failed', errorType: message.preparationError })
    return
  }
  try {
    acknowledge(step, { status: 'passed', ...await verify() })
  } catch (error) {
    const site = String(error.stack).match(/file_s17_[a-z_]+\.mjs:(\d+):\d+/)
    acknowledge(step, { status: 'failed', errorType: error.name, line: site?.[1] })
  }
}

const sequence = ['instructions', 'preview', 'copy_failed', 'approve', 'published', 'attribution', 'revoked', 'metadata']
let step = 'ready'
let passed = false
try {
  const requester = await login(state.requester, 'requester')
  const reader = await login(state.reader, 'reader')
  acknowledge(step, { sessions: 2 })
  const input = createInterface({ input: process.stdin, crlfDelay: Infinity })
  let index = 0
  for await (const line of input) {
    const message = JSON.parse(line)
    step = message.step
    assert.equal(step, sequence[index++])
    if (step === 'preview') {
      versions.filename = message.filename
      acknowledge(step, await privatePreview(requester, reader, message))
    }
    if (step === 'copy_failed') acknowledge(step, await unpublished(requester, reader, message))
    if (step === 'approve') acknowledge(step, await approve(requester))
    if (step === 'published') acknowledge(step, await published(reader, message))
    if (step === 'revoked') acknowledge(step, await revoked(reader))
    if (step === 'attribution') {
      const { verifyResultAttribution } = await import('./file_s17_metadata_browser.mjs')
      await recordAdditional(step, message, () =>
        verifyResultAttribution({ requester, reader, state, ...message, expect }))
    }
    if (step === 'instructions' || step === 'metadata') {
      const manager = await login(state.manager, 'manager')
      try {
        await recordAdditional(step, message, async () => {
          if (step === 'instructions') {
            const { verifyInstructionFiles } = await import('./file_s17_instruction_browser.mjs')
            return verifyInstructionFiles({ requester, manager, state, message, expect })
          }
          const { verifyFileMetadata } = await import('./file_s17_metadata_browser.mjs')
          return verifyFileMetadata({ requester, manager, reader, state, message, expect })
        })
      } finally {
        await manager.context.close()
      }
    }
  }
  assert.equal(index, sequence.length)
  passed = ['instructions', 'attribution', 'metadata'].every((name) => checks[name]?.status === 'passed')
} finally {
  await browser.close()
  const report = { status: passed ? 'passed' : 'failed', lastStep: step, checks, responses }
  await writeFile(path.join(state.output, 's17-browser.json'), JSON.stringify(report, null, 2) + '\n')
}
