import { randomUUID } from 'node:crypto'
import { z } from 'zod'
import { API_BASE, apiGetJson } from './fixtures'
import { expect, memberOptions, test } from './helpers/gateway-usage'

test.use(memberOptions)

test('룸에서 사람에게만 보낸 답글과 에이전트 퇴장 후 메시지는 무료이고 재초대하면 다시 위임한다', async ({
  page,
  member,
}) => {
  test.setTimeout(180_000)
  await member.setMonth('10')
  const agentId = await member.createAgent()
  const room = z
    .object({ id: z.uuid() })
    .parse(await member.post('/api/rooms', { request_id: randomUUID() }))
  const path = '/api/rooms/' + room.id
  async function invite() {
    expect(
      await member.post(path + '/agents', { agent_id: agentId, role: 'reviewer' }),
    ).toMatchObject({ agent_id: agentId, availability: 'available' })
  }
  await invite()
  const request = '회의록의 결정 사항을 검토해 주세요.'
  const answer = '다음 회의에서 일정 변경을 검토하기로 했습니다.'
  member.model.respondWith(answer)
  await page.goto('/projects/' + room.id)
  const timeline = page.getByRole('region', { name: '룸 대화', exact: true })
  const form = page.getByRole('form', { name: '룸 메시지 작성', exact: true })
  const input = form.getByRole('textbox', { name: '룸에 보낼 메시지' })
  async function send() {
    const [response] = await Promise.all([
      page.waitForResponse(
        (r) => r.request().method() === 'POST' && new URL(r.url()).pathname === path + '/commands',
      ),
      form.getByRole('button', { name: '보내기', exact: true }).click(),
    ])
    expect(response.status()).toBe(200)
    await expect(input).toHaveValue('')
  }
  async function assignAndPublish(text: string, reply: string) {
    await input.fill(text)
    await form.getByRole('button', { name: '참여자 멘션' }).click()
    await page.locator('[role="option"][data-moldy-participant-id="' + agentId + '"]').click()
    await expect(form.locator('[data-moldy-recipient-id="' + agentId + '"]')).toBeVisible()
    await send()
    const card = timeline
      .locator('[data-moldy-author-kind="user"]')
      .filter({ hasText: text })
      .locator('article[data-room-assignment-status]')
    await expect(card).toHaveAttribute('data-room-assignment-status', 'completed', {
      timeout: 75_000,
    })
    const id = z.uuid().parse(await card.getAttribute('data-room-assignment-id'))
    const result = timeline.locator(
      '[data-moldy-author-kind="agent"][data-room-assignment-id="' + id + '"]',
    )
    await expect(result).toHaveCount(0)
    await card.locator('[data-room-action="open-assignment"]').click()
    const detail = page.getByRole('dialog', { name: '배정 상세' })
    const preview = detail.locator('[data-room-result-id]').filter({ hasText: reply })
    await expect(preview).toContainText('결과 미리보기')
    await preview.getByRole('button', { name: '룸에 결과 공개', exact: true }).click()
    await preview.getByRole('button', { name: '공개하기', exact: true }).click()
    await expect(preview).toContainText('공개된 결과')
    await page.keyboard.press('Escape')
    await expect(detail).toBeHidden()
    await expect(result).toHaveAttribute('data-moldy-author-id', agentId)
    await expect(result).toContainText(reply)
    expect(member.model.received(text)).toBe(true)
    return { id, result }
  }
  const { id, result } = await assignAndPublish(request, answer)
  const billed = {
    periods: [{ held: 0, used: 0.12, remaining: 9.88 }],
    month_totals: { request_count: 1, total_tokens: 44, cost_usd: 0.12 },
  }
  await expect.poll(member.readBudget).toMatchObject(billed)
  await page.reload()
  await expect(result).toContainText(answer)
  await result.locator('[data-room-action="reply"]').click()
  const people = form.getByRole('button', { name: '사람에게만', exact: true })
  if ((await people.getAttribute('aria-pressed')) !== 'true') await people.click()
  await expect(people).toHaveAttribute('aria-pressed', 'true')
  const note = '회의 일정은 제가 확인했습니다.'
  await input.fill(note)
  await send()
  await expect(timeline.getByText(note, { exact: true })).toBeVisible()
  await page.reload()
  await expect(timeline.getByText(note, { exact: true })).toBeVisible()
  expect(member.model.received(note)).toBe(false)
  expect(await member.readBudget()).toMatchObject(billed)
  const snapshot = await apiGetJson(page.request, API_BASE + path + '/snapshot')
  expect(snapshot).toMatchObject({
    assignments: expect.arrayContaining([expect.objectContaining({ id, status: 'completed' })]),
    messages: expect.arrayContaining([expect.objectContaining({ assignmentId: id, body: answer })]),
  })

  const removed = await page.request.delete(API_BASE + path + '/agents/' + agentId, {
    headers: member.csrf,
  })
  expect(removed.status()).toBe(204)
  await page.reload()
  const roster = page.locator('[data-room-action="roster"]')
  const participants = page.getByRole('list', { name: '참여자', exact: true })
  const participant = participants.getByRole('listitem').filter({ hasText: member.displayName })
  await roster.click()
  await expect(participants).toBeVisible()
  await expect(participant).toHaveCount(0)
  await roster.click()
  const ordinary = '다음 회의 일정은 다시 알려 드리겠습니다.'
  await input.fill(ordinary)
  await send()
  await expect(timeline.getByText(ordinary, { exact: true })).toBeVisible()
  expect(member.model.received(ordinary)).toBe(false)
  expect(await member.readBudget()).toMatchObject(billed)
  await invite()
  await page.reload()
  await roster.click()
  await expect(participant).toBeVisible()
  await roster.click()
  const next = '수정된 회의 시간을 검토해 주세요.'
  const updated = '다음 회의는 오전 열 시에 시작합니다.'
  member.model.respondWith(updated)
  const { result: saved } = await assignAndPublish(next, updated)
  await page.reload()
  await expect(saved).toBeVisible()
  await expect.poll(member.readBudget).toMatchObject({
    periods: [{ held: 0, used: 0.24, remaining: 9.76 }],
    month_totals: { request_count: 2, total_tokens: 88, cost_usd: 0.24 },
  })
})
