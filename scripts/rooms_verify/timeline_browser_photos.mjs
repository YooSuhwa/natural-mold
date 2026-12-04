import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import {
  browserFailureSite,
  browserSession,
  openRoom,
  roomForm,
  roomRegion,
  roomRow,
} from './timeline_browser_session.mjs'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = frontend('@playwright/test')
const timing = { timeout: 45_000 }
const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
for (const url of [state.app_url, state.api_url, state.second_api_url]) {
  assert.equal(new URL(url).hostname, '127.0.0.1')
}
assert.notEqual(state.api_url, state.second_api_url)
assert.notEqual(state.requester.id, state.manager.id)
const key = 'projects.rooms.profile_photos'
const name = '편집팀'
const colors = ['sky', 'violet']
const initials = ['봄', '솔']
const personal = '/api/auth/me/avatar-image'

async function settings(admin) {
  const url = admin.base + '/api/orgs/' + state.org_id + '/features'
  const res = await admin.context.request.get(url)
  assert.equal(res.status(), 200)
  const body = await res.json()
  const feature = body.features.find((row) => row.key === key)
  assert.ok(feature)
  return { url, stored: feature.stored, value: feature.value, version: body.updated_at }
}

async function setPhotos(admin, value) {
  const { url, version } = await settings(admin)
  const res = await admin.context.request.put(url + '/' + key, {
    headers: { ...admin.headers, 'If-Match': '"' + version + '"' },
    data: { value },
  })
  assert.equal(res.status(), 200, 'Organization admin must be able to change the photo setting')
  const feature = (await res.json()).features.find((row) => row.key === key)
  assert.equal(feature.stored, value)
  if (value !== null) assert.equal(feature.value, value)
}

async function initialProfile(actor) {
  const me = await actor.context.request.get(actor.base + '/api/auth/me')
  assert.equal(me.status(), 200)
  const { id, is_super_user, display_name, avatar_mode, avatar_initials, avatar_color } =
    await me.json()
  assert.equal(id, actor.account.id)
  assert.equal(is_super_user, false)
  const photo = await actor.context.request.get(actor.base + personal)
  assert.ok([200, 204].includes(photo.status()))
  return {
    display_name,
    avatar_mode,
    avatar_initials,
    avatar_color,
    image: photo.status() === 200 ? await photo.body() : null,
  }
}

async function profile(actor, data) {
  const res = await actor.context.request.patch(actor.base + '/api/auth/me/profile', {
    headers: actor.headers,
    data,
  })
  assert.equal(res.status(), 200)
}

async function upload(actor, buffer, type, filename) {
  const res = await actor.context.request.post(actor.base + personal, {
    headers: actor.headers,
    multipart: { file: { name: filename, mimeType: type, buffer } },
  })
  assert.equal(res.status(), 200)
}

async function prepareProfile(actor, index) {
  await profile(actor, {
    display_name: name,
    avatar_color: colors[index],
    avatar_initials: initials[index],
  })
  // Two synthetic PNG fixtures: choose visibly different source images before the server's WebP conversion.
  const encoded = await actor.page.evaluate(
    (color) => {
      const canvas = document.createElement('canvas')
      canvas.width = canvas.height = 32
      const ctx = canvas.getContext('2d')
      ctx.fillStyle = color
      ctx.fillRect(0, 0, 32, 32)
      return canvas.toDataURL('image/png').split(',')[1]
    },
    index ? '#6051a5' : '#298ca6',
  )
  await upload(actor, Buffer.from(encoded, 'base64'), 'image/png', 'fixture.png')
}

async function restoreProfile(actor, original) {
  const { image, avatar_mode, ...fields } = original
  if (image) await upload(actor, image, 'image/webp', 'fixture.webp')
  else {
    const res = await actor.context.request.delete(actor.base + personal, {
      headers: actor.headers,
    })
    assert.equal(res.status(), 200)
  }
  await profile(actor, avatar_mode === 'image' ? fields : { ...fields, avatar_mode })
}

async function post(actor, text) {
  const form = roomForm(actor.page)
  await form.getByRole('textbox', { name: '룸에 보낼 메시지' }).fill(text)
  const [response] = await Promise.all([
    actor.page.waitForResponse(
      (r) => r.request().method() === 'POST' && new URL(r.url()).pathname.endsWith('/commands'),
      timing,
    ),
    form.getByRole('button', { name: '보내기', exact: true }).click(),
  ])
  assert.equal(response.status(), 200)
  const row = roomRegion(actor.page)
    .locator('[data-moldy-message-id]')
    .filter({ has: actor.page.getByText(text, { exact: true }) })
  await expect(row).toHaveAttribute('data-moldy-author-id', actor.account.id, timing)
  return row.getAttribute('data-moldy-message-id')
}

async function getPhotos(viewer, people, rows) {
  const refs = []
  const hashes = []
  const rendered = []
  const labels = []
  for (const [index, person] of people.entries()) {
    const row = roomRow(viewer.page, rows[index])
    await expect(row).toHaveAttribute('data-moldy-author-id', person.account.id, timing)
    const avatar = row.locator('img')
    await expect(avatar).toBeVisible(timing)
    await avatar.scrollIntoViewIfNeeded()
    await expect
      .poll(() => avatar.evaluate((img) => img.complete && img.naturalWidth > 0), timing)
      .toBe(true)
    rendered.push(
      createHash('sha256')
        .update(await avatar.screenshot())
        .digest('hex'),
    )
    const ref = new URL(await avatar.getAttribute('src'))
    assert.equal(
      ref.pathname,
      '/api/rooms/' + state.room_id + '/authors/user/' + person.account.id + '/avatar',
    )
    assert.match(ref.search, /^\?v=[0-9a-f]{16}$/)
    const download = await viewer.context.request.get(viewer.base + ref.pathname + ref.search)
    assert.equal(download.status(), 200)
    assert.equal(download.headers()['content-type'], 'image/webp')
    const bytes = await download.body()
    assert.ok(bytes.length > 0)
    hashes.push(createHash('sha256').update(bytes).digest('hex'))
    refs.push(ref.pathname + ref.search)
    const label = await row.locator('button[data-room-participant-id]').getAttribute('aria-label')
    assert.ok(label.includes(name))
    labels.push(label)
  }
  assert.notEqual(hashes[0], hashes[1])
  assert.notEqual(rendered[0], rendered[1])
  assert.notEqual(labels[0], labels[1])
  return { refs, hashes, labels }
}

async function fallbacks(viewer, people, rows, labels, marks) {
  for (const [index, person] of people.entries()) {
    const row = roomRow(viewer.page, rows[index])
    const author = row.locator('button[data-room-participant-id]')
    await expect(author).toHaveAttribute('data-room-participant-id', person.account.id, timing)
    await expect(author).toHaveAccessibleName(labels[index], timing)
    const fallback = author.locator('[role="img"]')
    await expect(fallback).toHaveText(marks[index], timing)
    await expect(fallback).toHaveClass(new RegExp('moldy-user-avatar-' + colors[index]), timing)
    await expect(author.locator('img')).toHaveCount(0)
  }
}

const browser = await chromium.launch()
const people = []
const saved = []
let priorPolicy
let admin
let receipt
try {
  for (const [index, account] of [state.requester, state.manager].entries()) {
    const base = index ? state.second_api_url : state.api_url
    const viewport = index ? { width: 390, height: 844 } : { width: 1280, height: 900 }
    people.push(await browserSession(browser, state, account, base, viewport))
  }
  admin = people[1]
  priorPolicy = await settings(admin)
  assert.equal(priorPolicy.value, true)
  for (const [i, person] of people.entries()) {
    saved.push(await initialProfile(person))
    await prepareProfile(person, i)
  }
  await Promise.all(people.map((person) => openRoom(person, state.room_id)))
  const rows = []
  for (const [index, person] of people.entries())
    rows.push(await post(person, index ? '시안 확인했습니다.' : '시안 살펴봤습니다.'))
  const baseline = await Promise.all(people.map((p) => getPhotos(p, people, rows)))
  assert.deepEqual(baseline[0], baseline[1])
  await setPhotos(admin, false)
  await Promise.all(people.map((p) => fallbacks(p, people, rows, baseline[0].labels, ['편', '편'])))
  for (const person of people) {
    for (const ref of baseline[0].refs)
      assert.equal((await person.context.request.get(person.base + ref)).status(), 404)
    // Re-enter with a cold room surface. App-shell profile photos remain outside this check.
    const imageRequests = []
    const watch = (req) => {
      if (
        req.resourceType() === 'image' &&
        new URL(req.url()).pathname.startsWith('/api/rooms/' + state.room_id + '/authors/')
      )
        imageRequests.push(req)
    }
    person.page.on('request', watch)
    try {
      await person.page.reload({ waitUntil: 'domcontentloaded' })
      await fallbacks(person, people, rows, baseline[0].labels, ['편', '편'])
      assert.equal(imageRequests.length, 0)
    } finally {
      person.page.off('request', watch)
    }
  }
  await setPhotos(admin, true)
  for (const person of people) assert.deepEqual(await getPhotos(person, people, rows), baseline[0])
  // Explicit initials survive the user-level change from image to initials on both replicas.
  await Promise.all(people.map((p) => profile(p, { avatar_mode: 'initials' })))
  await Promise.all(people.map((p) => fallbacks(p, people, rows, baseline[0].labels, initials)))
  receipt = {
    status: 'passed',
    accounts: 2,
    viewports: 2,
    visiblePhotos: 4,
    distinctImages: 2,
    policyDeniedDownloads: 4,
    initialsFallbacks: 4,
    restoredPhotos: 4,
    configuredInitials: 4,
  }
} catch (error) {
  throw new Error('Room photo verification failed at ' + browserFailureSite(error))
} finally {
  try {
    const restores = await Promise.allSettled(
      saved.map((orig, i) => restoreProfile(people[i], orig)),
    )
    assert.ok(
      restores.every((r) => r.status === 'fulfilled'),
      'Both fixture profiles must be restored',
    )
  } finally {
    try {
      if (priorPolicy && (await settings(admin)).stored !== priorPolicy.stored)
        await setPhotos(admin, priorPolicy.stored)
    } finally {
      await browser.close()
    }
  }
}
await writeFile(state.exchange, JSON.stringify(receipt))
