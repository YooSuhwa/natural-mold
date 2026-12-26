import { render, screen, userEvent, waitFor } from '../../test-utils'
import { CompanyCredentialsTab } from '@/features/company-settings/components/company-credentials-tab'
import { CompanyCatalogContent } from '@/features/company-settings/components/company-catalog-content'
import { credentialsApi } from '@/lib/api/credentials'
import { ApiError } from '@/lib/api/client'
import { makeOrganization } from '../../unit/hooks/organization-fixtures'
import { orgApiMock } from '../organizations/org-admin-mocks'
import { makeOverview, pending, tenantCatalogApiMock, VERSION } from './company-mocks'

vi.mock(
  '@/lib/api/organizations',
  async () => (await import('../organizations/org-admin-mocks')).orgApiMock,
)
vi.mock(
  '@/lib/api/tenant-catalog',
  async () => (await import('./company-mocks')).tenantCatalogApiMock,
)
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const api = tenantCatalogApiMock.tenantCatalogApi
const SECRET_VALUE = 'sk-never-shown'

const model = (overrides = {}) => ({
  id: 'm-1',
  source: 'platform',
  provider: 'anthropic',
  model_name: 'claude-sonnet',
  display_name: 'Claude Sonnet',
  kind: 'chat',
  embedding_dimensions: null,
  base_url: null,
  is_default: false,
  is_visible: true,
  default_credential_id: null,
  company_enabled: true,
  requires_company_key: false,
  allowed_org_ids: null,
  ...overrides,
})

describe('CompanyCatalogContent (S07)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    orgApiMock.meOrganizationsApi.list.mockResolvedValue([makeOrganization()])
    orgApiMock.tenantOrganizationsApi.list.mockResolvedValue({
      view: 'admin',
      items: [
        { id: 'org-1', name: '인사팀', slug: 'hr', status: 'active', is_default: true },
        { id: 'org-2', name: '연구소', slug: 'lab', status: 'active', is_default: false },
      ],
      next_cursor: null,
      has_more: false,
    })
    api.listModels.mockResolvedValue({
      prompt_cache: { source: 'installation', org_ids: ['org-1'], updated_at: VERSION },
      items: [
        model(),
        model({
          id: 'm-2',
          source: 'company',
          display_name: '사내 Qwen',
          version: '"test-1"',
          cost_per_cache_read_token: 0,
          cost_per_cache_write_token: 0.000002,
          retires_on: '2080-05-01',
          default_credential_id: 'c-1',
          allowed_org_ids: ['org-2'],
        }),
      ],
      allow_system_models: true,
    })
    api.listCredentials.mockResolvedValue([
      {
        id: 'c-1',
        definition_key: 'openai_compatible',
        name: '사내 vLLM 키',
        field_keys: ['api_key'],
        status: 'active',
        allowed_org_ids: ['org-2'],
        created_at: '2026-10-01T00:00:00Z',
        updated_at: '2026-10-01T00:00:00Z',
      },
    ])
    api.getModelRouting.mockResolvedValue({
      mode: 'off',
      organizations: [],
      models: [],
      org_ids: null,
      updated_at: VERSION,
    })
    api.getModelRoutingSummary.mockResolvedValue({
      runs: 0,
      by_tier: [],
      priced_runs: 0,
      saved_usd: 0,
      classifier_usd: 0,
    })
    api.getCatalogPolicy.mockResolvedValue({
      items: [
        {
          type: 'tool',
          id: 't-1',
          name: 'Web Search',
          source: 'platform',
          platform_available: true,
          company_enabled: true,
        },
        {
          type: 'skill',
          id: 's-1',
          name: 'Hidden Skill',
          source: 'platform',
          platform_available: false,
          company_enabled: true,
        },
      ],
      allow_system_models: true,
      updated_at: VERSION,
    })
    api.getLlmSettings.mockResolvedValue({
      items: [
        {
          role: 'text_primary',
          inherits: false,
          credential_id: 'c-1',
          credential_name: '사내 vLLM 키',
          provider: 'openai',
          model_name: 'qwen-72b',
          configured: true,
        },
        {
          role: 'image',
          inherits: true,
          credential_id: null,
          credential_name: null,
          provider: null,
          model_name: null,
          configured: false,
        },
      ],
      allow_system_models: true,
    })
  })

  it('preserves company scope and disabled status when a saved key date is cleared', async () => {
    const definitions = vi.spyOn(credentialsApi, 'listTypes').mockResolvedValue([
      {
        key: 'openai_compatible',
        display_name: '사내 모델',
        category: 'llm',
        extends: [],
        properties: [],
        has_test: false,
        has_oauth: false,
      },
    ])
    const key = {
      id: 'c-1',
      definition_key: 'openai_compatible',
      name: '사내 vLLM 키',
      field_keys: ['api_key'],
      status: 'disabled',
      allowed_org_ids: ['org-2'],
      expires_on: '2035-05-14',
      created_at: VERSION,
      updated_at: VERSION,
    }
    api.listCredentials.mockResolvedValue([key])
    api.updateCredential.mockResolvedValueOnce({ ...key, expires_on: null })
    try {
      render(<CompanyCredentialsTab tenantId="tenant-1" />)
      await userEvent.click(await screen.findByRole('button', { name: '사내 vLLM 키 수정' }))
      expect(await screen.findByLabelText('키 만료일(선택)')).toHaveValue('2035-05-14')
      await userEvent.click(screen.getByRole('button', { name: '날짜 지우기' }))
      await userEvent.click(screen.getByRole('button', { name: '저장' }))
      await waitFor(() =>
        expect(api.updateCredential).toHaveBeenCalledWith(
          'tenant-1',
          key.id,
          {
            name: key.name,
            status: 'disabled',
            allowed_org_ids: ['org-2'],
            expires_on: null,
          },
          VERSION,
        ),
      )
    } finally {
      definitions.mockRestore()
    }
  })

  it('shows the tools still using a company credential after a deletion conflict', async () => {
    api.deleteCredential.mockRejectedValueOnce(
      new ApiError(409, 'in_use', 'busy', {
        resources: [{ resource_type: 'tool', resource_id: 'tool-example', is_default: true }],
        other_member_count: 3,
      }),
    )
    render(<CompanyCredentialsTab tenantId="tenant-1" />)
    await userEvent.click(await screen.findByRole('button', { name: '사내 vLLM 키 삭제' }))
    await userEvent.click(screen.getByRole('button', { name: '삭제' }))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('tool-example')
    expect(alert).toHaveTextContent('다른 구성원 3명이 사용 중입니다.')
    expect(screen.getByText('사내 vLLM 키')).toBeVisible()
  })

  it('migrates just the selected organizations to company cache settings', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    orgApiMock.tenantOrganizationsApi.list
      .mockResolvedValueOnce({
        view: 'admin',
        items: [{ id: 'org-1', name: '인사팀', status: 'active' }],
        has_more: true,
        next_cursor: 'page-2',
      })
      .mockResolvedValueOnce({
        view: 'admin',
        items: [{ id: 'org-2', name: '연구소', status: 'active' }],
        has_more: false,
        next_cursor: null,
      })
    render(<CompanyCatalogContent />)
    expect(await screen.findByRole('checkbox', { name: '인사팀' })).toBeChecked()
    await userEvent.click(screen.getByRole('checkbox', { name: '연구소' }))
    await userEvent.click(screen.getByRole('button', { name: '회사 설정으로 저장' }))
    await waitFor(() =>
      expect(api.putPromptCache).toHaveBeenCalledWith(
        expect.any(String),
        ['org-1', 'org-2'],
        VERSION,
      ),
    )
  })

  it('lets a company admin narrow models, edit the catalog and service LLM', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    api.updateModel.mockResolvedValue(model())
    api.putCatalogPolicy.mockResolvedValue({})
    api.putLlmSetting.mockResolvedValue({ items: [], allow_system_models: true })
    render(<CompanyCatalogContent />)

    expect(await screen.findByText('사내 Qwen')).toBeInTheDocument()
    expect(await screen.findByRole('cell', { name: '연구소' })).toBeInTheDocument()
    expect(screen.getAllByText('사내 vLLM 키').length).toBeGreaterThan(0)
    expect(screen.queryByRole('button', { name: 'Claude Sonnet 삭제' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '사내 Qwen 삭제' })).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Claude Sonnet 수정' }))
    await userEvent.click(await screen.findByRole('checkbox', { name: '모든 조직' }))
    await userEvent.click(screen.getByRole('checkbox', { name: '연구소' }))
    await userEvent.click(screen.getByRole('button', { name: '저장' }))
    expect(api.updateModel).toHaveBeenCalledWith('tenant-1', 'm-1', { allowed_org_ids: ['org-2'] })

    await userEvent.click(screen.getByRole('tab', { name: '공용 자격증명' }))
    expect(await screen.findByText('api_key')).toBeInTheDocument()
    expect(document.body.textContent).not.toContain(SECRET_VALUE)

    await userEvent.click(screen.getByRole('tab', { name: '회사 카탈로그' }))
    expect(await screen.findByRole('switch', { name: 'Hidden Skill 사용' })).toHaveAttribute(
      'aria-disabled',
      'true',
    )
    await userEvent.click(screen.getByRole('switch', { name: 'Web Search 사용' }))
    await userEvent.click(screen.getByRole('button', { name: '카탈로그 저장' }))
    expect(api.putCatalogPolicy).toHaveBeenCalledWith(
      'tenant-1',
      [{ type: 'tool', id: 't-1', enabled: false }],
      VERSION,
    )

    await userEvent.click(screen.getByRole('tab', { name: '서비스 LLM' }))
    expect(await screen.findByText('회사 값: 사내 vLLM 키 / qwen-72b')).toBeInTheDocument()
    await userEvent.click(
      screen.getByRole('button', { name: '기본 텍스트 모델 플랫폼 기본값 따르기' }),
    )
    expect(api.putLlmSetting).toHaveBeenCalledWith('tenant-1', {
      role: 'text_primary',
      credential_id: null,
      model_name: null,
    })
  })

  it('edits a company chat model with the same pricing and replacement controls', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    api.updateModel.mockResolvedValue(model())
    render(<CompanyCatalogContent />)
    await userEvent.click(await screen.findByRole('button', { name: '사내 Qwen 수정' }))
    expect(screen.getByLabelText(/캐시 읽기/)).toHaveValue(0)
    const write = screen.getByLabelText(/캐시 쓰기/)
    expect(write).toHaveValue(2)
    await userEvent.clear(write)
    await userEvent.type(write, '0.8')
    expect(screen.getByLabelText('종료일')).toHaveValue('2080-05-01')
    await userEvent.selectOptions(screen.getByLabelText('대체 모델'), 'm-1')
    await userEvent.click(screen.getByRole('button', { name: '저장' }))
    await waitFor(() =>
      expect(api.updateModel).toHaveBeenCalledWith(
        'tenant-1',
        'm-2',
        expect.objectContaining({
          cost_per_cache_read_token: 0,
          cost_per_cache_write_token: 0.0000008,
          retires_on: '2080-05-01',
          successor_model_id: 'm-1',
          version: '"test-1"',
        }),
      ),
    )
  })

  it('registers a company embedding model with its dimensions (Q14)', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    api.createModel.mockResolvedValue(model({ id: 'm-3', source: 'company' }))
    render(<CompanyCatalogContent />)

    await userEvent.click(await screen.findByRole('button', { name: '모델 추가' }))
    await userEvent.click(await screen.findByTestId('company-model-kind-trigger'))
    await userEvent.click(await screen.findByRole('option', { name: '임베딩 모델' }))
    await userEvent.type(screen.getByLabelText(/제공자/), 'openai')
    await userEvent.type(screen.getByLabelText(/모델 ID/), 'bge-m3-ko')
    await userEvent.type(screen.getByLabelText(/표시 이름/), '사내 임베딩')
    expect(screen.getByLabelText(/차원/)).toHaveValue(1024)
    await userEvent.click(screen.getByRole('button', { name: '저장' }))

    await waitFor(() =>
      expect(api.createModel).toHaveBeenCalledWith(
        'tenant-1',
        expect.objectContaining({
          model_name: 'bge-m3-ko',
          kind: 'embedding',
          embedding_dimensions: 1024,
        }),
      ),
    )
  })

  it.each(['member', 'auditor'] as const)('fails closed for a company %s', async (access) => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview(access))
    render(<CompanyCatalogContent />)
    expect(await screen.findByText('회사 관리자만 볼 수 있습니다')).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: '모델' })).not.toBeInTheDocument()
    expect(api.listModels).not.toHaveBeenCalled()
  })

  it('renders no tabs while the company authority is loading', async () => {
    orgApiMock.tenantsApi.overview.mockReturnValue(pending())
    render(<CompanyCatalogContent />)
    expect(await screen.findByTestId('company-loading')).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: '모델' })).not.toBeInTheDocument()
  })

  it('shows the shared error state when the server refuses the model list', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    api.listModels.mockRejectedValue(new ApiError(403, 'permission_required', 'no'))
    render(<CompanyCatalogContent />)
    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveAttribute('data-error-kind', 'permission_required'),
    )
    expect(screen.queryByText('사내 Qwen')).not.toBeInTheDocument()
  })
})
