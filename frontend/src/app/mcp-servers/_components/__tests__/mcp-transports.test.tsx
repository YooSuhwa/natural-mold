import { NextIntlClientProvider } from 'next-intl'
import { expect, it, vi } from 'vitest'

import ko from '../../../../../messages/ko.json'
import { render, screen, userEvent } from '../../../../../tests/test-utils'
import { McpServerCard } from '../mcp-server-card'
import { createInitialMcpWizardState } from '../mcp-wizard-form-state'
import { McpWizardTransportSection } from '../mcp-wizard-transport-section'

vi.mock('@/components/sharing/resource-share-button', () => ({
  ResourceShareButton: () => null,
  SharedWithMeBadge: () => null,
}))
vi.mock('@/components/marketplace/use-marketplace-publish', () => ({
  useCanPublishMarketplace: () => true,
}))

it('offers HTTP and SSE without a local command or stdio registry preset', async () => {
  const change = vi.fn()
  render(
    <NextIntlClientProvider locale="ko" messages={ko}>
      <McpWizardTransportSection
        registry={[
          {
            key: 'legacy',
            display_name: 'Local preset',
            description: null,
            icon_id: null,
            transport: 'stdio',
            url: null,
            command: 'unused',
            args: [],
            env_vars: {},
            credential_definition_key: null,
            documentation_url: null,
          },
        ]}
        state={createInitialMcpWizardState()}
        onChange={vi.fn()}
        onTransportChange={change}
        onPickRegistry={vi.fn()}
        onClearRegistry={vi.fn()}
      />
    </NextIntlClientProvider>,
  )
  expect(screen.queryByText('Local preset')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'stdio' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Streamable HTTP' })).toBeInTheDocument()
  await userEvent.setup().click(screen.getByRole('button', { name: 'SSE' }))
  expect(change).toHaveBeenCalledWith('sse')
})

it('labels an unsupported stored server while keeping management available', async () => {
  const open = vi.fn()
  render(
    <NextIntlClientProvider locale="ko" messages={ko}>
      <McpServerCard
        server={{
          id: 'stored',
          user_id: 'owner',
          name: 'Legacy',
          transport: 'stdio',
          status: 'connected',
          command: 'unused',
          description: null,
          url: null,
          args: [],
          env_vars: {},
          headers: {},
          credential_id: null,
          last_pinged_at: null,
          last_tool_count: null,
          last_error: null,
          health_message: null,
          health_status: null,
          health_polled_at: null,
          is_system: false,
          created_at: '',
          updated_at: '',
        }}
        healthEntry={undefined}
        checking={false}
        toolCountLabel="도구 0개"
        endpointLabel="unused"
        lastResponseLabel=""
        checkedAtLabel={null}
        checkNowLabel="지금 확인"
        checkNowAriaLabel="지금 확인"
        manageLabel="관리"
        publishLabel="공유하기"
        onOpen={open}
        onPublish={vi.fn()}
        onCheckNow={vi.fn()}
        canEdit
        canShare
      />
    </NextIntlClientProvider>,
  )
  expect(screen.getByText(ko.mcp.detail.unsupportedStdio)).toBeInTheDocument()
  expect(screen.queryByText('unused')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '지금 확인' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '공유하기' })).not.toBeInTheDocument()
  await userEvent.setup().click(screen.getByRole('button', { name: '관리' }))
  expect(open).toHaveBeenCalledWith('stored')
})
