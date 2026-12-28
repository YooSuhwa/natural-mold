import { NextIntlClientProvider } from 'next-intl'
import { getMessages } from 'next-intl/server'
import { toast } from 'sonner'

import McpServersLayout from '@/app/mcp-servers/layout'
import ToolsLayout from '@/app/tools/layout'
import { ManagedToolTier } from '@/features/tool-approval/components/managed-tool-tier'
import { ScopedIntlProvider } from '@/i18n/scoped-messages'
import { mcpApi } from '@/lib/api/mcp'
import { toolsApi } from '@/lib/api/tools'
import en from '../../../messages/en.json'
import ko from '../../../messages/ko.json'
import { render, screen, userEvent, waitFor, within } from '../../test-utils'

vi.mock('next-intl/server', () => ({ getMessages: vi.fn(), getTimeZone: async () => 'UTC' }))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))

const target = {
  base_tier: 2,
  effective_tier: 2,
  tier_editable: true,
  tierVersion: '"v1"',
  tool_fingerprint: 'a'.repeat(64),
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.clearAllMocks()
})

describe.each([
  { path: '/tools', layout: ToolsLayout, serverId: undefined },
  { path: '/mcp-servers', layout: McpServersLayout, serverId: 'server' },
])('$path risk tier translations', ({ layout, serverId }) => {
  it.each([
    { locale: 'ko', messages: ko, summary: '기본 2등급 · 적용 2등급', option: '3등급' },
    { locale: 'en', messages: en, summary: 'Base tier 2 · Effective tier 2', option: 'Tier 3' },
  ])(
    'renders and reports save errors with its $locale route messages',
    async ({ locale, messages, summary, option }) => {
      vi.mocked(getMessages).mockResolvedValue(messages)
      const save = serverId ? vi.spyOn(mcpApi, 'setToolTier') : vi.spyOn(toolsApi, 'setTier')
      save.mockRejectedValueOnce(new Error('offline'))
      const route = layout({
        children: <ManagedToolTier target={target} toolId="tool" serverId={serverId} canEdit />,
      })
      const provider = await ScopedIntlProvider(route.props)
      render(<NextIntlClientProvider {...provider.props} locale={locale} />)

      expect(screen.getByText(summary)).toBeVisible()
      const labels = messages.guardrails.toolPolicies
      const field = screen.getByRole('combobox', { name: labels.tierField })
      await userEvent.selectOptions(field, within(field).getByRole('option', { name: option }))
      await userEvent.click(screen.getByRole('button', { name: labels.tierRaise }))
      await waitFor(() =>
        expect(toast.error).toHaveBeenCalledWith(messages.orgAdmin.errors.generic),
      )
    },
  )
})
