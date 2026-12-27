import { randomUUID } from 'node:crypto'
import { expect, memberOptions, test } from './helpers/gateway-usage'

test.use(memberOptions)

test('시크릿 대화를 같은 탭에서 이어 쓰고 종료하면 본문은 사라지고 실제 비용만 남는다', async ({
  page,
  member,
}) => {
  test.setTimeout(120_000)
  await member.setMonth('40')
  await member.post('/api/moldy/sessions', {
    request_id: randomUUID(),
    mode: 'main',
    expected_generation: 0,
    intent: 'send',
    model_id: member.modelId,
  })
  await page.goto('/')
  await page.getByRole('button', { name: '더보기', exact: true }).click()
  await page.getByRole('menuitem', { name: '시크릿 대화' }).click()
  const dialog = page.getByRole('dialog', { name: '시크릿 대화' })
  await expect(dialog).toContainText(member.displayName)
  await dialog.getByRole('button', { name: '시크릿 대화 시작' }).click()
  const input = dialog.getByRole('textbox', { name: '시크릿 메시지를 입력하세요' })
  const transcript = dialog.getByRole('log')
  const prompt = '비공개 검토 의견을 요약해 주세요.'
  const answer = '비공개 검토를 마쳤습니다.'
  member.model.respondWith(answer)
  await input.fill(prompt)
  await input.press('Enter')
  await expect(transcript).toContainText(answer, { timeout: 30_000 })
  expect(member.model.received(prompt)).toBe(true)
  const settled = {
    periods: [{ held: 0, used: 0.12, remaining: 39.88 }],
    month_totals: { request_count: 1, total_tokens: 44, cost_usd: 0.12 },
  }
  await expect.poll(member.readBudget).toMatchObject(settled)
  await page.reload()
  await expect(transcript).toContainText(prompt)
  await expect(transcript).toContainText(answer)
  expect(await member.readBudget()).toMatchObject(settled)
  const second = '요약 내용을 두 줄로 줄였습니다.'
  member.model.respondWith(second)
  await input.fill('두 줄로 줄여 주세요.')
  await dialog.getByRole('button', { name: '보내기', exact: true }).click()
  await expect(transcript).toContainText(second, { timeout: 30_000 })
  const [ended] = await Promise.all([
    page.waitForResponse(
      (r) => r.request().method() === 'DELETE' && r.url().includes('/moldy/private/sessions/'),
    ),
    dialog.getByRole('button', { name: '시크릿 대화 종료' }).click(),
  ])
  expect(ended.ok()).toBe(true)
  await expect(dialog).toBeHidden()
  await page.reload()
  await page.getByRole('button', { name: '더보기', exact: true }).click()
  await page.getByRole('menuitem', { name: '시크릿 대화' }).click()
  await dialog.getByRole('button', { name: '시크릿 대화 시작' }).click()
  await expect(transcript).toBeEmpty()
  await dialog.getByRole('button', { name: '시크릿 대화 종료' }).click()
  await expect(dialog).toBeHidden()
  await expect.poll(member.readBudget).toMatchObject({
    periods: [{ held: 0, used: 0.24, remaining: 39.76 }],
    month_totals: { request_count: 2, total_tokens: 88, cost_usd: 0.24 },
  })
  await page.goto('/settings/usage')
  await expect(page.getByRole('region', { name: '이 조직에서 남은 내 예산' })).toContainText(
    '$0.24 사용 / 한도 $40.00',
  )
})
