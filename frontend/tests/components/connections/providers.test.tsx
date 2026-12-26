import { CompanyConnectionProviders } from '@/features/company-settings/components/company-connection-providers'
import { ApiError } from '@/lib/api/client'
import { connectionProvidersApi } from '@/lib/api/connections'
import { render, screen, userEvent, waitFor } from '../../test-utils'

const company = 'test-company'
const provider = {
  provider_key: 'demo',
  name: '도구 허브',
  kind: 'delegated' as const,
  docs_url: 'https://docs.example.test/privacy',
  token_storage: '도구 허브의 전용 보관소',
  enabled: false,
}
const disabled = { items: [provider], version: '"initial"' }
const enabled = { items: [{ ...provider, enabled: true }], version: '"updated"' }

afterEach(() => {
  vi.restoreAllMocks()
})

it('등록된 외부 공급자가 없으면 설정 구역을 표시하지 않는다', async () => {
  const list = vi
    .spyOn(connectionProvidersApi, 'list')
    .mockResolvedValue({ items: [], version: '"1"' })
  render(<CompanyConnectionProviders tenantId={company} canEdit />)
  await waitFor(() => expect(list).toHaveResolved())
  await waitFor(() => expect(screen.queryByRole('status')).not.toBeInTheDocument())
  expect(screen.queryByText('외부 연결 공급자')).not.toBeInTheDocument()
})

it('회사 관리 권한이 없는 감사자는 공급자 목록을 요청하지 않는다', () => {
  const list = vi.spyOn(connectionProvidersApi, 'list').mockResolvedValue(disabled)
  render(<CompanyConnectionProviders tenantId={company} canEdit={false} />)
  expect(list).not.toHaveBeenCalled()
  expect(screen.queryByText('외부 연결 공급자')).not.toBeInTheDocument()
})

it('보관 위치와 문서를 읽고 확인한 뒤에 켜고 최신 버전으로 다시 끈다', async () => {
  vi.spyOn(connectionProvidersApi, 'list')
    .mockResolvedValueOnce(disabled)
    .mockResolvedValueOnce(enabled)
    .mockResolvedValue(disabled)
  const save = vi
    .spyOn(connectionProvidersApi, 'update')
    .mockResolvedValueOnce({ item: enabled.items[0], version: enabled.version })
    .mockResolvedValueOnce({ item: provider, version: '"off"' })
  const user = userEvent.setup()
  render(<CompanyConnectionProviders tenantId={company} canEdit />)
  await user.click(await screen.findByRole('button', { name: '도구 허브 켜기' }))
  expect(screen.getByText(provider.name)).toBeVisible()
  expect(screen.getByText(provider.token_storage)).toBeVisible()
  expect(screen.getByRole('link', { name: '데이터 처리 안내' })).toHaveAttribute(
    'href',
    provider.docs_url,
  )
  expect(save).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '확인하고 켜기' }))
  await waitFor(() => expect(save).toHaveBeenCalledWith(company, 'demo', true, '"initial"'))
  await user.click(await screen.findByRole('button', { name: '도구 허브 끄기' }))
  await user.click(screen.getByRole('button', { name: '사용 중지' }))
  await waitFor(() => expect(save).toHaveBeenCalledWith(company, 'demo', false, '"updated"'))
})

it('다른 관리자가 먼저 저장한 설정은 덮어쓰지 않고 다시 표시한다', async () => {
  vi.spyOn(connectionProvidersApi, 'list')
    .mockResolvedValueOnce(disabled)
    .mockResolvedValue(enabled)
  vi.spyOn(connectionProvidersApi, 'update').mockRejectedValue(
    new ApiError(409, 'stale_version', 'changed'),
  )
  const user = userEvent.setup()
  render(<CompanyConnectionProviders tenantId={company} canEdit />)
  await user.click(await screen.findByRole('button', { name: '도구 허브 켜기' }))
  await user.click(screen.getByRole('button', { name: '확인하고 켜기' }))
  expect(await screen.findByRole('button', { name: '도구 허브 끄기' })).toBeVisible()
  expect(screen.getByRole('alert')).toHaveTextContent(/다른 관리자가/)
})

it.each([
  ['문서 주소 없음', { ...disabled, items: [{ ...provider, docs_url: '' }] }],
  ['버전 없음', { ...disabled, version: null }],
])('%s 상태에서 켜지 못한다', async (_case, result) => {
  vi.spyOn(connectionProvidersApi, 'list').mockResolvedValue(result)
  render(<CompanyConnectionProviders tenantId={company} canEdit />)
  expect(await screen.findByRole('button', { name: '도구 허브 켜기' })).toBeDisabled()
})
