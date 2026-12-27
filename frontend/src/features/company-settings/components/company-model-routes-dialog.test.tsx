import { fireEvent, render, screen } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import en from '../../../../messages/en.json'
import ko from '../../../../messages/ko.json'
import { beforeEach, expect, it, vi } from 'vitest'
import { CompanyModelsTab } from './company-models-tab'

const state = vi.hoisted(() => ({
  save: vi.fn(),
  reset: vi.fn(),
  missingVersion: false,
  status: 'open',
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
        health: { live_state: state.status, open_until: '2026-01-01T09:01:00Z' },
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
            live_state: state.status,
            open_until: '2026-01-01T09:01:00Z',
            last_error_kind: 'timeout',
          },
        ],
      },
    },
    save: { mutate: state.save, isPending: false },
  }),
}))

beforeEach(() => {
  state.status = 'open'
  state.missingVersion = false
})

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
})

it('clears the retry time during a probe and hides reset after recovery', async () => {
  const panel = () => (
    <NextIntlClientProvider locale="ko" timeZone="Asia/Seoul" messages={ko}>
      <CompanyModelsTab tenantId="company" />
    </NextIntlClientProvider>
  )
  const tab = render(panel())
  fireEvent.click(screen.getByRole('button', { name: 'First 경로 관리' }))
  expect(await screen.findByText(/다시 시도/)).toBeVisible()
  state.status = 'half_open'
  tab.rerender(panel())
  expect(screen.getByText('연결 복구 확인 중')).toBeVisible()
  expect(screen.queryByText(/다시 시도/)).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '제외 해제' })).toBeEnabled()
  state.status = 'closed'
  tab.rerender(panel())
  expect(screen.queryByText('연결 복구 확인 중')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '제외 해제' })).not.toBeInTheDocument()
})

it.each([
  {
    locale: 'ko',
    messages: ko,
    manage: 'First 경로 관리',
    warning: /같은 공급자 계정에서 발급한 키는 사용 한도를 공유할 수 있습니다/,
    advice: /서로 다른 계정이나 주소를 선택하세요/,
    paused: '일시 제외',
    retry: /6:01:00부터 다시 시도/,
    reset: '제외 해제',
    disabled: /모든 경로가 꺼져 있어 이 모델을 사용할 수 없습니다/,
    remove: '삭제',
    empty: /등록한 경로가 없어 모델의 기본 연결을 사용합니다/,
  },
  {
    locale: 'en',
    messages: en,
    manage: 'Manage routes for First',
    warning: /Keys from the same provider account may share a rate limit/,
    advice: /Choose different accounts or endpoints/,
    paused: 'Temporarily excluded',
    retry: /Retry after 6:01:00 PM/,
    reset: 'Clear exclusion',
    disabled: /This model is unavailable because all its routes are disabled/,
    remove: 'Remove',
    empty: /With no registered routes this model uses its default connection/,
  },
])(
  'explains shared limits, retry time and the effect of removing all routes in $locale',
  async ({
    locale,
    messages,
    manage,
    warning,
    advice,
    paused,
    retry,
    reset,
    disabled,
    remove,
    empty,
  }) => {
    render(
      <NextIntlClientProvider locale={locale} timeZone="Asia/Seoul" messages={messages}>
        <CompanyModelsTab tenantId="company" />
      </NextIntlClientProvider>,
    )
    fireEvent.click(screen.getByRole('button', { name: manage }))
    expect(await screen.findByText(warning)).toBeVisible()
    expect(screen.getByText(advice)).toBeVisible()
    expect(screen.getByText(paused)).toBeVisible()
    expect(screen.getByText(retry)).toBeVisible()
    expect(screen.getByRole('button', { name: reset })).toBeEnabled()
    fireEvent.click(screen.getByRole('switch'))
    expect(screen.getByText(disabled)).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: remove }))
    expect(screen.queryByText(disabled)).not.toBeInTheDocument()
    expect(screen.getByText(empty)).toBeVisible()
  },
)
