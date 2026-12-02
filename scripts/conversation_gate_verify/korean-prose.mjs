import assert from 'node:assert/strict'
import { writeFile } from 'node:fs/promises'
import path from 'node:path'

import { dbProof } from './db-proof.mjs'
import { memberChatContext, newMember, openChat, publishPolicy } from './fault-support.mjs'

const greeting = '안녕하세요! 일상을 도와드리는 비서예요. 😊'
const person = '홍길동'
const question = `이름: ${person}. ${greeting} E2E_DAILY_GREETING`
const maskedQuestion = question.replace(person, '[이름]')
const wait = { timeout: 90_000 }

async function checkViewport(ctx, size, label) {
  const { page, expect } = ctx
  await page.setViewportSize(size)
  const { composer, conversation } = await openChat(ctx, '한국어 비서')
  const base = `/api/conversations/${conversation.id}/ag-ui`
  const user = page.locator('[data-moldy-message-role="user"] [data-chat-quote-text]')
  const answer = page.locator('[data-moldy-message-role="assistant"] .prose-chat')
  await composer.fill(question)
  const [response] = await Promise.all([
    page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === base + '/runs', wait),
    page.getByRole('button', { name: '전송', exact: true }).last().click(),
  ])
  assert.equal(response.status(), 200)
  const runId = response.request().postDataJSON().runId
  await expect(answer).toContainText('무엇부터 시작해볼까요?', wait)
  await expect(answer).toContainText(greeting, wait)
  await expect(user).toHaveText(maskedQuestion, wait)

  let replay
  await expect.poll(async () => {
    replay = await ctx.api.get(base + '/events?limit=256&runId=' + encodeURIComponent(runId))
    return replay.terminal
  }, wait).toBe(true)
  assert.equal(replay.frames.at(-1)?.event.type, 'RUN_FINISHED')
  const body = replay.frames.filter(f => f.event.type === 'TEXT_MESSAGE_CONTENT').map(f => f.event.delta).join('')
  assert.ok(body.includes(greeting), 'ordinary Korean prose changed in durable reply')
  assert.ok(!JSON.stringify(replay).includes(person), 'personal name in replay')
  await page.reload()
  await expect(answer).toContainText(greeting, wait)
  await expect(user).toHaveText(maskedQuestion, wait)
  const history = await ctx.api.get(base + '/history-page')
  assert.ok(!JSON.stringify(history).includes(person), 'personal name in refreshed history')
  const raw = dbProof(ctx.state, conversation.id, [person, '[이름]', greeting])
  for (const [surface, hits] of Object.entries(raw.hits)) {
    assert.ok(!hits.includes(0), 'personal name persisted in ' + surface)
  }
  assert.ok(raw.hits.conversation_run_inputs?.includes(1), 'missing checked name in queue')
  assert.ok(raw.hits['message_event_chunks.joined']?.includes(2), 'greeting missing from persisted reply')
  assert.equal(raw.runs[0]?.status, 'completed')
  assert.equal(raw.jobs[0]?.state, 'succeeded')
  assert.equal(raw.jobs[0]?.attempts, 1)
  assert.ok(raw.runs[0]?.worker)
  assert.equal(raw.counts.calls, 1)
  await page.screenshot({ path: path.join(ctx.outDir, label + '.png') })
  await writeFile(path.join(ctx.outDir, label + '.aria.yml'), await page.locator('body').ariaSnapshot())
  return { viewport: size, worker: raw.runs[0].worker, usageRows: raw.counts.calls, runId,
    greetingPreserved: true, adjacentPersonMasked: true, storedOriginalHits: 0 }
}

export default async function koreanProse(admin) {
  const org = (await admin.api.get('/api/me/organizations')).find(row => row.is_active)
  const settings = '/api/tenants/' + org.tenant_id + '/guardrails/conversation-gate'
  const original = (await admin.api.get(settings)).configured
  const member = await newMember(admin, admin.context.browser(), org)
  const ctx = memberChatContext(admin, member)
  try {
    const policy = await publishPolicy(admin, { web_mode: 'enforce', prohibit_original: true, required_detector: 'common',
      on_detection: 'redact', output_hold: 'complete', entity_actions: {} })
    assert.equal(policy.effective.web_ingress, 'enforce')
    assert.equal(policy.effective.web_output, 'enforce')
    return {
      desktop: await checkViewport(ctx, { width: 1366, height: 880 }, 'desktop'),
      mobile: await checkViewport(ctx, { width: 390, height: 844 }, 'mobile'),
    }
  } finally {
    await member.context.close()
    await publishPolicy(admin, original)
  }
}
