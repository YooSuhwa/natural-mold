import ko from '../messages/ko.json'
import { supportsWebGL } from '../src/lib/agents/avatar-capture'
import { API_BASE, expect } from './fixtures'
import { button, slow } from './helpers/gateway-approval'
import { callNames, test } from './helpers/gateway-approval-http'

test('한글 도구 두 개를 설정에 저장한 뒤 다시 열어 각각의 호출 이름을 확인한다', async ({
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
    const pending = page.getByRole('status').filter({ hasText: ko.agent.settings.avatar.syncPending })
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
  expect(await callNames(request, agent, daily)).toEqual(names)
})
