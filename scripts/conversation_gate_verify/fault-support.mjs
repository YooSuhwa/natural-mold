import assert from 'node:assert/strict'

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

export async function openChat(ctx, name) {
  const agent = await ctx.api.post('/api/agents', {
    name: name + ' ' + Date.now(),
    model_id: await ctx.scriptedModelId(),
    system_prompt: 'Reply briefly.',
  })
  const conversation = await ctx.api.post('/api/agents/' + agent.id + '/conversations', {})
  const path = '/agents/' + agent.id + '/conversations/' + conversation.id
  await ctx.page.goto(path)
  const composer = ctx.page.locator('textarea[data-moldy-composer-input="true"]').last()
  await ctx.expect(composer).toBeEnabled({ timeout: 90_000 })
  return { agent, conversation, composer, path }
}
