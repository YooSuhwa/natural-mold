export default async function ({ page, api, step, expect, scriptedModelId, messages, example }) {
  const items = await api.get('/api/marketplace/items?resource_type=skill&source_kind=system_seed&limit=200')
  const docx = items.find((i) => i.slug === 'docx-document')
  if (!docx) throw new Error('docx-document system skill is not seeded')
  const install = await api.post(`/api/marketplace/items/${docx.id}/install`, { install_mode: 'overwrite_existing' })
  const skillId = install.installed_skill_id ?? docx.installation?.installed_resource_id
  if (!skillId) throw new Error(`skill install returned no id: ${JSON.stringify(install).slice(0, 200)}`)

  const agent = await api.post('/api/agents', {
    name: example.reportAgent,
    system_prompt: 'Use execute_in_skill exactly when the scripted model requests it.',
    model_id: await scriptedModelId(),
    skill_ids: [skillId],
  })
  const conversation = await api.post(`/api/agents/${agent.id}/conversations`, { title: example.reportTitle })

  await page.goto(`/agents/${agent.id}/conversations/${conversation.id}`)
  const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
  await expect(composer).toBeEnabled({ timeout: 60_000 })
  await composer.fill(example.reportPrompt)
  await composer.press('Enter')

  await expect(page.getByText(messages.chat.approval.approvalRequired).last()).toBeVisible({ timeout: 30_000 })
  await step('approval-card')
  await page.getByRole('button', { name: messages.chat.approval.reject, exact: true }).last().click()
  await page.getByRole('button', { name: messages.chat.approval.rejectConfirm }).last().click()
  await expect(page.getByText(messages.chat.approval.rejected, { exact: true }).last()).toBeVisible({ timeout: 30_000 })
  await expect(page.getByText(messages.chat.approval.resumeFailed)).toHaveCount(0)
  await step('rejected')

  await expect
    .poll(async () => (await api.get(`/api/conversations/${conversation.id}/runs/active`))?.status ?? 'idle', { timeout: 30_000 })
    .toBe('idle')
  const artifacts = await api.get(`/api/conversations/${conversation.id}/artifacts`)
  const names = artifacts.map((a) => a.display_name)
  expect(names).toEqual([])

  const attention = page.locator(`[data-moldy-run-attention="${conversation.id}"]`)
  const settleStart = Date.now()
  await expect(attention).toHaveCount(0, { timeout: 15_000 })
  const sidebarSettledMs = Date.now() - settleStart
  await step('sidebar-settled', `${sidebarSettledMs}ms after run idle`)
  return { agentId: agent.id, agentName: agent.name, conversationId: conversation.id, artifacts: names, sidebarSettledMs }
}
