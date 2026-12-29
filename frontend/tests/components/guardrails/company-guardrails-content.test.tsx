import { act } from 'react'
import { http, HttpResponse } from 'msw'
import { focusManager } from '@tanstack/react-query'
import { server } from '../../setup'
import { render, screen, userEvent, waitFor, within } from '../../test-utils'
import { toast } from 'sonner'
import { CompanyGuardrailsContent } from '@/features/guardrails/components/company-guardrails-content'
import { ApiError } from '@/lib/api/client'
import { DEFAULT_TOOL_RISK } from '@/features/guardrails/lib/labels'
import type {
  ConversationGateSettings,
  GuardrailRule,
  GuardrailTemplate,
} from '@/lib/types/guardrails'
import { makeOrganization } from '../../unit/hooks/organization-fixtures'
import { orgApiMock } from '../organizations/org-admin-mocks'
import { makeOverview, VERSION } from '../company-settings/company-mocks'

const guardrailsApi = vi.hoisted(() => ({
  getGateSummary: vi.fn(),
  getConversationGate: vi.fn(),
  previewConversationGate: vi.fn(),
  putConversationGate: vi.fn(),
  getPolicy: vi.fn(),
  putPolicy: vi.fn(),
  listTemplates: vi.fn(),
  createTemplate: vi.fn(),
  updateTemplate: vi.fn(),
  publishTemplate: vi.fn(),
  archiveTemplate: vi.fn(),
  listVersions: vi.fn(),
  revertTemplate: vi.fn(),
}))

const registrationApi = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }))
const toolPoliciesApi = vi.hoisted(() => ({
  list: vi.fn(),
  targets: vi.fn(),
  save: vi.fn(),
  impact: vi.fn(),
}))

vi.mock(
  '@/lib/api/organizations',
  async () => (await import('../organizations/org-admin-mocks')).orgApiMock,
)
vi.mock('@/lib/api/guardrails', () => ({ guardrailsApi, registrationApi, toolPoliciesApi }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const rule = (id: string, overrides: Partial<GuardrailRule> = {}): GuardrailRule => ({
  id,
  packs: ['common'],
  stages: ['llm_send'],
  action: 'block',
  entities: null,
  restore_for_tools: false,
  pseudonym_style: 'tag',
  ...overrides,
})
const DEFAULT_RULES = [
  rule('secrets'),
  rule('people', { action: 'pseudonymize', restore_for_tools: true }),
]
const gateSettings: ConversationGateSettings = {
  configured: {
    web_mode: 'off',
    display_restriction: 'protected',
    on_detection: 'redact',
    required_detector: 'common',
    prohibit_original: false,
    entity_actions: {},
    output_hold: 'progressive',
  },
  effective: {
    web_ingress: 'not_applied',
    web_output: 'not_applied',
    room_ingress: 'not_applied',
    room_output: 'not_applied',
    other_web: 'not_applied',
    slack_dm: 'not_applied',
    slack_channel: 'not_applied',
    agent_api: 'not_applied',
  },
  policy_version: 'gate-v1-sample',
  required_detector_ready: null,
  supported_entities: ['EMAIL', 'PERSON'],
  updated_at: VERSION,
}
const policy = (overrides = {}) => ({
  mode: 'default',
  default_template: 'builtin:kr-default',
  locked_rules: [],
  tool_risk: DEFAULT_TOOL_RISK,
  saved: true,
  updated_at: VERSION,
  templates: [
    {
      ref: 'builtin:kr-default',
      name: 'kr-default',
      kind: 'builtin',
      version: 3,
      rules: DEFAULT_RULES,
    },
    {
      ref: 'builtin:kr-observe',
      name: 'kr-observe',
      kind: 'builtin',
      version: 2,
      rules: [rule('observe', { action: 'warn' })],
    },
  ],
  ...overrides,
})
const template = (overrides: Partial<GuardrailTemplate> = {}): GuardrailTemplate => ({
  id: 'tpl-1',
  ref: 'company:tpl-1',
  name: '고객 상담',
  description: '',
  status: 'draft',
  draft_rules: DEFAULT_RULES,
  published_version: null,
  updated_at: VERSION,
  ...overrides,
})

const settingsLoad = { timeout: 10_000 }

async function chatProtectionMode(name: string) {
  const modes = await screen.findByRole('group', { name: '진입 검사' }, settingsLoad)
  return within(modes).getByRole('button', { name, exact: true })
}

describe('CompanyGuardrailsContent (회사 가드레일)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    server.use(
      http.get('http://localhost:8001/api/tenants/tenant-1/guardrails/skill-agent-evaluation', () =>
        HttpResponse.json(
          { enabled: true, invalid: false },
          { headers: { ETag: '"skill-policy-v1"' } },
        ),
      ),
    )
    orgApiMock.meOrganizationsApi.list.mockResolvedValue([makeOrganization()])
    guardrailsApi.getPolicy.mockResolvedValue(policy())
    guardrailsApi.getConversationGate.mockResolvedValue(gateSettings)
    guardrailsApi.getGateSummary.mockResolvedValue({
      items: [],
      days: 14,
      confirmed_count: 0,
      incorrect_count: 0,
      false_positive_rate: null,
      can_enforce: false,
      review_required: false,
    })
    guardrailsApi.listTemplates.mockResolvedValue([template()])
    toolPoliciesApi.list.mockResolvedValue({ policies: [] })
    toolPoliciesApi.targets.mockResolvedValue([])
    registrationApi.get.mockResolvedValue({
      kinds: {
        mcp_server: {
          who: 'members',
          review: 'off',
          member_sharing: 'shareable',
          reviewable: true,
        },
        tool: { who: 'members', review: 'off', member_sharing: 'shareable', reviewable: true },
        skill: { who: 'members', review: 'off', member_sharing: 'shareable', reviewable: false },
        agent: { who: 'members', review: 'off', member_sharing: 'shareable', reviewable: false },
      },
      saved: false,
      updated_at: VERSION,
    })
  })

  it.each([
    [199, 0, false],
    [200, 5, false],
    [200, 4, true],
  ] as const)(
    'shows only counts and requires manual enforcement after %i reviews with %i incorrect',
    async (confirmed, incorrect, eligible) => {
      orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
      const observing: ConversationGateSettings = {
        ...gateSettings,
        supported_entities: ['EMAIL', 'PERSON', 'ADDRESS'],
        configured: {
          ...gateSettings.configured,
          web_mode: 'observe',
          display_restriction: 'none',
        },
        effective: { ...gateSettings.effective, web_ingress: 'observe', web_output: 'observe' },
      }
      guardrailsApi.getConversationGate.mockResolvedValue(observing)
      guardrailsApi.getGateSummary.mockResolvedValue({
        days: 14,
        confirmed_count: confirmed,
        incorrect_count: incorrect,
        false_positive_rate: incorrect / confirmed,
        can_enforce: eligible,
        review_required: true,
        items: [
          {
            date: '2026-12-25',
            entity: 'EMAIL',
            inputs: 301,
            outputs: 55,
            confirmed_count: confirmed,
            incorrect_count: incorrect,
            false_positive_rate: incorrect / confirmed,
          },
        ],
      })
      guardrailsApi.putConversationGate.mockResolvedValue(observing)
      render(<CompanyGuardrailsContent />)
      expect(await screen.findByText('최근 14일간의 관찰 결과')).toBeVisible()
      expect(
        screen.getByText(
          `확인 ${confirmed}건 · 틀림 ${incorrect}건 (${(incorrect / confirmed) * 100}%)`,
        ),
      ).toBeVisible()
      await userEvent.click(screen.getByText('날짜와 유형별 감지 건수', { selector: 'summary' }))
      const row = screen.getByRole('row', { name: /2026-12-25 이메일 301 55/ })
      expect(within(row).getByRole('cell', { name: String(confirmed) })).toBeVisible()
      const enforce = screen.getByRole('button', { name: '강제 적용' })
      expect(enforce).toHaveAttribute('aria-pressed', 'false')
      expect(screen.getByRole('button', { name: '그대로 표시' })).toHaveAttribute(
        'aria-pressed',
        'true',
      )
      expect(guardrailsApi.putConversationGate).not.toHaveBeenCalled()
      if (!eligible) {
        expect(enforce).toBeDisabled()
        expect(screen.getByText(/200건 이상 확인하고 틀림 비율이 2%/)).toBeVisible()
        return
      }
      expect(enforce).toBeEnabled()
      await userEvent.click(enforce)
      expect(guardrailsApi.putConversationGate).not.toHaveBeenCalled()
      await userEvent.click(screen.getByRole('button', { name: '채팅 보호 설정 저장' }))
      expect(guardrailsApi.putConversationGate).toHaveBeenCalledWith(
        'tenant-1',
        {
          ...observing.configured,
          web_mode: 'enforce',
          display_restriction: 'protected',
          entity_actions: { PERSON: 'observe', ADDRESS: 'observe' },
        },
        VERSION,
      )
    },
  )

  it('keeps enforcement unavailable until an admin can read the review result again', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    guardrailsApi.getConversationGate.mockResolvedValue({
      ...gateSettings,
      configured: { ...gateSettings.configured, web_mode: 'observe', display_restriction: 'none' },
      effective: { ...gateSettings.effective, web_ingress: 'observe', web_output: 'observe' },
    })
    guardrailsApi.getGateSummary.mockRejectedValueOnce(new ApiError(503, 'unavailable', 'busy'))
    render(<CompanyGuardrailsContent />)
    const retry = await screen.findByRole('button', { name: '다시 시도' })
    const enforce = screen.getByRole('button', { name: '강제 적용' })
    expect(enforce).toBeDisabled()
    expect(screen.queryByText('최근 14일간의 관찰 결과')).not.toBeInTheDocument()
    guardrailsApi.getGateSummary.mockResolvedValue({
      days: 14,
      confirmed_count: 200,
      incorrect_count: 0,
      false_positive_rate: 0,
      can_enforce: true,
      review_required: true,
      items: [],
    })
    await userEvent.click(retry)
    expect(await screen.findByText('확인 200건 · 틀림 0건 (0%)')).toBeVisible()
    expect(enforce).toBeEnabled()
    expect(enforce).toHaveAttribute('aria-pressed', 'false')
    expect(guardrailsApi.putConversationGate).not.toHaveBeenCalled()
  })

  it('saves the desired protection without claiming a pending path is enforced', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    const saved: ConversationGateSettings = {
      ...gateSettings,
      configured: {
        ...gateSettings.configured,
        web_mode: 'enforce',
        on_detection: 'block',
        required_detector: 'kr_model',
        prohibit_original: true,
      },
      updated_at: '2026-12-02T05:00:00Z',
      policy_version: 'gate-v1-saved',
    }
    guardrailsApi.getConversationGate.mockResolvedValueOnce(gateSettings).mockResolvedValue(saved)
    guardrailsApi.putConversationGate.mockResolvedValue(saved)
    render(<CompanyGuardrailsContent />)

    await userEvent.click(await chatProtectionMode('강제 적용'))
    await userEvent.click(screen.getByRole('button', { name: '설치 내부의 한국어 모델로 검사' }))
    await userEvent.click(screen.getByRole('button', { name: '전체 차단' }))
    await userEvent.click(screen.getByRole('switch', { name: '원문 보관 금지' }))
    await userEvent.click(screen.getByRole('button', { name: '채팅 보호 설정 저장' }))
    expect(guardrailsApi.putConversationGate).toHaveBeenCalledWith(
      'tenant-1',
      saved.configured,
      VERSION,
    )
    expect(await screen.findByText('정책 버전 gate-v1-saved')).toBeVisible()
    expect(screen.getByRole('button', { name: '채팅 보호 설정 저장' })).toBeDisabled()
    expect(screen.getAllByText('미적용 · 보호 경로 미연결')).toHaveLength(8)
    expect(screen.getByText('룸 입력 저장')).toBeVisible()
    expect(screen.getByText('룸 멤버별 출력·재생')).toBeVisible()
    expect(screen.getByText('외부 Agent API')).toBeVisible()
  })

  it('lets an admin publish saved settings with the current version and no edits', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    const pending: ConversationGateSettings = {
      ...gateSettings,
      configured: { ...gateSettings.configured, web_mode: 'enforce', prohibit_original: true },
      effective: { ...gateSettings.effective, web_ingress: 'pending', web_output: 'pending' },
    }
    const published: ConversationGateSettings = {
      ...pending,
      effective: { ...pending.effective, web_ingress: 'enforce', web_output: 'enforce' },
      updated_at: '2026-12-02T05:00:00Z',
    }
    guardrailsApi.getConversationGate.mockResolvedValueOnce(pending).mockResolvedValue(published)
    guardrailsApi.putConversationGate.mockResolvedValue(published)
    render(<CompanyGuardrailsContent />)

    const publish = await screen.findByRole('button', { name: '저장한 설정 적용' })
    expect(publish).toBeEnabled()
    expect(screen.getByText(/파일 첨부와 자료 인용은 접수되지 않습니다/)).toBeVisible()
    expect(screen.getAllByText('회사 관리자의 적용 대기 중')).toHaveLength(2)
    await userEvent.click(publish)
    expect(guardrailsApi.putConversationGate).toHaveBeenCalledWith(
      'tenant-1',
      pending.configured,
      VERSION,
    )
    expect(await screen.findAllByText('강제 적용 중')).toHaveLength(2)
    expect(screen.getByRole('button', { name: '채팅 보호 설정 저장' })).toBeDisabled()
  })

  it('compares an unsaved type override against current policy and clears that result when the draft changes', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    const changed = {
      ...gateSettings.configured,
      web_mode: 'enforce',
      entity_actions: { PERSON: 'observe', EMAIL: 'block' },
      output_hold: 'complete',
    }
    const before = { decision: 'allowed', text: 'sample@example.test' }
    const after = { decision: 'blocked', text: null }
    const unapplied = { decision: 'not_applied', text: null }
    guardrailsApi.previewConversationGate.mockResolvedValue({
      sample: before.text,
      paths: {
        web_ingress: { before, after },
        web_output: { before, after },
        slack_dm: { before: unapplied, after: unapplied },
        slack_channel: { before: unapplied, after: unapplied },
      },
    })
    render(<CompanyGuardrailsContent />)
    await userEvent.click(await chatProtectionMode('강제 적용'))
    await userEvent.selectOptions(screen.getByLabelText('개인정보 유형'), 'PERSON')
    await userEvent.selectOptions(screen.getByLabelText('선택한 유형의 처리'), 'observe')
    const retention = screen.getByRole('switch', { name: '원문 보관 금지' })
    expect(retention).toHaveAttribute('aria-disabled', 'true')
    await userEvent.click(retention)
    expect(retention).not.toBeChecked()
    await userEvent.selectOptions(screen.getByLabelText('개인정보 유형'), 'EMAIL')
    await userEvent.selectOptions(screen.getByLabelText('선택한 유형의 처리'), 'block')
    await userEvent.click(screen.getByRole('button', { name: '답변 전체 검사 후 표시' }))
    await userEvent.click(screen.getByRole('button', { name: '예시로 변경 전후 비교' }))
    expect(guardrailsApi.previewConversationGate).toHaveBeenCalledWith('tenant-1', changed)
    const table = await screen.findByRole('table', { name: '경로별 예시 처리 결과' })
    expect(within(table).getAllByRole('cell', { name: '차단' })).toHaveLength(2)
    expect(within(table).getAllByRole('cell', { name: '미적용' })).toHaveLength(4)
    expect(guardrailsApi.putConversationGate).not.toHaveBeenCalled()
    await userEvent.selectOptions(screen.getByLabelText('선택한 유형의 처리'), 'inherit')
    expect(screen.queryByRole('table', { name: '경로별 예시 처리 결과' })).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: '채팅 보호 설정 저장' }))
    expect(guardrailsApi.putConversationGate).toHaveBeenCalledWith(
      'tenant-1',
      {
        ...changed,
        entity_actions: { PERSON: 'observe' },
      },
      VERSION,
    )
  })

  it('explains the affected paths and shows saved type actions to a read-only member', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('member'))
    guardrailsApi.getConversationGate.mockResolvedValue({
      ...gateSettings,
      configured: {
        ...gateSettings.configured,
        web_mode: 'enforce',
        required_detector: 'kr_model',
        entity_actions: { PERSON: 'observe' },
      },
      required_detector_ready: false,
      effective: { ...gateSettings.effective, web_ingress: 'paused', web_output: 'paused' },
    } satisfies ConversationGateSettings)
    render(<CompanyGuardrailsContent />)
    expect(
      await screen.findAllByText('필수 한국어 검사기를 사용할 수 없어 처리를 보류합니다.'),
    ).toHaveLength(2)
    expect(screen.getByText('이름 · 관찰만')).toBeVisible()
    expect(screen.queryByRole('button', { name: '예시로 변경 전후 비교' })).toBeNull()
    expect(screen.queryByRole('button', { name: '채팅 보호 설정 저장' })).toBeNull()
  })

  it('keeps saved settings pending when worker readiness prevents publication', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    guardrailsApi.getConversationGate.mockResolvedValue({
      ...gateSettings,
      configured: { ...gateSettings.configured, web_mode: 'enforce' },
      effective: { ...gateSettings.effective, web_ingress: 'pending', web_output: 'pending' },
    } satisfies ConversationGateSettings)
    guardrailsApi.putConversationGate.mockRejectedValue(
      new ApiError(503, 'CONVERSATION_GATE_WORKER_INCOMPATIBLE', 'worker unavailable'),
    )
    render(<CompanyGuardrailsContent />)

    const publish = await screen.findByRole('button', { name: '저장한 설정 적용' })
    await userEvent.click(publish)
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        '채팅 워커의 호환성을 확인할 수 없어 설정을 적용하지 못했습니다. 운영자가 모든 채팅 워커의 버전과 연결 상태를 확인한 뒤 다시 적용해 주세요.',
      ),
    )
    expect(screen.getAllByText('회사 관리자의 적용 대기 중')).toHaveLength(2)
    expect(screen.queryByText('강제 적용 중')).not.toBeInTheDocument()
    expect(publish).toBeEnabled()
  })

  it('shows members when new requests are paused while protected output is still enforced', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('member'))
    guardrailsApi.getConversationGate.mockResolvedValue({
      ...gateSettings,
      configured: { ...gateSettings.configured, web_mode: 'enforce', prohibit_original: true },
      effective: { ...gateSettings.effective, web_ingress: 'paused', web_output: 'enforce' },
    } satisfies ConversationGateSettings)
    render(<CompanyGuardrailsContent />)

    const ingress = await screen.findByText('일반 웹 채팅 텍스트 입력 저장')
    expect(ingress.nextElementSibling).toHaveTextContent('신규 접수 일시 중지')
    const output = screen.getByText('일반 웹 채팅 텍스트 답변·재생')
    expect(output.nextElementSibling).toHaveTextContent('강제 적용 중')
    expect(screen.queryByRole('button', { name: '저장한 설정 적용' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '채팅 보호 설정 저장' })).not.toBeInTheDocument()
  })

  it.each([
    ['관찰', 'observe'],
    ['사용 안 함', 'off'],
  ])(
    'clears the original-storage prohibition when changing enforcement to %s',
    async (label, mode) => {
      orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
      guardrailsApi.getConversationGate.mockResolvedValue({
        ...gateSettings,
        configured: { ...gateSettings.configured, web_mode: 'enforce', prohibit_original: true },
      })
      guardrailsApi.putConversationGate.mockResolvedValue(gateSettings)
      render(<CompanyGuardrailsContent />)

      const modeButton = await chatProtectionMode(label)
      const toggle = screen.getByRole('switch', { name: '원문 보관 금지' })
      expect(toggle).toBeChecked()
      await userEvent.click(modeButton)
      expect(toggle).toHaveAttribute('aria-disabled', 'true')
      await userEvent.click(toggle)
      expect(toggle).not.toBeChecked()
      expect(toggle).toHaveAccessibleDescription(
        '진입 검사를 ‘강제 적용’으로 설정하면 선택할 수 있습니다.',
      )
      await userEvent.click(screen.getByRole('button', { name: '채팅 보호 설정 저장' }))
      expect(guardrailsApi.putConversationGate).toHaveBeenCalledWith(
        'tenant-1',
        { ...gateSettings.configured, web_mode: mode, prohibit_original: false },
        VERSION,
      )
    },
  )

  it('keeps a conflicting draft until the editor explicitly reloads and never repeats the write', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    guardrailsApi.getConversationGate.mockResolvedValueOnce(gateSettings).mockResolvedValue({
      ...gateSettings,
      updated_at: '2026-12-02T05:00:00Z',
      configured: { ...gateSettings.configured, web_mode: 'observe' },
      policy_version: 'gate-v1-updated',
    })
    guardrailsApi.putConversationGate.mockRejectedValue(new ApiError(409, 'stale_version', 'x'))
    render(<CompanyGuardrailsContent />)

    await userEvent.click(await chatProtectionMode('강제 적용'))
    await userEvent.click(screen.getByRole('button', { name: '채팅 보호 설정 저장' }))
    expect(await screen.findByText('정책 버전 gate-v1-updated')).toBeVisible()
    expect(screen.getByRole('button', { name: '강제 적용', exact: true })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    expect(screen.getByRole('button', { name: '채팅 보호 설정 저장' })).toBeDisabled()
    expect(guardrailsApi.putConversationGate).toHaveBeenCalledWith(
      'tenant-1',
      { ...gateSettings.configured, web_mode: 'enforce' },
      VERSION,
    )
    await userEvent.click(screen.getByRole('button', { name: '초안을 버리고 최신 설정 불러오기' }))
    expect(screen.getByRole('button', { name: '관찰', exact: true })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    expect(guardrailsApi.putConversationGate).toHaveBeenCalledTimes(1)
    expect(toast.error).toHaveBeenCalled()
  })

  it('refreshes readiness while editing and requires a reload if another editor changes the ETag', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    const initial: ConversationGateSettings = {
      ...gateSettings,
      configured: {
        ...gateSettings.configured,
        web_mode: 'enforce',
        required_detector: 'kr_model',
      },
      effective: { ...gateSettings.effective, web_ingress: 'enforce', web_output: 'enforce' },
      required_detector_ready: true,
    }
    guardrailsApi.getConversationGate.mockResolvedValue(initial)
    render(<CompanyGuardrailsContent />)
    const hold = await screen.findByRole('button', { name: '답변 전체 검사 후 표시' })
    await userEvent.click(hold)
    async function refreshFromOtherTab(latest: ConversationGateSettings) {
      guardrailsApi.getConversationGate.mockResolvedValue(latest)
      await act(async () => {
        focusManager.setFocused(false)
        focusManager.setFocused(true)
        focusManager.setFocused(undefined)
      })
    }
    const paused: ConversationGateSettings = {
      ...initial,
      required_detector_ready: false,
      effective: { ...initial.effective, web_ingress: 'paused', web_output: 'paused' },
    }
    await refreshFromOtherTab(paused)
    expect(
      await screen.findAllByText('필수 한국어 검사기를 사용할 수 없어 처리를 보류합니다.'),
    ).toHaveLength(2)
    expect(hold).toHaveAttribute('aria-pressed', 'true')
    const save = screen.getByRole('button', { name: '채팅 보호 설정 저장' })
    expect(save).toBeEnabled()
    const newVersion = '2026-12-02T05:20:00Z'
    await refreshFromOtherTab({
      ...initial,
      updated_at: newVersion,
      configured: { ...initial.configured, on_detection: 'block' },
    })
    const reload = await screen.findByRole('button', { name: '초안을 버리고 최신 설정 불러오기' })
    expect(hold).toHaveAttribute('aria-pressed', 'true')
    expect(save).toBeDisabled()
    await userEvent.click(save)
    expect(guardrailsApi.putConversationGate).not.toHaveBeenCalled()
    await userEvent.click(reload)
    expect(hold).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByRole('button', { name: '전체 차단' })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    expect(save).toBeDisabled()
    await userEvent.click(hold)
    await userEvent.click(save)
    expect(guardrailsApi.putConversationGate).toHaveBeenCalledWith(
      'tenant-1',
      {
        ...initial.configured,
        on_detection: 'block',
        output_hold: 'complete',
      },
      newVersion,
    )
  })

  it('lets a company admin enforce the default and lock a rule', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    guardrailsApi.putPolicy.mockResolvedValue(policy({ mode: 'enforced' }))
    render(<CompanyGuardrailsContent />)

    expect(await screen.findByText('저장된 설정은 허용이에요.', {}, settingsLoad)).toBeVisible()
    expect(screen.getByRole('switch', { name: '실제 실행 평가 허용' })).toBeChecked()
    expect(screen.getByRole('button', { name: '실제 실행 평가 설정 저장' })).toBeDisabled()
    await userEvent.click(await screen.findByRole('button', { name: '강제' }))
    const locks = screen.getByRole('group', { name: '잠근 규칙' })
    await userEvent.click(within(locks).getByRole('checkbox', { name: '비밀값(API 키·토큰)' }))
    await userEvent.click(screen.getByRole('button', { name: '정책 저장' }))

    expect(guardrailsApi.putPolicy).toHaveBeenCalledWith(
      'tenant-1',
      { mode: 'enforced', default_template: 'builtin:kr-default', locked_rules: ['secrets'] },
      VERSION,
    )
  })

  it('saves the actions per tool risk level with the policy as it is', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    guardrailsApi.putPolicy.mockResolvedValue(policy())
    render(<CompanyGuardrailsContent />)

    const external = await screen.findByRole('group', { name: '외부 변경' })
    await userEvent.click(within(external).getByRole('button', { name: '차단' }))
    const readOnly = screen.getByRole('group', { name: '조회' })
    await userEvent.click(within(readOnly).getByRole('button', { name: '승인 필요' }))
    await userEvent.click(screen.getByRole('button', { name: '기본 조치 저장' }))

    expect(guardrailsApi.putPolicy).toHaveBeenCalledWith(
      'tenant-1',
      {
        mode: 'default',
        default_template: 'builtin:kr-default',
        locked_rules: [],
        tool_risk: { ...DEFAULT_TOOL_RISK, external_mutation: 'block', read_only: 'approval' },
        always_ask_tools: [],
      },
      VERSION,
    )
  })

  it('maps a guardrail error code to its message', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    guardrailsApi.putPolicy.mockRejectedValue(new ApiError(422, 'GUARDRAIL_TEMPLATE_UNUSABLE', 'x'))
    render(<CompanyGuardrailsContent />)

    await userEvent.click(await screen.findByRole('button', { name: '강제' }))
    await userEvent.click(screen.getByRole('button', { name: '정책 저장' }))

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        '고른 템플릿을 쓸 수 없습니다. 게시된 템플릿인지 확인해 주세요.',
      ),
    )
  })

  it('shows company members the policy read-only and no templates', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('member'))
    render(<CompanyGuardrailsContent />)

    expect(await screen.findByText('저장된 설정은 허용이에요.', {}, settingsLoad)).toBeVisible()
    expect(screen.queryByRole('switch', { name: '실제 실행 평가 허용' })).not.toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: '실제 실행 평가 설정 저장' }),
    ).not.toBeInTheDocument()
    expect(await screen.findByText(/회사 구성원은 정책을 볼 수만 있습니다/)).toBeInTheDocument()
    expect(await chatProtectionMode('강제 적용')).toBeDisabled()
    expect(screen.queryByRole('button', { name: '채팅 보호 설정 저장' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '강제' })).toBeDisabled()
    expect(screen.queryByRole('button', { name: '정책 저장' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '기본 조치 저장' })).not.toBeInTheDocument()
    expect(
      within(screen.getByRole('group', { name: '외부 변경' })).getByRole('button', {
        name: '차단',
      }),
    ).toBeDisabled()
    expect(screen.queryByText('회사 템플릿')).not.toBeInTheDocument()
    expect(guardrailsApi.getGateSummary).not.toHaveBeenCalled()
    expect(screen.queryByText('최근 14일간의 관찰 결과')).toBeNull()
    expect(guardrailsApi.listTemplates).not.toHaveBeenCalled()
    expect(await screen.findByText(/정해 둔 도구별 정책이 없습니다/)).toBeInTheDocument()
    expect(toolPoliciesApi.targets).not.toHaveBeenCalled()
  })

  it('edits a draft rule and publishes the template', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    guardrailsApi.updateTemplate.mockResolvedValue(template())
    guardrailsApi.publishTemplate.mockResolvedValue(
      template({ status: 'published', published_version: 1 }),
    )
    render(<CompanyGuardrailsContent />)

    await userEvent.click(await screen.findByRole('button', { name: '고객 상담 편집' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.click(
      within(within(dialog).getByRole('group', { name: '이름·주소 · 검사 단계' })).getByRole(
        'checkbox',
        { name: '답변' },
      ),
    )
    await userEvent.click(
      within(dialog).getByRole('button', { name: '비밀값(API 키·토큰) 규칙 삭제' }),
    )
    const warningSwitch = within(dialog).getByRole('switch', {
      name: '다음 턴부터 경고 내용을 대체 문구로 전달',
    })
    expect(warningSwitch).not.toBeChecked()
    await userEvent.click(warningSwitch)
    await userEvent.click(within(dialog).getByRole('button', { name: '초안 저장' }))

    expect(guardrailsApi.updateTemplate).toHaveBeenCalledWith(
      'tenant-1',
      'tpl-1',
      {
        name: '고객 상담',
        description: '',
        rules: [{ ...DEFAULT_RULES[1], stages: ['llm_send', 'output'] }],
        replace_warning_history: true,
      },
      VERSION,
    )
    await userEvent.click(screen.getByRole('button', { name: '고객 상담 게시' }))
    expect(guardrailsApi.publishTemplate).toHaveBeenCalledWith('tenant-1', 'tpl-1', VERSION)
  })

  it('reverts a template to an earlier version', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    guardrailsApi.listTemplates.mockResolvedValue([
      template({ status: 'published', published_version: 2 }),
    ])
    guardrailsApi.listVersions.mockResolvedValue([
      { version: 2, rules: DEFAULT_RULES, published_at: VERSION, published_by: null },
      { version: 1, rules: [DEFAULT_RULES[0]], published_at: VERSION, published_by: null },
    ])
    guardrailsApi.revertTemplate.mockResolvedValue(template({ published_version: 3 }))
    render(<CompanyGuardrailsContent />)

    await userEvent.click(await screen.findByRole('button', { name: '고객 상담 버전' }))
    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByText('지금 게시됨')).toBeInTheDocument()
    expect(
      within(dialog).queryByRole('button', { name: 'v2 버전으로 되돌리기' }),
    ).not.toBeInTheDocument()
    await userEvent.click(within(dialog).getByRole('button', { name: 'v1 버전으로 되돌리기' }))

    expect(guardrailsApi.revertTemplate).toHaveBeenCalledWith('tenant-1', 'tpl-1', 1, VERSION)
  })

  it('creates a template from a built-in one', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    guardrailsApi.createTemplate.mockResolvedValue(template())
    render(<CompanyGuardrailsContent />)

    await userEvent.click(await screen.findByRole('button', { name: '새 템플릿' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/이름/), '고객 상담')
    await userEvent.click(within(dialog).getByRole('button', { name: '만들기' }))

    expect(guardrailsApi.createTemplate).toHaveBeenCalledWith('tenant-1', {
      name: '고객 상담',
      description: '',
      copy_from: 'builtin:kr-default',
    })
  })

  it('explains why the default template cannot be archived', async () => {
    orgApiMock.tenantsApi.overview.mockResolvedValue(makeOverview('admin'))
    guardrailsApi.archiveTemplate.mockRejectedValue(
      new ApiError(409, 'GUARDRAIL_TEMPLATE_IN_USE', 'x'),
    )
    render(<CompanyGuardrailsContent />)

    await userEvent.click(await screen.findByRole('button', { name: '고객 상담 보관' }))
    await userEvent.click(await screen.findByRole('button', { name: '보관하기' }))

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        '회사 기본 템플릿은 보관할 수 없습니다. 먼저 정책의 기본 템플릿을 바꾸세요.',
      ),
    )
  })
})
