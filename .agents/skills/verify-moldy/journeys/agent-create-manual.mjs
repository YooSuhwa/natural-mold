// Feature: agent-create (features/agent-create.md)
// User path: /agents/new -> "직접 만들기" -> fill name -> 저장 -> lands on settings;
// API and the reloaded settings page both show the saved agent.
export default async function ({ page, api, step, expect, locale, messages, example }) {
  const name = example.agent

  await page.goto('/agents/new')
  await expect(page.getByRole('heading', { name: messages.agent.new.hero.title })).toBeVisible({ timeout: 60_000 })
  await step('creation-chooser')
  await page.getByRole('main').getByText(messages.agent.new.manual.title).click()
  await page.waitForURL(/\/agents\/new\/manual/, { timeout: 30_000 })

  await page.getByPlaceholder(messages.agent.settings.namePlaceholder).fill(name)
  await step('form-filled')
  await page.getByRole('button', { name: messages.common.save, exact: true }).click()
  await expect(page).toHaveURL(/\/agents\/[^/]+\/settings$/, { timeout: 30_000 })
  const agentId = page.url().match(/\/agents\/([^/]+)\/settings$/)[1]
  await step('saved-settings')

  const agent = await api.get(`/api/agents/${agentId}`)
  if (agent.name !== name) throw new Error(`API agent name ${agent.name} != ${name}`)

  if (locale === 'en') await page.setViewportSize({ width: 1600, height: 1024 })
  await page.reload()
  await expect(page.getByPlaceholder(messages.agent.settings.namePlaceholder)).toHaveValue(name, { timeout: 30_000 })
  const assistant = page.getByRole('tabpanel', {
    name: locale === 'en' ? 'Edit with AI' : messages.agent.settings.tabs.fix,
  })
  const assistantHeading = locale === 'en'
    ? `Edit ${name}`
    : messages.agent.assistant.fixHeroTitle.replace('{agentName}', name)
  await expect(assistant.getByRole('heading', { name: assistantHeading, exact: true })).toBeVisible({ timeout: 30_000 })
  if (locale === 'en') {
    await expect(assistant.getByText("Describe what you'd like to change.", { exact: true })).toBeVisible()
    await expect(assistant.getByRole('button', { name: 'Add Tavily web search' })).toBeVisible()
    await expect(assistant.getByRole('button', { name: 'Add a to-do list for tracking tasks' })).toBeVisible()
    await expect(assistant.getByRole('button', { name: "Make the agent's instructions shorter" })).toBeVisible()
    await expect(assistant.getByPlaceholder('Type a message...', { exact: true })).toBeVisible()
  }
  await step('settings-after-reload')
  return { agentId, name, modelId: agent.model?.id ?? null, modelName: agent.model?.display_name ?? null }
}
