import en from '../../messages/en.json'
import ko from '../../messages/ko.json'
import { LOCALE_COOKIE_NAME } from '../../src/i18n/locales'
import { checkCapture, examples } from './shareable.cjs'
import { API_BASE, apiGetJson, expect, loginApi, test } from '../fixtures'
import { openMainAgentsMenu } from '../helpers/open-main-conversation'

const locale = process.env.E2E_FIXTURE_LOCALE === 'en' ? 'en' : 'ko'
const messages = locale === 'en' ? en : ko
const names = examples[locale]

test.use({ locale: locale === 'en' ? 'en-US' : 'ko-KR', viewport: { width: 1440, height: 900 } })

test('captures the account, company, team and saved agent in the selected language', async ({
  baseURL,
  context,
  page,
}, testInfo) => {
  if (!baseURL) throw new Error('The capture requires a frontend URL.')
  await context.addCookies([{ name: LOCALE_COOKIE_NAME, value: locale, url: baseURL }])
  const screenshot = async (name: string) => {
    await checkCapture(page.locator('body'))
    await page.screenshot({
      path: testInfo.outputPath(`${locale}-${name}.png`),
      style: 'nextjs-portal{display:none}',
    })
  }
  const organization = page.getByTestId('organization-switcher-current')

  await page.goto('/')
  await expect(page.locator('html')).toHaveAttribute('lang', locale)
  await expect(
    page.getByRole('heading', { name: messages.moldyHome.main, exact: true }),
  ).toBeVisible()
  const agents = await openMainAgentsMenu(page, messages.moldyHome)
  await agents.click()
  await expect(page).toHaveURL(/\/agents$/)
  await expect(
    page.getByRole('heading', {
      name: messages.dashboard.greetingName.replace('{name}', names.user),
      exact: true,
    }),
  ).toBeVisible()
  await expect(organization.getByText(names.company, { exact: true })).toBeVisible()
  await expect(organization.getByText(names.team, { exact: true })).toBeVisible()

  await page.goto('/agents/new/manual')
  const agentName = page.getByPlaceholder(messages.agent.settings.namePlaceholder)
  await agentName.fill(names.agent)
  await page.getByRole('button', { name: messages.common.save, exact: true }).click()
  await expect(page).toHaveURL(/\/agents\/[^/]+\/settings$/)
  const agentId = new URL(page.url()).pathname.split('/')[2]
  if (locale === 'en') await page.setViewportSize({ width: 1600, height: 1024 })
  await page.reload()
  await expect(agentName).toHaveValue(names.agent)
  await expect(organization.getByText(names.company, { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: names.user })).toBeVisible()
  const assistant = page.getByRole('tabpanel', {
    name: locale === 'en' ? 'Edit by chat' : messages.agent.settings.tabs.fix,
  })
  const assistantHeading =
    locale === 'en'
      ? `Edit ${names.agent}`
      : messages.agent.assistant.fixHeroTitle.replace('{agentName}', names.agent)
  await expect(
    assistant.getByRole('heading', { name: assistantHeading, exact: true }),
  ).toBeVisible()
  if (locale === 'en') {
    await expect(
      assistant.getByText('Pick an example to fill in the chat box.', { exact: true }),
    ).toBeVisible()
    await expect(assistant.getByRole('button', { name: 'Add Tavily web search' })).toBeVisible()
    await expect(
      assistant.getByRole('button', { name: 'Add a to-do list for tracking tasks' }),
    ).toBeVisible()
    await expect(
      assistant.getByRole('button', { name: "Make the agent's instructions shorter" }),
    ).toBeVisible()
    await expect(assistant.getByPlaceholder('Type a message...', { exact: true })).toBeVisible()
  }
  await screenshot('agent-settings')

  if (locale === 'en') await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/agents')
  await expect(page.getByRole('main').getByText(names.agent, { exact: true })).toBeVisible()
  await expect(organization.getByText(names.team, { exact: true })).toBeVisible()
  await screenshot('dashboard')

  await loginApi(page.request)
  expect(await apiGetJson(page.request, `${API_BASE}/api/agents/${agentId}`)).toMatchObject({
    name: names.agent,
  })
})
