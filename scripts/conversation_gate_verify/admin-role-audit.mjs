import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { request } from './fault-support.mjs'

const audit = '/settings/company/audit'
const timeout = 60_000
const grant = 'tenant.role_grant'
const revoke = 'tenant.role_revoke'

async function register(ctx, name, org, role) {
  const email = 'role-' + randomUUID() + '@moldy.dev'
  const password = 'Verify-' + randomUUID() + '!'
  const invite = org && await ctx.api.post('/api/orgs/' + org.id + '/invitations', {email, role})
  const context = await ctx.context.browser().newContext()
  try {
    const response = await context.request.post(ctx.apiUrl + '/api/auth/register', {
      data: {email, password, name, ...(invite ? {invitation_token: invite.token} : {})},
    })
    assert.equal(response.status(), 201, 'provision an ordinary account')
    const {user} = await response.json()
    assert.equal(user.is_super_user, false)
    return {id: user.id, name: user.display_name, email, password}
  } finally {
    await context.close()
  }
}

async function login(ctx, actor) {
  await ctx.page.goto(ctx.apiUrl + '/api/health')
  await ctx.context.clearCookies()
  await ctx.page.goto('/login')
  await ctx.page.locator('#login-email').fill(actor.email)
  await ctx.page.locator('#login-password').fill(actor.password)
  await ctx.page.getByRole('button', {name: '로그인', exact: true}).click()
  await ctx.page.waitForURL(url => url.pathname === '/', {timeout})
  const me = await ctx.api.get('/api/auth/me')
  assert.equal(me.id, actor.id)
  return (await ctx.api.get('/api/me/organizations')).find(org => org.is_active)
}

async function changeAuditor(ctx, tenant, actor, assign) {
  // A fresh directory view obtains the current company If-Match after the previous mutation.
  await ctx.page.goto('/settings/company/members')
  const label = assign ? actor.name + ' 님을 회사 감사자로 지정' : actor.name + ' 님의 회사 감사자 해제'
  const [response] = await Promise.all([
    ctx.page.waitForResponse(res => res.request().method() === 'PUT' &&
      new URL(res.url()).pathname === '/api/tenants/' + tenant + '/roles/' + actor.id, {timeout}),
    ctx.page.getByRole('button', {name: label, exact: true}).click({timeout}),
  ])
  assert.equal(response.status(), 200, 'change the company auditor role from its member row')
  assert.deepEqual((await response.json()).roles, assign ? ['auditor'] : [])
}

async function checkFeed(ctx, api, wanted) {
  await ctx.page.goto(audit)
  const filter = ctx.page.getByRole('textbox', {name: '기능', exact: true})
  for (const [action, eventID] of Object.entries(wanted)) {
    await filter.fill(action, {timeout})
    const [res] = await Promise.all([
      ctx.page.waitForResponse(r => {
        const url = new URL(r.url())
        return url.pathname === api && url.searchParams.get('action') === action &&
          url.searchParams.get('view') === 'summary'
      }, {timeout}),
      ctx.page.getByRole('button', {name: '필터 적용', exact: true}).click(),
    ])
    assert.equal(res.status(), 200)
    const {items} = await res.json()
    const event = items.find(row => row.id === eventID)
    assert.equal(event?.action, action, 'the filtered company feed contains this precise role change')
    assert.equal(event.target_type, 'tenant_role')
    for (const field of ['target_id', 'target_name_snapshot', 'actor_email_snapshot', 'ip_address', 'user_agent']) {
      assert.equal(event[field], null, 'summary field ' + field)
    }
    const button = ctx.page.getByRole('button').filter({hasText: eventID})
    await button.click({timeout})
    const detail = ctx.page.getByRole('complementary').filter({hasText: '이벤트 ID'})
    await ctx.expect(detail).toContainText(eventID)
    await ctx.expect(detail).toContainText(action)
  }
}

async function expectDenied(ctx, api) {
  assert.equal((await request(ctx, 'GET', api + '?view=summary')).status(), 403)
  await ctx.page.goto(audit)
  await ctx.expect(ctx.page.getByText('회사 관리자와 감사자만 회사 감사 기록을 볼 수 있습니다.', {exact:true}))
    .toBeVisible({timeout})
  await ctx.expect(ctx.page.getByRole('button', {name: '필터 적용'})).toHaveCount(0)
}

export default async function run(ctx) {
  const company = (await ctx.api.get('/api/me/organizations')).find(org => org.is_active)
  const tenant = company.tenant_id
  const api = '/api/tenants/' + tenant + '/audit-events'
  const reader = await register(ctx, 'Auditor ' + randomUUID().slice(0, 8), company, 'member')
  const target = await register(ctx, 'Org admin ' + randomUUID().slice(0, 8), company, 'admin')
  // An uninvited signup gets its own company in the multi-tenant, personal-registration lane.
  const foreign = await register(ctx, 'Other company ' + randomUUID().slice(0, 8))
  const controller = await ctx.context.browser().newContext({
    baseURL: ctx.appUrl, locale: 'ko-KR', storageState: await ctx.context.storageState(),
  })
  try {
    await changeAuditor(ctx, tenant, reader, true)
    await changeAuditor(ctx, tenant, target, true)
    await changeAuditor(ctx, tenant, target, false)
    const ids = {}
    for (const action of [grant, revoke]) {
      const page = await ctx.api.get(api + '?view=detail&action=' + action)
      const rows = page.items.filter(row => row.target_type === 'tenant_role' && row.target_id === target.id)
      assert.equal(rows.length, 1, action + ' for the new target must be company-scoped')
      assert.deepEqual(rows[0].metadata.roles, ['auditor'])
      ids[action] = rows[0].id
    }
    await checkFeed(ctx, api, ids)
    await ctx.step('admin-opens-scoped-role-changes')
    const auditorOrg = await login(ctx, reader)
    assert.equal(auditorOrg.tenant_id, tenant)
    assert.equal((await ctx.api.get('/api/tenants/' + tenant)).access, 'auditor')
    await checkFeed(ctx, api, ids)
    await ctx.step('auditor-filters-grant-and-revoke')

    const controlPage = await controller.newPage()
    await changeAuditor({...ctx, page: controlPage}, tenant, reader, false)
    await expectDenied(ctx, api)
    await ctx.step('revoked-auditor-cannot-read')
    const orgAdmin = await login(ctx, target)
    assert.ok(orgAdmin.roles.includes('admin'))
    assert.equal((await ctx.api.get('/api/tenants/' + tenant)).access, 'member')
    await expectDenied(ctx, api)
    await ctx.step('organization-admin-cannot-read-company-audit')

    const foreignOrg = await login(ctx, foreign)
    assert.notEqual(foreignOrg.tenant_id, tenant, 'this journey requires two independent companies')
    assert.equal((await ctx.api.get('/api/tenants/' + foreignOrg.tenant_id)).access, 'admin')
    const foreignAudit = '/api/tenants/' + foreignOrg.tenant_id + '/audit-events'
    for (const [action, id] of Object.entries(ids)) {
      const own = await ctx.api.get(foreignAudit + '?view=summary&action=' + action)
      assert.ok(own.items.every(row => row.id !== id))
      const other = await request(ctx, 'GET', api + '?view=summary&action=' + action)
      assert.equal(other.status(), 404)
    }
    await ctx.page.goto(audit)
    await ctx.expect(ctx.page.getByRole('textbox', {name:'기능', exact:true})).toBeVisible({timeout})
    for (const id of Object.values(ids)) await ctx.expect(ctx.page.getByText(id, {exact:true})).toHaveCount(0)
    await ctx.step('separate-company-audit')
    return {companyRoleEvents: ids, adminSummary:200, auditorSummary:200, revokedAuditor:403,
      organizationAdmin:403, otherCompanyCrossRead:404, otherCompanyOwnFeed:200}
  } finally {
    await controller.close()
  }
}
