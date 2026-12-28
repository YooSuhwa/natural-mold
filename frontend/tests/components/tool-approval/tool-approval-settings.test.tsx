import { ChatConversationContext, ToolApprovalAgent } from '@/components/chat/conversation-context'
import { ApiError } from '@/lib/api/client'
import { toolApprovalApi } from '@/lib/api/tool-approval'
import { ConversationGrantButton } from '@/features/tool-approval/components/conversation-tool-grants'
import {
  ToolApprovalFields,
  ToolApprovalSettings,
} from '@/features/tool-approval/components/tool-approval-settings'
import type { RuntimePolicyV1 } from '@/lib/types/runtime-policy'
import { render, screen, userEvent, within } from '../../test-utils'

const state = vi.hoisted(() => ({
  tools: [] as unknown[],
  parts: [] as unknown[],
  grants: [] as unknown[],
  grant: vi.fn(),
}))

vi.mock('next/navigation', () => ({ useParams: () => ({ agentId: 'agent-1' }) }))
vi.mock('@/lib/hooks/use-tool-approval', () => ({
  useToolApproval: () => ({
    data: { revision: 3, settings: null, tools: state.tools, parts: state.parts },
  }),
  useToolGrants: () => ({ data: state.grants }),
  useToolGrantMutations: () => ({
    grant: { isPending: false, mutate: state.grant },
    revoke: { isPending: false, mutate: vi.fn() },
  }),
}))

const cell = (path: string, kind: string, reason = '위험 등급 기본값') => ({
  path,
  kind,
  layer: 'risk_default',
  reason,
  delivery: 'card',
  rule: null,
})

const POLICY: RuntimePolicyV1 = {
  version: 1,
  filesystem: { mode: 'artifact_write' },
  todo: { enabled: true },
  summarization: { mode: 'auto' },
}

describe('ToolApprovalSettings', () => {
  beforeEach(() => {
    state.parts = []
    state.tools = [
      {
        key: 'tool:t1',
        name: 'send_mail',
        level: 'external_mutation',
        locked: false,
        grantable: true,
        cells: [cell('chat', 'ask'), cell('workflow', 'auto')],
      },
      {
        key: 'builtin:execute_in_skill',
        name: 'execute_in_skill',
        level: 'code_execution',
        locked: true,
        grantable: false,
        cells: [cell('chat', 'ask', '회사 정책: 이 위험 등급은 승인 필요')],
      },
    ]
  })

  it('does not carry the previous agent draft into the next agent', async () => {
    const { rerender } = render(<ToolApprovalSettings agentId="agent-1" />)
    await userEvent.selectOptions(screen.getByLabelText('send_mail 승인 설정'), 'never')
    expect(screen.getByRole('button', { name: '승인 설정 저장' })).toBeEnabled()
    rerender(<ToolApprovalSettings agentId="agent-2" />)
    expect(screen.getByLabelText('send_mail 승인 설정')).toHaveValue('default')
    expect(screen.getByRole('button', { name: '승인 설정 저장' })).toBeDisabled()
  })

  it('writes the path mode and a per-tool setting into the approval draft', async () => {
    const onChange = vi.fn()
    render(<ToolApprovalFields agentId="agent-1" value={null} onValueChange={onChange} />)
    await userEvent.selectOptions(screen.getByLabelText('예약'), 'auto')
    expect(onChange.mock.calls[0][0]).toEqual({
      paths: { trigger: 'auto' },
    })
    await userEvent.selectOptions(screen.getByLabelText('send_mail 승인 설정'), 'never')
    expect(onChange.mock.calls[1][0].tools).toEqual({
      'tool:t1': { mode: 'never' },
    })
    expect(screen.getByRole('list', { name: 'send_mail 실제 적용' })).toHaveTextContent(
      '채팅 · 묻기',
    )
    expect(screen.getByLabelText('스킬 실행 승인 설정')).toBeDisabled()
    expect(screen.getAllByText('회사 정책: 이 위험 등급은 승인 필요').length).toBeGreaterThan(0)
  })

  it('says a schedule refuses a tool no administrator allowed in advance', () => {
    const reason = '예약 실행에서는 관리자가 미리 허용한 3등급 도구만 쓸 수 있습니다.'
    state.tools = [
      {
        key: 'tool:t1',
        name: 'send_mail',
        level: 'external_mutation',
        locked: true,
        grantable: false,
        cells: [cell('chat', 'ask'), cell('trigger', 'refused', reason)],
      },
    ]
    render(<ToolApprovalFields agentId="agent-1" value={null} onValueChange={vi.fn()} />)

    expect(screen.getByText('예약 · 거절')).toHaveAttribute('title', reason)
  })

  it('says where a file tool asks only before it changes an existing file', () => {
    state.tools = [
      {
        key: 'builtin:edit_file',
        name: 'edit_file',
        level: 'write_internal',
        locked: true,
        grantable: false,
        cells: [cell('chat', 'ask'), { ...cell('trigger', 'ask'), only_changes: true }],
      },
    ]
    render(<ToolApprovalFields agentId="agent-1" value={null} onValueChange={vi.fn()} />)

    expect(screen.getByText('채팅 · 묻기')).toBeInTheDocument()
    expect(screen.getByText('예약 · 기존 파일만 묻기')).toBeInTheDocument()
    expect(screen.getByText(/새 파일을 묻지 않고 만들고/)).toBeInTheDocument()
  })

  it('sets a skill and a child agent by their keys, never by a name', async () => {
    state.parts = [
      {
        key: 'skill:k1',
        name: 'send_mail',
        kind: 'skill',
        level: 'code_execution',
        locked: false,
        cells: [cell('chat', 'ask')],
      },
      {
        key: 'agent:a1',
        name: 'Researcher',
        kind: 'agent',
        level: null,
        locked: false,
        cells: [cell('chat', 'auto')],
      },
      {
        key: 'skill:k2',
        name: 'locked_skill',
        kind: 'skill',
        level: 'code_execution',
        locked: true,
        allowed_modes: ['always'],
        cells: [cell('chat', 'ask', '회사 정책: 이 도구는 고정')],
      },
    ]
    const onChange = vi.fn()
    const value = {
      ...POLICY,
      tool_approval: { tools: { 'skill:k1': { mode: 'always' as const } } },
    }
    render(
      <ToolApprovalFields agentId="agent-1" value={value.tool_approval} onValueChange={onChange} />,
    )

    const parts = within(screen.getByRole('list', { name: '스킬과 하위 에이전트' }))
    expect(parts.getByText('하위 에이전트')).toBeInTheDocument()
    expect(parts.getByLabelText('send_mail 승인 설정')).toHaveValue('always')
    expect(screen.queryByRole('list', { name: '확인이 필요한 설정' })).not.toBeInTheDocument()

    await userEvent.selectOptions(parts.getByLabelText('Researcher 승인 설정'), 'always')
    expect(onChange.mock.calls[0][0].tools).toEqual({
      'skill:k1': { mode: 'always' },
      'agent:a1': { mode: 'always' },
    })
    await userEvent.selectOptions(parts.getByLabelText('send_mail 승인 설정'), 'default')
    expect(onChange.mock.calls[1][0].tools ?? {}).toEqual({})
    expect(parts.getByLabelText('locked_skill 승인 설정')).toBeDisabled()
  })

  it('shows no skill section for an agent without skills or child agents', () => {
    render(<ToolApprovalFields agentId="agent-1" value={null} onValueChange={vi.fn()} />)
    expect(screen.queryByText('스킬과 하위 에이전트')).not.toBeInTheDocument()
  })

  it('offers only the modes the company allows for a tool', () => {
    state.tools = [
      {
        key: 'tool:t1',
        name: 'send_mail',
        level: 'external_mutation',
        locked: false,
        grantable: true,
        allowed_modes: ['always', 'when'],
        cells: [cell('chat', 'ask')],
      },
      {
        key: 'tool:t2',
        name: 'read_mail',
        level: 'read_only',
        locked: false,
        grantable: true,
        allowed_modes: null,
        cells: [cell('chat', 'auto')],
      },
    ]
    const policy = {
      ...POLICY,
      tool_approval: { tools: { 'tool:t2': { mode: 'never' as const } } },
    }
    render(
      <ToolApprovalFields agentId="agent-1" value={policy.tool_approval} onValueChange={vi.fn()} />,
    )

    const limited = within(screen.getByLabelText('send_mail 승인 설정'))
    expect(limited.getByRole('option', { name: '묻지 않기' })).toBeDisabled()
    expect(limited.getByRole('option', { name: '항상 묻기' })).toBeEnabled()
    expect(limited.getByRole('option', { name: '조건부' })).toBeEnabled()
    expect(limited.getByRole('option', { name: '기본(모드를 따름)' })).toBeEnabled()
    expect(screen.getByText('회사가 허용한 단계: 항상 묻기, 조건부')).toBeInTheDocument()
    const free = within(screen.getByLabelText('read_mail 승인 설정'))
    expect(free.getByRole('option', { name: '묻지 않기' })).toBeEnabled()
  })

  it('patches only the approval key with its original revision', async () => {
    const patch = vi
      .spyOn(toolApprovalApi, 'patch')
      .mockRejectedValueOnce(new ApiError(412, 'STALE', 'conflict'))
    render(<ToolApprovalSettings agentId="agent-1" />)
    expect(
      screen.getByText('승인 설정은 따로 저장하며 새 대화부터 적용됩니다.'),
    ).toBeInTheDocument()
    await userEvent.selectOptions(screen.getByLabelText('채팅'), 'auto')
    await userEvent.click(screen.getByRole('button', { name: '승인 설정 저장' }))
    expect(patch).toHaveBeenCalledWith('agent-1', 3, [{ key: 'path:chat', mode: 'auto' }])
    expect(await screen.findByRole('alert')).toHaveTextContent('다른 곳에서')
    expect(screen.getByLabelText('채팅')).toHaveValue('auto')
    patch.mockRestore()
  })
})

describe('ToolApprovalSettings keys', () => {
  const mcp = (key: string, source: string) => ({
    key,
    name: 'search',
    source,
    level: 'external_mutation',
    locked: false,
    grantable: false,
    cells: [],
  })

  it('reads a setting saved by name and moves it to the key on change', async () => {
    state.tools = [
      { key: 'tool:t1', name: 'send_mail', level: 'x', locked: false, grantable: true, cells: [] },
    ]
    const onChange = vi.fn()
    const value = {
      ...POLICY,
      tool_approval: { tools: { send_mail: { mode: 'always' as const } } },
    }
    render(
      <ToolApprovalFields agentId="agent-1" value={value.tool_approval} onValueChange={onChange} />,
    )
    expect(screen.getByLabelText('send_mail 승인 설정')).toHaveValue('always')
    expect(screen.queryByRole('list', { name: '확인이 필요한 설정' })).toBeNull()
    await userEvent.selectOptions(screen.getByLabelText('send_mail 승인 설정'), 'never')
    expect(onChange.mock.calls[0][0].tools).toEqual({ 'tool:t1': { mode: 'never' } })
  })

  it('등록한 이름을 먼저 보여 주고 호출 이름으로 같은 이름의 도구를 구분한다', () => {
    const korean = (key: string, name: string) => ({
      ...mcp(key, ''),
      name,
      label: '일정 조회',
      source: null,
    })
    state.tools = [korean('tool:a', 'http_39634a29'), korean('tool:b', 'http_e86176db')]
    render(<ToolApprovalFields agentId="agent-1" value={null} onValueChange={vi.fn()} />)
    expect(screen.getAllByText('일정 조회')).toHaveLength(2)
    expect(screen.getByText('http_39634a29')).toBeInTheDocument()
    expect(screen.getByLabelText('일정 조회 (http_39634a29) 승인 설정')).toHaveValue('default')
    expect(screen.getByLabelText('일정 조회 (http_e86176db) 승인 설정')).toHaveValue('default')
  })

  it('sets two same-named tools apart and reports what names no single tool', async () => {
    state.tools = [mcp('mcp:a', 'Docs'), mcp('mcp:b', 'Wiki')]
    const onChange = vi.fn()
    const value = {
      ...POLICY,
      tool_approval: {
        tools: {
          'mcp:a': { mode: 'always' as const },
          search: { mode: 'never' as const },
          gone: { mode: 'always' as const },
        },
      },
    }
    render(
      <ToolApprovalFields agentId="agent-1" value={value.tool_approval} onValueChange={onChange} />,
    )
    expect(screen.getByLabelText('search (Docs) 승인 설정')).toHaveValue('always')
    expect(screen.getByLabelText('search (Wiki) 승인 설정')).toHaveValue('default')
    const list = screen.getByRole('list', { name: '확인이 필요한 설정' })
    expect(list).toHaveTextContent('search')
    expect(list).toHaveTextContent('gone')
    await userEvent.selectOptions(screen.getByLabelText('search (Wiki) 승인 설정'), 'always')
    expect(onChange.mock.calls[0][0].tools).toEqual({
      'mcp:a': { mode: 'always' },
      'mcp:b': { mode: 'always' },
      search: { mode: 'never' },
      gone: { mode: 'always' },
    })
    await userEvent.click(screen.getByRole('button', { name: 'gone 설정 지우기' }))
    expect(onChange.mock.calls[1][0].tools).toEqual({
      'mcp:a': { mode: 'always' },
      search: { mode: 'never' },
    })
  })
})

function GrantInChat({ tool }: { tool: string }) {
  return (
    <ChatConversationContext value="conv-1">
      <ToolApprovalAgent value="agent-1">
        <ConversationGrantButton tool={tool} />
      </ToolApprovalAgent>
    </ChatConversationContext>
  )
}

describe('ConversationGrantButton', () => {
  it('does not infer the right to grant tools from an agent in the URL', () => {
    state.grants = []
    state.tools = [
      {
        key: 'tool:t1',
        name: 'send_mail',
        level: 'external_mutation',
        locked: false,
        grantable: true,
        cells: [],
      },
    ]
    render(
      <ChatConversationContext value="conv-1">
        <ConversationGrantButton tool="send_mail" />
      </ChatConversationContext>,
    )
    expect(screen.queryByRole('button')).toBeNull()
  })
  it('shows only for a grantable tool not granted yet', async () => {
    state.grant.mockReset()
    state.tools = [
      {
        key: 'tool:t1',
        name: 'send_mail',
        level: 'external_mutation',
        locked: false,
        grantable: true,
        cells: [],
      },
      {
        key: 'builtin:run_code',
        name: 'run_code',
        level: 'code_execution',
        locked: true,
        grantable: false,
        cells: [],
      },
    ]
    state.grants = []
    const { rerender } = render(<GrantInChat tool="run_code" />)
    expect(screen.queryByRole('button')).toBeNull()
    rerender(<GrantInChat tool="send_mail" />)
    await userEvent.click(screen.getByRole('button', { name: '이 대화 동안 이 도구는 묻지 않기' }))
    expect(state.grant.mock.calls[0][0]).toBe('tool:t1')
    state.grants = [{ id: 'g1', tool_name: 'tool:t1', created_at: '' }]
    rerender(<GrantInChat tool="send_mail" />)
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('hides for a name two tools share', () => {
    const row = (key: string) => ({
      key,
      name: 'search',
      level: 'read_only',
      locked: false,
      grantable: true,
      cells: [],
    })
    state.grants = []
    state.tools = [row('mcp:a'), row('mcp:b')]
    render(<GrantInChat tool="search" />)
    expect(screen.queryByRole('button')).toBeNull()
  })
})
