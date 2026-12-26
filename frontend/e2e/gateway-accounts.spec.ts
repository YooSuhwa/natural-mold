import { randomUUID } from 'node:crypto'
import type { Locator } from '@playwright/test'
import { z } from 'zod'

import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiJson,
  apiPostJson,
  expect,
  loginApi,
  test,
} from './fixtures'
import {
  button,
  clickForResponse,
  openTool,
  resource,
  slow,
  startDesk,
} from './helpers/gateway-accounts'
import { scriptedModelId } from './helpers/scripted-model'

const service = 'http_bearer'
const profiles = '/api/connections'
const credentials = '/api/credentials'
const credentialList = z.array(resource.extend({ name: z.string(), definition_key: z.string() }))

test('hide the external provider section when only Moldy connections are available', async ({
  page,
  errors,
}) => {
  const [providers] = await Promise.all([
    page.waitForResponse(
      (r) =>
        r.request().method() === 'GET' &&
        new URL(r.url()).origin === new URL(API_BASE).origin &&
        /^\/api\/tenants\/[^/]+\/connection-providers$/.test(new URL(r.url()).pathname),
      slow,
    ),
    page.goto('/settings/company/policies'),
  ])
  expect(await apiJson(providers, '관리자의 외부 연결 공급자 목록')).toMatchObject({ items: [] })
  expect(await providers.headerValue('etag')).toBeTruthy()
  await expect(button(page, '정책 저장')).toBeVisible(slow)
  await expect(page.getByText('외부 연결 공급자', { exact: true })).toHaveCount(0)
  await page.goto('/settings/credentials')
  await button(page, '연결 계정 관리').click(slow)
  await expect(button(page.getByRole('dialog'), '새 계정 연결')).toBeEnabled(slow)
  expect(errors.console).toEqual([])
  expect(errors.network).toEqual([])
})

test('choose a chat account, change the default, protect it in use and reconnect after unlinking', async ({
  page,
  request,
  errors,
}) => {
  test.setTimeout(240_000)
  const csrf = await loginApi(request)
  const names = new Map<string, string>()
  const desk = await startDesk(names)
  const suffix = randomUUID().slice(0, 8)
  const morning = '오전 열람실 ' + suffix
  const evening = '오후 열람실 ' + suffix
  const manager = page.getByRole('dialog', { name: '연결 계정 관리', exact: true })
  const row = (label: string) =>
    manager.getByRole('listitem').filter({
      has: page.getByText(label, { exact: true }),
    })
  const badge = (label: string) => row(label).getByText('기본 계정', { exact: true })
  const storedCredentials = async () =>
    credentialList
      .parse(await apiGetJson(request, API_BASE + credentials))
      .filter((item) => item.definition_key === service && [morning, evening].includes(item.name))
  async function manage() {
    await page.goto('/settings/credentials')
    await button(page, '연결 계정 관리').click(slow)
    await expect(button(manager, '새 계정 연결')).toBeEnabled(slow)
  }
  async function register(label: string) {
    await button(manager, '새 계정 연결').click(slow)
    const form = page.getByRole('dialog', { name: '새 계정 연결', exact: true })
    await form
      .getByRole('combobox', { name: '서비스' })
      .selectOption(JSON.stringify(['moldy', service]))
    await form.getByRole('textbox', { name: '계정 이름' }).fill(label)
    const start = await clickForResponse(
      page,
      button(form, '연결 시작'),
      'POST',
      profiles + '/start',
    )
    const { connection_id: id } = z
      .object({ kind: z.literal('form'), connection_id: z.string().uuid() })
      .parse(await apiJson(start, '계정 연결 시작'))
    const complete = button(form, '입력 완료')
    await expect(complete).toBeDisabled()
    const sample = 'sample-' + randomUUID()
    names.set('Bearer ' + sample, label)
    await form.locator('input[type=password]').fill(sample)
    const response = await clickForResponse(
      page,
      complete,
      'POST',
      profiles + '/' + id + '/complete',
    )
    expect(await apiJson(response, '계정 연결 완료')).toMatchObject({
      kind: 'active',
      connection_id: id,
    })
    await expect(row(label).getByText('사용 중', { exact: true })).toBeVisible(slow)
    expect(await apiGetJson(request, API_BASE + profiles + '/' + id)).toMatchObject({
      id,
      label,
      provider_key: 'moldy',
      definition_key: service,
      status: 'active',
      used_by: [],
    })
    return id
  }

  let agentUrl: string | undefined
  let toolUrl: string | undefined
  try {
    const tool = await desk.createTool(request, csrf)
    toolUrl = API_BASE + '/api/tools/' + tool.id
    const mode = { credential_mode: 'per_user', credential_definition_key: service }
    expect(
      await apiJson(
        await request.put(toolUrl + '/credential-mode', { headers: csrf, data: mode }),
        '개인 계정 설정',
      ),
    ).toMatchObject(mode)
    const agent = resource.parse(
      await apiPostJson(request, API_BASE + '/api/agents', csrf, {
        name: '열람실 도우미 ' + suffix,
        model_id: await scriptedModelId(request),
        system_prompt: '열람실 현황을 확인합니다.',
        tool_ids: [tool.id],
      }),
    )
    agentUrl = API_BASE + '/api/agents/' + agent.id
    const chat = resource.parse(
      await apiPostJson(request, agentUrl + '/conversations', csrf, { title: '열람실 조회' }),
    )
    const binding = '/api/credential-bindings/tool/' + tool.id
    const chatPath = '/agents/' + agent.id + '/conversations/' + chat.id
    const item = page
      .getByRole('dialog')
      .getByRole('listitem')
      .filter({ has: page.getByText(tool.name, { exact: true }) })
    async function chooseInChat() {
      await page.goto(chatPath)
      await button(page, '점검 보기').click(slow)
      await expect(item).toContainText('연결 필요', slow)
      await button(item, '연결하기').click(slow)
      await expect(page.getByRole('heading', { name: '연결 계정 선택' })).toBeVisible(slow)
    }
    async function bind(control: Locator, id: string, isDefault: boolean) {
      const saved = await clickForResponse(page, control, 'PUT', binding)
      expect(await saved.request().headerValue('if-match')).toBeTruthy()
      expect(await apiJson(saved, '도구에 계정 연결')).toMatchObject({
        profile_id: id,
        resource_id: tool.id,
        is_default: isDefault,
      })
    }
    async function unlink(label: string, id: string) {
      const action = button(row(label), tool.name + '에서 ' + label + ' 연결 해제')
      await action.click(slow)
      const removed = await clickForResponse(
        page,
        button(row(label), '이 도구에서 해제'),
        'DELETE',
        binding,
      )
      expect(removed.status()).toBe(204)
      expect(new URL(removed.url()).searchParams.get('profile_id')).toBe(id)
      await expect(action).toHaveCount(0, slow)
      expect(await apiGetJson(request, API_BASE + profiles + '/' + id)).toMatchObject({
        label,
        used_by: [],
      })
    }
    async function checkAccount(label: string) {
      const panel = await openTool(page, tool)
      expect(await panel.run()).toMatchObject({ success: true, result: { body: { desk: label } } })
      await expect(panel.result).toContainText(label, slow)
      expect(desk.visits.at(-1)).toBe(label)
    }

    await manage()
    const first = await register(morning)
    const second = await register(evening)
    expect(second).not.toBe(first)
    const saved = await storedCredentials()
    const firstKey = saved.find((item) => item.name === morning)
    const secondKey = saved.find((item) => item.name === evening)
    if (!firstKey || !secondKey) throw new Error('두 열람실 계정의 자격증명을 확인할 수 없습니다.')
    await chooseInChat()
    await expect(button(page, evening + ' 선택')).toBeVisible(slow)
    await bind(button(page, morning + ' 선택'), first, true)
    await expect(item).toContainText('사용 가능', slow)

    await manage()
    await row(evening)
      .getByRole('combobox', { name: evening + '에 연결할 도구' })
      .selectOption({ label: tool.name })
    await bind(button(row(evening), '추가 계정으로 연결'), second, false)
    const change = button(row(evening), tool.name + ' 기본 계정으로 ' + evening + ' 선택')
    await expect(change).toBeVisible(slow)
    await expect(badge(morning)).toBeVisible(slow)
    await checkAccount(morning)
    await manage()
    await bind(change, second, true)
    await expect(badge(evening)).toBeVisible(slow)
    await page.reload()
    await button(page, '연결 계정 관리').click(slow)
    await expect(badge(evening)).toBeVisible(slow)
    await expect(badge(morning)).toHaveCount(0)
    expect(
      await apiGetJson(request, API_BASE + '/api/credential-bindings?resource_type=tool'),
    ).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          resource_id: tool.id,
          credential_id: firstKey.id,
          profile_id: first,
          is_default: false,
        }),
        expect.objectContaining({
          resource_id: tool.id,
          credential_id: secondKey.id,
          profile_id: second,
          is_default: true,
        }),
      ]),
    )

    await button(row(evening), evening + ' 연결 해제').click(slow)
    const blockedProfile = await clickForResponse(
      page,
      button(row(evening), '계정 연결 해제'),
      'DELETE',
      profiles + '/' + second,
    )
    expect(blockedProfile.status()).toBe(409)
    expect(await blockedProfile.json()).toMatchObject({ error: { code: 'connection_in_use' } })
    await expect(row(evening).getByRole('alert')).toContainText(tool.name, slow)
    await page.goto('/settings/credentials')
    await page.getByRole('button', { name: new RegExp('^' + evening + ' ') }).click(slow)
    const detail = page.getByRole('dialog', { name: evening, exact: true })
    await button(detail, '삭제').click()
    const refused = await clickForResponse(
      page,
      button(detail, '삭제 확인'),
      'DELETE',
      credentials + '/' + secondKey.id,
    )
    expect(refused.status()).toBe(409)
    expect(await refused.json()).toMatchObject({
      error: {
        code: 'credential_in_use',
        details: {
          resources: expect.arrayContaining([
            expect.objectContaining({
              resource_id: tool.id,
              is_default: true,
              resource_name: tool.name,
            }),
          ]),
        },
      },
    })
    const conflict = detail.getByRole('alert').filter({ hasText: '사용 중인 연결입니다' })
    await expect(conflict).toContainText(tool.name, slow)
    await expect(conflict).not.toContainText(tool.id)
    await checkAccount(evening)

    await manage()
    await unlink(morning, first)
    await button(row(morning), morning + ' 연결 해제').click()
    const removed = await clickForResponse(
      page,
      button(row(morning), '계정 연결 해제'),
      'DELETE',
      profiles + '/' + first,
    )
    expect(await apiJson(removed, '몰디 계정 해제')).toMatchObject({
      revoked_upstream: 'unsupported',
    })
    await expect(row(morning)).toHaveCount(0, slow)
    await expect(badge(evening)).toBeVisible(slow)
    expect(await apiGetJson(request, API_BASE + credentials + '/' + firstKey.id)).toMatchObject({
      name: morning,
    })
    await unlink(evening, second)
    const disconnected = await openTool(page, tool)
    const previous = [...desk.visits]
    expect(await disconnected.run()).toMatchObject({
      success: false,
      error: expect.stringContaining('credential_binding_required'),
    })
    await expect(disconnected.result).toContainText('내 계정을 먼저 연결해 주세요', slow)
    expect(desk.visits).toEqual(previous)
    await chooseInChat()
    await expect(button(page, evening + ' 선택')).toBeVisible(slow)
    await expect(button(page, morning + ' 선택')).toHaveCount(0)
    await bind(button(page, evening + ' 선택'), second, true)
    await expect(item).toContainText('사용 가능', slow)
    await checkAccount(evening)
    expect(errors.network).toEqual(['api_response_failure'])
    const conflicts = test
      .info()
      .annotations.filter((entry) => entry.type === 'moldy.response-failure.v1')
      .map((entry) => JSON.parse(entry.description ?? '{}'))
    expect(conflicts).toEqual([
      { method: 'DELETE', status: 409, pathname: profiles + '/' + second },
      { method: 'DELETE', status: 409, pathname: credentials + '/' + secondKey.id },
    ])
    expect(
      errors.console.filter(
        (text) =>
          !/^Failed to load resource: the server responded with a status of 409\b/.test(text),
      ),
    ).toEqual([])
  } finally {
    await desk.close()
    if (agentUrl) await apiDeleteOk(request, agentUrl, csrf)
    if (toolUrl) await apiDeleteOk(request, toolUrl, csrf)
    for (const entry of await storedCredentials()) {
      await apiDeleteOk(request, API_BASE + credentials + '/' + entry.id, csrf)
    }
  }
})
