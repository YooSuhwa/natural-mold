import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { createServer } from 'node:http'
import { z } from 'zod'
import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiPostJson,
  dismissWelcomeDialogs,
  expect,
  loginApi,
  test,
} from './fixtures'
import { clickAndWait, requireScriptedInstallation, waitForApp } from './helpers/gateway-controls'
import {
  credential,
  daysFromToday,
  openKey,
  personal,
  type CredentialScope,
  type SavedKey,
} from './helpers/gateway-controls-credentials'

const notice = z.object({
  id: z.string(),
  kind: z.string(),
  link: z.string().nullish(),
  target: z
    .object({
      type: z.string(),
      name: z.string().nullish(),
      id: z.string().nullish(),
      accessible: z.boolean(),
    })
    .nullish(),
  payload: z.object({ expires_on: z.string().optional() }).nullish(),
})

test.beforeEach(() => requireScriptedInstallation())

test('managers save expiry dates, reject a stale edit, follow reminders and clear all three scopes', async ({
  page,
}) => {
  test.setTimeout(240_000)
  const request = page.request
  const headers = await loginApi(request)
  const get = (path: string) => apiGetJson(request, API_BASE + path)
  const current = z
    .array(z.object({ tenant_id: z.uuid(), is_active: z.boolean() }))
    .parse(await get('/api/me/organizations'))
    .find((entry) => entry.is_active)
  if (!current) throw new Error('Missing current organization')
  const company: CredentialScope = {
    scope: 'company',
    url: '/settings/company/models?tab=credentials',
    path: '/api/tenants/' + current.tenant_id + '/credentials',
  }
  const system: CredentialScope = {
    scope: 'system',
    url: '/settings/system-credentials',
    path: '/api/system-credentials',
  }
  const day = daysFromToday(30)
  const suffix = randomUUID().slice(0, 8)
  const names = { personal: '회의 정리 ', system: '공통 문서 처리 ', company: '사내 검색 ' }
  const created: SavedKey[] = []
  const notices = async () =>
    z.object({ items: z.array(notice) }).parse(await get('/api/notifications?limit=20')).items
  try {
    for (const scope of [personal, system, company]) {
      const key = credential.parse(
        await apiPostJson(request, API_BASE + scope.path, headers, {
          name: names[scope.scope] + suffix,
          definition_key: 'openai',
          data: { api_key: randomUUID() },
        }),
      )
      expect(key.expires_on).toBeNull()
      created.push({ ...scope, ...key })
    }
    const first = created[0]
    const earlier = await openKey(page, first)
    const other = await page.context().newPage()
    try {
      await dismissWelcomeDialogs(other)
      const later = await openKey(other, first)
      await earlier.field.fill(day)
      const distant = daysFromToday(45)
      created[0] = await later.save(distant)
      const conflict = await earlier.change(day, 409)
      expect(await conflict.json()).toMatchObject({ error: { code: 'stale_version' } })
      await expect(page.getByText(/이 자격 증명이 다른 화면에서 변경됐어요/)).toBeVisible(
        waitForApp,
      )
      await expect(earlier.field).toHaveValue(distant, waitForApp)
      expect((await notices()).some((item) => item.target?.id === first.id)).toBe(false)
    } finally {
      await other.close()
    }

    const due: SavedKey[] = []
    for (const key of created) {
      const updated = await (await openKey(page, key)).save(day)
      await openKey(page, updated)
      due.push(updated)
    }
    const listed = await notices()
    await page.goto('/')
    await page.getByTestId('notifications-bell').click(waitForApp)
    const ids: string[] = []
    for (const key of due) {
      const found = listed.find((item) => item.target?.id === key.id)
      if (!found) throw new Error('Missing expiry notice for ' + key.scope)
      expect(found).toMatchObject({
        kind: 'connection.owner_needed',
        payload: { expires_on: day },
        target: { type: 'credential_expiry', accessible: true, name: key.name },
      })
      ids.push(found.id)
      const item = page.locator('[data-notification-id="' + found.id + '"]')
      await expect(item).toContainText(key.name, waitForApp)
      await expect(item).toContainText(day)
      if (key.scope === 'company') {
        await item.click()
        await expect(page).toHaveURL((url) => url.pathname + url.search === company.url, waitForApp)
        await expect(page.getByRole('button', { name: key.name + ' 수정' })).toBeVisible(waitForApp)
      }
    }

    for (const key of due) {
      const cleared = await (await openKey(page, key)).save(null)
      await openKey(page, cleared)
    }
    const changed = await notices()
    for (const id of ids) {
      const old = changed.find((item) => item.id === id)
      expect(old?.target?.accessible).not.toBe(true)
      expect(old?.payload?.expires_on).toBeUndefined()
      expect(old?.link ?? null).toBeNull()
    }
    const audit = await get(first.path + '/' + first.id + '/audit-logs')
    expect(audit).toContainEqual(
      expect.objectContaining({
        action: 'update',
        log_metadata: expect.objectContaining({ expires_on_before: day, expires_on: null }),
      }),
    )
  } finally {
    for (const key of created)
      await apiDeleteOk(request, API_BASE + key.path + '/' + key.id, headers)
  }
})

test('an expired model key cannot be tested and its saved expiry can be renewed', async ({
  page,
}) => {
  test.setTimeout(120_000)
  const request = page.request
  const headers = await loginApi(request)
  const yesterday = daysFromToday(-1)
  const name = '지역 문서 분석 ' + randomUUID().slice(0, 8)
  await page.goto(personal.url)
  await page.getByRole('button', { name: /^(새 자격증명|자격증명 추가)$/ }).click(waitForApp)
  const dialog = page.getByRole('dialog')
  await dialog.getByText('OpenAI Compatible Endpoint', { exact: true }).click(waitForApp)
  await dialog.getByLabel('이름', { exact: true }).fill(name)
  const expiry = dialog.getByLabel('키 만료일(선택)', { exact: true })
  await expect(expiry).toHaveValue('')
  await expiry.fill(yesterday)
  await dialog.getByLabel(/Base URL/i).fill('https://127.0.0.1:9/v1')
  await dialog.getByLabel(/API Key/i).fill(randomUUID())
  const added = await clickAndWait(
    dialog.getByRole('button', { name: '자격증명 저장' }),
    'POST',
    personal.path,
    201,
  )
  const key = { ...personal, ...credential.parse(await added.json()) }
  try {
    expect(key).toMatchObject({ name, expires_on: yesterday })
    const opened = await openKey(page, key)
    const denied = await clickAndWait(
      opened.panel.getByRole('button', { name: '테스트', exact: true }),
      'POST',
      key.path + '/' + key.id + '/test',
      403,
    )
    expect(await denied.json()).toMatchObject({ error: { code: 'credential_expired' } })
    await expect(page.getByText(/키의 만료일이 지났어요/)).toBeVisible(waitForApp)
    const updated = await opened.save(daysFromToday(45))
    const cleared = await (await openKey(page, updated)).save(null)
    await openKey(page, cleared)
  } finally {
    await apiDeleteOk(request, API_BASE + key.path + '/' + key.id, headers)
  }
})

test('an expired tool key stops execution before transport and a renewed key works with the same tool', async ({
  page,
}) => {
  test.setTimeout(180_000)
  const request = page.request
  const headers = await loginApi(request)
  const post = (path: string, data: Record<string, unknown>) =>
    apiPostJson(request, API_BASE + path, headers, data)
  const previous = randomUUID()
  const replacement = randomUUID()
  let contact = false
  const library = createServer((req, res) => {
    contact = true
    const value = req.headers['x-api-key']
    const book = value === previous ? '도서-가' : value === replacement ? '도서-나' : null
    res.writeHead(book ? 200 : 401, { 'Content-Type': 'application/json' })
    res.end(JSON.stringify({ book }))
  })
  library.listen(0, '127.0.0.1')
  await once(library, 'listening')
  const suffix = randomUUID().slice(0, 8)
  let account: string | undefined
  let tool: string | undefined
  try {
    const address = library.address()
    if (!address || typeof address === 'string') throw new Error('No local library port')
    const key = {
      ...personal,
      ...credential.parse(
        await post(personal.path, {
          name: '도서 대출 조회 ' + suffix,
          definition_key: 'http_api_key',
          data: { header_name: 'X-API-Key', api_key: previous },
        }),
      ),
    }
    account = personal.path + '/' + key.id
    expect(key.expires_on).toBeNull()
    const name = 'loan_report_' + suffix
    const saved = z.object({ id: z.uuid() }).parse(
      await post('/api/tools', {
        name,
        definition_key: 'http_request',
        description: '도서관 대출 내역을 조회합니다.',
        parameters: { method: 'GET', url: 'http://127.0.0.1:' + address.port + '/loans' },
        credential_id: key.id,
      }),
    )
    tool = '/api/tools/' + saved.id
    const runPath = tool + '/run'
    const run = async () => {
      await page.goto('/tools')
      await page.getByRole('tab', { name: /설치됨/ }).click(waitForApp)
      await page.getByRole('button', { name }).click(waitForApp)
      const panel = page.getByRole('dialog', { name })
      await expect(panel.getByLabel('실행 인자 (JSON)')).toBeVisible(waitForApp)
      contact = false
      const [response] = await Promise.all([
        page.waitForResponse(
          (candidate) =>
            candidate.request().method() === 'POST' &&
            new URL(candidate.url()).pathname === runPath,
          waitForApp,
        ),
        panel.getByRole('button', { name: '실행', exact: true }).click(),
      ])
      return response
    }
    const expectBook = async (book: string) => {
      const response = await run()
      expect(response.status()).toBe(200)
      expect(await response.json()).toMatchObject({ success: true, http_status: 200 })
      expect(contact).toBe(true)
      const result = page.getByRole('dialog', { name }).locator('pre')
      await expect(result).toContainText(book, waitForApp)
      expect((await result.innerText()).includes(previous)).toBe(false)
      expect((await result.innerText()).includes(replacement)).toBe(false)
    }
    await expectBook('도서-가')
    const expired = await (await openKey(page, key)).save(daysFromToday(-1))
    const denied = await run()
    expect(
      contact,
      'The local library must receive no request while the credential is expired',
    ).toBe(false)
    expect(denied.status()).toBe(403)
    expect(await denied.json()).toMatchObject({ error: { code: 'credential_expired' } })
    await expect(page.getByText(/키의 만료일이 지났어요/)).toBeVisible(waitForApp)

    const editor = await openKey(page, expired)
    await editor.panel.getByRole('button', { name: '값 바꾸기' }).click()
    const replace = page.getByRole('dialog', { name: expired.name + ' 값 바꾸기' })
    await replace.getByLabel(/API Key/i).fill(replacement)
    await replace.getByRole('button', { name: '값 바꾸기', exact: true }).click()
    const rotated = await clickAndWait(
      page.getByRole('button', { name: '바꾸기', exact: true }),
      'PATCH',
      account,
    )
    const updated = { ...personal, ...credential.parse(await rotated.json()) }
    expect(updated).toMatchObject({ id: key.id, expires_on: expired.expires_on })
    const renewed = await (await openKey(page, updated)).save(daysFromToday(45))
    await openKey(page, renewed)
    await expectBook('도서-나')
  } finally {
    await new Promise<void>((resolve) => library.close(() => resolve()))
    if (tool) await apiDeleteOk(request, API_BASE + tool, headers)
    if (account) await apiDeleteOk(request, API_BASE + account, headers)
  }
})
