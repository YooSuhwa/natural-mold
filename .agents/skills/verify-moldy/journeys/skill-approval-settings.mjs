export default async function ({ page, api, step, expect, scriptedModelId, messages, example }) {
  const agent = await api.post('/api/agents', {
    name: example.agent, system_prompt: 'Reply briefly.', model_id: await scriptedModelId(),
  })
  const url = `/api/agents/${agent.id}`
  const before = await api.get(url)
  const approval = messages.toolApproval
  const open = async () => {
    const tab = page.getByRole('tab', { name: messages.agent.settings.tabs.settings, exact: true })
    await tab.click({ timeout: 60000 })
    const region = page.getByRole('region', { name: approval.title })
    await expect(region).toBeVisible({ timeout: 30000 })
    await region.getByRole('combobox', {name: approval.path.chat, exact:true}).scrollIntoViewIfNeeded()
    return region
  }
  await page.goto(`/agents/${agent.id}/settings`)
  for (const [width, height, mode, revision] of [[1440, 960, 'auto', 1], [390, 844, 'ask_all', 2]]) {
    await page.setViewportSize({width, height})
    const panel = await open()
    const chat = panel.getByRole('combobox', {name: approval.path.chat, exact:true})
    await expect(chat).toHaveValue(mode==='auto'?'ask_all':'auto')
    await chat.selectOption(mode)
    const save = page.getByRole('button', {name:approval.save, exact:true})
    await save.scrollIntoViewIfNeeded()
    await step(`pending-${width}`)
    await save.click()
    await expect(page.getByText(approval.saved,{exact:true})).toBeVisible({timeout:15000})
    await step(`saved-${width}`)
    await page.reload()
    const fresh = await open()
    await expect(fresh.getByRole('combobox', {name: approval.path.chat, exact:true})).toHaveValue(mode)
    const bounds = await fresh.boundingBox()
    if (!bounds || bounds.x < 0 || bounds.x + bounds.width > width + 1) throw Error('approval settings clipped')
    await step(`reloaded-${width}`)
    const current = await api.get(url)
    const data = await api.get(url+'/tool-approval')
    if (JSON.stringify(current.runtime_policy) !== JSON.stringify(before.runtime_policy) ||
        data.revision !== revision || (data.settings?.paths?.chat ?? 'ask_all') !== mode) {
      throw Error('runtime or approval revision mismatch')
    }
  }
  return {agentId:agent.id, revisions:2}
}
