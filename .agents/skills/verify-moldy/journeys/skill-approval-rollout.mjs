import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync, rmSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import { evidence } from './skill-replay-evidence.mjs'

export default async function ({
  page,
  api,
  apiLogin,
  state,
  step,
  expect,
  scriptedModelId,
  messages,
}) {
  if (state.PG_DB !== 'moldy_abcd_b') throw Error('Requires VERIFY_SKILL_REPLAY=1')
  const control = (...args) =>
    execFileSync(
      'bash',
      [
        fileURLToPath(new URL('../scripts/skill-replay.sh', import.meta.url)),
        state.RUN_ID,
        ...args,
      ],
      { stdio: 'inherit' },
    )
  const sql = (query) =>
    execFileSync(
      path.join(state.PG_BIN, 'psql'),
      [
        '-XAt',
        '-v',
        'ON_ERROR_STOP=1',
        '-U',
        'moldy',
        '-h',
        '127.0.0.1',
        '-p',
        state.PG_PORT,
        '-d',
        state.PG_DB,
        '-c',
        query,
      ],
      { env: { PGPASSFILE: path.join(state.WORK, 'pgpass') }, encoding: 'utf8' },
    ).trim()
  const marker = path.join(state.WORK, 'lose-receipt')
  const results = []
  const phase = async (mode) => {
    await page.goto('/api/health')
    control(mode)
    await apiLogin()
    console.log('switch', mode)
  }
  const start = async (mode, policy) => {
    const agent = await api.post('/api/agents', {
      name: '전환 검증 ' + Date.now(),
      system_prompt: 'Prepare documents for review.',
      model_id: await scriptedModelId(),
    })
    control('seed', agent.id)
    const c = await api.post('/api/agents/' + agent.id + '/conversations', {
      title: '전환 확인 ' + mode,
    })
    if (!/^[a-f0-9-]{36}$/.test(c.id)) throw Error('invalid chat')
    c.url = '/agents/' + agent.id + '/conversations/' + c.id
    await page.goto(c.url, { timeout: 120000 })
    const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
    await expect(composer).toBeEnabled({ timeout: 60000 })
    await composer.fill('스킬 재생 ' + mode + ' ' + c.id)
    await composer.press('Enter')
    console.log('chat', mode, c.id)
    await expect
      .poll(
        () =>
          sql(
            `select coalesce(metadata_json->>'skill_policy_mode','legacy') from conversation_runs where conversation_id='${c.id}' order by created_at limit 1`,
          ),
        { timeout: 30000 },
      )
      .toBe(policy)
    return c
  }
  const approve = page.getByTestId('approval-approve-button').last()
  const waiting = async (c) => {
    await expect(approve).toBeVisible({ timeout: 90000 })
    const row = sql(
      `select id from approval_requests where conversation_id='${c.id}' and status='pending'`,
    )
    expect(row).toMatch(/^[a-f0-9-]{36}$/)
    return row
  }
  const decide = async (c) => {
    await waiting(c)
    await approve.click()
    await expect(approve).not.toBeVisible({ timeout: 25000 })
  }
  const complete = async (c, name, cards) => {
    await expect(page.getByText('스킬 재생 완료', { exact: true }).last()).toBeVisible({
      timeout: 90000,
    })
    const files = await api.get('/api/conversations/' + c.id + '/artifacts')
    expect(files).toHaveLength(1)
    expect(files[0].display_name).toBe('이용실적.xlsx')
    expect(
      sql(
        `select count(*) from approval_requests where conversation_id='${c.id}' and status='approved'`,
      ),
    ).toBe(String(cards))
    const rows = evidence(state, c.id)
    expect(rows.length).toBe(name === 'compare' || name === 'legacy' ? 0 : 2)
    for (const row of rows) expect(row.decision).toBe(cards ? 'ASK' : 'AUTO')
    results.push({ name, cards, sha: files[0].sha256, rows })
    await step(name + '-done')
  }
  await phase('legacy')
  const original = await start('legacy', 'legacy')
  const pending = await waiting(original)
  await step('legacy-pending')
  await phase('compare')
  const comparison = await start('compare', 'compare')
  await decide(comparison)
  await decide(comparison)
  await complete(comparison, 'compare', 2)
  const log = readFileSync(path.join(state.RUN_DIR, 'logs', 'RUN_WORKER.log'), 'utf8')
  expect(
    log.match(/skill comparison tool=execute_in_skill candidate=AUTO reasons=verified_internal/g)
      ?.length,
  ).toBe(2)
  await phase('docs')
  const docs = await start('docs', 'enforce')
  await complete(docs, 'docs', 0)
  await phase('images')
  writeFileSync(marker, 'once', { flag: 'wx' })
  let unknown
  try {
    unknown = await start('unknown', 'enforce')
    await decide(unknown)
    await expect
      .poll(
        () =>
          sql(
            `select error_code from conversation_runs where conversation_id='${unknown.id}' order by created_at desc limit 1`,
          ),
        { timeout: 60000 },
      )
      .toBe('skill_provider_unknown')
    await expect(
      page.getByText(messages.chat.page.recovery.skill_provider_unknown).first(),
    ).toBeVisible({ timeout: 15000 })
    await step('unknown')
  } finally {
    rmSync(marker, { force: true })
  }
  const before = evidence(state, unknown.id)
  expect(before.map((r) => r.outbound)).toEqual([0, 0, 1])
  expect(before.some((r) => r.charges)).toBe(false)
  await phase('docs')
  const item = sql(
    `select i.tenant_id,i.org_id,i.item_id from skill_image_items i where i.conversation_id='${unknown.id}' and state='sent'`,
  ).split('|')
  expect(item).toHaveLength(3)
  control('lookup', ...item)
  control('lookup', ...item)
  const after = evidence(state, unknown.id)
  expect(after.map((r) => r.charges)).toEqual([0, 0, 1])
  expect(after.map((r) => r.outbound)).toEqual([0, 0, 1])
  expect(after.at(-1).amount).toBe(0.034)
  results.push({ name: 'images-off', before, after })
  await phase('manual')
  await page.goto(original.url)
  expect(await waiting(original)).toBe(pending)
  await decide(original)
  await decide(original)
  await complete(original, 'legacy', 2)
  const manual = await start('manual', 'enforce')
  await decide(manual)
  await decide(manual)
  await complete(manual, 'manual', 2)
  await phase('legacy')
  const last = await start('legacy', 'legacy')
  await waiting(last)
  await page.getByRole('button', { name: messages.chat.approval.reject, exact: true }).click()
  await page
    .getByRole('button', { name: messages.chat.approval.rejectConfirm, exact: true })
    .click()
  await expect
    .poll(() => sql(`select status from approval_requests where conversation_id='${last.id}'`))
    .toBe('rejected')
  expect(await api.get('/api/conversations/' + last.id + '/artifacts')).toHaveLength(0)
  expect(evidence(state, unknown.id)).toEqual(after)
  expect(await api.get('/api/conversations/' + original.id + '/artifacts')).toHaveLength(1)
  await step('legacy-rejected')
  return results
}
