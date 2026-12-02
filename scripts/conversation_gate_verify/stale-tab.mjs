import assert from 'node:assert/strict'
import { dbProof } from './db-proof.mjs'
import { openChat, publishPolicy } from './fault-support.mjs'

const timeout = 90_000
const marker = 'stale.tab@example.invalid'
const sent = 'E2E_CONVERSATION_GATE Contact ' + marker
const approved = 'E2E_CONVERSATION_GATE Contact [이메일]'
const reply = 'E2E scripted document model is ready.'

// Runs in Chromium, including in the new document after reload.
function watchRenderedText(marker) {
  const sample = { sawOriginal: false, sawMask: false, frames: 0 }
  window.staleTabVisibility = sample
  const measure = () => {
    if (!document.body) return
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
    let node
    while ((node = walker.nextNode())) {
      const parent = node.parentElement
      if (!parent || parent.closest('textarea,input,[contenteditable="true"],script,style')) continue
      if (parent.getClientRects().length && node.textContent.includes(marker)) sample.sawOriginal = true
    }
    for (const user of document.querySelectorAll('[data-moldy-message-role="user"]')) {
      if (!user.getClientRects().length) continue
      if (user.innerText.includes(marker)) sample.sawOriginal = true
      if (user.innerText.includes('[이메일]')) sample.sawMask = true
    }
  }
  new MutationObserver(measure).observe(document, { subtree: true, childList: true, characterData: true })
  const frame = () => {
    sample.frames++
    measure()
    requestAnimationFrame(frame)
  }
  requestAnimationFrame(frame)
}

const userBubble = page => page.locator('[data-moldy-message-role="user"] [data-chat-quote-text]')
const assistantBubble = page => page.locator('[data-moldy-message-role="assistant"] .prose-chat')
const sendButton = page => page.getByRole('button', { name: '전송', exact: true }).last()

function observeBeforeSending(target) {
  const original = window.fetch
  const sample = { posts: 0, framesBeforeRequest: 0, originalBeforeRequest: null }
  window.staleTabSend = sample
  window.fetch = async function (input, init) {
    const url = input instanceof Request ? input.url : new URL(String(input), location.href).href
    const method = init?.method ?? (input instanceof Request ? input.method : 'GET')
    if (url === target && method.toUpperCase() === 'POST') {
      sample.posts++
      const initial = window.staleTabVisibility.frames
      while (window.staleTabVisibility.frames < initial + 3) {
        await new Promise(resolve => requestAnimationFrame(resolve))
      }
      sample.framesBeforeRequest = window.staleTabVisibility.frames - initial
      sample.originalBeforeRequest = window.staleTabVisibility.sawOriginal
    }
    return original.call(this, input, init)
  }
}

export default async function (ctx) {
  const { api, page, expect, step, state } = ctx
  const orgs = await api.get('/api/me/organizations')
  const tenant = (orgs.find(org => org.is_active) ?? orgs[0]).tenant_id
  const original = await api.get('/api/tenants/' + tenant + '/guardrails/conversation-gate')
  try {
    await publishPolicy(ctx, { web_mode: 'off', prohibit_original: false,
      on_detection: 'redact', required_detector: 'common' })
    const off = await openChat(ctx, 'Gate off control')
    const plainText = 'Please answer briefly.'
    await off.composer.fill(plainText)
    await sendButton(page).click()
    await expect(userBubble(page)).toHaveText(plainText, { timeout })
    await expect(assistantBubble(page)).toHaveText(reply, { timeout })
    await page.reload()
    await expect(userBubble(page)).toHaveText(plainText, { timeout })
    await expect(assistantBubble(page)).toHaveText(reply, { timeout })
    await step('off-control-reloaded')

    const conversation = await api.post('/api/agents/' + off.agent.id + '/conversations', {})
    const chatPath = '/api/conversations/' + conversation.id + '/ag-ui'
    const historyRead = page.waitForResponse(r => new URL(r.url()).pathname === chatPath + '/history-page', { timeout })
    await page.goto('/agents/' + off.agent.id + '/conversations/' + conversation.id)
    const history = await historyRead
    assert.equal(history.status(), 200)
    assert.equal((await history.json()).history.outputPolicyVersion, undefined)
    const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
    await expect(composer).toBeEnabled({ timeout })
    await expect(page.locator('[data-moldy-message-role]')).toHaveCount(0)
    await step('mounted-under-off-policy')
    const settings = await publishPolicy(ctx, { web_mode: 'enforce', prohibit_original: true,
      on_detection: 'redact', required_detector: 'common' })
    assert.equal(settings.effective.web_ingress, 'enforce')
    await page.addInitScript(watchRenderedText, marker)
    await page.evaluate(watchRenderedText, marker)
    await composer.fill(sent)

    const url = ctx.apiUrl + chatPath + '/runs'
    await page.evaluate(observeBeforeSending, url)
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === url && r.request().method() === 'POST', { timeout }),
      sendButton(page).click(),
    ])
    assert.equal(response.status(), 200)
    assert.equal(response.headers()['x-moldy-output-policy-version'], settings.policy_version)
    await expect(userBubble(page)).toHaveText(approved, { timeout })
    await expect(assistantBubble(page)).toContainText('Gate stream complete.', { timeout })
    const first = await page.evaluate(() => window.staleTabVisibility)
    const { posts, framesBeforeRequest, originalBeforeRequest } = await page.evaluate(() => window.staleTabSend)
    assert.equal(posts, 1)
    assert.ok(framesBeforeRequest >= 3)
    assert.equal(originalBeforeRequest, false, 'unapproved input appeared before the POST reached the server')
    assert.equal(first.sawOriginal, false, 'the mounted tab rendered the unapproved input')
    assert.equal(first.sawMask, true)
    await step('open-tab-protected')
    await page.reload()
    await expect(userBubble(page)).toHaveText(approved, { timeout })
    await expect(assistantBubble(page)).toContainText('Gate stream complete.', { timeout })
    const reload = await page.evaluate(() => window.staleTabVisibility)
    assert.equal(reload.sawMask, true)
    assert.equal(reload.sawOriginal, false, 'reloading the protected turn rendered its original')
    const db = dbProof(state, conversation.id, [marker, 'fixture.output@example.invalid'])
    assert.deepEqual(db.hits, {})
    assert.equal(db.inputs[0].policyVersion, settings.policy_version)
    assert.deepEqual([db.counts.inputs, db.counts.receipts, db.counts.runs, db.counts.calls], [1, 1, 1, 1])
    assert.equal(db.runs[0].status, 'completed')
    assert.ok(db.runs[0].worker)
    await step('fresh-tab-protected')
    return { offControlVisibleAfterReload: true, framesBeforeRequest, posts, mounted: first,
      reloaded: reload, storedOriginalHits: db.hits, counts: db.counts, worker: db.runs[0].worker }
  } finally {
    await publishPolicy(ctx, original.configured)
  }
}
