import assert from 'node:assert/strict'
import { writeFile } from 'node:fs/promises'
import path from 'node:path'

import { dbProof } from './db-proof.mjs'
import { withDetector } from './detector-proxy.mjs'
import { newMember, publishPolicy, request } from './fault-support.mjs'
import { createChat } from './reader.mjs'

const timeout = 90_000
const syntheticInput = 'reader.input@example.invalid'
const syntheticOutput = 'fixture.output@example.invalid'

async function hasOriginal(page) {
  const body = await page.locator('body').innerText()
  return [syntheticInput, syntheticOutput].some(marker => body.includes(marker))
}

async function capture(admin, page, name) {
  await page.screenshot({path: path.join(admin.outDir, name + '.png')})
  await writeFile(path.join(admin.outDir, name + '.aria.yml'), await page.locator('body').ariaSnapshot())
}

// Chromium's network transition triggers the application's normal online revalidation.
async function reconnect(owner) {
  await owner.context.setOffline(true)
  await owner.page.waitForFunction(() => !navigator.onLine)
  await owner.context.setOffline(false)
  await owner.page.waitForFunction(() => navigator.onLine)
}

export default async function run(admin) {
  const detectorUrl = process.env.GATE_VERIFY_DETECTOR_URL
  assert.ok(detectorUrl, 'Supply a healthy local Schift endpoint via GATE_VERIFY_DETECTOR_URL')
  const org = (await admin.api.get('/api/me/organizations')).find(row => row.is_active)
  const policy = '/api/tenants/' + org.tenant_id + '/guardrails/conversation-gate'
  const original = await admin.api.get(policy)
  const owner = await newMember(admin, admin.context.browser(), org)
  const {page} = owner
  const reads = []
  const responseDetails = []
  const visibleMarkersOutsideMessages = {}
  let stage = 'setup'
  try {
    await publishPolicy(admin, {web_mode: 'off', prohibit_original: false, on_detection: 'redact', required_detector: 'common'})
    const chat = await createChat(admin, owner, 'history', syntheticInput + ' E2E_CONVERSATION_GATE history')
    const selector = '[data-moldy-message-role]'
    const user = page.locator('[data-moldy-message-role="user"] [data-chat-quote-text]')
    const assistant = page.locator('[data-moldy-message-role="assistant"] .prose-chat')
    const composer = page.locator('textarea[data-moldy-composer-input="true"]:enabled')
    const temporary = page.getByRole('status').filter({hasText: '대화를 안전하게 표시할 수 있는지 다시 확인하고 있어요.'})
    const denied = page.getByRole('alert').filter({hasText: '이 대화를 열 수 없어요.'})
    await admin.expect(user).toContainText(syntheticInput, {timeout})
    await admin.expect(assistant).toContainText('Gate stream complete.', {timeout})
    await admin.expect(assistant).toContainText(syntheticOutput)
    await admin.expect(page.getByRole('heading', {level: 1, name: syntheticInput})).toBeVisible({timeout})
    await admin.expect(page.getByRole('navigation', {name: '탐색 경로'})).toContainText(syntheticInput)
    await admin.expect(page.getByRole('link', {name: syntheticInput})).toBeVisible()
    await admin.expect.poll(() => dbProof(admin.state, chat.id).jobs.map(job => job.state), {timeout}).toEqual(['succeeded'])
    const before = dbProof(admin.state, chat.id)
    assert.equal(before.fixtureCalls - chat.callsBefore, 1)
    const timeOrigin = await page.evaluate(() => performance.timeOrigin)
    page.on('response', response => {
      const route = new URL(response.url()).pathname
      if ([chat.path + '/snapshot', chat.path + '/history-page'].includes(route)) {
        const read = {stage, method: response.request().method(), endpoint: route.slice(chat.path.length + 1), status: response.status()}
        reads.push(read)
        responseDetails.push(response.json().then(body => {
          if (read.status >= 400) read.code = body.error?.code ?? body.detail?.code ?? null
          else if (read.stage === 'recovered') {
            read.roles = body.messages?.map(message => message.role) ?? []
            read.masked = JSON.stringify(body.messages ?? []).includes('[이메일]')
          }
        }).catch(() => { read.bodyUnavailable = true }))
      }
    })

    const result = await withDetector(admin, detectorUrl, async setAvailable => {
      stage = 'outage'
      setAvailable(false)
      const published = await publishPolicy(admin, {
        web_mode: 'enforce', prohibit_original: true, on_detection: 'redact', required_detector: 'kr_model',
      })
      assert.equal(published.effective.web_output, 'paused')
      await reconnect(owner)
      await admin.expect(temporary).toBeVisible({timeout})
      await admin.expect(denied).toHaveCount(0)
      await admin.expect(page.locator(selector)).toHaveCount(0)
      await admin.expect(composer).toHaveCount(0)
      assert.ok(reads.some(read => read.stage === stage && read.status === 503), 'mounted history read actually received 503')
      visibleMarkersOutsideMessages.paused = await hasOriginal(page)
      await capture(admin, page, '01-history-paused')
      await page.evaluate(markers => {
        window.retiredHistoryVisible = false
        const check = () => {
          if (markers.some(marker => document.body.innerText.includes(marker))) window.retiredHistoryVisible = true
        }
        new MutationObserver(check).observe(document.body, {subtree: true, childList: true, characterData: true, attributes: true})
        check()
      }, [syntheticInput, syntheticOutput])

      stage = 'recovered'
      const refreshed = page.waitForResponse(response =>
        response.request().method() === 'GET' && new URL(response.url()).pathname === chat.path + '/snapshot' &&
        response.status() !== 503, {timeout})
      setAvailable(true)
      const refreshedResponse = await refreshed
      assert.equal(refreshedResponse.status(), 200, 'automatic snapshot after detector recovery')
      const snapshot = await refreshedResponse.json()
      assert.ok(snapshot.messages.some(message => message.role === 'user' && message.content.includes('[이메일]')))
      for (const marker of [syntheticInput, syntheticOutput]) assert.ok(!JSON.stringify(snapshot).includes(marker))
      await admin.expect(user).toContainText('[이메일]', {timeout})
      await admin.expect(assistant).toContainText('Gate stream complete.', {timeout})
      await admin.expect(assistant).toContainText('[이메일]')
      const recoveredText = await page.locator(selector).allTextContents()
      for (const marker of [syntheticInput, syntheticOutput]) assert.ok(recoveredText.every(text => !text.includes(marker)))
      await admin.expect(composer).toHaveCount(1)
      await admin.expect(temporary).toHaveCount(0)
      const recovered = await admin.api.get(policy)
      assert.equal(recovered.policy_version, published.policy_version)
      assert.equal(recovered.effective.web_output, 'enforce')
      assert.ok(reads.some(read => read.stage === stage && read.method === 'GET' && read.status === 200), 'authorized reread succeeded')
      assert.equal(await page.evaluate(() => window.retiredHistoryVisible), false, 'no original history or title flashed during recovery')
      visibleMarkersOutsideMessages.recovered = await hasOriginal(page)
      await capture(admin, page, '02-history-recovered')

      stage = 'second-outage'
      setAvailable(false)
      await reconnect(owner)
      await admin.expect(temporary).toBeVisible({timeout})
      await admin.expect(page.locator(selector)).toHaveCount(0)
      visibleMarkersOutsideMessages.secondOutage = await hasOriginal(page)
      assert.ok(reads.some(read => read.stage === stage && read.status === 503))

      stage = 'revoked'
      const orgView = await request(admin, 'GET', '/api/orgs/' + org.id)
      const suspension = await request(admin, 'PATCH', '/api/orgs/' + org.id + '/members/' + owner.user.id,
        {status: 'suspended'}, {'If-Match': orgView.headers().etag})
      assert.equal(suspension.status(), 200)
      await admin.expect(denied).toBeVisible({timeout})
      await admin.expect(temporary).toHaveCount(0)
      await admin.expect(page.locator(selector)).toHaveCount(0)
      await admin.expect(composer).toHaveCount(0)
      assert.ok(reads.some(read => read.stage === stage && read.status === 403), 'mounted browser detected the revoked membership')
      setAvailable(true)
      const attempts = reads.length
      await new Promise(resolve => setTimeout(resolve, 5500)) // longer than the maximum automatic retry delay
      assert.equal(reads.length, attempts, 'a final denial stopped automatic history reads')
      await admin.expect(denied).toBeVisible()
      await admin.expect(page.locator(selector)).toHaveCount(0)
      const fresh = await owner.context.request.get(admin.apiUrl + chat.path + '/snapshot?display=true&runId=' + encodeURIComponent(chat.runId))
      assert.equal(fresh.status(), 403)
      assert.equal(await page.evaluate(() => performance.timeOrigin), timeOrigin, 'all transitions happened in the same document')
      assert.equal(await page.evaluate(() => window.retiredHistoryVisible), false)
      visibleMarkersOutsideMessages.revoked = await hasOriginal(page)
      await capture(admin, page, '03-history-revoked')
      return {conversationId: chat.id, publishedVersion: published.policy_version, freshRevokedRead: fresh.status()}
    })
    const after = dbProof(admin.state, chat.id)
    for (const count of ['runs', 'jobs', 'calls', 'receipts']) assert.equal(after.counts[count], before.counts[count])
    assert.equal(after.fixtureCalls, before.fixtureCalls)
    assert.deepEqual(visibleMarkersOutsideMessages, {paused: false, recovered: false, secondOutage: false, revoked: false},
      'historical title must also be hidden across the page header, breadcrumb and sidebar cache')
    return {...result, reads, visibleMarkersOutsideMessages, workerJobs: after.counts.jobs, modelCalls: after.fixtureCalls - chat.callsBefore}
  } catch (error) {
    await capture(admin, page, 'owner-failure').catch(() => {})
    throw error
  } finally {
    await Promise.all(responseDetails)
    await writeFile(path.join(admin.outDir, 'mounted-reads.json'), JSON.stringify({reads, visibleMarkersOutsideMessages}, null, 2))
    await owner.context.close()
    await publishPolicy(admin, original.configured)
  }
}
