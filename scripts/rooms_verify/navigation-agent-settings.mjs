import assert from 'node:assert/strict'

const timing = { timeout: 30_000 }
const role = (page, name) => page.getByRole('combobox', { name, exact: true })
const button = (page, name) => page.getByRole('button', { name, exact: true })
const option = (page, name) => page.getByRole('option', { name, exact: true })

async function readOnClick(page, path, control) {
  const [response] = await Promise.all([
    page.waitForResponse((candidate) =>
      candidate.request().method() === 'GET' && new URL(candidate.url()).pathname === path, timing),
    control.click(),
  ])
  assert.equal(response.status(), 200)
  return response.json()
}

async function persistedRoster(page, path) {
  await page.reload()
  const participants = page.getByRole('tab', { name: '참여자', exact: true })
  return (await readOnClick(page, path + '/participants', participants)).agents
}

export async function verifyRoomAgentSettings({ page, path, expect, mutation, record }) {
  const overview = page.getByRole('tab', { name: '개요', exact: true })
  await overview.click()
  const mode = role(page, '에이전트 응답 방식')
  await expect(mode).toContainText('멘션할 때만', timing)
  await mode.click()
  const setting = await mutation(page, 'PATCH', path, option(page, '담당 에이전트 추천'), 200)
  assert.deepEqual(setting.request().postDataJSON(), { response_mode: 'suggest' })
  assert.equal((await setting.json()).response_mode, 'suggest')
  await page.reload()
  await overview.click()
  await expect(mode).toContainText('담당 에이전트 추천', timing)

  await page.getByRole('tab', { name: '참여자', exact: true }).click()
  await expect(page.getByText('참여 중인 에이전트가 없습니다.', { exact: true })).toBeVisible(timing)
  const { items } = await readOnClick(page, path + '/agent-candidates', button(page, '에이전트 초대'))
  assert.ok(items.length > 0, 'room owner can invite at least one available agent')
  const candidate = items[0]
  const dialog = page.getByRole('dialog', { name: '에이전트 초대', exact: true })
  const candidates = dialog.getByRole('group', { name: '초대할 수 있는 에이전트', exact: true })
  const radio = candidates.getByRole('radio').and(candidates.locator('input[value="' + candidate.agent_id + '"]'))
  await radio.check()
  await expect(radio).toBeChecked(timing)
  await role(dialog, '룸 역할').click()
  await option(page, '조사').click()
  const invited = await mutation(page, 'POST', path + '/agents', button(dialog, '초대'), 201)
  assert.deepEqual(invited.request().postDataJSON(), { agent_id: candidate.agent_id, role: 'researcher' })
  await expect(dialog).toBeHidden(timing)
  const agentPath = path + '/agents/' + candidate.agent_id
  const safeName = 'Agent ' + candidate.agent_id.replaceAll('-', '').slice(0, 8)
  const participant = (agentRole) => ({
    agent_id: candidate.agent_id, display_name: safeName, role: agentRole, availability: 'available',
  })
  assert.deepEqual(await invited.json(), participant('researcher'))
  assert.deepEqual(await persistedRoster(page, path), [participant('researcher')])

  const picker = role(page, safeName + '의 룸 역할')
  await expect(picker).toContainText('조사', timing)
  await picker.click()
  const changed = await mutation(page, 'PATCH', agentPath, option(page, '작성'), 200)
  assert.deepEqual(changed.request().postDataJSON(), { role: 'writer' })
  assert.deepEqual(await persistedRoster(page, path), [participant('writer')])
  await expect(picker).toContainText('작성', timing)
  await button(page, safeName + ' 룸에서 제거').click()
  const confirm = page.getByRole('alertdialog', { name: '에이전트를 룸에서 제거할까요?', exact: true })
  await mutation(page, 'DELETE', agentPath, button(confirm, '제거'), 204)
  assert.deepEqual(await persistedRoster(page, path), [])
  await expect(page.getByText('참여 중인 에이전트가 없습니다.', { exact: true })).toBeVisible(timing)
  record('owner-room-agent-settings', {
    responseModeUpdated: 200, agentInvited: 201, roleChanged: 200, agentRemoved: 204,
    rosterReloads: 3, persistedResponseMode: true,
  })
}

export async function verifyArchivedRoomControls(page, expect) {
  await page.getByRole('tab', { name: '개요', exact: true }).click()
  await expect(page.getByText('보관한 룸입니다. 복원하면 다시 수정할 수 있습니다.', { exact: true })).toBeVisible(timing)
  await expect(page.getByText('담당 에이전트 추천', { exact: true })).toBeVisible(timing)
  await expect(role(page, '에이전트 응답 방식')).toHaveCount(0, timing)
  await page.getByRole('tab', { name: '참여자', exact: true }).click()
  await expect(page.getByText('참여 중인 에이전트가 없습니다.', { exact: true })).toBeVisible(timing)
  await expect(button(page, '에이전트 초대')).toHaveCount(0, timing)
  await page.getByRole('tab', { name: '개요', exact: true }).click()
}
