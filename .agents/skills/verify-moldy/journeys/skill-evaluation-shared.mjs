import path from 'node:path'

export const visible = { timeout: 30_000 }

export const button = (region, name) => region.getByRole('button', { name, exact: true })

export async function responseTo({ page, expect }, target, method, pathname, status) {
  const [response] = await Promise.all([
    page.waitForResponse(
      (res) => new URL(res.url()).pathname === pathname && res.request().method() === method,
      { timeout: 120_000 },
    ),
    target.click(),
  ])
  expect(response.status(), `${method} ${pathname}`).toBe(status)
  return response
}

export async function install(ctx, slug) {
  const { page, expect, step, state, messages, api } = ctx
  expect(state.PG_DB).toBe('moldy_skill_evaluation')
  page.setDefaultTimeout(90_000)
  const t = messages.skill
  await page.goto('/skills', { timeout: 120_000 })
  await button(page, t.studio.list.uploadPackage).click()
  const dialog = page.getByRole('dialog')
  await dialog
    .getByLabel(t.createDialog.package.submit, { exact: true })
    .setInputFiles(path.join(state.WORK, slug + '.zip'))
  await expect(dialog).toHaveCSS('opacity', '1', visible)
  await step('package-selected')
  const upload = await responseTo(
    ctx,
    button(dialog, t.intake.inspect),
    'POST',
    '/api/skill-intakes',
    202,
  )
  const intake = '/api/skill-intakes/' + (await upload.json()).id
  let row
  await expect
    .poll(
      async () => {
        row = await api.get(intake)
        return row.state
      },
      { timeout: 240_000 },
    )
    .not.toBe('inspecting')
  expect(row).toMatchObject({
    state: 'ready',
    inspection: { complete: true, missing_checks: [], scripts: 1 },
    sandbox_status: 'enabled',
  })
  const confirm = row.allowed_actions.includes('confirm_and_commit')
  const action = confirm ? 'confirm_and_commit' : 'commit'
  expect(row.allowed_actions).toContain(action)
  if (confirm) await page.getByRole('checkbox', { name: t.intake.ack, exact: true }).click()
  const commit = button(page, t.intake[action])
  await expect(commit).toBeEnabled({ timeout: 30_000 })
  await commit.scrollIntoViewIfNeeded()
  await step('inspection')
  const installation = await responseTo(ctx, commit, 'POST', intake + '/commit', 201)
  const { skill_id: skillId, revision_id: revisionId } = await installation.json()
  expect(revisionId).toBeTruthy()
  const sets = '/api/skills/' + skillId + '/evaluations'
  const [set] = await api.get(sets)
  expect(set.evals).toHaveLength(8)
  await page.getByRole('row').filter({ hasText: slug }).getByText(slug, { exact: true }).click()
  await page.getByTestId('studio-tab-evaluation').click()
  await page.waitForURL('**/skills/' + skillId + '/evaluation')
  await expect(page.getByTestId('evaluation-set-' + set.id)).toContainText(set.name, visible)
  await step('installed')
  return { skillId, revisionId, setId: set.id, route: sets + '/' + set.id, evals: set.evals }
}
