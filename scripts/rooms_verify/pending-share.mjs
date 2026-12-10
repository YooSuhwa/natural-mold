import assert from 'node:assert/strict'

const timing = { timeout: 60_000 }

export async function submitPendingShare({ ownerPage, roomId, member, expect }) {
  await ownerPage.goto('/projects/' + roomId)
  await expect(ownerPage.getByRole('heading', { level: 1, name: '새 룸', exact: true })).toBeVisible(timing)
  await ownerPage.getByRole('tab', { name: '참여자', exact: true }).click()
  await ownerPage.getByRole('button', { name: '사람 초대 및 권한 관리', exact: true }).click()
  const dialog = ownerPage.getByRole('dialog', { name: '새 룸 공유', exact: true })
  const form = dialog.getByRole('form', { name: '공유 대상 추가', exact: true })
  const pickerLabel = '공유할 사람 또는 그룹'
  const [search] = await Promise.all([
    ownerPage.waitForResponse((response) => {
      const url = new URL(response.url())
      return response.request().method() === 'GET' && url.pathname.endsWith('/principals')
        && url.searchParams.get('q') === member.name
    }, timing),
    form.getByRole('combobox', { name: pickerLabel, exact: true }).fill(member.name),
  ])
  assert.equal(search.status(), 200)
  const target = (await search.json()).find((result) => result.type === 'user' && result.id === member.id)
  assert.ok(target, 'ordinary member is selectable in the organization directory')
  const list = form.getByRole('listbox', { name: pickerLabel, exact: true })
  let option = list.getByRole('option').filter({ has: ownerPage.getByText(target.display_name, { exact: true }) })
  if (target.email) option = option.filter({ has: ownerPage.getByText(target.email, { exact: true }) })
  await option.click()
  const role = form.getByRole('radio', { name: '멤버', exact: true })
  await role.check()
  await expect(role).toBeChecked(timing)

  const path = '/api/resources/room/' + roomId + '/grants'
  const isGrantPost = (request) => request.method() === 'POST' && new URL(request.url()).pathname === path
  let submissions = 0
  const countSubmission = (request) => { if (isGrantPost(request)) submissions += 1 }
  ownerPage.on('request', countSubmission)
  try {
    const [saved] = await Promise.all([
      ownerPage.waitForResponse((response) => isGrantPost(response.request()), timing),
      form.getByRole('button', { name: '공유', exact: true }).click(),
    ])
    assert.equal(saved.status(), 202)
    const principal = { type: 'user', id: member.id }
    const payload = saved.request().postDataJSON()
    assert.deepEqual(payload.principal, principal)
    assert.equal(payload.level, 'member')
    const grant = await saved.json()
    assert.deepEqual(grant.principal, principal)
    assert.equal(grant.level, 'member')
    assert.equal(grant.projection_status, 'pending')
    assert.match(grant.grant_id, /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i)
    assert.ok(Number.isFinite(Date.parse(grant.granted_at)), 'grant has a valid version timestamp')
    const notice = dialog.getByRole('status').filter({
      hasText: '권한 변경을 저장했어요. 룸 접근 권한에 반영됐는지 확인하고 있어요.',
    })
    await expect(notice).toBeVisible(timing)
    assert.equal(submissions, 1, 'one share submission')
    return { dialog, grant }
  } finally {
    ownerPage.off('request', countSubmission)
  }
}
