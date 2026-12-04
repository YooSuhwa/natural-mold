import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { browserSession } from './timeline_browser_session.mjs'

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium, expect } = frontend('@playwright/test')
const state = JSON.parse(await readFile(process.argv[2], 'utf8'))
for (const origin of [state.app_url, state.api_url, state.second_api_url]) {
  assert.equal(new URL(origin).hostname, '127.0.0.1')
}
assert.equal(new Set([state.requester.id, state.manager.id, state.outsider.id]).size, 3)
const browser = await chromium.launch()
const timing = { timeout: 45_000 }
const viewport = { width: 1280, height: 900 }
const href = `/projects/${state.room_id}?assignment=${state.assignment_id}`
const decisionPath = `/api/approvals/${state.approval_id}/decision`
const detailPath = `/api/rooms/${state.room_id}/assignments/${state.assignment_id}/snapshot`
const sessions = []
let step = 'sign_in'

function matches(response, method, pathname) {
  return response.request().method() === method && new URL(response.url()).pathname === pathname
}

async function pending(page) {
  const [response] = await Promise.all([
    page.waitForResponse((r) => matches(r, 'GET', '/api/approvals') &&
      new URL(r.url()).searchParams.get('status') === 'pending', timing),
    page.goto('/approvals'),
  ])
  assert.equal(response.status(), 200)
  await expect(page.getByRole('heading', { name: '승인함', exact: true })).toBeVisible(timing)
  const { items } = await response.json()
  for (const id of [...state.private_ids, ...state.inline.private_ids]) {
    assert.ok(!JSON.stringify(items).includes(id), 'Internal execution identity in approval projection')
  }
  return items.filter((item) => item.id === state.approval_id)
}

async function checkOther(session) {
  const { page, context, base } = session
  assert.deepEqual(await pending(page), [])
  await expect(page.locator(`a[href="${href}"]`)).toHaveCount(0, timing)
  await expect(page.getByText('현재 시각 확인', { exact: true })).toHaveCount(0, timing)
  const response = await context.request.get(base + detailPath)
  assert.equal(response.status(), 404)
  const denied = await context.request.post(base + decisionPath, {
    headers: session.headers, data: { decisions: [{ type: 'approve' }] },
  })
  assert.equal(denied.status(), 404)
}

try {
  for (const [account, base] of [
    [state.requester, state.api_url], [state.manager, state.second_api_url],
    [state.outsider, state.second_api_url],
  ]) {
    sessions.push(await browserSession(browser, state, account, base, viewport))
  }
  const [requester, manager, outsider] = sessions
  step = 'other_users'
  await Promise.all([checkOther(manager), checkOther(outsider)])
  step = 'requester_card'
  const { page } = requester
  const items = await pending(page)
  assert.equal(items.length, 1)
  const [item] = items
  assert.equal(item.source, 'room')
  assert.equal(item.assignment_id, state.assignment_id)
  assert.equal(item.room_id, state.room_id)
  assert.equal(item.conversation_id, null)
  assert.deepEqual(item.actions, [{
    name: 'current_datetime', args: null, description: null, allowed_decisions: ['approve', 'reject'],
  }])
  const card = page.locator('li').filter({ has: page.locator(`a[href="${href}"]`) })
  await expect(card).toHaveCount(1, timing)
  await expect(card.getByText('현재 시각 확인', { exact: true })).toBeVisible(timing)
  await expect(card.getByText('실행 인자는 이 화면에서 숨겨요.', { exact: true })).toBeVisible(timing)
  await expect(card.getByRole('button', { name: '거절', exact: true })).toBeVisible(timing)
  await expect(card.getByRole('button', { name: '수정', exact: true })).toHaveCount(0)
  const visible = await card.innerText()
  for (const value of ['current_datetime', ...state.private_ids]) assert.ok(!visible.includes(value))
  let posts = 0
  page.on('request', (r) => {
    if (r.method() === 'POST' && new URL(r.url()).pathname === decisionPath) posts++
  })
  step = 'requester_decision'
  const approve = card.getByRole('button', { name: '승인', exact: true })
  await approve.click()
  await expect(approve).toHaveAttribute('aria-pressed', 'true', timing)
  const [response] = await Promise.all([
    page.waitForResponse((r) => matches(r, 'POST', decisionPath), timing),
    card.getByRole('button', { name: '결정 보내기', exact: true }).click(),
  ])
  assert.equal(response.status(), 200)
  assert.deepEqual(response.request().postDataJSON(), { decisions: [{ type: 'approve' }] })
  await expect(card).toHaveCount(0, timing)
  assert.deepEqual(await pending(page), [])
  assert.equal(posts, 1)
  for (const s of sessions) assert.equal(s.browserErrors.length, 0)
  const inbox = {
    authenticated_accounts: sessions.length, localized_clock_cards: 1,
    other_member_cards: 0, outsider_cards: 0, detail_denials: 2, decision_denials: 2,
    approved_browser_posts: posts,
  }
  await writeFile(state.inbox_exchange, JSON.stringify(inbox), { mode: 0o600 })
  step = 'inline_rejection'
  const { verifyInlineApproval } = await import('./room_inline_approval_browser.mjs')
  const inline = await verifyInlineApproval(state, { requester, manager, outsider }, (phase) => {
    step = 'inline_' + phase
  })
  for (const s of sessions) assert.equal(s.browserErrors.length, 0)
  await writeFile(state.exchange, JSON.stringify({ ...inbox, ...inline }), { mode: 0o600 })
} catch {
  throw new Error(`Clock approval browser check failed during ${step}`)
} finally {
  try {
    await Promise.all(sessions.map((s) => s.wire.close()))
  } finally {
    await browser.close()
  }
}
