import ko from '../messages/ko.json'
import { supportsWebGL } from '../src/lib/agents/avatar-capture'
import { API_BASE, apiGetJson, apiJson, expect } from './fixtures'
import { button, send, slow, waitIdle } from './helpers/gateway-approval'
import { account, callNames, detail, test } from './helpers/gateway-approval-http'

test('한글 이름 두 개를 설정에서 저장하고 각각 승인해 다른 주소의 결과를 받는다', async ({
  page,
  request,
  resources,
  daily,
}) => {
  test.setTimeout(180_000)
  const agent = await resources.agent('지점 현황 안내', {})
  const base = '/agents/' + agent.id
  await page.goto(base + '/settings')
  if (await page.evaluate(supportsWebGL)) {
    const avatar = page.locator('img[src*="/api/agents/' + agent.id + '/image"]')
    const pending = page
      .getByRole('status')
      .filter({ hasText: ko.agent.settings.avatar.syncPending })
    await expect(avatar.or(pending).first()).toBeAttached(slow)
  }
  await button(page, '추가').first().click()
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('tab', { name: 'My Tools' }).click()
  for (const tool of [daily.weather, daily.rates]) {
    await button(dialog, tool.name + ' 추가').click()
    await expect(button(dialog, tool.name + ' 제거')).toBeVisible(slow)
  }
  await button(dialog, '닫기').click()
  const [saved] = await Promise.all([
    page.waitForResponse(
      (r) => r.url() === API_BASE + '/api' + base && r.request().method() === 'PUT',
      slow,
    ),
    button(page, '저장').click(),
  ])
  expect(saved.status()).toBe(200)
  const names = await callNames(request, agent, daily)
  await page.reload()
  for (const kind of ['weather', 'rates'] as const) {
    const name = page.getByText(daily[kind].name, { exact: true })
    await expect(
      name.locator('..').getByText('호출 이름 ' + names[kind], { exact: true }),
    ).toBeVisible(slow)
  }
  const chat = await resources.conversation(agent, '지역별 날씨와 환율')
  await page.goto(chat.path)
  await send(page, names.prompt)
  for (const kind of ['weather', 'rates'] as const) {
    const card = page
      .getByRole('group', { name: ko.chat.approval.approvalRequired, exact: true })
      .filter({ hasText: daily[kind].name })
    await expect(card).toContainText(daily.origin, slow)
    await expect(card).toContainText(account)
    expect(daily.visits).toEqual(kind === 'weather' ? [] : ['/weather'])
    await card.getByTestId('approval-approve-button').click()
  }
  const answer = page.getByText('날씨와 환율 조회를 마쳤습니다.', { exact: true }).last()
  await expect(answer).toBeVisible(slow)
  await waitIdle(request, chat)
  await page.reload()
  await expect(answer).toBeVisible(slow)
  expect(await callNames(request, agent, daily)).toEqual(names)
  expect(daily.visits).toEqual(['/weather', '/rates'])
})

test('도구 시험 실행은 점검 중인 응답을 실패로 알리고 다시 실행하면 결과를 저장한다', async ({
  page,
  request,
  daily,
}) => {
  test.setTimeout(120_000)
  const url = API_BASE + '/api/tools/' + daily.weather.id
  const labels = ko.tool.runPanel
  const dialog = await detail(page, daily.weather)
  async function run(scenario: string) {
    await dialog.getByLabel(labels.runtimeArgs).fill(JSON.stringify({ query_params: { scenario } }))
    const [response] = await Promise.all([
      page.waitForResponse(
        (r) => r.url() === url + '/run' && r.request().method() === 'POST',
        slow,
      ),
      button(dialog, labels.run).click(),
    ])
    return apiJson(response, 'HTTP 도구 시험 실행')
  }
  expect(await run('offline')).toMatchObject({ success: false, http_status: 503 })
  await expect(dialog.locator('pre')).toContainText('"http_status": 503')
  expect(await apiGetJson(request, url)).toMatchObject({ last_used_at: null })
  expect(await run('online')).toMatchObject({ success: true, http_status: 200 })
  await expect(dialog.locator('pre')).toContainText('local-weather-ok')
  await expect(dialog.locator('pre')).not.toContainText('"http_status": 503')
  await page.reload()
  expect(await apiGetJson(request, url)).toMatchObject({ last_used_at: expect.any(String) })
  expect(daily.visits).toEqual(['/weather?scenario=offline', '/weather?scenario=online'])
})
