import { NextIntlClientProvider } from 'next-intl'
import { getMessages } from 'next-intl/server'

import SettingsLayout from '@/app/settings/layout'
import { EmergencyStopButton } from '@/features/approvals/components/emergency-stop-button'
import { ScopedIntlProvider } from '@/i18n/scoped-messages'
import { emergencyStopsApi } from '@/lib/api/approvals'
import en from '../../../messages/en.json'
import ko from '../../../messages/ko.json'
import { render, screen, userEvent } from '../../test-utils'

vi.mock('next-intl/server', () => ({ getMessages: vi.fn(), getTimeZone: async () => 'UTC' }))

afterEach(() => vi.restoreAllMocks())

it.each([
  { locale: 'ko', messages: ko },
  { locale: 'en', messages: en },
])('translates the tool stop dialog in $locale company settings', async ({ locale, messages }) => {
  vi.mocked(getMessages).mockResolvedValue(messages)
  vi.spyOn(emergencyStopsApi, 'toolState').mockResolvedValue({ active: false, version: '"v1"' })
  const route = SettingsLayout({
    children: (
      <EmergencyStopButton scope="tool" tenantId="tenant" targetId="mcp:notes" targetName="Notes" />
    ),
  })
  const provider = await ScopedIntlProvider(route.props)
  render(<NextIntlClientProvider {...provider.props} locale={locale} />)

  const labels = messages.emergencyStop
  const button = screen.getByRole('button', { name: labels.title.replace('{name}', 'Notes') })
  expect(button).toHaveTextContent(labels.button)
  await userEvent.click(button)
  expect(screen.getByText(labels.description.tool)).toBeVisible()
  expect(screen.getByRole('textbox', { name: labels.reason })).toBeVisible()
  expect(screen.getByRole('button', { name: labels.confirm })).toBeDisabled()
})
