import { createHash, randomUUID } from 'node:crypto'
import type { APIRequestContext, Page, Request } from '@playwright/test'
import { companyPolicyUrl } from './helpers/company-guardrails'
import {
  API_BASE,
  dismissWelcomeDialogs,
  E2E_USER_NAME,
  expect,
  isRecord,
  loginApi,
  test,
} from './fixtures'
import {
  approveExecuteInSkill,
  expectFinalTextVisible,
  records,
  REPORT_FILE,
  sendMessage,
  setupLangGraphV3Agent,
  stringField,
  waitForArtifact,
} from './langgraph-v3-helpers'

const empty = { cookies: [], origins: [] }

async function allowFileSharing(
  request: APIRequestContext,
  url: string,
  headers: Record<string, string>,
) {
  if (!process.env.MOLDY_TEST_RUN_ROOT || process.env.E2E_PROTECTED_HTTPS !== '1') {
    throw new Error('File sharing requires an isolated HTTPS test installation')
  }
  const gate = await request.get(url)
  expect(gate.status()).toBe(200)
  const { configured } = await gate.json()
  const version = gate.headers().etag
  expect(version).toBeTruthy()
  const response = await request.put(url, {
    headers: { ...headers, 'If-Match': version },
    data: { ...configured, web_mode: 'off', prohibit_original: false },
  })
  expect(response.status()).toBe(200)
  expect(await response.json()).toMatchObject({ effective: { web_output: 'off' } })
  return async (admin: APIRequestContext) => {
    const csrf = await loginApi(admin)
    const current = await admin.get(url)
    expect(current.status()).toBe(200)
    const restored = await admin.put(url, {
      headers: { ...csrf, 'If-Match': current.headers().etag },
      data: configured,
    })
    expect(restored.status()).toBe(200)
    expect((await restored.json()).configured).toEqual(configured)
  }
}

let restoreGate: Awaited<ReturnType<typeof allowFileSharing>> | undefined

test.beforeAll(async ({ request }) => {
  const headers = await loginApi(request)
  const policy = await companyPolicyUrl(request)
  restoreGate = await allowFileSharing(request, policy + '/conversation-gate', headers)
})

test.afterAll(async ({ request }) => {
  await restoreGate?.(request)
})

async function read(page: Page, path: string, status: number, previous?: string) {
  const result = await page.evaluate(async (url) => {
    const response = await fetch(url)
    const bytes = await response.arrayBuffer()
    return {
      status: response.status,
      policy: response.headers.get('cache-control'),
      id: response.headers.get('x-request-id'),
      hash: Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), (x) =>
        x.toString(16).padStart(2, '0'),
      ).join(''),
      leaked:
        !response.ok &&
        /LangGraph v3 E2E Report|protected original|주간 보고서 작성/.test(
          new TextDecoder().decode(bytes),
        ),
    }
  }, path)
  expect(result.status).toBe(status)
  expect(result.policy).toBe('private, no-store')
  expect(result.id).toBeTruthy()
  expect(result.id).not.toBe(previous)
  expect(result.leaked).toBe(false)
  return result
}

test('F1 F2 logout and account change invalidate an upload in both tabs', async ({ browser }) => {
  const context = await browser.newContext({ storageState: empty })
  try {
    const headers = await loginApi(context.request)
    const bytes = Buffer.from('protected original')
    const upload = await context.request.post(API_BASE + '/api/uploads', {
      headers,
      multipart: { file: { name: 'report.txt', mimeType: 'text/plain', buffer: bytes } },
    })
    expect(upload.status()).toBe(201)
    const path = (await upload.json()).url + '?cv=2'
    const page = await context.newPage()
    const other = await context.newPage()
    for (const tab of [page, other]) {
      await dismissWelcomeDialogs(tab)
      await tab.goto(API_BASE + '/')
      await expect(tab.getByRole('button', { name: E2E_USER_NAME }).first()).toBeVisible()
    }
    for (const tab of [page, other]) {
      await tab.evaluate(() => {
        sessionStorage.setItem('document:' + crypto.randomUUID(), 'pending')
        sessionStorage.setItem('display-pref', 'wide')
      })
    }
    const before = await read(other, path, 200)
    expect(before.hash).toBe(createHash('sha256').update(bytes).digest('hex'))
    await page.getByRole('button', { name: E2E_USER_NAME }).first().click()
    await page.getByRole('menuitem', { name: '로그아웃' }).click()
    for (const tab of [page, other])
      await expect(tab.locator('#login-email')).toBeVisible({ timeout: 15000 })
    for (const tab of [page, other]) {
      expect(
        await tab.evaluate(() =>
          Object.keys(sessionStorage).filter((key) => key.startsWith('document:')),
        ),
      ).toEqual([])
      expect(await tab.evaluate(() => sessionStorage.getItem('display-pref'))).toBe('wide')
    }
    const denied = await read(other, path, 401, before.id ?? '')
    const registration = await context.request.post(API_BASE + '/api/auth/register', {
      data: { name: '준호', email: randomUUID() + '@example.com', password: randomUUID() },
    })
    expect(registration.status()).toBe(201)
    await read(other, path, 404, denied.id ?? '')
    const own = await context.request.post(API_BASE + '/api/uploads', {
      headers: { 'X-CSRF-Token': (await registration.json()).csrf_token },
      multipart: {
        file: { name: 'report.txt', mimeType: 'text/plain', buffer: Buffer.from('my report') },
      },
    })
    expect(own.status()).toBe(201)
    expect((await read(other, (await own.json()).url + '?cv=2', 200)).hash).toBe(
      createHash('sha256').update('my report').digest('hex'),
    )
  } finally {
    await context.close()
  }
})

for (const action of ['preview', 'download'] as const) {
  test('F4 @protected-webkit revoke a shared ' + action, async ({ request, browser, page }) => {
    test.setTimeout(210000)
    const setup = await setupLangGraphV3Agent(request)
    const { conversationId: id, parentAgentId: agent } = setup
    const route = '/agents/' + agent + '/conversations/' + id
    await page.goto(route)
    await sendMessage(page, 'E2E_LANGGRAPH_V3 subagent=' + setup.childRuntimeName)
    await approveExecuteInSkill(page)
    await expectFinalTextVisible(page)
    await waitForArtifact(request, id, REPORT_FILE)
    const owner = '/api/conversations/' + id
    const share = await request.post(API_BASE + owner + '/share', { headers: setup.csrfHeaders })
    expect(share.ok()).toBe(true)
    const token = (await share.json()).share_token
    const root = '/api/shares/' + token
    const guest = await browser.newContext({ storageState: empty })
    try {
      const visitor = await guest.newPage()
      let privateRequests = 0
      visitor.on('request', (r) => {
        if (
          /^\/api\/(agents|artifacts|conversations|uploads|builder)\//.test(
            new URL(r.url()).pathname,
          )
        )
          privateRequests++
      })
      await visitor.goto(API_BASE + '/shared/' + token)
      await expect(visitor.locator('[data-slot="moldy-shared-transcript"]')).toBeVisible()
      if (action === 'preview') {
        await guest.setOffline(true)
        await visitor.evaluate(() => window.dispatchEvent(new Event('focus')))
        const retry = visitor.getByRole('button', { name: '다시 시도', exact: true })
        await expect(retry).toBeVisible()
        await expect(visitor.locator('[data-slot="moldy-shared-transcript"]')).toHaveCount(0)
        await guest.setOffline(false)
        await retry.click()
        await expect(visitor.locator('[data-slot="moldy-shared-transcript"]')).toBeVisible()
      }
      const list = await guest.request.get(API_BASE + root + '/artifacts')
      expect(list.status()).toBe(200)
      const item = records(await list.json(), 'shared files').find(
        (row) => row.display_name === REPORT_FILE,
      )
      if (!isRecord(item)) throw new Error('Missing published report')
      const aid = stringField(item, 'id', 'shared report')
      const card = root + '/artifacts/' + aid
      const paths = [
        root,
        root + '/messages',
        root + '/artifacts',
        card,
        card + '/content',
        card + '/download',
      ].map((p) => p + '?cv=2')
      const ids: string[] = []
      for (const path of paths) ids.push((await read(visitor, path, 200)).id ?? '')
      const download = owner + '/artifacts/' + aid + '/download?cv=2'
      const original = await read(page, download, 200)
      const current = await read(visitor, paths[5], 200, ids[5])
      expect(current.hash).toBe(original.hash)
      let ownerHash = original.hash
      if (action === 'preview') {
        const preview = await visitor.evaluate(
          async (url) => (await (await fetch(url)).text()).includes('LangGraph v3 E2E Report'),
          paths[4],
        )
        expect(preview).toBe(true)
        const headers = setup.csrfHeaders
        const url = API_BASE + '/api/artifacts/' + aid + '/proposals'
        const staged = await request.post(url, {
          headers,
          data: {
            mode: 'edit',
            target_conversation_id: id,
            request_id: randomUUID(),
            base_version_id: item.version_id,
            changes: [
              { op: 'replace', before: 'LangGraph v3 E2E Report', value: 'Revised report' },
            ],
          },
        })
        expect(staged.status()).toBe(202)
        const { proposal_id, request_id, base_version_id, digest } = await staged.json()
        const committed = await request.post(url + '/' + proposal_id + '/commit', {
          headers,
          data: { request_id, base_version_id, digest },
        })
        expect(committed.status()).toBe(201)
        ownerHash = (await read(page, download, 200, original.id ?? '')).hash
        expect(ownerHash).not.toBe(original.hash)
        expect((await read(visitor, paths[5], 200, current.id ?? '')).hash).toBe(original.hash)
      } else {
        await visitor.evaluate((url) => {
          const a = document.createElement('a')
          a.href = url
          a.download = 'report.txt'
          a.textContent = '보고서 저장'
          document.body.append(a)
        }, paths[5])
        const [file] = await Promise.all([
          visitor.waitForEvent('download', { timeout: 15000 }),
          visitor.getByText('보고서 저장', { exact: true }).click(),
        ])
        const stream = await file.createReadStream()
        const hash = createHash('sha256')
        for await (const part of stream) hash.update(part)
        expect(hash.digest('hex')).toBe(original.hash)
      }
      expect(privateRequests).toBe(0)
      const historyTab = await guest.newPage()
      await historyTab.goto(API_BASE + '/shared/' + token)
      const historyTranscript = historyTab.locator('[data-slot="moldy-shared-transcript"]')
      await expect(historyTranscript).toBeVisible()
      await historyTab.goto('about:blank')
      await visitor.bringToFront()
      const row = page.locator('[data-chat-session-href="' + route + '"]')
      await row.getByRole('button', { name: '대화 메뉴' }).click()
      await page.getByRole('menuitem', { name: '공유', exact: true }).click()
      const revoked = page.waitForResponse(
        (r) => r.request().method() === 'DELETE' && new URL(r.url()).pathname === owner + '/share',
      )
      await page.getByRole('button', { name: '공유 해제', exact: true }).click()
      expect((await revoked).status()).toBe(204)
      await historyTab.bringToFront()
      await historyTab.goBack()
      await expect(historyTab.getByText('공유된 대화를 찾을 수 없어요')).toBeVisible()
      await expect(historyTranscript).toHaveCount(0)
      await historyTab.close()
      await visitor.bringToFront()
      await visitor.evaluate(() => window.dispatchEvent(new Event('focus')))
      await expect(visitor.getByText('공유된 대화를 찾을 수 없어요')).toBeVisible()
      await expect(visitor.locator('[data-slot="moldy-shared-transcript"]')).toHaveCount(0)
      await expect(visitor.getByRole('button', { name: '다시 시도', exact: true })).toHaveCount(0)
      for (const [i, path] of paths.entries()) await read(visitor, path, 404, ids[i])
      expect((await read(page, download, 200, original.id ?? '')).hash).toBe(ownerHash)
      if (action === 'preview') {
        const republished = await request.post(API_BASE + owner + '/share', {
          headers: setup.csrfHeaders,
        })
        expect(republished.ok()).toBe(true)
        const next = (await republished.json()).share_token
        expect(next !== token).toBe(true)
        expect((await read(visitor, paths[5].replace(token, next), 200)).hash).toBe(ownerHash)
        await read(visitor, paths[5], 404)
      }
      await visitor.goto(API_BASE + '/shared/' + token)
      await expect(visitor.locator('.moldy-error-icon')).toBeVisible()
      await expect(visitor.locator('[data-slot="moldy-shared-transcript"]')).toHaveCount(0)
      expect(privateRequests).toBe(0)
    } finally {
      await guest.close()
    }
  })
}

test('F3 F8 S4 resume after logout and isolate a pending document edit across companies', async ({
  page,
}) => {
  test.setTimeout(210000)
  const api = page.request
  const setup = await setupLangGraphV3Agent(api)
  const id = setup.conversationId
  const route = '/agents/' + setup.parentAgentId + '/conversations/' + id
  await page.goto(route)
  await sendMessage(page, 'E2E_LANGGRAPH_V3 subagent=' + setup.childRuntimeName)
  await expect(page.getByTestId('approval-approve-button').last()).toBeVisible({ timeout: 60000 })
  await page.getByRole('button', { name: E2E_USER_NAME }).first().click()
  await page.getByRole('menuitem', { name: '로그아웃' }).click()
  await expect(page.locator('#login-email')).toBeVisible({ timeout: 15000 })
  expect((await api.get(API_BASE + '/api/conversations/' + id + '/artifacts')).status()).toBe(401)
  const headers = await loginApi(api)
  await page.goto(route)
  await approveExecuteInSkill(page)
  await expectFinalTextVisible(page)
  await waitForArtifact(api, id, REPORT_FILE)
  const list = await api.get(API_BASE + '/api/conversations/' + id + '/artifacts')
  const report = records(await list.json(), 'report list').find(
    (row) => row.display_name === REPORT_FILE,
  )
  if (!report) throw new Error('Missing resumed report')
  const asset = '/api/artifacts/' + stringField(report, 'id', 'report')
  const v1 = stringField(report, 'version_id', 'report')
  const proposals = asset + '/proposals'
  const staged = await api.post(API_BASE + proposals, {
    headers,
    data: {
      mode: 'edit',
      target_conversation_id: id,
      request_id: randomUUID(),
      base_version_id: v1,
      changes: [
        { op: 'replace', before: 'LangGraph v3 E2E Report', value: 'Company A revised report' },
      ],
    },
  })
  expect(staged.status()).toBe(202)
  const { proposal_id, request_id, base_version_id, digest } = await staged.json()
  const confirm = { headers, data: { request_id, base_version_id, digest } }
  const proposal = proposals + '/' + proposal_id
  const commit = API_BASE + proposal + '/commit'
  const oldFile = asset + '/download?version_id=' + v1 + '&cv=2'
  const sources = [
    oldFile,
    asset + '/content?full_text=true&version_id=' + v1 + '&cv=2',
    asset + '/versions?cv=2',
    proposal + '?cv=2',
    proposal + '/preview?cv=2',
  ]
  const previous = []
  for (const source of sources) previous.push(await read(page, source, 200))
  expect(previous[0].hash).toBe(previous[1].hash)
  expect(previous[4].hash).not.toBe(previous[0].hash)

  const me = await (await api.get(API_BASE + '/api/auth/me')).json()
  const orgs = async () =>
    records(await (await api.get(API_BASE + '/api/me/organizations')).json(), 'organizations')
  const home = (await orgs()).find((o) => o.is_active)
  if (!home) throw new Error('Missing home organization')
  const company = await api.post(API_BASE + '/api/admin/tenants', {
    headers,
    data: {
      name: '검증물산',
      slug: 'files-' + randomUUID().slice(0, 8),
      first_admin_email: me.email,
      first_organization_name: '기획팀',
      allow_system_models: true,
    },
  })
  expect(company.status()).toBe(201)
  const { tenant, invitation } = await company.json()
  expect(tenant.id).not.toBe(home.tenant_id)
  const acceptance = await api.post(API_BASE + '/api/invitations/accept', {
    headers,
    data: { token: invitation.token },
  })
  expect(acceptance.status()).toBe(200)
  expect((await acceptance.json()).tenant_id).toBe(tenant.id)
  const created = await api.post(API_BASE + '/api/tenants/' + tenant.id + '/organizations', {
    headers,
    data: { name: '자료검토팀', administrator: { user_id: me.id } },
  })
  expect(created.status()).toBe(201)
  const peer = (await created.json()).organization
  expect(await orgs()).toContainEqual(
    expect.objectContaining({ id: peer.id, tenant_id: tenant.id }),
  )
  const upload = await api.post(API_BASE + '/api/uploads', {
    headers,
    multipart: {
      file: {
        name: 'company.txt',
        mimeType: 'text/plain',
        buffer: Buffer.from('protected original'),
      },
    },
  })
  expect(upload.status()).toBe(201)
  const path = (await upload.json()).url + '?cv=2'
  await page.goto('/agents')
  const before = await read(page, path, 200)
  const switchTo = async (name: string, org: string, tenantId: string) => {
    const trigger = page.getByTestId('organization-switcher-trigger')
    await trigger.click()
    const switched = page.waitForResponse(
      (r) => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/me/active-org',
    )
    await page.getByRole('menuitem', { name: new RegExp(name) }).click()
    expect(await (await switched).json()).toMatchObject({ org_id: org, tenant_id: tenantId })
    await expect(trigger).toContainText(name)
  }
  const pending = 'document:' + randomUUID()
  await page.evaluate((key) => sessionStorage.setItem(key, 'pending'), pending)
  await switchTo(peer.name, peer.id, tenant.id)
  expect(await page.evaluate((key) => sessionStorage.getItem(key), pending)).toBeNull()
  const blocked = await read(page, path, 404, before.id ?? '')
  await expect(page.getByText(REPORT_FILE, { exact: true })).toHaveCount(0)
  await expect(page.getByText('주간 보고서 작성', { exact: true })).toHaveCount(0)
  for (const [i, source] of sources.entries()) await read(page, source, 404, previous[i].id ?? '')
  expect((await api.post(commit, confirm)).status()).toBe(404)
  const provider = API_BASE + '/api/tenants/' + tenant.id + '/sso-connections'
  const draft = await api.post(provider, {
    headers,
    data: {
      protocol: 'oidc',
      issuer: 'https://login.example.test',
      client_id: 'local-client',
      client_secret: randomUUID(),
    },
  })
  expect(draft.status()).toBe(201)
  const config = await draft.json()
  expect(config.idp_logout_enabled).toBe(false)
  await page.goto('/settings/company/sso')
  const check = page
    .getByTestId('sso-connection-' + config.id)
    .getByRole('checkbox', { name: /회사 계정에서도 로그아웃/ })
  await expect(check).not.toBeChecked()
  for (const value of [true, false]) {
    const change = page.waitForResponse(
      (r) => r.url() === provider + '/' + config.id && r.request().method() === 'PATCH',
    )
    await check.focus()
    await check.press('Space')
    expect(await (await change).json()).toMatchObject({ idp_logout_enabled: value })
    await page.reload()
    await expect(check).toBeChecked({ checked: value })
  }
  await page.goto('/agents')
  await switchTo(
    stringField(home, 'name', 'home'),
    stringField(home, 'id', 'home'),
    stringField(home, 'tenant_id', 'home'),
  )
  expect((await read(page, path, 200, blocked.id ?? '')).hash).toBe(before.hash)
  expect((await read(page, oldFile, 200)).hash).toBe(previous[0].hash)
  expect((await read(page, proposal + '/preview?cv=2', 200)).hash).toBe(previous[4].hash)
  expect((await api.post(commit, confirm)).status()).toBe(201)
  expect((await read(page, asset + '/download?cv=2', 200)).hash).toBe(previous[4].hash)
  expect((await read(page, oldFile, 200)).hash).toBe(previous[0].hash)
  const versions = await api.get(API_BASE + asset + '/versions?cv=2')
  expect((await versions.json()).items).toHaveLength(2)
  await page.getByRole('button', { name: E2E_USER_NAME }).first().click()
  await page.getByRole('menuitem', { name: '로그아웃' }).click()
  await expect(page.locator('#login-email')).toBeVisible({ timeout: 15000 })
  await read(page, oldFile, 401)
})

test('S1 S3 @protected-webkit expired access renews once and ends only the starting session', async ({
  browser,
}) => {
  const a = await browser.newContext({ storageState: empty })
  const b = await browser.newContext({ storageState: empty })
  const replay = await browser.newContext({ storageState: empty })
  try {
    await loginApi(a.request)
    await loginApi(b.request)
    const page = await a.newPage()
    await dismissWelcomeDialogs(page)
    const pendingReads = new Set<Request>()
    let readGeneration = 0
    page.on('request', (request) => {
      if (request.method() === 'GET' && new URL(request.url()).pathname.startsWith('/api/')) {
        readGeneration++
        pendingReads.add(request)
      }
    })
    page.on('requestfinished', (request) => pendingReads.delete(request))
    page.on('requestfailed', (request) => pendingReads.delete(request))
    const current = page.waitForResponse(
      (r) => new URL(r.url()).pathname === '/api/auth/me' && r.status() === 200,
    )
    await page.goto(API_BASE + '/')
    const identity = await (await current).headerValue('x-logout-context')
    expect(identity?.length).toBe(64)
    const original = await a.cookies()
    const access = original.find((c) => c.name === 'moldy_at')
    expect(access?.httpOnly && access.secure).toBe(true)
    if (!access) throw new Error('Missing access cookie')
    const me = API_BASE + '/api/auth/me'
    const bearer = { headers: { Authorization: 'Bearer ' + access.value } }
    expect((await replay.request.get(me, bearer)).status()).toBe(200)
    await page.getByRole('button', { name: E2E_USER_NAME }).first().click()
    const actions: string[] = []
    let acknowledged = false
    page.on('response', (r) => {
      if (new URL(r.url()).pathname === '/api/auth/logout' && r.status() === 200)
        acknowledged = true
    })
    let matched = 0
    page.on('request', (r) => {
      if (acknowledged) return
      const path = new URL(r.url()).pathname
      if (path === '/api/auth/logout' || path === '/api/auth/refresh') actions.push(path)
      if (path === '/api/auth/logout' && r.headers()['x-logout-context'] === identity) matched++
    })
    const logout = page.getByRole('menuitem', { name: '로그아웃' })
    await expect(logout).toBeEnabled()
    let settledGeneration = -1
    await expect
      .poll(() => {
        const settled = pendingReads.size === 0 && settledGeneration === readGeneration
        settledGeneration = pendingReads.size === 0 ? readGeneration : -1
        return settled
      }, { intervals: [500], timeout: 15_000 })
      .toBe(true)
    await a.clearCookies({ name: 'moldy_at' })
    const [first, renewed, confirmed] = await Promise.all([
      page.waitForResponse((r) => new URL(r.url()).pathname === '/api/auth/logout'),
      page.waitForResponse((r) => new URL(r.url()).pathname === '/api/auth/refresh'),
      page.waitForResponse(
        (r) => new URL(r.url()).pathname === '/api/auth/logout' && r.status() === 200,
      ),
      logout.click(),
    ])
    expect(first.status()).toBe(401)
    expect(renewed.status()).toBe(200)
    expect(await confirmed.finished()).toBeNull()
    await expect(page.locator('#login-email')).toBeVisible({ timeout: 15000 })
    expect(acknowledged).toBe(true)
    expect(actions).toEqual(['/api/auth/logout', '/api/auth/refresh', '/api/auth/logout'])
    expect(matched).toBe(2)
    expect((await replay.request.get(me, bearer)).status()).toBe(401)
    await replay.addCookies(original)
    expect((await replay.request.get(me)).status()).toBe(401)
    expect((await replay.request.post(API_BASE + '/api/auth/refresh')).status()).toBe(401)
    expect((await b.request.get(me)).status()).toBe(200)
    expect((await b.request.post(API_BASE + '/api/auth/refresh')).status()).toBe(200)
  } finally {
    await Promise.all([a.close(), b.close(), replay.close()])
  }
})

test('F5 F6 a public snapshot depends on its author and not the visiting member', async ({
  page,
  browser,
}) => {
  test.setTimeout(200000)
  const api = page.request,
    headers = await loginApi(api)
  const root = API_BASE + '/api'
  const me = await (await api.get(root + '/auth/me')).json()
  const company = await api.post(root + '/admin/tenants', {
    headers,
    data: {
      name: '문서검증',
      slug: 'docs-' + randomUUID().slice(0, 8),
      first_admin_email: me.email,
      first_organization_name: '관리팀',
      allow_system_models: true,
    },
  })
  expect(company.status()).toBe(201)
  const { tenant, invitation } = await company.json()
  expect(
    (
      await api.post(root + '/invitations/accept', { headers, data: { token: invitation.token } })
    ).status(),
  ).toBe(200)
  const scope = root + '/tenants/' + tenant.id
  const created = await api.post(scope + '/organizations', {
    headers,
    data: { name: '공유검수팀', administrator: { user_id: me.id } },
  })
  expect(created.status()).toBe(201)
  const org_id = (await created.json()).organization.id
  expect((await api.post(root + '/me/active-org', { headers, data: { org_id } })).status()).toBe(
    200,
  )
  const restoreCompanyGate = await allowFileSharing(
    api,
    scope + '/guardrails/conversation-gate',
    headers,
  )
  const author = await browser.newContext({ storageState: empty })
  const visitor = await browser.newContext({ storageState: empty })
  const member = async (context: typeof author, name: string) => {
    const email = randomUUID() + '@example.com'
    const invite = await api.post(root + '/orgs/' + org_id + '/invitations', {
      headers,
      data: { email, role: 'builder' },
    })
    expect(invite.status()).toBe(201)
    const signup = await context.request.post(root + '/auth/register', {
      data: {
        email,
        display_name: name,
        password: randomUUID(),
        invitation_token: (await invite.json()).token,
      },
    })
    expect(signup.status()).toBe(201)
    const { user, csrf_token } = await signup.json()
    const csrf = { 'X-CSRF-Token': csrf_token }
    expect(
      (
        await context.request.post(root + '/me/active-org', { headers: csrf, data: { org_id } })
      ).status(),
    ).toBe(200)
    const tab = await context.newPage()
    await dismissWelcomeDialogs(tab)
    return { id: user.id, csrf, tab }
  }
  const remove = async (id: string) => {
    const scopeRes = await api.get(scope)
    expect(scopeRes.status()).toBe(200)
    const version = scopeRes.headers().etag
    expect(version).toBeTruthy()
    const result = await api.delete(scope + '/members/' + id, {
      headers: { ...headers, 'If-Match': version },
    })
    expect(result.status()).toBe(204)
  }
  try {
    const owner = await member(author, '작성자')
    const reader = await member(visitor, '수신자')
    const setup = await setupLangGraphV3Agent(author.request, owner.csrf)
    const id = setup.conversationId
    await owner.tab.goto(API_BASE + '/agents/' + setup.parentAgentId + '/conversations/' + id)
    await sendMessage(owner.tab, 'E2E_LANGGRAPH_V3 subagent=' + setup.childRuntimeName)
    await approveExecuteInSkill(owner.tab)
    await expectFinalTextVisible(owner.tab)
    await waitForArtifact(author.request, id, REPORT_FILE)
    const share = await author.request.post(root + '/conversations/' + id + '/share', {
      headers: owner.csrf,
    })
    expect(share.ok()).toBe(true)
    const token = (await share.json()).share_token
    const url = '/api/shares/' + token
    await reader.tab.goto(API_BASE + '/shared/' + token)
    await expect(reader.tab.locator('[data-slot="moldy-shared-transcript"]')).toBeVisible()
    const items = await visitor.request.get(API_BASE + url + '/artifacts')
    expect(items.status()).toBe(200)
    const file = records(await items.json(), 'files').find(
      (row) => row.display_name === REPORT_FILE,
    )
    if (!file) throw new Error('Missing report')
    const card = url + '/artifacts/' + file.id
    const paths = [
      url,
      url + '/messages',
      url + '/artifacts',
      card,
      card + '/content',
      card + '/download',
    ].map((s) => s + '?cv=2')
    const upload = await visitor.request.post(root + '/uploads', {
      headers: reader.csrf,
      multipart: {
        file: {
          name: 'member.txt',
          mimeType: 'text/plain',
          buffer: Buffer.from('protected original'),
        },
      },
    })
    expect(upload.status()).toBe(201)
    const personal = (await upload.json()).url + '?cv=2'
    const uploadBefore = await read(reader.tab, personal, 200)
    const before = []
    for (const path of paths) before.push(await read(reader.tab, path, 200))
    await remove(reader.id)
    await read(reader.tab, personal, 403, uploadBefore.id ?? '')
    for (const [i, path] of paths.entries()) {
      const current = await read(reader.tab, path, 200, before[i].id ?? '')
      if (i === 5) expect(current.hash).toBe(before[i].hash)
    }
    for (const status of ['suspended', 'active']) {
      const version = (await api.get(scope)).headers().etag
      expect(version).toBeTruthy()
      const change = await api.patch(scope + '/members/' + owner.id, {
        headers: { ...headers, 'If-Match': version },
        data: { status },
      })
      expect(change.status()).toBe(200)
      for (const [i, path] of paths.entries()) {
        await read(reader.tab, path, status === 'active' ? 200 : 404, before[i].id ?? '')
      }
    }
    for (const [kind, resourceId] of [
      ['agent', setup.parentAgentId],
      ['agent', setup.childAgentId],
    ]) {
      const transfer = await author.request.post(
        root + '/resources/' + kind + '/' + resourceId + '/transfer',
        {
          headers: owner.csrf,
          data: { new_owner_id: me.id, reason: '회사 탈퇴 전 소유권 이전' },
        },
      )
      expect(transfer.status(), kind).toBe(200)
    }
    const uninstall = await author.request.delete(
      root + '/marketplace/installations/' + setup.installationId + '?delete_resource=true',
      { headers: owner.csrf },
    )
    expect(uninstall.status()).toBe(204)
    for (const path of paths) await read(reader.tab, path, 404)
    await remove(owner.id)
    for (const [i, path] of paths.entries()) await read(reader.tab, path, 404, before[i].id ?? '')
    await reader.tab.reload()
    await expect(reader.tab.locator('.moldy-error-icon')).toBeVisible()
  } finally {
    await author.close()
    await visitor.close()
    await restoreCompanyGate(api)
  }
})
