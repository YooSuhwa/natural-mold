import assert from 'node:assert/strict'

const timing = { timeout: 30_000 }

function matchingResponse(method, pathname) {
  return (response) =>
    response.request().method() === method && new URL(response.url()).pathname === pathname
}

export async function revokeMemberFromRoom({ owner, member, state, expect }) {
  const room = state.rooms.a
  const roomPath = '/projects/' + room.id
  const ownerPage = owner.page
  assert.equal(new URL(member.page.url()).pathname, roomPath)
  await ownerPage.goto(roomPath)
  const heading = ownerPage.getByRole('heading', { level: 1, name: room.name, exact: true })
  await expect(heading).toBeVisible(timing)
  await ownerPage.getByRole('tab', { name: '참여자', exact: true }).click()
  const accessPath = '/api/resources/room/' + room.id + '/access'
  const [accessResponse] = await Promise.all([
    ownerPage.waitForResponse(matchingResponse('GET', accessPath), timing),
    ownerPage.getByRole('button', { name: '사람 초대 및 권한 관리', exact: true }).click(),
  ])
  assert.equal(accessResponse.status(), 200)
  const { items } = await accessResponse.json()
  const grant = items.find((row) => row.grant_id === state.member_a_grant_id)
  assert.ok(grant)
  assert.equal(grant.source, 'direct')
  assert.equal(grant.principal.type, 'user')
  assert.equal(grant.principal.id, state.member.id)
  assert.equal(grant.level, 'member')
  assert.ok(grant.revocable)

  const dialog = ownerPage.getByRole('dialog', { name: room.name + ' 공유', exact: true })
  const accessList = dialog.getByRole('list', { name: '접근 권한이 있는 대상', exact: true })
  const displayName = grant.principal.display_name || grant.principal.id
  const role = accessList.getByRole('combobox', { name: displayName + ' 역할 변경', exact: true })
  await role.click()
  const grantsPath = '/api/resources/room/' + room.id + '/grants'
  const [updated] = await Promise.all([
    ownerPage.waitForResponse(matchingResponse('POST', grantsPath), timing),
    ownerPage.getByRole('option', { name: '편집', exact: true }).click(),
  ])
  assert.equal(updated.status(), 201)
  const edited = await updated.json()
  assert.ok(edited.grant_id && edited.grant_id !== state.member_a_grant_id)
  assert.deepEqual(edited.principal, { type: 'user', id: state.member.id })
  assert.equal(edited.level, 'editor')
  assert.equal(edited.expires_at, grant.expires_at)
  await expect(role).toContainText('편집', timing)
  const activeAccess = await owner.api('GET', accessPath)
  assert.equal(activeAccess.status(), 200)
  const directGrants = (await activeAccess.json()).items.filter(
    (entry) => entry.source === 'direct' && entry.principal.type === 'user' && entry.principal.id === state.member.id,
  )
  assert.deepEqual(directGrants.map((entry) => [entry.grant_id, entry.level]), [[edited.grant_id, 'editor']])
  await expect.poll(async () => {
    const detail = await member.api('GET', '/api/rooms/' + room.id)
    assert.equal(detail.status(), 200)
    const { permissions } = await detail.json()
    return permissions.includes('can_view') && permissions.includes('can_edit_room')
  }, timing).toBe(true)

  const remove = accessList.getByRole('button', { name: displayName + ' 공유 회수', exact: true })
  await remove.click()
  const confirm = ownerPage.getByRole('alertdialog', {
    name: displayName + '의 공유를 회수할까요?',
    exact: true,
  })
  const expectedDelete = '/api/grants/' + edited.grant_id
  const [deleted] = await Promise.all([
    ownerPage.waitForResponse(matchingResponse('DELETE', expectedDelete), timing),
    confirm.getByRole('button', { name: '회수', exact: true }).click(),
  ])
  assert.equal(deleted.status(), 204)
  await expect(accessList).toBeVisible(timing)
  await expect(remove).toHaveCount(0, timing)
  assert.equal(new URL(member.page.url()).pathname, roomPath)
}
