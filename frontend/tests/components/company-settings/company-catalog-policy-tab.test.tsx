import { render, screen, userEvent, waitFor, within } from '../../test-utils'
import { CompanyCatalogPolicyTab } from '@/features/company-settings/components/company-catalog-policy-tab'
import { tenantCatalogApiMock, VERSION } from './company-mocks'

vi.mock(
  '@/lib/api/tenant-catalog',
  async () => (await import('./company-mocks')).tenantCatalogApiMock,
)
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const api = tenantCatalogApiMock.tenantCatalogApi
const policy = {
  mode: 'off',
  light_model_id: null,
  heavy_model_id: null,
  classifier_model_id: null,
  org_ids: null,
  updated_at: VERSION,
  version: 1,
  organizations: [
    { id: 'first', name: '개발팀' },
    { id: 'second', name: '재무팀' },
  ],
  models: [
    { id: 'm1', name: 'Mini', provider: 'openai', org_ids: ['first', 'second'] },
    { id: 'm2', name: 'Large', provider: 'openai', org_ids: ['second'] },
  ],
}

beforeEach(() => {
  vi.clearAllMocks()
  api.getCatalogPolicy.mockResolvedValue({
    items: [],
    updated_at: VERSION,
    allow_system_models: true,
  })
  api.getModelRouting.mockResolvedValue(policy)
  api.getModelRoutingSummary.mockResolvedValue({
    runs: 4,
    priced_runs: 2,
    saved_usd: 3,
    classifier_usd: 0.01,
    by_tier: [
      { tier: 'light', runs: 1, reason: 'short_text' },
      { tier: 'standard', runs: 1, reason: 'hard_words' },
      { tier: 'light', runs: 2, reason: 'classifier' },
    ],
  })
})

it('starts disabled, limits candidates to selected organizations and submits observe with the loaded version', async () => {
  render(<CompanyCatalogPolicyTab tenantId="tenant" />)
  const mode = await screen.findByLabelText('자동 선택 방식')
  expect(mode).toHaveValue('off')
  expect(api.putModelRouting).not.toHaveBeenCalled()
  await userEvent.selectOptions(mode, 'observe')
  const save = screen.getByRole('button', { name: '자동 선택 저장' })
  expect(save).toBeDisabled()
  const light = screen.getByLabelText('가벼운 모델')
  expect(within(light).queryByText(/Large/)).not.toBeInTheDocument()
  await userEvent.selectOptions(light, 'm1')
  await userEvent.click(screen.getByRole('checkbox', { name: '모든 조직' }))
  await userEvent.click(screen.getByRole('checkbox', { name: '재무팀' }))
  await userEvent.selectOptions(screen.getByLabelText('상위 모델'), 'm2')
  await userEvent.click(save)
  await waitFor(() =>
    expect(api.putModelRouting).toHaveBeenCalledWith(
      'tenant',
      {
        mode: 'observe',
        light_model_id: 'm1',
        heavy_model_id: 'm2',
        classifier_model_id: null,
        org_ids: ['second'],
      },
      VERSION,
    ),
  )
})

it('groups reasons into ratios and can turn routing off even after a candidate was removed', async () => {
  api.getModelRouting.mockResolvedValue({ ...policy, mode: 'on', light_model_id: 'gone' })
  render(<CompanyCatalogPolicyTab tenantId="tenant" />)
  expect(await screen.findByText(/75%/)).toBeInTheDocument()
  expect(screen.getByText(/짧은 질문/)).toBeInTheDocument()
  expect(screen.getByText(/분류 모델의 판단/)).toBeInTheDocument()
  expect(screen.getByText(/\$3\.00/)).toBeInTheDocument()
  await userEvent.selectOptions(screen.getByLabelText('자동 선택 방식'), 'off')
  await userEvent.click(screen.getByRole('button', { name: '자동 선택 저장' }))
  await waitFor(() =>
    expect(api.putModelRouting).toHaveBeenCalledWith('tenant', { mode: 'off' }, VERSION),
  )
})

it('shows an increase as additional cost with a positive value', async () => {
  api.getModelRoutingSummary.mockResolvedValueOnce({
    runs: 1,
    priced_runs: 1,
    saved_usd: -0.000108,
    classifier_usd: 0,
    by_tier: [{ tier: 'light', runs: 1, reason: 'short_text' }],
  })
  render(<CompanyCatalogPolicyTab tenantId="tenant" />)
  const costs = await screen.findByText(/예상 추가 비용/)
  expect(costs).toHaveTextContent('예상 추가 비용 $0.000108 (1건 기준)')
  expect(costs).not.toHaveTextContent('절감')
})

it('requires an allowed classifier when a manager widens the active policy', async () => {
  render(<CompanyCatalogPolicyTab tenantId="tenant" />)
  const mode = await screen.findByLabelText('자동 선택 방식')
  await userEvent.selectOptions(mode, 'on')
  const save = screen.getByRole('button', { name: '자동 선택 저장' })
  const all = screen.getByRole('checkbox', { name: '모든 조직' })
  await userEvent.click(all)
  expect(screen.getByText('적용할 조직을 하나 이상 선택하세요.')).toBeVisible()
  expect(save).toBeDisabled()
  await userEvent.click(screen.getByRole('checkbox', { name: '재무팀' }))
  const classifier = screen.getByLabelText('분류 모델')
  await userEvent.selectOptions(classifier, 'm2')
  expect(save).toBeDisabled()
  await userEvent.selectOptions(screen.getByLabelText('가벼운 모델'), 'm1')
  expect(save).toBeEnabled()
  await userEvent.click(all)
  expect(within(classifier).getByRole('option', { name: '사용할 수 없는 모델' })).toBeDisabled()
  expect(save).toBeDisabled()
  await userEvent.selectOptions(classifier, 'm1')
  await userEvent.click(save)
  await waitFor(() =>
    expect(api.putModelRouting).toHaveBeenCalledWith(
      'tenant',
      {
        mode: 'on',
        light_model_id: 'm1',
        heavy_model_id: null,
        classifier_model_id: 'm1',
        org_ids: null,
      },
      VERSION,
    ),
  )
})

it('recovers a missing summary without losing the unsaved routing policy', async () => {
  api.getModelRoutingSummary.mockRejectedValueOnce(new Error('summary offline'))
  render(<CompanyCatalogPolicyTab tenantId="tenant" />)
  const mode = await screen.findByLabelText('자동 선택 방식')
  await userEvent.selectOptions(mode, 'observe')
  await userEvent.selectOptions(screen.getByLabelText('가벼운 모델'), 'm1')
  expect(screen.getByText(/기록만 할 때도 분류에 비용이 들 수 있습니다/)).toBeVisible()
  const failure = await screen.findByRole('alert')
  expect(failure).not.toHaveTextContent('summary offline')
  await userEvent.click(within(failure).getByRole('button', { name: /다시 시도/ }))
  expect(await screen.findByText(/75%/)).toBeVisible()
  expect(screen.getByLabelText('자동 선택 방식')).toHaveValue('observe')
  expect(screen.getByLabelText('가벼운 모델')).toHaveValue('m1')
  expect(screen.getByRole('button', { name: '자동 선택 저장' })).toBeEnabled()
  expect(api.putModelRouting).not.toHaveBeenCalled()
})
