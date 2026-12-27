import { NextIntlClientProvider } from 'next-intl'
import { getMessages } from 'next-intl/server'

import SettingsLayout from '@/app/settings/layout'
import { CompanyConnectionProviders } from '@/features/company-settings/components/company-connection-providers'
import { AccountPicker } from '@/features/connections/account-picker'
import { ConnectionManagement } from '@/features/connections/connection-management'
import { ConnectionUseNotice } from '@/features/connections/connection-use-notice'
import {
  getScopedMessages,
  ROOT_MESSAGE_NAMESPACES,
  ScopedIntlProvider,
} from '@/i18n/scoped-messages'
import { connectionProvidersApi, connectionsApi } from '@/lib/api/connections'
import en from '../../../messages/en.json'
import ko from '../../../messages/ko.json'
import { render, screen, userEvent } from '../../test-utils'

vi.mock('next-intl/server', () => ({ getMessages: vi.fn(), getTimeZone: async () => 'UTC' }))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'owner' } }) }))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: { id: 'org' } }),
}))

beforeEach(() => {
  vi.spyOn(connectionsApi, 'catalog').mockResolvedValue({ enabled: true, items: [] })
  vi.spyOn(connectionsApi, 'list').mockResolvedValue({ version: '"v1"', items: [] })
})

afterEach(() => vi.restoreAllMocks())

describe.each([
  { locale: 'ko', messages: ko, others: '다른 구성원 2명이 사용 중입니다.' },
  { locale: 'en', messages: en, others: '2 other members are using this.' },
])('$locale connected accounts', ({ locale, messages, others }) => {
  const { profiles, providers } = messages.connections

  it('shows account management, usage notices and third-party controls under settings', async () => {
    vi.mocked(getMessages).mockResolvedValue(messages)
    vi.spyOn(connectionProvidersApi, 'list').mockResolvedValue({
      version: '"v1"',
      items: [
        {
          provider_key: 'demo',
          name: 'Demo',
          kind: 'delegated',
          docs_url: 'https://docs.example.test',
          token_storage: 'Demo',
          enabled: false,
        },
      ],
    })
    const route = SettingsLayout({
      children: (
        <>
          <ConnectionManagement definitions={[]} />
          <ConnectionUseNotice
            resources={[
              {
                resource_id: 'tool',
                resource_type: 'tool',
                resource_name: 'Notes',
                is_default: true,
              },
            ]}
            otherMembers={2}
          />
          <CompanyConnectionProviders tenantId="tenant" canEdit />
        </>
      ),
    })
    const provider = await ScopedIntlProvider(route.props)
    render(<NextIntlClientProvider {...provider.props} locale={locale} />)
    expect(await screen.findByRole('button', { name: profiles.title })).toBeVisible()
    expect(screen.getByRole('alert')).toHaveTextContent(profiles.inUse)
    expect(screen.getByRole('alert')).toHaveTextContent(others)
    expect(screen.getByText(profiles.tool + ' · Notes')).toBeVisible()
    expect(await screen.findByText(providers.title)).toBeVisible()
    expect(
      screen.getByRole('button', { name: providers.enable.replace('{name}', 'Demo') }),
    ).toBeEnabled()
  })

  it('opens account setup from a root chat picker with translated form validation', async () => {
    vi.mocked(getMessages).mockResolvedValue(messages)
    vi.spyOn(connectionsApi, 'start').mockResolvedValue({
      version: '"v2"',
      connection_id: 'demo',
      kind: 'form',
      fields: [{ name: 'workspace', display_name: 'Workspace', kind: 'password', required: true }],
    })
    const root = await getScopedMessages(ROOT_MESSAGE_NAMESPACES)
    render(
      <NextIntlClientProvider locale={locale} messages={root}>
        <AccountPicker
          target={{
            resourceType: 'tool',
            resourceId: 'tool',
            resourceName: 'Notes',
            definitionKey: 'notes',
          }}
          onConnected={vi.fn()}
        />
      </NextIntlClientProvider>,
    )
    expect(await screen.findByText(profiles.select)).toBeVisible()
    await userEvent.click(await screen.findByRole('button', { name: profiles.new }))
    await userEvent.type(screen.getByRole('textbox', { name: profiles.label }), 'Demo')
    await userEvent.click(screen.getByRole('button', { name: profiles.start }))
    expect(
      await screen.findByText(messages.shared.validation.required.replace('{field}', 'Workspace')),
    ).toBeVisible()
    expect(
      screen.getByRole('button', { name: messages.shared.dynamicFields.showValue }),
    ).toBeVisible()
  })
})
