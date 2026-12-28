import { toast } from 'sonner'

import { GuardrailToolPoliciesCard } from '@/features/guardrails/components/guardrail-tool-policies-card'
import * as apiClient from '@/lib/api/client'
import { ApiError } from '@/lib/api/client'
import type { ToolPolicy, ToolPolicyTarget } from '@/lib/types/guardrails'
import { render, screen, userEvent, waitFor, within } from '../../test-utils'

const toolPoliciesApi = vi.hoisted(() => ({
  list: vi.fn(),
  targets: vi.fn(),
  save: vi.fn(),
  setTier: vi.fn(),
  impact: vi.fn(),
}))

vi.mock('@/lib/api/guardrails', () => ({ toolPoliciesApi }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const TARGETS: ToolPolicyTarget[] = [
  { key: 'mcp_server:s1', name: 'Mail', kind: 'mcp_server', risk_level: null },
  {
    key: 'mcp:t1',
    name: 'send',
    kind: 'mcp_tool',
    server_key: 'mcp_server:s1',
    source: 'Mail',
    risk_level: 'external_mutation',
  },
  { key: 'builtin:web_search', name: 'web_search', kind: 'builtin', risk_level: 'read_only' },
]
const saved = (overrides: Partial<ToolPolicy> = {}): ToolPolicy => ({
  resource_key: 'mcp:t1',
  resource_name: 'send',
  enabled: null,
  default_mode: 'always',
  allowed_modes: ['always', 'when'],
  rule: null,
  updated_at: '2026-11-10T00:00:00Z',
  ...overrides,
})
const NO_IMPACT = { agents: [], total: 0, warnings: [] }

function editor() {
  return within(document.querySelector('[data-tool-policy-editor]') as HTMLElement)
}

async function pick(key: string) {
  const add = await screen.findByLabelText('정책 추가')
  await waitFor(() => expect(add.querySelector(`option[value="${key}"]`)).not.toBeNull())
  await userEvent.selectOptions(add, key)
}

describe('GuardrailToolPoliciesCard (회사 도구별 정책)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    toolPoliciesApi.list.mockResolvedValue({ version: '"v1"', policies: [] })
    toolPoliciesApi.targets.mockResolvedValue(TARGETS)
    toolPoliciesApi.impact.mockResolvedValue(NO_IMPACT)
    toolPoliciesApi.save.mockResolvedValue({ policy: saved(), warnings: [] })
  })

  it('validates a per-user limit and shows the stop action only on a tool', async () => {
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)
    await pick('mcp:t1')
    const limit = editor().getByLabelText('사용자별 분당 호출 한도')
    expect(limit).toHaveValue('')
    await userEvent.type(limit, '0')
    expect(editor().getByRole('button', { name: '저장' })).toBeDisabled()
    await userEvent.clear(limit)
    await userEvent.type(limit, '12')
    expect(editor().getByRole('button', { name: 'Mail · send 긴급 중지' })).toBeInTheDocument()
    await userEvent.click(editor().getByRole('button', { name: '저장' }))
    await waitFor(() =>
      expect(toolPoliciesApi.save).toHaveBeenCalledWith(
        'tenant-1',
        'mcp:t1',
        expect.objectContaining({ max_calls_per_minute: 12 }),
        '"v1"',
      ),
    )
    await pick('mcp_server:s1')
    expect(editor().queryByLabelText('사용자별 분당 호출 한도')).not.toBeInTheDocument()
    expect(editor().queryByRole('button', { name: /긴급 중지/ })).not.toBeInTheDocument()
  })

  it('opens a saved policy only after the tool list arrives, so the limit is always shown', async () => {
    let arrive: (targets: ToolPolicyTarget[]) => void = () => {}
    toolPoliciesApi.targets.mockReturnValue(
      new Promise<ToolPolicyTarget[]>((resolve) => {
        arrive = resolve
      }),
    )
    toolPoliciesApi.list.mockResolvedValue({
      version: '"v1"',
      policies: [saved({ max_calls_per_minute: 3 })],
    })
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)
    const edit = await screen.findByRole('button', { name: 'send 정책 편집' })
    expect(edit).toBeDisabled()
    arrive(TARGETS)
    await waitFor(() => expect(edit).toBeEnabled())
    await userEvent.click(edit)
    expect(editor().getByLabelText('사용자별 분당 호출 한도')).toHaveValue('3')
  })

  it('still opens a saved policy when the tool list cannot be loaded', async () => {
    toolPoliciesApi.targets.mockRejectedValue(new ApiError(503, 'unavailable', 'unavailable'))
    toolPoliciesApi.list.mockResolvedValue({ version: '"v1"', policies: [saved()] })
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)
    const edit = await screen.findByRole('button', { name: 'send 정책 편집' })
    await waitFor(() => expect(edit).toBeEnabled())
    await userEvent.click(edit)
    expect(editor().getByRole('button', { name: '저장' })).toBeInTheDocument()
  })

  it('asks for a reason and posts the registered tool key for an emergency stop', async () => {
    const load = vi
      .spyOn(apiClient, 'apiFetchResponse')
      .mockResolvedValueOnce(Response.json({ items: [] }, { headers: { ETag: '"stop-1"' } }))
    const send = vi.spyOn(apiClient, 'apiFetch').mockResolvedValue({})
    try {
      render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)
      await pick('mcp:t1')
      await userEvent.click(editor().getByRole('button', { name: 'Mail · send 긴급 중지' }))
      const stop = await screen.findByRole('button', { name: '지금 중지' })
      expect(stop).toBeDisabled()
      await userEvent.type(screen.getByLabelText('중지 사유'), '점검')
      await userEvent.click(stop)
      await waitFor(() =>
        expect(send).toHaveBeenCalledWith('/api/emergency-stops', {
          method: 'POST',
          headers: { 'If-Match': '"stop-1"' },
          body: JSON.stringify({ scope_type: 'tool', resource_key: 'mcp:t1', reason: '점검' }),
        }),
      )
      expect(load).toHaveBeenCalledWith(
        '/api/emergency-stops?resource_key=mcp%3At1&tenant_id=tenant-1',
      )
    } finally {
      send.mockRestore()
      load.mockRestore()
    }
  })

  it('keeps the reason and requires confirmation again after refreshing a stale tool stop', async () => {
    const load = vi
      .spyOn(apiClient, 'apiFetchResponse')
      .mockResolvedValueOnce(Response.json({ items: [] }, { headers: { ETag: '"before"' } }))
      .mockResolvedValueOnce(Response.json({ items: [] }, { headers: { ETag: '"after"' } }))
    const send = vi
      .spyOn(apiClient, 'apiFetch')
      .mockRejectedValueOnce(new ApiError(409, 'stale_version', 'stale'))
      .mockResolvedValueOnce({})
    try {
      render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)
      await pick('mcp:t1')
      await userEvent.click(editor().getByRole('button', { name: 'Mail · send 긴급 중지' }))
      const button = await screen.findByRole('button', { name: '지금 중지' })
      await userEvent.type(screen.getByLabelText('중지 사유'), '연결 점검')
      await userEvent.click(button)
      expect(await screen.findByText(/중지 상태가 바뀌었어요/)).toBeVisible()
      await waitFor(() => expect(button).toBeEnabled())
      expect(screen.getByLabelText('중지 사유')).toHaveValue('연결 점검')
      expect(load).toHaveBeenLastCalledWith(
        '/api/emergency-stops?resource_key=mcp%3At1&tenant_id=tenant-1',
      )
      expect(send).toHaveBeenLastCalledWith(
        '/api/emergency-stops',
        expect.objectContaining({
          headers: { 'If-Match': '"before"' },
        }),
      )
      await userEvent.click(button)
      await waitFor(() =>
        expect(send).toHaveBeenLastCalledWith('/api/emergency-stops', {
          method: 'POST',
          headers: { 'If-Match': '"after"' },
          body: JSON.stringify({ scope_type: 'tool', resource_key: 'mcp:t1', reason: '연결 점검' }),
        }),
      )
      await waitFor(() => expect(screen.queryByLabelText('중지 사유')).not.toBeInTheDocument())
    } finally {
      send.mockRestore()
      load.mockRestore()
    }
  })

  it.each([
    {
      state: 'read has no ETag',
      initial: () => Response.json({ items: [] }),
      hint: '이 도구의 중지 상태를 확인하지 못했어요.',
    },
    {
      state: 'state is already stopped',
      initial: () =>
        Response.json({ items: [{ status: 'active' }] }, { headers: { ETag: '"active"' } }),
      hint: '이미 긴급 중지한 도구예요.',
    },
  ])('can reload the tool stop state when the initial $state', async ({ initial, hint }) => {
    const load = vi
      .spyOn(apiClient, 'apiFetchResponse')
      .mockResolvedValueOnce(initial())
      .mockResolvedValueOnce(Response.json({ items: [] }, { headers: { ETag: '"new"' } }))
    const send = vi.spyOn(apiClient, 'apiFetch').mockResolvedValueOnce({})
    try {
      render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)
      await pick('mcp:t1')
      await userEvent.click(editor().getByRole('button', { name: 'Mail · send 긴급 중지' }))
      const stop = await screen.findByRole('button', { name: '지금 중지' })
      await userEvent.type(screen.getByLabelText('중지 사유'), '점검')
      expect(stop).toBeDisabled()
      expect(send).not.toHaveBeenCalled()
      expect(await screen.findByText(hint)).toBeVisible()
      await userEvent.click(await screen.findByRole('button', { name: '상태 다시 확인' }))
      await waitFor(() => expect(stop).toBeEnabled())
      await userEvent.click(stop)
      await waitFor(() =>
        expect(send).toHaveBeenCalledWith(
          '/api/emergency-stops',
          expect.objectContaining({
            headers: { 'If-Match': '"new"' },
          }),
        ),
      )
    } finally {
      send.mockRestore()
      load.mockRestore()
    }
  })

  it('clears only the saved limit while retaining the other policy choices', async () => {
    toolPoliciesApi.list.mockResolvedValue({
      version: '"v1"',
      policies: [saved({ max_calls_per_minute: 11 })],
    })
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)
    await userEvent.click(await screen.findByRole('button', { name: /send.*편집/ }))
    const limit = editor().getByLabelText('사용자별 분당 호출 한도')
    expect(limit).toHaveValue('11')
    await userEvent.clear(limit)
    await userEvent.click(editor().getByRole('button', { name: '저장' }))
    await waitFor(() =>
      expect(toolPoliciesApi.save).toHaveBeenCalledWith(
        'tenant-1',
        'mcp:t1',
        expect.objectContaining({ max_calls_per_minute: null, default_mode: 'always' }),
        '"v1"',
      ),
    )
  })

  it('shows a member the saved policies and nothing to change them with', async () => {
    toolPoliciesApi.list.mockResolvedValue({
      policies: [saved(), saved({ resource_key: 'tool:x', resource_name: 'old', enabled: false })],
    })
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin={false} />)

    expect(await screen.findByText('send')).toBeInTheDocument()
    expect(screen.getByText('허용: 항상 묻기, 조건부')).toBeInTheDocument()
    expect(screen.getByText('기본: 항상 묻기')).toBeInTheDocument()
    expect(screen.getByText('사용 안 함')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /편집/ })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('정책 추가')).not.toBeInTheDocument()
    expect(toolPoliciesApi.targets).not.toHaveBeenCalled()
  })

  it('keeps the selected provider, service and tool together when saving a policy', async () => {
    const key = 'provider:demo:notes:summary'
    toolPoliciesApi.targets.mockResolvedValue([
      ...TARGETS,
      { key, name: '요약', source: '문서', kind: 'provider', risk_level: 'read_only' },
    ])
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)
    await pick(key)
    expect(editor().getByText('문서 · 요약')).toBeVisible()
    await userEvent.selectOptions(editor().getByLabelText('기본 단계'), 'always')
    await userEvent.click(editor().getByRole('button', { name: '저장' }))
    await waitFor(() =>
      expect(toolPoliciesApi.save).toHaveBeenCalledWith(
        'tenant-1',
        key,
        expect.objectContaining({ default_mode: 'always' }),
        '"v1"',
      ),
    )
  })

  it('needs a default once the modes are limited, then previews and saves', async () => {
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)

    await pick('mcp:t1')
    expect(editor().getByText('Mail · send')).toBeInTheDocument()
    expect(editor().getByText('외부 변경')).toBeInTheDocument()
    expect(editor().getByRole('button', { name: '저장' })).toBeDisabled()

    await userEvent.click(editor().getByRole('checkbox', { name: '묻지 않기' }))
    expect(editor().getByText('단계를 제한하면 기본 단계를 골라야 합니다.')).toBeInTheDocument()
    expect(editor().getByRole('button', { name: '저장' })).toBeDisabled()
    expect(
      within(editor().getByLabelText('기본 단계')).queryByRole('option', { name: '묻지 않기' }),
    ).not.toBeInTheDocument()

    await userEvent.selectOptions(editor().getByLabelText('기본 단계'), 'always')
    await userEvent.click(editor().getByRole('button', { name: '저장' }))

    const data = {
      enabled: null,
      default_mode: 'always',
      allowed_modes: ['always', 'when'],
      rule: null,
    }
    await waitFor(() =>
      expect(toolPoliciesApi.save).toHaveBeenCalledWith('tenant-1', 'mcp:t1', data, '"v1"'),
    )
    expect(toolPoliciesApi.impact).toHaveBeenCalledWith('tenant-1', 'mcp:t1', data)
    expect(toast.success).toHaveBeenCalledWith('도구별 정책을 저장했습니다.')
    expect(document.querySelector('[data-tool-policy-editor]')).toBeNull()
  })

  it('fixes the default when one mode is left', async () => {
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)

    await pick('mcp:t1')
    await userEvent.click(editor().getByRole('checkbox', { name: '묻지 않기' }))
    await userEvent.click(editor().getByRole('checkbox', { name: '조건부' }))
    await userEvent.click(editor().getByRole('checkbox', { name: '항상 묻기' }))

    expect(editor().getByLabelText('기본 단계')).toHaveValue('always')
    expect(editor().getByLabelText('기본 단계')).toBeDisabled()
    await userEvent.click(editor().getByRole('button', { name: '저장' }))
    await waitFor(() =>
      expect(toolPoliciesApi.save).toHaveBeenCalledWith(
        'tenant-1',
        'mcp:t1',
        {
          enabled: null,
          default_mode: 'always',
          allowed_modes: ['always'],
          rule: null,
        },
        '"v1"',
      ),
    )
  })

  it('saves only after the admin has seen what stops applying', async () => {
    toolPoliciesApi.impact.mockResolvedValue({
      agents: [
        {
          id: 'a1',
          name: '상담 봇',
          tool_key: 'mcp:t1',
          tool_name: 'send',
          mode: 'never',
          reason: 'disabled',
        },
      ],
      total: 1,
      warnings: [],
    })
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)

    await pick('mcp_server:s1')
    await userEvent.selectOptions(editor().getByLabelText('사용 여부'), 'off')
    await userEvent.click(editor().getByRole('button', { name: '저장' }))

    expect(
      await editor().findByText('저장하면 에이전트 설정 1건이 적용되지 않습니다.'),
    ).toBeInTheDocument()
    expect(
      editor().getByText('상담 봇 · send: 도구를 쓸 수 없게 됩니다(묻지 않기 설정).'),
    ).toBeInTheDocument()
    expect(toolPoliciesApi.save).not.toHaveBeenCalled()

    await userEvent.selectOptions(editor().getByLabelText('사용 여부'), 'on')
    expect(editor().queryByText(/적용되지 않습니다/)).not.toBeInTheDocument()
    await userEvent.selectOptions(editor().getByLabelText('사용 여부'), 'off')
    await userEvent.click(editor().getByRole('button', { name: '저장' }))
    await userEvent.click(await editor().findByRole('button', { name: '이대로 저장' }))

    await waitFor(() =>
      expect(toolPoliciesApi.save).toHaveBeenCalledWith(
        'tenant-1',
        'mcp_server:s1',
        {
          enabled: false,
          default_mode: null,
          allowed_modes: null,
          rule: null,
        },
        '"v1"',
      ),
    )
  })

  it('warns before a risky tool is set to run without asking', async () => {
    toolPoliciesApi.impact.mockResolvedValue({
      agents: [],
      total: 0,
      warnings: [{ code: 'risky_without_asking', risk_level: 'external_mutation' }],
    })
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)

    await pick('mcp:t1')
    await userEvent.selectOptions(editor().getByLabelText('기본 단계'), 'never')
    await userEvent.click(editor().getByRole('button', { name: '저장' }))

    expect(
      await editor().findByText(
        '이 도구는 외부 변경 등급인데 묻지 않고 실행됩니다. 감사 기록에 남습니다.',
      ),
    ).toBeInTheDocument()
    expect(toolPoliciesApi.save).not.toHaveBeenCalled()
  })

  it('edits a saved policy, removes it and offers only tools without one', async () => {
    toolPoliciesApi.list.mockResolvedValue({ version: '"v1"', policies: [saved()] })
    toolPoliciesApi.save.mockResolvedValue({ policy: null, warnings: [] })
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)

    const add = await screen.findByLabelText('정책 추가')
    await waitFor(() =>
      expect(within(add).getByRole('option', { name: 'web_search' })).toBeInTheDocument(),
    )
    expect(within(add).queryByRole('option', { name: 'Mail · send' })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'send 정책 편집' }))
    expect(editor().getByRole('checkbox', { name: '묻지 않기' })).not.toBeChecked()
    expect(editor().getByLabelText('기본 단계')).toHaveValue('always')
    expect(editor().getByRole('button', { name: '저장' })).toBeDisabled()
    await userEvent.click(editor().getByRole('button', { name: '정책 삭제' }))

    await waitFor(() =>
      expect(toolPoliciesApi.save).toHaveBeenCalledWith(
        'tenant-1',
        'mcp:t1',
        {
          enabled: null,
          default_mode: null,
          allowed_modes: null,
          rule: null,
        },
        '"v1"',
      ),
    )
    expect(toast.success).toHaveBeenCalledWith('도구별 정책을 삭제했습니다.')
  })

  it('lets a policy name a skill or delegating to an agent, by its key', async () => {
    toolPoliciesApi.targets.mockResolvedValue([
      ...TARGETS,
      { key: 'skill:k1', name: 'report', kind: 'skill', risk_level: 'code_execution' },
      { key: 'agent:a1', name: 'Researcher', kind: 'agent', risk_level: null },
    ])
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)

    const add = await screen.findByLabelText('정책 추가')
    await waitFor(() => expect(add.querySelector('option[value="agent:a1"]')).not.toBeNull())
    expect(add.querySelector('optgroup[label="스킬"] option[value="skill:k1"]')).not.toBeNull()
    expect(
      add.querySelector('optgroup[label="하위 에이전트로 맡기기"] option[value="agent:a1"]'),
    ).not.toBeNull()

    await pick('agent:a1')
    await userEvent.selectOptions(editor().getByLabelText('사용 여부'), 'off')
    await userEvent.click(editor().getByRole('button', { name: '저장' }))
    await waitFor(() =>
      expect(toolPoliciesApi.save.mock.calls.at(-1)?.slice(0, 2)).toEqual(['tenant-1', 'agent:a1']),
    )
  })

  it('keeps the editor open and says why when the save is refused', async () => {
    toolPoliciesApi.save.mockRejectedValue(new ApiError(422, 'TOOL_POLICY_INVALID', 'x'))
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)

    await pick('mcp:t1')
    await userEvent.selectOptions(editor().getByLabelText('사용 여부'), 'on')
    await userEvent.click(editor().getByRole('button', { name: '저장' }))

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        '도구별 정책을 저장할 수 없습니다. 값을 확인해 주세요.',
      ),
    )
    expect(document.querySelector('[data-tool-policy-editor]')).not.toBeNull()
  })

  it('retains the version the administrator reviewed and needs confirmation to preapprove', async () => {
    toolPoliciesApi.targets.mockResolvedValue([
      { ...TARGETS[1], effective_tier: 3, base_tier: 2, tool_fingerprint: 'a'.repeat(64) },
    ])
    toolPoliciesApi.list.mockResolvedValue({
      version: '"v1"',
      policies: [saved({ allowed_modes: null, default_mode: null, preapproval_stale: true })],
    })
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)
    expect(await screen.findByText('다시 허용해야 합니다')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'send 정책 편집' }))
    await userEvent.click(editor().getByRole('checkbox', { name: '3등급 도구 사전 허용' }))
    expect(editor().getByRole('button', { name: '저장' })).toBeDisabled()
    await userEvent.click(editor().getByRole('checkbox', { name: /승인 없이 실행할 수 있음/ }))
    await userEvent.click(editor().getByRole('button', { name: '저장' }))
    await waitFor(() =>
      expect(toolPoliciesApi.save).toHaveBeenCalledWith(
        'tenant-1',
        'mcp:t1',
        expect.objectContaining({
          preapprove_tier3: true,
          tool_fingerprint: 'a'.repeat(64),
        }),
        '"v1"',
      ),
    )
  })

  it('asks to refresh when the displayed tool tiers and policies have different versions', async () => {
    toolPoliciesApi.targets.mockResolvedValue(
      TARGETS.map((target) => ({ ...target, tierVersion: '"older"' })),
    )
    toolPoliciesApi.list.mockResolvedValue({ version: '"v1"', policies: [saved()] })
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)

    expect(await screen.findByRole('alert')).toHaveTextContent(
      '정책 정보를 다시 불러온 뒤 편집해 주세요.',
    )
    expect(screen.getByLabelText('정책 추가')).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'send 정책 편집' })).toBeNull()
  })

  it('requires confirmation to lower a tier and sends the displayed fingerprint', async () => {
    toolPoliciesApi.targets.mockResolvedValue([
      {
        ...TARGETS[1],
        effective_tier: 3,
        base_tier: 3,
        risk_tier: null,
        tool_fingerprint: 'a'.repeat(64),
        tier_editable: true,
      },
    ])
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)
    await pick('mcp:t1')
    expect(editor().getByText('기본 3등급 · 적용 3등급')).toBeInTheDocument()
    await userEvent.selectOptions(editor().getByLabelText('위험 등급 지정'), '2')
    expect(editor().getByRole('button', { name: '등급 저장' })).toBeDisabled()
    await userEvent.click(editor().getByRole('checkbox', { name: /승인 기준이 달라짐/ }))
    await userEvent.click(editor().getByRole('button', { name: '등급 저장' }))
    await waitFor(() =>
      expect(toolPoliciesApi.setTier).toHaveBeenCalledWith(
        'tenant-1',
        'mcp:t1',
        { risk_tier: 2, tool_fingerprint: 'a'.repeat(64) },
        '"v1"',
      ),
    )
  })

  it('can confirm a previously lowered tier again after a definition change', async () => {
    toolPoliciesApi.targets.mockResolvedValue([
      {
        ...TARGETS[1],
        effective_tier: 3,
        base_tier: 3,
        risk_tier: 1,
        tool_fingerprint: 'b'.repeat(64),
        tier_editable: true,
      },
    ])
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)
    await pick('mcp:t1')
    expect(editor().getByRole('button', { name: '등급 저장' })).toBeDisabled()
    await userEvent.click(editor().getByRole('checkbox', { name: /승인 기준이 달라짐/ }))
    await userEvent.click(editor().getByRole('button', { name: '등급 저장' }))
    await waitFor(() =>
      expect(toolPoliciesApi.setTier).toHaveBeenCalledWith(
        'tenant-1',
        'mcp:t1',
        { risk_tier: 1, tool_fingerprint: 'b'.repeat(64) },
        '"v1"',
      ),
    )
  })

  it('revokes standing approval when the tool is switched off', async () => {
    toolPoliciesApi.targets.mockResolvedValue([
      { ...TARGETS[1], effective_tier: 3, base_tier: 2, tool_fingerprint: 'a'.repeat(64) },
    ])
    toolPoliciesApi.list.mockResolvedValue({
      version: '"v1"',
      policies: [saved({ allowed_modes: null, default_mode: null, preapprove_tier3: true })],
    })
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)
    await userEvent.click(await screen.findByRole('button', { name: 'send 정책 편집' }))
    expect(editor().getByRole('checkbox', { name: '3등급 도구 사전 허용' })).toBeChecked()
    await userEvent.selectOptions(editor().getByLabelText('사용 여부'), 'off')
    await userEvent.click(editor().getByRole('button', { name: '저장' }))
    await waitFor(() =>
      expect(toolPoliciesApi.save).toHaveBeenCalledWith(
        'tenant-1',
        'mcp:t1',
        expect.objectContaining({ enabled: false, preapprove_tier3: false }),
        '"v1"',
      ),
    )
  })

  it('never offers standing approval for a group of skills', async () => {
    const key = 'builtin:execute_in_skill'
    toolPoliciesApi.targets.mockResolvedValue([
      {
        key,
        name: 'execute_in_skill',
        kind: 'builtin',
        effective_tier: 3,
        base_tier: 3,
        tool_fingerprint: 'a'.repeat(64),
      },
    ])
    render(<GuardrailToolPoliciesCard tenantId="tenant-1" isAdmin />)
    await pick(key)
    expect(editor().queryByRole('checkbox', { name: '3등급 도구 사전 허용' })).toBeNull()
  })
})
