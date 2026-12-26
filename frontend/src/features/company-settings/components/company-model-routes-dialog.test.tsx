import { fireEvent, render, screen } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import ko from '../../../../messages/ko.json'
import { expect, it, vi } from 'vitest'
import { CompanyModelsTab } from './company-models-tab'

const state = vi.hoisted(() => ({
  save: vi.fn(),
  reset: vi.fn(),
  missingVersion: false,
}))

vi.mock('./org-multi-select', () => ({ useOrgNames: () => () => 'North' }))
vi.mock('@/lib/hooks/use-health', () => ({
  useResetModelHealth: () => ({ mutate: state.reset, isPending: false }),
}))
vi.mock('@/lib/hooks/use-tenant-catalog', () => ({
  useTenantModels: () => ({
    data: {
      allow_system_models: true,
      items: [
        {
          id: 'first',
          source: 'company',
          display_name: 'First',
          provider: 'openai',
          model_name: 'base',
          kind: 'chat',
          company_enabled: true,
          base_url: null,
        },
        {
          id: 'platform',
          source: 'platform',
          display_name: 'Platform',
          provider: 'openai',
          model_name: 'shared',
          kind: 'chat',
          company_enabled: true,
        },
      ],
    },
  }),
  useTenantCredentials: () => ({
    data: [
      { id: 'own', name: 'Own key', definition_key: 'openai', status: 'active' },
      { id: 'other', name: 'Other key', definition_key: 'openai', status: 'active' },
    ],
  }),
  useTenantModelMutations: () => ({ remove: { isPending: false } }),
  useTenantModelRoutes: () => ({
    query: {
      data: {
        updated_at: state.missingVersion ? 'new' : 'first-version',
        health_version: 'state-version',
        health: { live_state: 'open', open_until: '2026-01-01T09:01:00Z' },
        items: [
          {
            id: 'route-a',
            row_version: 1,
            provider: 'openai',
            model_name: 'base',
            credential_id: 'own',
            enabled: true,
            priority: 2,
            base_url: null,
            live_state: 'open',
            open_until: '2026-01-01T09:01:00Z',
            last_error_kind: 'timeout',
          },
        ],
      },
    },
    save: { mutate: state.save, isPending: false },
  }),
}))

it('edits company routes and preserves the version displayed when editing began', async () => {
  const tab = render(
    <NextIntlClientProvider locale="ko" timeZone="Asia/Seoul" messages={ko}>
      <CompanyModelsTab tenantId="company" />
    </NextIntlClientProvider>,
  )
  expect(screen.queryByRole('button', { name: 'Platform 경로 관리' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'First 경로 관리' }))
  const reset = await screen.findByRole('button', { name: '제외 해제' })
  fireEvent.click(reset)
  expect(state.reset).toHaveBeenCalledWith(
    { modelId: 'first', version: 'state-version' },
    expect.anything(),
  )
  fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '7' } })
  fireEvent.click(screen.getByRole('switch'))
  fireEvent.click(screen.getByRole('button', { name: '저장' }))
  expect(state.save).toHaveBeenCalledWith(
    {
      items: [
        {
          model_name: 'base',
          provider: 'openai',
          credential_id: 'own',
          base_url: null,
          priority: 7,
          enabled: false,
        },
      ],
      version: 'first-version',
    },
    expect.anything(),
  )
  state.missingVersion = true
  tab.rerender(
    <NextIntlClientProvider locale="ko" timeZone="Asia/Seoul" messages={ko}>
      <CompanyModelsTab tenantId="company" />
    </NextIntlClientProvider>,
  )
  expect(screen.getByRole('button', { name: '저장' })).toBeDisabled()
  state.missingVersion = false
})
