import { evidence } from './skill-replay-evidence.mjs'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
export default async function ({ page, api, state, step, expect, scriptedModelId, messages }) {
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
  if (state.PG_DB !== 'moldy_abcd_b') throw Error('Start with VERIFY_SKILL_REPLAY=1')
  const preview = page.locator('[data-slot="chat-right-rail"]').getByRole('dialog')
  const manualPreview = process.env.REPLAY_PREVIEW === '1'
  const openFile = async () => {
    await expect(preview).toHaveCount(0)
    const name = messages.chat.message.artifacts.openLabel.replace('{name}', '이용실적.xlsx')
    await page.getByRole('button', { name, exact: true }).click({ timeout: 45000 })
    await expect(preview.getByRole('cell', { name: '30', exact: true })).toBeVisible({
      timeout: 30000,
    })
  }
  const returnFromFile = async (prior) => {
    const approval = messages.chat.approval
    const jump = preview.getByRole('button', {
      name: prior ? approval.goToOffer : approval.goToRequest,
      exact: true,
    })
    await expect(jump).toBeInViewport({ ratio: 1, timeout: 45000 })
    await step(prior ? 'panel-with-offer' : 'file-with-request')
    if (prior) await jump.click()
    else await jump.press('Enter')
    await expect(preview).toHaveCount(0)
    const target = prior
      ? page.getByRole('region', { name: approval.priorAllow })
      : page.getByRole('group', {
          name: approval.approvalRequired,
          exact: true,
        })
    await expect(target).toBeFocused()
    await expect(target).toBeInViewport()
    if (!prior) {
      await expect(target.getByText(approval.approvalRequired, { exact: true })).toBeInViewport({
        ratio: 1,
      })
    }
  }
  const reports = []
  for (const mode of (
    process.env.REPLAY_MODE ?? '0,1,2,14,reject,cancel,double,lost,restart'
  ).split(',')) {
    const full = ['0', '1', '2', '14'].includes(mode)
    const approval = messages.chat.approval
    await page.setViewportSize(
      ['2', '0', 'parallel'].includes(mode)
        ? { width: 390, height: 844 }
        : { width: 1440, height: 960 },
    )
    let clicks = 0
    const agent = await api.post('/api/agents', {
      name: '문서 검토 ' + Date.now(),
      system_prompt: 'Prepare documents for review.',
      model_id: await scriptedModelId(),
    })
    control('seed', agent.id)
    if (mode === '14') {
      const url = '/api/agents/' + agent.id + '/tool-approval'
      const policy = await api.get(url)
      const changes = ['execute_in_skill', 'export_saved_pdf'].map((name) => {
        const tool = policy.tools.find((t) => t.name === name)
        if (!tool) throw Error('Missing ' + name + ' in ' + policy.tools.map((t) => t.name))
        return { key: tool.key, mode: 'always' }
      })
      await api.patch(url, { changes }, policy.revision)
    }
    const c = await api.post('/api/agents/' + agent.id + '/conversations', {
      title: '실행 확인 ' + mode,
    })
    console.log('chat', mode, c.id)
    await page.goto('/agents/' + agent.id + '/conversations/' + c.id, {
      timeout: 150000,
    })
    const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
    await expect(composer).toBeEnabled({ timeout: 60000 })
    await composer.fill('스킬 재생 ' + mode + ' ' + c.id)
    await composer.press('Enter')
    const button = page.getByTestId('approval-approve-button').last()
    if (mode === 'parallel') {
      const group = page.getByTestId('approval-group')
      await expect(group).toBeVisible({ timeout: 90000 })
      const send = group.getByTestId('approval-send-batch')
      for (const index of [0, 1]) {
        const card = group.getByTestId('approval-action-' + index)
        await expect(group.getByTestId('approval-approve-all-button')).toBeDisabled()
        await expect(send).toHaveCount(0)
        await expect(card.getByText(/0\.04/).first()).toBeVisible()
        await step('parallel-' + index)
        await card.getByRole('button', { name: approval.approveOne, exact: true }).click()
      }
      await expect(send).toBeEnabled()
      const pending = evidence(state, c.id)
      expect(pending).toHaveLength(2)
      for (const row of pending) {
        expect(row).toMatchObject({
          answer: 'pending',
          decision: 'ASK',
          cost: 'true',
          outbound: 0,
          charges: 0,
          published: 0,
        })
      }
      for (const index of [0, 1]) {
        await expect(
          group
            .getByTestId('approval-action-' + index)
            .getByText(/0\.04/)
            .first(),
        ).toBeVisible()
      }
      await step('parallel-review')
      await send.click()
      await expect(page.getByText('스킬 재생 완료', { exact: true }).last()).toBeVisible({
        timeout: 90000,
      })
      await step('parallel-done')
      const rows = evidence(state, c.id)
      expect(rows).toHaveLength(2)
      for (const row of rows) {
        expect(row).toMatchObject({
          answer: 'approved',
          state: 'completed',
          amount: 0.034,
          outbound: 1,
          charges: 1,
          published: 1,
        })
      }
      reports.push({ mode, pending, rows })
      continue
    }
    if (mode === '0') {
      const prior = page.getByRole('button', {
        name: messages.chat.approval.priorAllow,
      })
      if (manualPreview) {
        await expect(preview).toHaveCount(0)
        await page
          .getByRole('button', {
            name: messages.chat.page.artifacts,
            exact: true,
          })
          .click()
        await returnFromFile(true)
      }
      await expect(prior).toBeVisible({ timeout: 45000 })
      await expect(preview).toHaveCount(0)
      await step('prior')
      await prior.click()
      await expect(page.getByText(messages.chat.approval.priorDone)).toBeVisible()
      await step('prior-done')
    } else if (mode !== 'docs')
      for (let n = 1; n <= (Number(mode) || 1); n++) {
        await expect(button).toBeVisible({ timeout: 90000 })
        await expect(preview).toHaveCount(0)
        if (n === 1) {
          const pending = evidence(state, c.id).at(-1)
          expect(pending?.answer).toBe('pending')
          if (manualPreview && mode === '2') {
            await openFile()
            await returnFromFile(false)
            expect(evidence(state, c.id).at(-1).answer).toBe('pending')
          }
          await step(mode + '-before-reload')
          if (mode === 'restart') control('restart')
          await page.reload()
          await expect(button).toBeVisible({ timeout: 30000 })
          await expect(preview).toHaveCount(0)
          expect(evidence(state, c.id).at(-1).card).toBe(pending.card)
        }
        const current = evidence(state, c.id).at(-1)
        if (current.adapter === 'image') {
          await expect(button).toHaveText(
            mode === '2' || mode === '14' ? approval.approveOne : approval.approvePair,
          )
          await expect(page.getByText(/0\.0[48]/).first()).toBeVisible()
        }
        if (mode === 'reject') {
          await page.getByRole('button', { name: approval.reject, exact: true }).click()
          await page.getByRole('button', { name: approval.rejectConfirm, exact: true }).click()
          await expect
            .poll(() => evidence(state, c.id).at(-1).answer, { timeout: 20000 })
            .toBe('rejected')
          break
        }
        if (mode === 'lost') {
          const path = '/api/conversations/' + c.id + '/ag-ui/runs*'
          const lost = new Promise((resolve, reject) => {
            const timeout = setTimeout(() => reject(Error('No resume POST')), 130000)
            void page
              .route('**' + path, async (route) => {
                if (route.request().method() !== 'POST') return route.continue()
                try {
                  const response = await route.fetch({ timeout: 120000 })
                  expect(response.status()).toBe(200)
                  await route.abort('connectionreset')
                  clearTimeout(timeout)
                  resolve()
                } catch (err) {
                  clearTimeout(timeout)
                  reject(err)
                }
              })
              .then(() => button.click())
              .catch(reject)
          })
          await lost
          await page.unroute('**' + path)
          await expect
            .poll(() => evidence(state, c.id).find((r) => r.card === current.card)?.answer, {
              timeout: 20000,
            })
            .toBe('approved')
          await page.reload()
        } else if (mode === 'double') {
          await button.dblclick()
          clicks++
        } else await button.click()
        clicks++
        if (mode === 'cancel') {
          await page.locator('[data-moldy-stop-button]').last().click({ timeout: 15000 })
          await expect
            .poll(async () => await api.get('/api/conversations/' + c.id + '/runs/active'), {
              timeout: 30000,
            })
            .toBeNull()
          break
        }
        await expect(button).not.toBeVisible({ timeout: 25000 })
        await step(mode + '-approved-' + n)
      }
    const stopped = ['reject', 'cancel'].includes(mode)
    if (!stopped)
      await expect(page.getByText('스킬 재생 완료', { exact: true }).last()).toBeVisible({
        timeout: 360000,
      })
    await page.reload()
    await expect(composer).toBeVisible({ timeout: 30000 })
    if (!stopped)
      await expect(page.getByText('스킬 재생 완료', { exact: true }).last()).toBeVisible({
        timeout: 30000,
      })
    await expect(preview).toHaveCount(0)
    await step(mode + '-done')
    const rows = evidence(state, c.id)
    const files = await api.get('/api/conversations/' + c.id + '/artifacts')
    const asks = full ? Number(mode) : mode === 'docs' ? 0 : 1
    const paid = stopped || mode === 'docs' ? 0 : 2
    expect(rows.length).toBe(full ? 14 : mode === 'docs' ? 2 : stopped ? 3 : 4)
    expect(rows.filter((x) => x.card)).toHaveLength(asks)
    expect(new Set(rows.filter((x) => x.card).map((x) => x.card)).size).toBe(asks)
    expect(rows.reduce((n, x) => n + x.outbound, 0)).toBe(paid)
    expect(rows.filter((x) => x.charges)).toHaveLength(paid)
    expect(files).toHaveLength(full ? 8 : paid + 1)
    expect(rows.filter((x) => x.published)).toHaveLength(files.length)
    expect(new Set(rows.map((r) => r.call)).size).toBe(rows.length)
    for (const row of rows) {
      const ask =
        mode === '14' || (row.step === 3 && mode !== '0') || (row.step === 4 && mode === '2')
      expect(row.decision).toBe(ask ? 'ASK' : 'AUTO')
      expect(row.reasons.length).toBeGreaterThan(0)
      if (!ask)
        expect(row.reasons).toEqual([
          row.adapter === 'image' ? 'matched_batch_item' : 'verified_internal',
        ])
      if (ask) {
        expect(row.answer).toBe(mode === 'reject' ? 'rejected' : 'approved')
        if (mode !== 'reject') expect(row.resume).toBeTruthy()
        if (row.adapter === 'image') expect(row.cost).toBe('true')
      }
      if (!stopped || row.step < 3) expect(row.state).toBe('completed')
      if (row.amount !== null) expect(row.amount).toBe(0.034)
      if (row.version)
        expect(
          files.some((f) => f.current_version_id === row.version || f.version_id === row.version),
        ).toBe(true)
    }
    reports.push({ mode, clicks, asks, paid, rows })
  }
  return reports
}
