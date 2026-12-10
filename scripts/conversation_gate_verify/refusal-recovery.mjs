import assert from 'node:assert/strict'
import { dbProof } from './db-proof.mjs'
import { openChat, publishPolicy } from './fault-support.mjs'

const blockedInput = 'blocked-turn@example.invalid'
const refusedInput = 'E2E_CHAT_SAFETY_REFUSAL'
const blockedNotice = '개인정보 보호 정책에 따라 이 메시지를 처리할 수 없어요.'
const providerNotice = /모델의 안전 정책에 따라 이 요청에는 답변하지 않았습니다/
const answer = 'E2E scripted document model is ready.'

async function send(ctx, chat, text, status) {
  const url = ctx.apiUrl + '/api/conversations/' + chat.conversation.id + '/ag-ui/runs'
  const pending = ctx.page.waitForResponse(
    response => response.request().method() === 'POST' && response.url() === url,
    {timeout: 60_000},
  )
  await chat.composer.fill(text)
  await chat.composer.press('Enter')
  const response = await pending
  assert.equal(response.status(), status)
  return response
}

async function expectReply(ctx, text) {
  const reply = ctx.page.locator('[data-moldy-message-role="assistant"]').filter({hasText: text})
  await ctx.expect(reply.last()).toBeVisible({timeout: 40_000})
  return reply
}

function policyStatus(ctx) {
  return ctx.page.getByRole('status').filter({hasText: blockedNotice})
}

export default async function refusalRecovery(ctx) {
  await publishPolicy(ctx, {
    web_mode: 'enforce',
    prohibit_original: true,
    on_detection: 'block',
    required_detector: 'common',
    output_hold: 'complete',
    entity_actions: {},
  })

  const blocked = await openChat(ctx, 'Policy notice')
  const response = await send(ctx, blocked, blockedInput, 422)
  assert.equal((await response.json()).error.code, 'CONVERSATION_GATE_POLICY_BLOCKED')
  await ctx.expect(policyStatus(ctx)).toBeInViewport({ratio: 1})
  await ctx.step('gate-notice')
  const blockedProof = dbProof(ctx.state, blocked.conversation.id, [blockedInput])
  assert.equal(blockedProof.counts.inputs, 0)
  assert.equal(blockedProof.counts.runs, 0)
  assert.deepEqual(blockedProof.hits, {})
  await send(ctx, blocked, '안녕', 200)
  await expectReply(ctx, answer)
  await ctx.expect(policyStatus(ctx)).toHaveCount(0)
  await ctx.step('after-gate-notice')

  const refused = await openChat(ctx, 'Model safety notice')
  await send(ctx, refused, refusedInput, 200)
  await expectReply(ctx, providerNotice)
  await ctx.step('model-safety-notice')
  await ctx.page.reload()
  await expectReply(ctx, providerNotice)
  await ctx.expect(refused.composer).toBeEnabled({timeout: 40_000})
  await send(ctx, refused, '안녕', 200)
  await expectReply(ctx, answer)
  const notices = await expectReply(ctx, providerNotice)
  await ctx.expect(notices).toHaveCount(1)
  await ctx.step('after-model-safety-notice')
  const refusedProof = dbProof(ctx.state, refused.conversation.id)
  assert.equal(refusedProof.counts.inputs, 2)
  assert.equal(refusedProof.counts.runs, 2)
  assert.equal(refusedProof.counts.jobs, 2)

  const blockedOutput = await openChat(ctx, 'Output policy notice')
  await send(ctx, blockedOutput, 'E2E_CONVERSATION_GATE', 200)
  await ctx.expect(policyStatus(ctx)).toBeInViewport({
    ratio: 1,
    timeout: 40_000,
  })
  await expectReply(ctx, blockedNotice)
  await ctx.expect(ctx.page.getByRole('button', {name: '다시 시도', exact: true})).toHaveCount(0)
  await ctx.expect(ctx.page.getByText('fixture.output@example.invalid')).toHaveCount(0)
  await ctx.step('output-gate-notice')
  const outputProof = dbProof(ctx.state, blockedOutput.conversation.id, [
    'fixture.output@example.invalid',
  ])
  assert.deepEqual(outputProof.hits, {})
  await send(ctx, blockedOutput, '안녕', 200)
  await expectReply(ctx, answer)
  await ctx.step('after-output-gate-notice')

  return {policyNotice: true, outputNotice: true, providerNoticeReplayed: true, cleanFollowups: 3,
    acceptedProviderConversationRuns: refusedProof.counts.runs}
}
