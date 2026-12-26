import type { APIRequestContext, Locator, Page } from '@playwright/test'
import { z } from 'zod'

import { API_BASE, expect } from './fixtures'
import { company, type Gateway, modelRecord, submit, test } from './helpers/gateway-models'

const retirement = new Date().getUTCFullYear() + 2 + '-12-31'
const pricing = {
  cost_per_cache_read_token: 0.0000008,
  cost_per_cache_write_token: 0.0000025,
}

async function editCompanyModel(page: Page, label: string) {
  await company(page)
  const name = label + ' 수정'
  await page.getByRole('button', { name, exact: true }).click()
  const dialog = page.getByRole('dialog', { name, exact: true })
  await expect(dialog).toBeVisible()
  return dialog
}

async function changeLifecycle(dialog: Locator, successor: string, save: Locator) {
  const read = dialog.locator('#e-cache-read')
  await read.fill('-1')
  await expect(save).toBeDisabled()
  await read.fill('0.8')
  await dialog.locator('#e-cache-write').fill('2.5')
  await dialog.locator('#e-retirement').fill(retirement)
  await dialog.locator('#e-successor').selectOption(successor)
  await expect(save).toBeEnabled()
}

async function checkLifecycle(dialog: Locator, successor: { id: string; display_name: string }) {
  await expect(dialog.locator('#e-cache-read')).toHaveValue('0.8')
  await expect(dialog.locator('#e-cache-write')).toHaveValue('2.5')
  await expect(dialog.locator('#e-retirement')).toHaveValue(retirement)
  await expect(dialog.locator('#e-successor')).toHaveValue(successor.id)
  await expect(dialog.locator('#e-successor option:checked')).toContainText(successor.display_name)
  await expect(dialog.getByText(/종료일부터 새 채팅은 대체 모델로 시작합니다/)).toBeVisible()
}

test('회사 모델을 등록하고 종료일에 새 채팅만 대체 모델로 전환한다', async ({
  page,
  gateway,
  request,
}) => {
  test.setTimeout(180_000)
  const origin = await gateway.connection('회의록 초안 서버')
  const replacement = await gateway.connection('회의록 개선 서버')
  const next = await gateway.model('minutes-next', '개선형', {
    base_url: replacement.baseUrl,
    default_credential_id: replacement.id,
  })
  const privateModel = await gateway.model('minutes-private', '미공개 모델', {
    allowed_org_ids: [],
  })
  const initialName = '회의록 생성 ' + gateway.suffix
  const slug = 'minutes-' + gateway.suffix
  await company(page)
  await page.getByRole('button', { name: '모델 추가', exact: true }).click()
  const create = page.getByRole('dialog', { name: '회사 모델 추가' })
  const save = create.getByRole('button', { name: '저장' })
  await expect(save).toBeDisabled()
  await create.locator('#model-provider').fill('openai_compatible')
  await create.locator('#model-name').fill(slug)
  await create.locator('#model-display-name').fill(initialName)
  await create.locator('#model-base-url').fill(origin.baseUrl)
  await create.locator('#model-credential').click()
  await page.getByRole('option', { name: origin.name, exact: true }).click()
  await create.getByRole('checkbox', { name: gateway.active.name, exact: true }).click()
  const created = await submit(save, 'POST', gateway.models, 201)
  const original = modelRecord.parse(await created.json())
  gateway.trackModel(gateway.models, original.id)
  expect(original).toMatchObject({ display_name: initialName, model_name: slug })
  await expect(create).toBeHidden()
  const agent = await gateway.agent(original.id)
  const path = gateway.models + '/' + original.id
  const renamed = '회의록 기본형 ' + gateway.suffix
  let dialog = await editCompanyModel(page, initialName)
  await expect(dialog.locator('#model-credential')).toContainText(origin.name)
  await expect(
    dialog.getByRole('checkbox', { name: gateway.active.name, exact: true }),
  ).toBeChecked()
  await dialog.locator('#model-display-name').fill(renamed)
  const update = dialog.getByRole('button', { name: '저장' })
  await changeLifecycle(dialog, next.id, update)
  for (const blocked of [original.id, privateModel.id]) {
    await expect(dialog.locator('#e-successor option[value="' + blocked + '"]')).toHaveCount(0)
  }
  await submit(update, 'PATCH', path)
  await expect(dialog).toBeHidden()
  const stale = await request.patch(API_BASE + path, {
    headers: { ...gateway.headers, 'If-Match': original.version },
    data: { successor_model_id: null },
  })
  expect(stale.status()).toBe(409)
  const records = z.object({ items: z.array(modelRecord.passthrough()) })
  const read = async () =>
    records.parse(await gateway.get(gateway.models)).items.find((item) => item.id === original.id)
  expect(await read()).toMatchObject({
    ...pricing,
    allowed_org_ids: [gateway.active.id],
    default_credential_id: origin.id,
    display_name: renamed,
    retires_on: retirement,
    successor_model_id: next.id,
  })
  const question = '회의를 한 줄로 정리해 줘.'
  const firstRun = await gateway.chat(agent.id, question, origin.reply(slug), slug)
  const originalChat = page.url()
  dialog = await editCompanyModel(page, renamed)
  await checkLifecycle(dialog, next)
  const today = new Date().toISOString().slice(0, 10)
  await dialog.locator('#e-retirement').fill(today)
  await submit(dialog.getByRole('button', { name: '저장' }), 'PATCH', path)
  await expect(dialog).toBeHidden()
  expect(await read()).toMatchObject({ ...pricing, retires_on: today, successor_model_id: next.id })
  await gateway.chat(agent.id, question, replacement.reply(next.model_name), next.model_name)
  await page.goto(originalChat)
  await expect(
    page.locator('[data-moldy-message-role="assistant"]').filter({ hasText: origin.reply(slug) }),
  ).toBeVisible({ timeout: 30_000 })
  await expect(page.getByTestId('run-summary')).toHaveAttribute('data-run-id', firstRun)
  await expect(
    page.getByTestId('run-summary').getByText('사용한 모델 ' + slug, { exact: true }),
  ).toBeVisible()
  expect(await gateway.get('/api/agents/' + agent.id)).toMatchObject({ model: { id: original.id } })
})

test('플랫폼 모델의 캐시 단가와 종료일을 저장하고 영향받는 에이전트 설정을 연다', async ({
  page,
  gateway,
}) => {
  test.setTimeout(120_000)
  const platform = '/api/models'
  const next = await gateway.model(
    'report-next',
    '자료 요약 개선형',
    { provider: 'e2e_scripted' },
    platform,
  )
  const original = await gateway.model(
    'report-current',
    '자료 요약 기본형',
    { provider: 'e2e_scripted' },
    platform,
  )
  const agent = await gateway.agent(original.id)
  const path = platform + '/' + original.id
  const open = async (saved: boolean) => {
    const [health] = await Promise.all([
      page.waitForResponse(
        (response) =>
          response.request().method() === 'GET' &&
          new URL(response.url()).pathname === '/api/health/models',
      ),
      page.goto('/settings/models'),
    ])
    expect(health.status()).toBe(200)
    expect(await health.json()).toContainEqual(
      expect.objectContaining({
        target_id: original.id,
        target_kind: 'model',
        name: original.display_name,
        status: null,
        live_state: 'closed',
        open_until: null,
        last_error_kind: null,
      }),
    )
    await page.getByPlaceholder('이름이나 모델 ID로 검색').fill(original.model_name)
    const model = page.getByText('e2e_scripted · ' + original.model_name, { exact: true })
    const row = page.getByRole('row').filter({ has: model })
    await expect(row).toBeVisible()
    await expect(row.getByText('일시 제외', { exact: true })).toHaveCount(0)
    if (saved) {
      await expect(row.getByText(retirement + ' 종료')).toBeVisible()
      await expect(row.getByText('캐시 읽기', { exact: true })).toBeVisible()
      await expect(row.getByText('캐시 쓰기', { exact: true })).toBeVisible()
    }
    await model.click()
    const editor = page.getByRole('dialog').filter({ has: page.locator('#e-cache-read') })
    await expect(editor.getByText('현재 회사에서 에이전트 1개가 사용 중입니다.')).toBeVisible()
    return editor
  }
  let editor = await open(false)
  const save = editor.getByRole('button', { name: '변경사항 저장' })
  await changeLifecycle(editor, next.id, save)
  await submit(save, 'PATCH', path)
  await expect(editor).toBeHidden()
  const saved = modelRecord
    .extend({
      cost_per_cache_read_token: z.coerce.number(),
      cost_per_cache_write_token: z.coerce.number(),
      retires_on: z.string(),
      successor_model_id: z.uuid(),
    })
    .parse(await gateway.get(path))
  expect(saved).toMatchObject({
    ...pricing,
    retires_on: retirement,
    successor_model_id: next.id,
  })
  editor = await open(true)
  await page.setViewportSize({ width: 390, height: 844 })
  await checkLifecycle(editor, next)
  await expect(
    editor.getByRole('heading', { name: '현재 조직에서 모델 변경이 필요한 에이전트' }),
  ).toBeVisible()
  const link = editor.getByRole('link', { name: agent.name, exact: true })
  await expect(link).toHaveAttribute('href', '/agents/' + agent.id + '/settings')
  await link.click()
  await expect(page.getByPlaceholder('에이전트 이름', { exact: true })).toHaveValue(agent.name)
  expect(await gateway.get('/api/agents/' + agent.id)).toMatchObject({ model: { id: original.id } })
})

const routing = z.object({
  mode: z.enum(['off', 'observe', 'on']),
  version: z.number(),
  updated_at: z.string(),
  light_model_id: z.uuid().nullable(),
  heavy_model_id: z.uuid().nullable(),
  classifier_model_id: z.uuid().nullable(),
  org_ids: z.array(z.uuid()).nullable(),
})
const summary = z.object({
  runs: z.number(),
  priced_runs: z.number(),
  saved_usd: z.number(),
  classifier_usd: z.number(),
  by_tier: z.array(z.object({ tier: z.string(), reason: z.string(), runs: z.number() })),
})

async function routingEditor(page: Page, request: APIRequestContext, gateway: Gateway) {
  const path = gateway.tenant + '/model-routing'
  const read = async () => routing.parse(await gateway.get(path))
  const stats = async () => summary.parse(await gateway.get(path + '/summary?days=14'))
  const put = (version: string, data: object) =>
    request.put(API_BASE + path, {
      headers: { ...gateway.headers, 'If-Match': JSON.stringify(version) },
      data,
    })
  const mode = page.locator('#routing-mode')
  const lightPicker = page.locator('#light_model_id')
  const save = page.getByRole('button', { name: '자동 선택 저장', exact: true })
  const org = page.getByRole('group', { name: '적용할 조직', exact: true })
  const selected = org.getByRole('checkbox', { name: gateway.active.name, exact: true })
  const open = async (state: string) => {
    await company(page, '회사 카탈로그')
    await expect(mode).toHaveValue(state)
    await expect(save).toBeDisabled()
    if (state === 'off') await expect(lightPicker).toHaveCount(0)
    else await expect(selected).toBeChecked()
  }
  const baseline = await read()
  expect(baseline.mode).toBe('off')
  const initial = await stats()
  let previous = baseline
  async function persist(
    state: 'off' | 'observe' | 'on',
    target: string | null,
    advanced?: { heavy: string; classifier: string },
  ) {
    const response = await submit(save, 'PUT', path)
    const saved = routing.parse(await response.json())
    expect(saved).toMatchObject({
      mode: state,
      org_ids: state === 'off' ? null : [gateway.active.id],
      light_model_id: target,
      heavy_model_id: advanced?.heavy ?? null,
      classifier_model_id: advanced?.classifier ?? null,
      version: previous.version + 1,
    })
    expect(await read()).toEqual(saved)
    await expect(save).toBeDisabled()
    previous = saved
  }
  async function reset() {
    const current = await read()
    if (current.mode !== 'off') {
      expect((await put(current.updated_at, { mode: 'off' })).status()).toBe(200)
    }
  }
  return {
    mode,
    lightPicker,
    save,
    org,
    selected,
    open,
    baseline,
    initial,
    read,
    put,
    stats,
    persist,
    reset,
  }
}

function runsFor(data: z.infer<typeof summary>, reason: string) {
  return data.by_tier.find((item) => item.reason === reason)?.runs ?? 0
}

test('자동 선택은 기록만 할 때 답변을 유지하고 사용 중일 때만 허용한 모델로 전환한다', async ({
  page,
  gateway,
  request,
}) => {
  test.setTimeout(240_000)
  const origin = await gateway.connection('기본 모델 서버')
  const alternate = await gateway.connection('가벼운 모델 서버')
  const original = await gateway.model('standard', '기본 모델', {
    base_url: origin.baseUrl,
    default_credential_id: origin.id,
  })
  const candidate = {
    base_url: alternate.baseUrl,
    default_credential_id: alternate.id,
    cost_per_input_token: 0.000001,
    cost_per_output_token: 0.000002,
  }
  const light = await gateway.model('quick', '빠른 모델', candidate)
  const short = await gateway.model('tiny', '짧은 문맥', { ...candidate, context_window: 8 })
  const restricted = await gateway.model('limited', '조직 미공개', {
    ...candidate,
    allowed_org_ids: [],
  })
  const agent = await gateway.agent(original.id)
  const {
    mode,
    lightPicker,
    save,
    org,
    selected,
    open,
    baseline,
    initial,
    read,
    put,
    stats,
    persist,
    reset,
  } = await routingEditor(page, request, gateway)
  const question = '다음 회의 안건을 알려 줘.'
  const regular = () =>
    gateway.chat(agent.id, question, origin.reply(original.model_name), original.model_name)
  try {
    await open('off')
    const before = await regular()
    expect(await stats()).toEqual(initial)
    await open('off')
    await mode.selectOption('observe')
    await expect(page.getByText('선택 결과만 기록하고 에이전트 모델로 답합니다.')).toBeVisible()
    await org.getByRole('checkbox', { name: '모든 조직', exact: true }).click()
    await expect(page.getByText('적용할 조직을 하나 이상 선택하세요.')).toBeVisible()
    await expect(save).toBeDisabled()
    await selected.click()
    await expect(save).toBeDisabled()
    for (const field of ['light', 'heavy', 'classifier']) {
      const picker = page.locator('#' + field + '_model_id')
      await expect(picker.locator('option[value="' + light.id + '"]')).toHaveText(
        light.display_name + ' · openai_compatible',
      )
      await expect(picker.locator('option[value="' + restricted.id + '"]')).toHaveCount(0)
    }
    const denied = await put(baseline.updated_at, {
      mode: 'on',
      org_ids: [gateway.active.id],
      light_model_id: restricted.id,
    })
    expect(denied.status()).toBe(422)
    expect(await read()).toEqual(baseline)
    await lightPicker.selectOption(light.id)
    await persist('observe', light.id)
    const stale = await put(baseline.updated_at, { mode: 'off' })
    expect(stale.status()).toBe(409)
    expect(await stale.json()).toMatchObject({ error: { code: 'stale_version' } })
    await open('observe')
    await expect(lightPicker).toHaveValue(light.id)
    const observed = await regular()
    expect(observed).not.toBe(before)
    const after = await stats()
    expect(after.runs).toBe(initial.runs + 1)
    expect(runsFor(after, 'short_text')).toBe(runsFor(initial, 'short_text') + 1)
    expect(after.priced_runs).toBe(initial.priced_runs + 1)
    expect(after.saved_usd - initial.saved_usd).toBeCloseTo(30 * 0.000001 + 12 * 0.000002, 10)
    expect(after.classifier_usd).toBe(initial.classifier_usd)
    await open('observe')
    await expect(
      page.getByRole('heading', { name: '최근 14일 선택 기록 · ' + after.runs + '건' }),
    ).toBeVisible()
    const lightRuns = after.by_tier
      .filter((item) => item.tier === 'light')
      .reduce((sum, item) => sum + item.runs, 0)
    const percent = Math.round((1000 * lightRuns) / after.runs) / 10
    await expect(page.getByText('가벼운 모델 · ' + percent + '%', { exact: true })).toBeVisible()
    await expect(
      page.getByText('짧은 질문 · ' + runsFor(after, 'short_text') + '건', { exact: true }),
    ).toBeVisible()
    await expect(
      page.getByText('예상 절감액 $' + after.saved_usd.toFixed(6), { exact: false }),
    ).toBeVisible()
    await mode.selectOption('on')
    await persist('on', light.id)
    await open('on')
    await expect(lightPicker).toHaveValue(light.id)
    await gateway.chat(agent.id, question, alternate.reply(light.model_name), light.model_name)

    await open('on')
    await lightPicker.selectOption(short.id)
    await persist('on', short.id)
    await regular()
    const rejected = await stats()
    const unavailable = 'short_text:model_unavailable'
    expect(runsFor(rejected, unavailable)).toBe(runsFor(after, unavailable) + 1)
    await open('on')
    await expect(page.getByText(/짧은 질문 · .*건 \(사용할 수 없는 모델\)/)).toBeVisible()
    await mode.selectOption('off')
    await persist('off', null)
    await open('off')
    await regular()
    expect(await stats()).toEqual(rejected)
  } finally {
    await reset()
  }
})

test('긴 요청은 상위 모델로 보내고 분류가 실패하면 기본 모델로 답한다', async ({
  page,
  gateway,
  request,
}) => {
  test.setTimeout(240_000)
  const chat = await gateway.connection('회의자료 서버')
  const classifier = await gateway.connection('분류 서버', 'light')
  const register = (slug: string, label: string, connection = chat) =>
    gateway.model(slug, label, {
      base_url: connection.baseUrl,
      default_credential_id: connection.id,
    })
  const original = await register('standard', '기본 모델')
  const light = await register('light', '빠른 모델')
  const heavy = await register('heavy', '상위 모델')
  const judge = await register('classifier', '분류 모델', classifier)
  const agent = await gateway.agent(original.id)
  const { mode, lightPicker, org, selected, open, initial, stats, persist, reset } =
    await routingEditor(page, request, gateway)
  const heavyPicker = page.locator('#heavy_model_id')
  const classifierPicker = page.locator('#classifier_model_id')
  const ask = (question: string, model: string) =>
    gateway.chat(agent.id, question, chat.reply(model), model)
  const notes = (lines: number) =>
    Array.from(
      { length: lines },
      (_, index) =>
        index + 1 + '번째 회의에서는 자료 정리를 마치고 다음 일정과 참석자를 정했습니다.',
    ).join(' ') + ' 위 내용을 한 문장으로 정리해 줘.'
  try {
    await open('off')
    await mode.selectOption('on')
    await org.getByRole('checkbox', { name: '모든 조직', exact: true }).click()
    await selected.click()
    await lightPicker.selectOption(light.id)
    await heavyPicker.selectOption(heavy.id)
    await classifierPicker.selectOption(judge.id)
    await persist('on', light.id, { heavy: heavy.id, classifier: judge.id })
    await open('on')
    await expect(heavyPicker).toHaveValue(heavy.id)
    await expect(classifierPicker).toHaveValue(judge.id)
    await ask(notes(110), heavy.model_name)
    const long = await stats()
    expect(runsFor(long, 'long_text')).toBe(runsFor(initial, 'long_text') + 1)
    expect(long.classifier_usd).toBe(initial.classifier_usd)

    const medium = notes(8)
    await ask(medium, light.model_name)
    const classified = await stats()
    expect(runsFor(classified, 'classifier')).toBe(runsFor(initial, 'classifier') + 1)
    expect(classified.classifier_usd - initial.classifier_usd).toBeCloseTo(
      30 * 0.000002 + 12 * 0.000004,
      10,
    )
    classifier.fail('always')
    await ask(medium, original.model_name)
    const failed = await stats()
    expect(runsFor(failed, 'classifier_failed')).toBe(runsFor(initial, 'classifier_failed') + 1)
    await open('on')
    await expect(
      page.getByText('분류 실패 · ' + runsFor(failed, 'classifier_failed') + '건'),
    ).toBeVisible()
    classifier.fail(null)
    await ask(medium, light.model_name)
    const restored = await stats()
    expect(runsFor(restored, 'classifier')).toBe(runsFor(classified, 'classifier') + 1)
    await open('on')
    await expect(
      page.getByText('분류 모델의 판단 · ' + runsFor(restored, 'classifier') + '건'),
    ).toBeVisible()
    await expect(page.getByText('분류 비용 $' + restored.classifier_usd.toFixed(6))).toBeVisible()
    await mode.selectOption('off')
    await persist('off', null)
  } finally {
    await reset()
  }
})
