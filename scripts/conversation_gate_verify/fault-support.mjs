import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'

export async function request(ctx, method, path, data, headers = {}) {
  const url = new URL(path, ctx.apiUrl).href
  const csrf = (await ctx.context.cookies(url)).find(cookie => cookie.name === 'moldy_csrf')
  return ctx.context.request.fetch(url, {
    method,
    ...(data === undefined ? {} : { data }),
    headers: {
      ...(method !== 'GET' && csrf ? { 'X-CSRF-Token': csrf.value } : {}),
      ...headers,
    },
    timeout: 90_000,
  })
}

export async function publishPolicy(ctx, desired) {
  const orgs = await ctx.api.get('/api/me/organizations')
  const tenant = (orgs.find(org => org.is_active) ?? orgs[0]).tenant_id
  const path = '/api/tenants/' + tenant + '/guardrails/conversation-gate'
  const previous = await request(ctx, 'GET', path)
  assert.equal(previous.status(), 200)
  const { configured } = await previous.json()
  const next = { ...configured, ...desired }
  const saved = await request(ctx, 'PUT', path, next, { 'If-Match': previous.headers().etag })
  assert.equal(saved.status(), 200, 'company admin can publish the gate policy')
  const result = await saved.json()
  assert.deepEqual(result.configured, next)
  return result
}

export async function newMember(admin, browser, org) {
  const email = `reader-${randomUUID()}@moldy.dev`
  const invitation = await admin.api.post(`/api/orgs/${org.id}/invitations`, { email, role: 'member' })
  const context = await browser.newContext({ baseURL: admin.appUrl, locale: 'ko-KR' })
  try {
    const registered = await context.request.post(`${admin.apiUrl}/api/auth/register`, {
      data: { email, password: `Verify-${randomUUID()}!`, name: 'Reader verification', invitation_token: invitation.token },
    })
    assert.ok(registered.ok(), 'invited member registration HTTP ' + registered.status())
    const { user, csrf_token: csrfToken } = await registered.json()
    assert.equal(user.is_super_user, false)
    const organizations = await context.request.get(admin.apiUrl + '/api/me/organizations')
    assert.equal(organizations.status(), 200)
    const membership = (await organizations.json()).find(row => row.id === org.id && row.tenant_id === org.tenant_id)
    assert.ok(membership && !membership.roles.includes('admin'), 'invited user must be an ordinary member')
    if (!membership.is_active) {
      const selected = await context.request.post(admin.apiUrl + '/api/me/active-org', {
        headers: {'X-CSRF-Token': csrfToken}, data: {org_id: org.id},
      })
      assert.ok(selected.ok(), 'select the invited organization')
    }
    await context.addInitScript(() => sessionStorage.setItem('moldy.onboarding_dismissed', '1'))
    return { context, user, csrfToken, page: await context.newPage() }
  } catch (error) {
    await context.close()
    throw error
  }
}

export function memberChatContext(admin, member) {
  const ctx = {...admin, page: member.page, context: member.context}
  async function json(method, path, data) {
    const response = await request(ctx, method, path, data)
    assert.ok(response.ok(), 'member ' + method + ' ' + path.split('?')[0] + ' HTTP ' + response.status())
    return response.json()
  }
  return {...ctx, api: {get: path => json('GET', path), post: (path, data) => json('POST', path, data)}}
}

export async function openChat(ctx, name, systemPrompt = 'Reply briefly.') {
  const agent = await ctx.api.post('/api/agents', {
    name: name + ' ' + Date.now(),
    model_id: await ctx.scriptedModelId(),
    system_prompt: systemPrompt,
  })
  const conversation = await ctx.api.post('/api/agents/' + agent.id + '/conversations', {})
  const path = '/agents/' + agent.id + '/conversations/' + conversation.id
  await ctx.page.goto(path)
  const composer = ctx.page.locator('textarea[data-moldy-composer-input="true"]').last()
  await ctx.expect(composer).toBeEnabled({ timeout: 90_000 })
  return { agent, conversation, composer, path }
}
