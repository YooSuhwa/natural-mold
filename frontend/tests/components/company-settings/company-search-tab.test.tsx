import { render, screen, userEvent, waitFor } from '../../test-utils'
import { CompanySearchTab } from '@/features/company-settings/components/company-search-tab'
import { tenantCatalogApiMock, VERSION } from './company-mocks'

vi.mock(
  '@/lib/api/tenant-catalog',
  async () => (await import('./company-mocks')).tenantCatalogApiMock,
)

const api = tenantCatalogApiMock.tenantCatalogApi
const key = {
  id: 'first',
  name: '테스트',
  status: 'active',
  definition_key: 'tavily',
  allowed_org_ids: ['org'],
  updated_at: VERSION,
}

it('시험에 동의한 키와 단가를 전송하고 교체된 키에는 이전 성공을 표시하지 않는다', async () => {
  api.getSearch.mockResolvedValue({
    credential_id: key.id,
    configured: true,
    designated_org_count: 1,
    unit_price: { amount: '0.01', currency: 'USD' },
    updated_at: VERSION,
  })
  api.listCredentials
    .mockResolvedValueOnce([key])
    .mockResolvedValue([{ ...key, updated_at: 'new' }])
  api.probe.mockResolvedValue({ outcome: 'success' })
  const user = userEvent.setup()
  render(<CompanySearchTab tenantId="tenant" />)
  await user.click(await screen.findByRole('checkbox'))
  const submit = screen.getByRole('button', { name: '선택한 키로 연결 시험' })
  await user.click(submit)
  await waitFor(() => expect(api.listCredentials).toHaveBeenCalledTimes(2))
  expect(api.probe).toHaveBeenCalledWith('tenant', {
    id: key.id,
    token: expect.any(String),
    revision: VERSION,
    amount: '0.01',
  })
  expect(screen.queryByText('연결을 확인했습니다.')).not.toBeInTheDocument()
  expect(submit).toBeDisabled()
})
