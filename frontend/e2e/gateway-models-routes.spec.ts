import type { Locator, Page } from '@playwright/test'
import { z } from 'zod'
import { API_BASE, expect } from './fixtures'
import { company, submit, test } from './helpers/gateway-models'
import {
  sendMessage,
  sendMessageForRun,
  waitForAcceptedRunStart,
  waitForRunStatus,
} from './langgraph-v3-helpers'

const liveState = z.object({
  live_state: z.string(),
  last_error_kind: z.string().nullable(),
  open_until: z.string().nullable(),
})
const routeList = z.object({
  updated_at: z.string(),
  health_version: z.string(),
  health: liveState,
  items: z.array(
    liveState.extend({
      id: z.uuid(),
      credential_id: z.uuid(),
      base_url: z.string(),
      priority: z.number(),
      enabled: z.boolean(),
      row_version: z.number(),
    }),
  ),
})

async function openRoutes(page: Page, displayName: string) {
  await company(page)
  const name = displayName + ' 경로 관리'
  await page.getByRole('button', { name, exact: true }).click()
  const dialog = page.getByRole('dialog', { name, exact: true })
  await expect(dialog).toBeVisible()
  return dialog
}

const button = (dialog: Locator, name: string) => dialog.getByRole('button', { name, exact: true })
const rowAt = (dialog: Locator, index: number) => dialog.locator('fieldset').nth(index)

async function assignRoute(row: Locator, key: { name: string; baseUrl: string }, priority: number) {
  const select = row.locator('[data-slot="select-trigger"]')
  await select.click()
  await row.page().getByRole('option', { name: key.name, exact: true }).click()
  await expect(select).toContainText(key.name)
  await row.locator('input[id$="-url"]').fill(key.baseUrl)
  await row.getByRole('spinbutton').fill(String(priority))
}

test('회사 키가 없는 공급자에는 경로를 추가할 수 없다', async ({ page, gateway }) => {
  const item = await gateway.model('archive', '자료 분류', { provider: 'anthropic' })
  const dialog = await openRoutes(page, item.display_name)
  await expect(dialog.getByText('이 공급자의 활성 회사 키를 먼저 등록하세요.')).toBeVisible()
  await expect(button(dialog, '저장')).toBeDisabled()
  await expect(button(dialog, '경로 추가')).toHaveCount(0)
  await button(dialog, '취소').click()
  expect(await gateway.get(gateway.models + '/' + item.id + '/routes')).toMatchObject({ items: [] })
})

test('경로 순서를 저장하고 사용 중인 키를 보호하며 중단과 재개를 유지한다', async ({
  page,
  gateway,
  request,
}) => {
  test.setTimeout(150_000)
  const first = await gateway.connection('기본 연결')
  const second = await gateway.connection('보조 연결')
  const model = await gateway.model('minutes', '회의록 정리', {
    base_url: first.baseUrl,
    default_credential_id: first.id,
  })
  const path = gateway.models + '/' + model.id + '/routes'
  const read = async () => routeList.parse(await gateway.get(path))
  const initial = await read()
  let dialog = await openRoutes(page, model.display_name)
  await expect(dialog.getByText('등록한 경로가 없어 모델의 기본 연결을 사용합니다.')).toBeVisible()
  const add = button(dialog, '경로 추가')
  await add.click()
  await assignRoute(rowAt(dialog, 0), second, 20)
  await add.click()
  await assignRoute(rowAt(dialog, 1), second, 10)
  await expect(dialog.getByRole('alert')).toHaveText(
    '같은 키와 주소로 경로를 두 번 등록할 수 없습니다.',
  )
  await expect(button(dialog, '저장')).toBeDisabled()
  await assignRoute(rowAt(dialog, 1), first, 10)
  await submit(button(dialog, '저장'), 'PUT', path)
  await expect(dialog).toBeHidden()
  const saved = await read()
  expect(saved.items).toMatchObject([
    { credential_id: first.id, base_url: first.baseUrl, priority: 10, enabled: true },
    { credential_id: second.id, base_url: second.baseUrl, priority: 20, enabled: true },
  ])
  const stale = await request.put(API_BASE + path, {
    headers: { ...gateway.headers, 'If-Match': JSON.stringify(initial.updated_at) },
    data: { items: [] },
  })
  expect(stale.status()).toBe(409)
  expect(await stale.json()).toMatchObject({ error: { code: 'stale_version' } })

  await company(page, '공용 자격증명')
  const remove = page.getByRole('button', { name: second.name + ' 삭제' })
  await remove.click()
  const confirm = button(page.getByRole('alertdialog'), '삭제')
  const deletion = await submit(
    confirm,
    'DELETE',
    gateway.tenant + '/credentials/' + second.id,
    409,
  )
  expect(await deletion.json()).toMatchObject({
    error: {
      code: 'credential_in_use',
      details: {
        routes: [{ id: saved.items[1].id, model_id: model.id, model_name: model.model_name }],
      },
    },
  })
  await expect(
    page.getByText('다음 모델의 경로에서 이 키를 먼저 제거해 주세요. ' + model.model_name),
  ).toBeVisible()
  await expect(remove).toBeVisible()
  expect((await read()).items).toEqual(saved.items)

  dialog = await openRoutes(page, model.display_name)
  for (const [index, key] of [first, second].entries()) {
    const row = rowAt(dialog, index)
    await expect(row.locator('[data-slot="select-trigger"]')).toContainText(key.name)
    await expect(row.locator('input[id$="-url"]')).toHaveValue(key.baseUrl)
    await expect(row.getByRole('spinbutton')).toHaveValue(String(saved.items[index].priority))
    await row.getByRole('switch').click()
  }
  const disabled = '모든 경로가 꺼져 있어 이 모델을 사용할 수 없습니다.'
  await expect(dialog.getByText(disabled)).toBeVisible()
  await submit(button(dialog, '저장'), 'PUT', path)
  await expect(dialog).toBeHidden()
  expect((await read()).items).toMatchObject(saved.items.map(({ id }) => ({ id, enabled: false })))
  const agent = await gateway.agent(model.id)
  const thread = z.object({ id: z.uuid() }).parse(
    await gateway.post('/api/agents/' + agent.id + '/conversations', {
      title: '회의 일정 확인',
    }),
  )
  const question = '회의 일정을 한 문장으로 알려 줘.'
  await page.goto('/agents/' + agent.id + '/conversations/' + thread.id)
  const [blocked] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response.request().method() === 'POST' &&
        new URL(response.url()).pathname === '/api/conversations/' + thread.id + '/ag-ui/runs',
    ),
    sendMessage(page, question),
  ])
  expect(blocked.status()).toBe(422)
  expect(await blocked.json()).toMatchObject({ error: { code: 'llm_credential_required' } })
  await expect(page.getByText(/모델에 사용할 API 키가 없어요/)).toBeVisible()
  expect(await gateway.get('/api/conversations/' + thread.id + '/messages')).toMatchObject({
    messages: [],
  })
  await page.setViewportSize({ width: 390, height: 844 })
  dialog = await openRoutes(page, model.display_name)
  await expect(dialog.getByText(disabled)).toBeVisible()
  for (const index of [0, 1]) {
    const toggle = rowAt(dialog, index).getByRole('switch')
    await expect(toggle).not.toBeChecked()
    await toggle.click()
  }
  await expect(dialog.getByText(disabled)).toHaveCount(0)
  await submit(button(dialog, '저장'), 'PUT', path)
  await expect(dialog).toBeHidden()
  expect((await read()).items).toMatchObject(saved.items.map(({ id }) => ({ id, enabled: true })))
  dialog = await openRoutes(page, model.display_name)
  await expect(rowAt(dialog, 0).getByRole('switch')).toBeChecked()
  await expect(rowAt(dialog, 1).getByRole('switch')).toBeChecked()
  await button(rowAt(dialog, 1), '삭제').click()
  await submit(button(dialog, '저장'), 'PUT', path)
  await expect(dialog).toBeHidden()
  await company(page, '공용 자격증명')
  await remove.click()
  await submit(confirm, 'DELETE', gateway.tenant + '/credentials/' + second.id, 204)
  await expect(remove).toHaveCount(0)
  expect((await read()).items).toMatchObject([{ id: saved.items[0].id, enabled: true }])
  await page.setViewportSize({ width: 1440, height: 960 })
  await gateway.chat(agent.id, question, first.reply(model.model_name), model.model_name, thread.id)
  await expect(page).toHaveURL(
    (url) => url.pathname === '/agents/' + agent.id + '/conversations/' + thread.id,
  )
})

test('채팅에서 일시 오류를 재시도하고 장애 경로를 제외한 뒤 관리자가 복구한다', async ({
  page,
  gateway,
  request,
}) => {
  test.setTimeout(240_000)
  const first = await gateway.connection('기본 서버')
  const second = await gateway.connection('예비 서버')
  const model = await gateway.model('agenda', '안건 정리', {
    base_url: first.baseUrl,
    default_credential_id: first.id,
  })
  const path = gateway.models + '/' + model.id + '/routes'
  const read = async () => routeList.parse(await gateway.get(path))
  const agent = await gateway.agent(model.id)
  const chat = (question: string, answer: string) =>
    gateway.chat(agent.id, question, answer, model.model_name)

  await test.step('등록 경로가 없을 때 기본 연결로 답변한다', async () => {
    await chat('오늘 논의할 안건을 알려 줘.', first.reply(model.model_name))
  })
  const dialog = await openRoutes(page, model.display_name)
  for (const [index, key] of [first, second].entries()) {
    await button(dialog, '경로 추가').click()
    await assignRoute(rowAt(dialog, index), key, index + 1)
  }
  await submit(button(dialog, '저장'), 'PUT', path)
  await expect(dialog).toBeHidden()
  const healthy = await read()
  await test.step('첫 서버의 503이 해소되면 같은 경로로 다시 시도한다', async () => {
    first.fail('once')
    await chat('지난주 회의 내용을 정리해 줘.', first.reply(model.model_name, true))
  })
  await test.step('오류가 이어지면 예비 서버로 전환하고 다섯 번째 오류에서 첫 서버만 제외한다', async () => {
    first.fail('always')
    await chat('내일 회의 안건을 작성해 줘.', second.reply(model.model_name))
    expect((await read()).items[0].live_state).toBe('closed')
    await chat('회의 안건을 짧게 줄여 줘.', second.reply(model.model_name))
  })
  const paused = await read()
  expect(paused.health).toMatchObject({ live_state: 'open', last_error_kind: 'server' })
  expect(Date.parse(paused.health.open_until ?? '')).toBeGreaterThan(Date.now())
  expect(paused.items).toMatchObject([
    { id: healthy.items[0].id, ...paused.health },
    { id: healthy.items[1].id, live_state: 'closed', last_error_kind: null },
  ])
  first.fail(null)
  await chat('회의 결론을 알려 줘.', second.reply(model.model_name))
  const reset = '/api/health/models/' + model.id + '/reset'
  const stale = await request.post(API_BASE + reset, {
    headers: { ...gateway.headers, 'If-Match': JSON.stringify(healthy.health_version) },
  })
  expect(stale.status()).toBe(409)
  expect((await read()).health).toEqual(paused.health)
  const editor = await openRoutes(page, model.display_name)
  await expect(rowAt(editor, 0).getByText('일시 제외', { exact: true })).toBeVisible()
  await expect(rowAt(editor, 0).getByText(/부터 다시 시도/)).toBeVisible()
  await expect(rowAt(editor, 1).getByText('일시 제외')).toHaveCount(0)
  await submit(button(editor, '제외 해제'), 'POST', reset, 204)
  await expect(editor.getByText('일시 제외')).toHaveCount(0)
  const restored = await read()
  expect(restored.health).toMatchObject({
    live_state: 'closed',
    open_until: null,
    last_error_kind: null,
  })
  expect(restored.items).toEqual(healthy.items)
  expect(restored.health_version).not.toBe(paused.health_version)
  const after = await openRoutes(page, model.display_name)
  await expect(rowAt(after, 0).getByRole('switch')).toBeChecked()
  await expect(button(after, '제외 해제')).toHaveCount(0)
  await chat('다음 회의 날짜를 정리해 줘.', first.reply(model.model_name))
})

test('모든 경로가 일시 제외돼도 사용자가 다시 시도하면 첫 경로의 성공으로 복구한다', async ({
  gateway,
  request,
  page,
}) => {
  test.setTimeout(180_000)
  const first = await gateway.connection('주 연결')
  const second = await gateway.connection('예비 연결')
  const model = await gateway.model('recovery', '회복 확인', {
    base_url: first.baseUrl,
    default_credential_id: first.id,
  })
  const path = gateway.models + '/' + model.id + '/routes'
  const read = async () => routeList.parse(await gateway.get(path))
  const configured = await request.put(API_BASE + path, {
    headers: { ...gateway.headers, 'If-Match': JSON.stringify((await read()).updated_at) },
    data: {
      items: [first, second].map((key, priority) => ({
        credential_id: key.id,
        base_url: key.baseUrl,
        provider: 'openai_compatible',
        model_name: model.model_name,
        priority,
        enabled: true,
      })),
    },
  })
  expect(configured.status()).toBe(200)
  const agent = await gateway.agent(model.id)
  const { id } = z
    .object({ id: z.uuid() })
    .parse(
      await gateway.post('/api/agents/' + agent.id + '/conversations', { title: '자료 준비 재개' }),
    )
  await page.goto('/agents/' + agent.id + '/conversations/' + id)
  first.fail('always')
  second.fail('always')
  const failed = await sendMessageForRun(page, id, '다음 회의 자료를 준비해 줘.')
  await waitForRunStatus(request, id, failed, 'failed')
  const retry = page.getByRole('button', { name: '다시 시도', exact: true }).last()
  const resume = async () => {
    await expect(retry).toBeVisible({ timeout: 30_000 })
    return waitForAcceptedRunStart(page, id, () => retry.click())
  }
  const again = await resume()
  expect(again).not.toBe(failed)
  await waitForRunStatus(request, id, again, 'failed')
  expect((await read()).items).toMatchObject([
    { credential_id: first.id, live_state: 'open' },
    { credential_id: second.id, live_state: 'open' },
  ])
  first.fail(null)
  const restored = await resume()
  expect(restored).not.toBe(again)
  await waitForRunStatus(request, id, restored, 'completed')
  const answer = first.reply(model.model_name)
  const message = page.locator('[data-moldy-message-role="assistant"]').filter({ hasText: answer })
  await expect(message).toBeVisible({ timeout: 30_000 })
  await page.reload()
  await expect(message).toBeVisible({ timeout: 30_000 })
  expect(await gateway.get('/api/conversations/' + id + '/runs/' + restored)).toMatchObject({
    model_name: model.model_name,
    status: 'completed',
  })
  expect((await read()).items).toMatchObject([
    { credential_id: first.id, live_state: 'closed', open_until: null, last_error_kind: null },
    { credential_id: second.id, live_state: 'open' },
  ])
})
