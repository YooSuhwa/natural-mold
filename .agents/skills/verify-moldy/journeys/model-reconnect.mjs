import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import { evidence } from './skill-replay-evidence.mjs'

export default async function ({ page, api, state, step, expect, scriptedModelId, messages }) {
  if (state.PG_DB !== 'moldy_abcd_b') throw Error('Requires VERIFY_SKILL_REPLAY=1')
  const agent = await api.post('/api/agents', {
    name: '모델 연결 ' + Date.now(),
    system_prompt: 'Prepare images.',
    model_id: await scriptedModelId(),
  })
  execFileSync(
    'bash',
    [
      fileURLToPath(new URL('../scripts/skill-replay.sh', import.meta.url)),
      state.RUN_ID,
      'seed',
      agent.id,
    ],
    { stdio: 'inherit' },
  )
  const data = JSON.parse(readFileSync(path.join(state.WORK, 'replay.json'), 'utf8'))
  const skill = Object.keys(data.skills).find((id) => data.skills[id].image)
  const url = '/api/skills/' + skill + '/credential-bindings/image_endpoint'
  const t = messages.model.connection
  const button = (name) => page.getByRole('button', { name, exact: true })
  const open = async () => {
    const c = await api.post('/api/agents/' + agent.id + '/conversations', {
      title: '연결 확인',
    })
    await page.goto('/agents/' + agent.id + '/conversations/' + c.id, {
      timeout: 150000,
    })
    const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
    await expect(composer).toBeEnabled({ timeout: 60000 })
    return { c, composer }
  }
  await page.setViewportSize({ width: 390, height: 844 })
  await api.delete(url)
  try {
    const { c, composer } = await open()
    await composer.fill('스킬 재생 reconnect ' + c.id)
    await composer.press('Enter')
    await expect(button(t.reconnect)).toBeVisible({ timeout: 60000 })
    await step('missing-image')
    expect(evidence(state, c.id)).toEqual([])
    await button(t.retry).click()
    await expect(page.getByRole('heading', { name: t.blocked })).toBeVisible({
      timeout: 30000,
    })
    await expect(button(t.reconnect)).toBeEnabled({ timeout: 30000 })
    await button(t.reconnect).click()
    await expect(page.getByRole('dialog')).toContainText(t.image)
    let model = (await api.get('/api/models')).find(
      (m) => m.provider === 'openai' && m.model_name === 'gpt-image-2',
    )
    if (!model) {
      await button(t.addModel).click()
      const add = messages.model.addDialog
      await page.getByRole('tab', { name: add.tabs.custom }).click()
      await page.locator('#m-model-name').fill('gpt-image-2')
      await page.locator('#m-display-name').fill('Photo Fixture')
      await page.getByRole('checkbox', { name: t.output }).click()
      await button(add.actions.save).click()
      await expect(page.locator('#m-model-name')).toHaveCount(0)
      model = (await api.get('/api/models')).find(
        (m) => m.provider === 'openai' && m.model_name === 'gpt-image-2',
      )
    }
    expect(model.output_modalities).toContain('image')
    writeFileSync(
      path.join(state.WORK, 'image-rates.json'),
      JSON.stringify([
        {
          provider: 'openai',
          model_id: model.id,
          base_url: 'https://api.openai.com/v1',
          model: model.model_name,
          version: 'test',
          maximum_usd: '0.04',
          fixed_usd: '0.03',
          idempotency_verified: true,
          expires_at: data.until,
          sizes: ['1536x864'],
          operations: ['generations'],
          inline_result: true,
          evidence_sha256: 'a'.repeat(64),
        },
      ]),
    )
    await page.getByRole('button', { name: new RegExp(messages.skill.detailDialog.imageEndpoint) }).click()
    await page.getByRole('combobox', { name: t.selectImage }).click()
    await page.getByRole('option', { name: /Photo Fixture/ }).click()
    await expect(page.getByRole('combobox', { name: t.selectImage })).toContainText(model.display_name)
    await expect(page.locator('#field-base_url')).toHaveValue('https://api.openai.com/v1')
    await expect(page.locator('#field-image_model')).toHaveValue(model.model_name)
    await page.locator('#cred-name').fill('Photo ' + Date.now())
    await page.locator('#field-api_key').fill('fixture-only')
    await button(messages.credentials.create.save).click()
    await expect(
      page.getByText(messages.skill.detailDialog.allRequiredCredentialsBound),
    ).toBeVisible()
    await step('image-connected')
    await button(t.back).click()
    await expect(button(t.retry)).toBeEnabled()
    expect(evidence(state, c.id)).toEqual([])
    await button(t.retry).click()
    const approve = page.getByTestId('approval-approve-button').last()
    await expect(approve).toBeEnabled({ timeout: 60000 })
    expect(evidence(state, c.id)).toMatchObject([
      { decision: 'ASK', cost: 'true', outbound: 0, charges: 0 },
    ])
    await step('image-approval')
    await approve.click()
    await expect(page.getByText('스킬 재생 완료', { exact: true }).last()).toBeVisible({
      timeout: 90000,
    })
    expect(evidence(state, c.id)).toMatchObject([{ outbound: 1, charges: 1, published: 1 }])
    await step('image-done')
  } finally {
    await api.put(url, { credential_id: data.credential })
  }
  await page.setViewportSize({ width: 1366, height: 900 })
  const chat = await api.post('/api/models', {
    provider: 'openai',
    model_name: 'fixture-' + Date.now(),
    display_name: '업무 대화 ' + Date.now(),
    output_modalities: ['text'],
  })
  const { composer } = await open()
  const bodies = []
  await page.route('**/ag-ui/runs*', async (route) => {
    if (route.request().method() !== 'POST') return route.continue()
    bodies.push(route.request().postData())
    if (bodies.length === 1)
      return route.fulfill({
        status: 422,
        json: {
          error: { code: 'llm_credential_required', message: 'fixture' },
        },
      })
    return route.continue()
  })
  await composer.fill('모델 연결 확인')
  await composer.press('Enter')
  await button(t.reconnect).click()
  await expect(page.getByRole('dialog')).toContainText(t.chat)
  await expect(page.getByRole('combobox', { name: t.select })).toContainText('e2e_scripted')
  const prior = await scriptedModelId()
  const registered = (await api.get('/api/models')).find((m) => m.id === prior)
  await expect(page.getByRole('combobox', { name: t.select })).toContainText(registered.display_name)
  await button(t.back).click()
  await button(t.reconnect).click()
  await page.getByRole('combobox', { name: t.select }).click()
  await page.getByRole('option', { name: new RegExp(chat.display_name) }).click()
  await expect(page.getByRole('combobox', { name: t.select })).toContainText(chat.display_name)
  await expect(page.getByRole('listbox')).toHaveCount(0)
  await expect(page.locator('body')).not.toContainText('e2e_scripted', { useInnerText: true })
  await step('chat-connect')
  await button(t.newKey).click()
  await page.locator('#cred-name').fill('Chat ' + Date.now())
  await page.locator('#field-api_key').fill('fixture-only')
  await button(messages.credentials.create.save).click()
  await expect(page.locator('#field-api_key')).toHaveCount(0)
  await button(t.save).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  const connected = await api.get('/api/agents/' + agent.id)
  expect(connected.model.id).toBe(chat.id)
  expect(connected.llm_credential_id).toBeTruthy()
  expect(bodies).toHaveLength(1)
  await button(t.reconnect).click()
  await page.getByRole('combobox', { name: t.select }).click()
  await page.getByRole('option', { name: /e2e_scripted/ }).click()
  await button(t.save).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  expect(bodies).toHaveLength(1)
  const restored = await api.get('/api/agents/' + agent.id)
  expect(restored.model.id).toBe(prior)
  expect(restored.llm_credential_id).toBeNull()
  await button(messages.chat.page.retryMessage).dblclick()
  await expect(page.getByText('모델을 다시 연결했어요.', { exact: true }).last()).toBeVisible({
    timeout: 60000,
  })
  expect(bodies).toEqual([bodies[0], bodies[0]])
  await step('chat-retried')
  const next = await open()
  await next.composer.fill('로그인 만료 확인 ' + next.c.id)
  await next.composer.press('Enter')
  await expect(page.getByText(t.expired)).toBeVisible({ timeout: 45000 })
  await button(t.reconnect).click()
  await expect(page.getByRole('dialog')).toContainText(t.chat)
  await button(t.back).click()
  await step('expired')
  await button(messages.chat.message.retry).click()
  await expect(page.getByText('모델을 다시 연결했어요.', { exact: true })).toBeVisible({
    timeout: 45000,
  })
  await step('expired-retried')
  return { image: 'one approved post', chat: 'one retry' }
}
