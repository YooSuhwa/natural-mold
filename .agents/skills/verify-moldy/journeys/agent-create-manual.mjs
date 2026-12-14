// Feature: agent-create (features/agent-create.md)
// User path: /agents/new -> "직접 만들기" -> fill name -> 저장 -> lands on settings;
// API and the reloaded settings page both show the saved agent.
export default async function ({ page, api, step, expect, locale, messages, example }) {
  const name = example.agent

  await page.goto('/agents/new')
  await expect(page.getByRole('heading', { name: messages.agent.new.hero.title })).toBeVisible({ timeout: 60_000 })
  await step('creation-chooser')
  const manual = page.getByRole('main').getByRole('link').filter({ hasText: messages.agent.new.manual.title })
  await expect(manual).toHaveAttribute('href', '/agents/new/manual')
  await manual.click()
  await expect(page).toHaveURL(/\/agents\/new\/manual$/, { timeout: 60_000 })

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
  const assistant = page.getByRole('tabpanel', { name: messages.agent.settings.tabs.fix, exact: true })
  const assistantHeading = messages.agent.assistant.fixHeroTitle.replace('{agentName}', name)
  await expect(assistant.getByRole('heading', { name: assistantHeading, exact: true })).toBeVisible({ timeout: 30_000 })
  if (locale === 'en') {
    await expect(assistant.getByText(messages.agent.assistant.fixHeroSubtitle, { exact: true })).toBeVisible()
    const { addTavily, addTodo, compactPrompt } = messages.agent.suggestion
    for (const suggestion of [addTavily, addTodo, compactPrompt]) {
      await expect(assistant.getByRole('button', { name: suggestion })).toBeVisible()
    }
    await expect(assistant.getByPlaceholder(messages.chat.input.placeholder, { exact: true })).toBeVisible()
  }
  await step('settings-after-reload')
  return { agentId, name, modelId: agent.model?.id ?? null, modelName: agent.model?.display_name ?? null }
}
