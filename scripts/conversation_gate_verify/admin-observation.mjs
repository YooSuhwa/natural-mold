import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { createServer } from 'node:http'
import { once } from 'node:events'

import { dbProof } from './db-proof.mjs'
import { openChat, publishPolicy, request } from './fault-support.mjs'

const companySettings = '/settings/company/guardrails'
const operatorSettings = '/api/guardrail-model-settings'
const webInput = '일반 웹 채팅 텍스트 입력 저장'
const webOutput = '일반 웹 채팅 텍스트 답변·재생'
const unavailable = '필수 한국어 검사기를 사용할 수 없어 처리를 보류합니다.'
const email = 'observation.fixture@example.invalid'
const timeout = 90_000

async function choose(ctx, group, choice) {
  const button = ctx.page.getByRole('group', {name: group, exact: true})
    .getByRole('button', {name: choice, exact: true})
  await ctx.expect(button).toBeEnabled({timeout})
  await button.click()
}

async function save(ctx, policyPath) {
  const [response] = await Promise.all([
    ctx.page.waitForResponse(res => new URL(res.url()).pathname === policyPath && res.request().method() === 'PUT'),
    ctx.page.getByRole('button', {name: '채팅 보호 설정 저장', exact: true}).click(),
  ])
  assert.equal(response.status(), 200)
  return response.json()
}

async function entity(ctx, name, action) {
  await ctx.page.getByRole('combobox', {name: '개인정보 유형', exact: true}).selectOption(name)
  await ctx.page.getByRole('combobox', {name: '선택한 유형의 처리', exact: true}).selectOption(action)
}

async function status(ctx, surface, text) {
  await ctx.expect(ctx.page.locator('dt').filter({hasText: surface}).locator('..').locator('dd'))
    .toContainText(text, {timeout})
}

// A real installation-local Schift endpoint can be supplied for outage/recovery testing.
// The same company policy and detector URL remain published across all three reads.
async function withDetector(ctx, url, test) {
  const upstream = new URL(url)
  assert.equal(upstream.protocol, 'http:')
  assert.equal(upstream.hostname, '127.0.0.1')
  assert.equal(upstream.pathname, '/')
  let available = true
  const server = createServer(async (req, res) => {
    if (!available || !['/healthz', '/detect'].includes(req.url)) {
      res.writeHead(503).end()
      return
    }
    try {
      const chunks = []
      for await (const chunk of req) chunks.push(chunk)
      const result = await fetch(new URL(req.url, upstream), {
        method: req.method,
        headers: {
          'content-type': 'application/json',
          'accept-encoding': 'identity',
          ...(req.headers['x-moldy-required-detector']
            ? {'X-Moldy-Required-Detector': req.headers['x-moldy-required-detector']} : {}),
        },
        body: req.method === 'POST' ? Buffer.concat(chunks) : undefined,
        signal: AbortSignal.timeout(10_000),
      })
      res.writeHead(result.status, {'content-type': 'application/json'}).end(await result.text())
    } catch {
      res.writeHead(503).end()
    }
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  try {
    const saved = await request(ctx, 'PUT', operatorSettings, {
      enabled: true, url: 'http://127.0.0.1:' + server.address().port, credential_id: null,
    })
    assert.equal(saved.status(), 200)
    return await test(value => { available = value })
  } finally {
    await request(ctx, 'DELETE', operatorSettings)
    server.closeAllConnections()
    await new Promise(resolve => server.close(resolve))
  }
}

async function checkReadiness(ctx, path) {
  await ctx.page.goto(companySettings)
  await choose(ctx, '웹 채팅 보호 모드', '강제 적용')
  await choose(ctx, '필수 검사기', '설치 내부의 한국어 모델로 검사')
  const published = await save(ctx, path)
  for (const surface of ['web_ingress', 'web_output']) assert.equal(published.effective[surface], 'paused')
  await status(ctx, webInput, unavailable)
  await status(ctx, webOutput, unavailable)
  await status(ctx, '외부 Agent API', '미적용')
  await ctx.step('disabled-detector-pauses-required-paths')
  const results = [{case: 'disabled', requiredDetectorReady: published.required_detector_ready}]
  assert.equal(published.required_detector_ready, false)
  if (process.env.GATE_VERIFY_DETECTOR_URL) {
    await withDetector(ctx, process.env.GATE_VERIFY_DETECTOR_URL, async setAvailable => {
      let version
      for (const [label, ready] of [['available', true], ['outage', false], ['recovered', true]]) {
        setAvailable(ready)
        await ctx.page.goto('/settings/guardrail-model')
        await ctx.expect(ctx.page.getByTestId('guardrail-model-readiness')).toHaveAttribute('data-status', ready ? 'ready' : 'paused', {timeout})
        await ctx.page.goto(companySettings)
        await status(ctx, webInput, ready ? '강제 적용 중' : unavailable)
        await status(ctx, webOutput, ready ? '강제 적용 중' : unavailable)
        const current = await ctx.api.get(path)
        assert.equal(current.required_detector_ready, ready)
        if (!version) version = current.policy_version
        assert.equal(current.policy_version, version)
        assert.equal(current.effective.web_ingress, ready ? 'enforce' : 'paused')
        assert.equal(current.effective.web_output, ready ? 'enforce' : 'paused')
        await ctx.step('real-detector-' + label)
        results.push({case: label, requiredDetectorReady: ready, policyVersion: version})
      }
    })
  }
  return results
}

async function checkPreview(ctx, policyPath, initial, tenant) {
  await publishPolicy(ctx, initial.configured)
  await ctx.page.goto(companySettings)
  await choose(ctx, '웹 채팅 보호 모드', '강제 적용')
  await entity(ctx, 'EMAIL', 'block')
  await entity(ctx, 'PERSON', 'observe')
  await ctx.expect(ctx.page.getByRole('switch', {name: '원문 보관 금지'})).toBeDisabled()
  await ctx.page.getByRole('button', {name: '답변 전체 검사 후 표시', exact: true}).click()
  const before = await ctx.api.get(policyPath)
  const [previewResponse] = await Promise.all([
    ctx.page.waitForResponse(res => new URL(res.url()).pathname === policyPath + '/preview' && res.request().method() === 'POST'),
    ctx.page.getByRole('button', {name: '예시로 변경 전후 비교', exact: true}).click(),
  ])
  assert.equal(previewResponse.status(), 200)
  const preview = await previewResponse.json()
  assert.ok(preview.sample.length > 0)
  const table = ctx.page.getByRole('table', {name: '경로별 예시 처리 결과', exact: true})
  for (const [surface, label] of [['web_ingress', webInput], ['web_output', webOutput]]) {
    const {before: old, after} = preview.paths[surface]
    assert.equal(old.text, preview.sample)
    assert.equal(after.decision, 'blocked')
    assert.equal(after.text, null)
    const row = table.getByRole('row', {name: new RegExp(label)})
    await ctx.expect(row.getByRole('cell').first()).toContainText(preview.sample)
    await ctx.expect(row.getByRole('cell').last()).toContainText('차단')
  }
  assert.equal(preview.paths.slack_dm.after.decision, 'not_applied')
  assert.equal(preview.paths.slack_channel.after.decision, 'not_applied')
  assert.equal((await ctx.api.get(policyPath)).policy_version, before.policy_version)
  await ctx.step('unsaved-draft-preview')
  const saved = await save(ctx, policyPath)
  assert.deepEqual(saved.configured.entity_actions, {EMAIL:'block', PERSON:'observe'})
  assert.equal(saved.configured.output_hold, 'complete')
  assert.equal(saved.configured.prohibit_original, false)
  await ctx.page.reload()
  await status(ctx, webInput, '강제 적용 중')
  await ctx.expect(ctx.page.getByRole('button', {name: '답변 전체 검사 후 표시', exact: true})).toHaveAttribute('aria-pressed', 'true')
  const type = ctx.page.getByRole('combobox', {name: '개인정보 유형', exact: true})
  const action = ctx.page.getByRole('combobox', {name: '선택한 유형의 처리', exact: true})
  await type.selectOption('EMAIL')
  await ctx.expect(action).toHaveValue('block')
  await type.selectOption('PERSON')
  await ctx.expect(action).toHaveValue('observe')
  await ctx.step('published-company-type-rules')
  // Test the saved name override on a real turn before switching to company-wide observation.
  const {conversation, composer} = await openChat(ctx, 'Gate name observation')
  const nameMessage = '이름: 홍길동. 간단히 답해 주세요.'
  await composer.fill(nameMessage)
  const endpoint = '/api/conversations/' + conversation.id + '/ag-ui/runs'
  const [accepted] = await Promise.all([
    ctx.page.waitForResponse(res => new URL(res.url()).pathname === endpoint && res.request().method() === 'POST'),
    ctx.page.getByRole('button', {name: '전송', exact: true}).last().click(),
  ])
  assert.equal(accepted.status(), 200)
  await ctx.expect(ctx.page.locator('[data-moldy-message-role="assistant"]'))
    .toContainText('E2E scripted document model is ready.', {timeout})
  const log = await ctx.api.get('/api/tenants/' + tenant + '/audit-events?action=conversation.message_send')
  const admitted = log.items.find(row => row.target_id === conversation.id)
  assert.deepEqual(admitted?.metadata, {decision:'allowed', policy_version:saved.policy_version, observed_counts:{PERSON:1}})
  assert.ok(!JSON.stringify(admitted).includes('홍길동'))
  await ctx.page.goto(companySettings)
  // In observe mode with no minima, a common email should yield counts without enforcement.
  await choose(ctx, '웹 채팅 보호 모드', '관찰')
  await entity(ctx, 'EMAIL', 'inherit')
  await entity(ctx, 'PERSON', 'inherit')
  const observed = await save(ctx, policyPath)
  assert.equal(observed.effective.web_ingress, 'observe')
  return {publishedVersion: saved.policy_version, observedVersion: observed.policy_version,
    enforcedTurnObservation: admitted.metadata.observed_counts, preview: preview.paths}
}

async function checkAudit(ctx, tenant, expectedVersion) {
  const {conversation, composer} = await openChat(ctx, 'Gate observation')
  const before = dbProof(ctx.state, conversation.id)
  await composer.fill('E2E_CONVERSATION_GATE ' + email)
  const endpoint = '/api/conversations/' + conversation.id + '/ag-ui/runs'
  const [response] = await Promise.all([
    ctx.page.waitForResponse(res => res.request().method() === 'POST' && new URL(res.url()).pathname === endpoint),
    ctx.page.getByRole('button', {name: '전송', exact: true}).last().click(),
  ])
  assert.equal(response.status(), 200)
  await ctx.expect(ctx.page.locator('[data-moldy-message-role="assistant"]')).toContainText('Gate stream complete.', {timeout})
  await ctx.expect.poll(() => dbProof(ctx.state, conversation.id).jobs.map(job => job.state), {timeout}).toEqual(['succeeded'])
  const db = dbProof(ctx.state, conversation.id, [email])
  assert.equal(db.counts.receipts, 1)
  assert.equal(db.counts.inputs, 1)
  assert.equal(db.fixtureCalls - before.fixtureCalls, 1)
  assert.equal(db.fixtureCallsByProcess['backend.log'], before.fixtureCallsByProcess['backend.log'])
  assert.ok(db.hits.conversation_run_inputs?.includes(0), 'ordinary observation preserves allowed input')
  const auditPath = '/api/tenants/' + tenant + '/audit-events?action=conversation.message_send'
  const detail = (await ctx.api.get(auditPath)).items.filter(row => row.target_id === conversation.id)
  assert.equal(detail.length, 1)
  const [event] = detail
  assert.ok(!JSON.stringify(event).includes(email))
  assert.deepEqual(event.metadata, {decision:'allowed', policy_version:expectedVersion, observed_counts:{EMAIL:1}})
  const summary = (await ctx.api.get(auditPath + '&view=summary')).items.find(row => row.id === event.id)
  assert.deepEqual(summary.metadata, event.metadata)
  await ctx.page.goto('/settings/company/audit')
  const row = ctx.page.getByRole('button').filter({hasText: 'conversation.message_send'}).first()
  await row.click({timeout})
  const panel = ctx.page.getByRole('complementary').filter({hasText: '관찰된 개인정보'})
  await ctx.expect(panel).toContainText('이메일')
  await ctx.expect(panel).toContainText('1건')
  await ctx.expect(panel).not.toContainText(email)
  await ctx.step('body-free-observation-audit')
  return {decision: event.metadata.decision, observedCounts: event.metadata.observed_counts, workerModelCalls: 1}
}

async function checkMember(ctx, org, policyPath) {
  const address = 'member-' + randomUUID() + '@moldy.dev'
  const inv = await ctx.api.post('/api/orgs/' + org.id + '/invitations', {email:address, role:'member'})
  const member = await ctx.context.browser().newContext({baseURL:ctx.appUrl, locale:'ko-KR'})
  try {
    const registered = await member.request.post(ctx.apiUrl + '/api/auth/register', {
      data:{email:address, password:'Verify-' + randomUUID() + '!', name:'Verify Member', invitation_token:inv.token},
    })
    assert.equal(registered.status(), 201)
    const {csrf_token: csrf} = await registered.json()
    const page = await member.newPage()
    await page.goto(companySettings)
    await ctx.expect(page.getByRole('group', {name:'웹 채팅 보호 모드'}).getByRole('button', {name:'관찰'})).toBeDisabled({timeout})
    await ctx.expect(page.getByRole('button', {name:'채팅 보호 설정 저장'})).toHaveCount(0)
    await ctx.expect(page.getByRole('button', {name:'예시로 변경 전후 비교'})).toHaveCount(0)
    const settings = await member.request.get(ctx.apiUrl + policyPath)
    assert.equal(settings.status(), 200)
    const data = (await settings.json()).configured
    const headers = {'X-CSRF-Token':csrf, 'If-Match':settings.headers().etag}
    const update = await member.request.put(ctx.apiUrl + policyPath, {data, headers})
    assert.equal(update.status(), 403)
    const preview = await member.request.post(ctx.apiUrl + policyPath + '/preview', {data, headers})
    assert.equal(preview.status(), 403)
    const audit = await member.request.get(ctx.apiUrl + '/api/tenants/' + org.tenant_id + '/audit-events?view=summary')
    assert.equal(audit.status(), 403)
    return {read:settings.status(), update:update.status(), preview:preview.status(), audit:audit.status()}
  } finally {
    await member.close()
  }
}

async function checkConcurrentDraft(ctx, policyPath) {
  await ctx.page.goto(companySettings)
  const partial = ctx.page.getByRole('button', {name: '검사를 마친 부분부터 표시', exact: true})
  const saveButton = ctx.page.getByRole('button', {name: '채팅 보호 설정 저장', exact: true})
  await partial.click({timeout})
  await ctx.expect(saveButton).toBeEnabled()
  const other = await ctx.context.newPage()
  try {
    await other.goto(companySettings)
    const second = {...ctx, page:other}
    await choose(second, '웹 채팅 보호 모드', '강제 적용')
    const published = await save(second, policyPath)
    await ctx.page.bringToFront()
    // The mounted operator form periodically rereads effective state while its draft is dirty.
    const reload = ctx.page.getByRole('button', {name: '초안을 버리고 최신 설정 불러오기', exact: true})
    await ctx.expect(reload).toBeVisible({timeout})
    await ctx.expect(saveButton).toBeDisabled()
    await ctx.expect(partial).toHaveAttribute('aria-pressed', 'true')
    await status(ctx, webInput, '강제 적용 중')
    assert.equal((await ctx.api.get(policyPath)).policy_version, published.policy_version)
    await ctx.step('concurrent-draft-kept-until-reload')
    await reload.click()
    await ctx.expect(reload).toHaveCount(0)
    await ctx.expect(saveButton).toBeDisabled()
    await ctx.expect(ctx.page.getByRole('button', {name: '답변 전체 검사 후 표시', exact: true}))
      .toHaveAttribute('aria-pressed', 'true')
    assert.equal((await ctx.api.get(policyPath)).policy_version, published.policy_version)
    return {draftKept: true, staleSaveDisabled: true, winningVersion: published.policy_version}
  } finally {
    await other.close()
  }
}

export default async function run(ctx) {
  const org = (await ctx.api.get('/api/me/organizations')).find(row => row.is_active)
  const path = '/api/tenants/' + org.tenant_id + '/guardrails/conversation-gate'
  const initial = await ctx.api.get(path)
  assert.equal(initial.configured.web_mode, 'off', 'start in a private, freshly seeded company')
  try {
    const readiness = await checkReadiness(ctx, path)
    const preview = await checkPreview(ctx, path, initial, org.tenant_id)
    const audit = await checkAudit(ctx, org.tenant_id, preview.observedVersion)
    const member = await checkMember(ctx, org, path)
    const concurrentDraft = await checkConcurrentDraft(ctx, path)
    return {readiness, preview, audit, member, concurrentDraft}
  } finally {
    await publishPolicy(ctx, initial.configured)
  }
}
