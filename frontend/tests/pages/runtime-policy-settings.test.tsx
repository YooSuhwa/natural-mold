import { useState } from 'react'
import { render, screen, userEvent, waitFor } from '../test-utils'
import {
  RuntimePolicySettings,
  type RuntimePolicySettingsProps,
} from '@/components/agent/runtime-policy-settings'
import type { MySetting, SettingLayer } from '@/lib/types/feature-settings'
import type { RuntimePolicyV1 } from '@/lib/types/runtime-policy'

const api = vi.hoisted(() => ({ mine: vi.fn() }))

vi.mock('@/lib/api/feature-settings', () => ({ featureSettingsApi: api }))

const DEFAULT_PROPS: RuntimePolicySettingsProps = {
  value: null,
  onValueChange: vi.fn(),
  contextWindow: 128_000,
  surface: 'existing-agent',
}

function ControlledRuntimePolicySettings(
  props: Omit<RuntimePolicySettingsProps, 'value' | 'onValueChange'> & {
    readonly initialValue?: RuntimePolicyV1 | null
  },
) {
  const [value, setValue] = useState<RuntimePolicyV1 | null>(props.initialValue ?? null)

  return <RuntimePolicySettings {...props} value={value} onValueChange={setValue} />
}

/** Keeps the value like the settings draft does and records every change. */
function RecordedRuntimePolicySettings({
  initialValue,
  record,
  ...props
}: Omit<RuntimePolicySettingsProps, 'value' | 'onValueChange'> & {
  readonly initialValue: RuntimePolicyV1
  readonly record: (value: RuntimePolicyV1 | null) => void
}) {
  const [value, setValue] = useState<RuntimePolicyV1 | null>(initialValue)
  return (
    <RuntimePolicySettings
      {...props}
      value={value}
      onValueChange={(next) => {
        record(next)
        setValue(next)
      }}
    />
  )
}

const CUSTOM: RuntimePolicyV1 = {
  version: 1,
  filesystem: { mode: 'artifact_write' },
  todo: { enabled: true },
  summarization: { mode: 'auto' },
}

describe('RuntimePolicySettings', () => {
  beforeEach(() => {
    api.mine.mockResolvedValue({ settings: [] })
  })

  it('creates the exact v1 custom policy from the recommended state', async () => {
    const user = userEvent.setup()
    const onValueChange = vi.fn()

    render(<RuntimePolicySettings {...DEFAULT_PROPS} onValueChange={onValueChange} />)

    for (const toggle of screen.getAllByRole('switch')) {
      expect(toggle).toHaveAttribute('aria-disabled', 'true')
    }

    await user.click(screen.getByRole('button', { name: '직접 설정' }))

    expect(onValueChange).toHaveBeenCalledWith({
      version: 1,
      filesystem: { mode: 'artifact_write' },
      todo: { enabled: true },
      summarization: { mode: 'auto' },
    })
  })

  it('resets a custom policy to the recommended state', async () => {
    const user = userEvent.setup()
    const onValueChange = vi.fn()

    render(
      <RuntimePolicySettings
        {...DEFAULT_PROPS}
        onValueChange={onValueChange}
        value={{
          version: 1,
          filesystem: { mode: 'inspect' },
          todo: { enabled: false },
          summarization: { mode: 'auto' },
        }}
      />,
    )

    await user.click(screen.getByRole('button', { name: '권장 설정 사용' }))

    expect(onValueChange).toHaveBeenCalledWith(null)
  })

  it('keeps an existing custom policy when custom is already selected', async () => {
    const user = userEvent.setup()
    const onValueChange = vi.fn()

    render(
      <RuntimePolicySettings
        {...DEFAULT_PROPS}
        onValueChange={onValueChange}
        value={{
          version: 1,
          filesystem: { mode: 'inspect' },
          todo: { enabled: false },
          summarization: { mode: 'preset', preset: 'balanced_context_v1' },
        }}
      />,
    )

    await user.click(screen.getByRole('button', { name: '직접 설정' }))

    expect(onValueChange).not.toHaveBeenCalled()
  })

  it('updates custom filesystem, todo, and summarization controls', async () => {
    const user = userEvent.setup()

    render(<ControlledRuntimePolicySettings {...DEFAULT_PROPS} />)

    await user.click(screen.getByRole('button', { name: '직접 설정' }))
    await user.click(screen.getByRole('button', { name: '검토만' }))
    await user.click(screen.getByRole('switch', { name: '할 일 목록 사용' }))
    await user.click(screen.getByRole('button', { name: '균형' }))

    expect(screen.getByRole('button', { name: '검토만' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('switch', { name: '할 일 목록 사용' })).toHaveAttribute(
      'aria-checked',
      'false',
    )
    expect(screen.getByRole('button', { name: '균형' })).toHaveAttribute('aria-pressed', 'true')
  })

  it('disconnects and reconnects past conversations without storing the default', async () => {
    const user = userEvent.setup()
    const onValueChange = vi.fn()
    const custom: RuntimePolicyV1 = {
      version: 1,
      filesystem: { mode: 'artifact_write' },
      todo: { enabled: true },
      summarization: { mode: 'auto' },
    }
    const { rerender } = render(
      <RuntimePolicySettings {...DEFAULT_PROPS} value={custom} onValueChange={onValueChange} />,
    )
    const toggle = screen.getByRole('switch', { name: '과거 대화 참조 연결' })
    expect(toggle).toBeChecked()

    await user.click(toggle)
    const disconnected = { ...custom, reference: { past_conversations: false } }
    expect(onValueChange).toHaveBeenLastCalledWith(disconnected)

    rerender(
      <RuntimePolicySettings
        {...DEFAULT_PROPS}
        value={disconnected}
        onValueChange={onValueChange}
      />,
    )
    expect(toggle).not.toBeChecked()
    await user.click(toggle)
    expect(onValueChange).toHaveBeenLastCalledWith(custom)
  })

  it('turns goals off for the agent and back on without storing the default', async () => {
    const user = userEvent.setup()
    const onValueChange = vi.fn()
    const custom: RuntimePolicyV1 = {
      version: 1,
      filesystem: { mode: 'artifact_write' },
      todo: { enabled: true },
      summarization: { mode: 'auto' },
    }
    const { rerender } = render(
      <RuntimePolicySettings {...DEFAULT_PROPS} value={custom} onValueChange={onValueChange} />,
    )
    const toggle = screen.getByRole('switch', { name: '목표 허용' })
    expect(toggle).toBeChecked()

    await user.click(toggle)
    const off = { ...custom, goals: { enabled: false } }
    expect(onValueChange).toHaveBeenLastCalledWith(off)
    rerender(<RuntimePolicySettings {...DEFAULT_PROPS} value={off} onValueChange={onValueChange} />)
    expect(toggle).not.toBeChecked()
    await user.click(toggle)
    expect(onValueChange).toHaveBeenLastCalledWith(custom)
  })

  it('stores requests to other conversations only while connected, next to past conversations', async () => {
    const user = userEvent.setup()
    const record = vi.fn()
    render(
      <RecordedRuntimePolicySettings
        {...DEFAULT_PROPS}
        initialValue={{ ...CUSTOM, reference: { past_conversations: false } }}
        record={record}
      />,
    )
    const toggle = screen.getByRole('switch', { name: '다른 대화에 요청 보내기 연결' })
    expect(toggle).not.toBeChecked()

    await user.click(toggle)
    expect(record).toHaveBeenLastCalledWith({
      ...CUSTOM,
      reference: { past_conversations: false, conversation_messages: true },
    })
    expect(toggle).toBeChecked()

    // Reconnecting past conversations leaves only what differs from the default.
    await user.click(screen.getByRole('switch', { name: '과거 대화 참조 연결' }))
    expect(record).toHaveBeenLastCalledWith({
      ...CUSTOM,
      reference: { conversation_messages: true },
    })

    await user.click(toggle)
    expect(record).toHaveBeenLastCalledWith(CUSTOM)
  })

  it('lets each connected subagent run in the background, and drops the section with the last one', async () => {
    const user = userEvent.setup()
    const record = vi.fn()
    const subAgents = [
      { id: '48cd7b2e-a918-403c-a796-471cd63640d5', name: '조사 담당' },
      { id: '710f2e6b-cb27-4e79-b71f-49deb06471ee', name: '검토 담당' },
    ]
    const [researcher] = subAgents
    render(
      <RecordedRuntimePolicySettings
        {...DEFAULT_PROPS}
        initialValue={CUSTOM}
        record={record}
        subAgents={subAgents}
      />,
    )
    const allow = screen.getByRole('switch', { name: '조사 담당 백그라운드 실행 허용' })
    expect(allow).not.toBeChecked()
    expect(screen.getByRole('switch', { name: '검토 담당 백그라운드 실행 허용' })).not.toBeChecked()
    expect(screen.queryByRole('switch', { name: '조사 담당 결과를 에이전트에게 전달' })).toBeNull()

    await user.click(allow)
    expect(record).toHaveBeenLastCalledWith({
      ...CUSTOM,
      async_subagents: {
        agents: { [researcher.id]: { notify_parent: true, update_strategy: 'enqueue' } },
      },
    })

    const notify = screen.getByRole('switch', { name: '조사 담당 결과를 에이전트에게 전달' })
    expect(notify).toBeChecked()
    await user.click(notify)
    const strategy = screen.getByRole('combobox', { name: '조사 담당 실행 중 후속 지시' })
    expect(strategy).toHaveValue('enqueue')
    await user.selectOptions(strategy, '중단 후 다시 시작')
    expect(record).toHaveBeenLastCalledWith({
      ...CUSTOM,
      async_subagents: {
        agents: { [researcher.id]: { notify_parent: false, update_strategy: 'interrupt' } },
      },
    })

    await user.click(allow)
    expect(record).toHaveBeenLastCalledWith(CUSTOM)
    expect(screen.queryByRole('combobox', { name: '조사 담당 실행 중 후속 지시' })).toBeNull()
  })

  it('says so when no subagent is connected, and keeps the choices locked under the recommended policy', () => {
    const { rerender } = render(<RuntimePolicySettings {...DEFAULT_PROPS} value={CUSTOM} />)
    expect(screen.getByText('연결된 서브에이전트가 없습니다.')).toBeInTheDocument()

    rerender(
      <RuntimePolicySettings
        {...DEFAULT_PROPS}
        value={null}
        subAgents={[{ id: '48cd7b2e-a918-403c-a796-471cd63640d5', name: '조사 담당' }]}
      />,
    )
    expect(screen.queryByText('연결된 서브에이전트가 없습니다.')).toBeNull()
    expect(screen.getByRole('switch', { name: '조사 담당 백그라운드 실행 허용' })).toHaveAttribute(
      'aria-disabled',
      'true',
    )
  })

  it('groups each mutually exclusive runtime choice under its visible purpose', async () => {
    const user = userEvent.setup()

    render(<ControlledRuntimePolicySettings {...DEFAULT_PROPS} />)

    expect(screen.getByRole('group', { name: '실행 동작 설정 방식' })).toContainElement(
      screen.getByRole('button', { name: '권장 설정 사용' }),
    )

    await user.click(screen.getByRole('button', { name: '직접 설정' }))

    expect(screen.getByRole('group', { name: '파일 작업' })).toContainElement(
      screen.getByRole('button', { name: '검토만' }),
    )
    expect(screen.getByRole('group', { name: '긴 대화 정리' })).toContainElement(
      screen.getByRole('button', { name: '자동' }),
    )
  })

  it('disables balanced summarization without a positive context window', async () => {
    const user = userEvent.setup()

    render(<ControlledRuntimePolicySettings {...DEFAULT_PROPS} contextWindow={null} />)

    await user.click(screen.getByRole('button', { name: '직접 설정' }))

    expect(screen.getByRole('button', { name: '균형' })).toBeDisabled()
    expect(
      screen.getByText('선택한 모델의 컨텍스트 길이 정보가 있어야 균형 모드를 사용할 수 있어요.'),
    ).toBeInTheDocument()
  })

  it('warns about an already invalid balanced policy without replacing it', () => {
    const onValueChange = vi.fn()

    render(
      <RuntimePolicySettings
        {...DEFAULT_PROPS}
        contextWindow={0}
        onValueChange={onValueChange}
        value={{
          version: 1,
          filesystem: { mode: 'artifact_write' },
          todo: { enabled: true },
          summarization: { mode: 'preset', preset: 'balanced_context_v1' },
        }}
      />,
    )

    expect(screen.getByRole('button', { name: '균형' })).toBeDisabled()
    expect(
      screen.getByText(
        '현재 선택은 이 모델에서 사용할 수 없습니다. 모델을 바꾸거나 자동으로 전환하세요.',
      ),
    ).toBeInTheDocument()
    expect(onValueChange).not.toHaveBeenCalled()
  })

  it('uses a closed advanced presentation only for manual creation', async () => {
    const user = userEvent.setup()

    render(<RuntimePolicySettings {...DEFAULT_PROPS} surface="new-agent" collapsible />)

    expect(screen.getByRole('button', { name: '직접 설정' })).not.toBeVisible()
    await user.click(screen.getByText('실행 동작 고급 설정'))
    expect(screen.getByRole('button', { name: '직접 설정' })).toBeInTheDocument()
    expect(screen.getByText('새 대화부터 설정이 적용됩니다.')).toBeInTheDocument()
  })

  it('labels the source without exposing internal runtime provenance', () => {
    render(<RuntimePolicySettings {...DEFAULT_PROPS} />)

    expect(screen.getByText('권장 설정')).toBeInTheDocument()
    expect(
      screen.getByText(
        '이미 실행된 대화에는 영향을 주지 않습니다. 아직 실행하지 않은 대화와 새 대화에는 변경된 설정이 적용됩니다.',
      ),
    ).toBeInTheDocument()
    expect(screen.queryByText(/legacy_compat|stored/i)).not.toBeInTheDocument()
  })
})

const RESEARCHER = { id: '48cd7b2e-a918-403c-a796-471cd63640d5', name: '조사 담당' }
/** Everything the agent can save that depends on a feature, set away from its default. */
const SAVED: RuntimePolicyV1 = {
  ...CUSTOM,
  reference: { past_conversations: false, conversation_messages: true },
  async_subagents: {
    agents: { [RESEARCHER.id]: { notify_parent: false, update_strategy: 'interrupt' } },
  },
}

/** A feature as it applies to me in this organization: on, or off because of `blockedBy`. */
function mySetting(key: string, blockedBy: SettingLayer | null): MySetting {
  return {
    key,
    value: blockedBy === null,
    source: blockedBy ?? 'default',
    blocked_by: blockedBy,
    reason:
      blockedBy === null ? null : blockedBy === 'operator' ? 'operator_stop' : `${blockedBy}_off`,
    choices: [false, true],
    editable: key === 'chat.past_conversations',
  }
}

function mySettings(blockedBy: SettingLayer | null) {
  return {
    settings: [
      mySetting('chat.past_conversations', blockedBy),
      mySetting('chat.conversation_messages', blockedBy),
      mySetting('agents.async_subagents', blockedBy),
    ],
  }
}

function featureControls() {
  return {
    past: screen.getByRole('switch', { name: '과거 대화 참조 연결' }),
    messages: screen.getByRole('switch', { name: '다른 대화에 요청 보내기 연결' }),
    allow: screen.getByRole('switch', { name: '조사 담당 백그라운드 실행 허용' }),
    notify: screen.getByRole('switch', { name: '조사 담당 결과를 에이전트에게 전달' }),
    strategy: screen.getByRole('combobox', { name: '조사 담당 실행 중 후속 지시' }),
  }
}

describe('RuntimePolicySettings with features the organization has off', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('locks each toggle, keeps the saved value shown and says where the feature is turned on', async () => {
    api.mine.mockResolvedValue(mySettings('organization'))
    const onValueChange = vi.fn()
    render(
      <RuntimePolicySettings
        {...DEFAULT_PROPS}
        value={SAVED}
        onValueChange={onValueChange}
        subAgents={[RESEARCHER]}
      />,
    )

    const { past, messages, allow, notify, strategy } = featureControls()
    const reason = (feature: string) =>
      `조직 설정 → 기능에서 ‘${feature}’ 기능을 먼저 켜야 합니다. 조직 관리자에게 요청해 주세요.`
    await waitFor(() => expect(past).toHaveAccessibleDescription(reason('과거 대화 참조')))
    expect(messages).toHaveAccessibleDescription(reason('다른 대화에 요청 보내기'))
    for (const control of [allow, notify, strategy]) {
      expect(control).toHaveAccessibleDescription(reason('백그라운드 서브에이전트'))
    }
    for (const toggle of [past, messages, allow, notify]) {
      expect(toggle).toHaveAttribute('aria-disabled', 'true')
    }
    expect(strategy).toBeDisabled()
    // What the agent saved is still what the screen shows.
    expect(past).not.toBeChecked()
    expect(messages).toBeChecked()
    expect(allow).toBeChecked()
    expect(notify).not.toBeChecked()
    expect(strategy).toHaveValue('interrupt')

    const user = userEvent.setup()
    for (const toggle of [past, messages, allow, notify]) await user.click(toggle)
    // The draft is never touched, so saving the agent keeps every value.
    expect(onValueChange).not.toHaveBeenCalled()
    // The settings that do not depend on a feature still work.
    await user.click(screen.getByRole('switch', { name: '할 일 목록 사용' }))
    expect(onValueChange).toHaveBeenCalledExactlyOnceWith({ ...SAVED, todo: { enabled: false } })
  })

  it.each([
    [
      'company',
      '회사 정책 → 기능에서 ‘백그라운드 서브에이전트’ 기능을 먼저 켜야 합니다. 회사 관리자에게 요청해 주세요.',
    ],
    [
      'operator',
      '설치 운영자가 ‘백그라운드 서브에이전트’ 기능을 일시 중지했습니다. 운영자에게 문의해 주세요.',
    ],
  ] as const)('names the %s that has background subagents off', async (blockedBy, reason) => {
    api.mine.mockResolvedValue(mySettings(blockedBy))
    render(<RuntimePolicySettings {...DEFAULT_PROPS} value={SAVED} subAgents={[RESEARCHER]} />)

    const { allow } = featureControls()
    await waitFor(() => expect(allow).toHaveAccessibleDescription(reason))
    expect(allow).toHaveAttribute('aria-disabled', 'true')
    expect(allow).toBeChecked()
  })

  it('works as before, with no reason, for the features that are on', async () => {
    // Past conversations is off so the test can tell when the settings have arrived.
    api.mine.mockResolvedValue({
      settings: [
        mySetting('chat.past_conversations', 'organization'),
        mySetting('chat.conversation_messages', null),
        mySetting('agents.async_subagents', null),
      ],
    })
    const onValueChange = vi.fn()
    render(
      <RuntimePolicySettings
        {...DEFAULT_PROPS}
        value={SAVED}
        onValueChange={onValueChange}
        subAgents={[RESEARCHER]}
      />,
    )

    const { past, messages, allow, notify, strategy } = featureControls()
    await waitFor(() => expect(past).toHaveAttribute('aria-disabled', 'true'))
    for (const control of [messages, allow, notify, strategy]) {
      expect(control).not.toHaveAccessibleDescription()
    }
    for (const toggle of [messages, allow, notify]) {
      expect(toggle).not.toHaveAttribute('aria-disabled', 'true')
    }
    expect(strategy).toBeEnabled()

    await userEvent.click(messages)
    expect(onValueChange).toHaveBeenLastCalledWith({
      ...SAVED,
      reference: { past_conversations: false },
    })
    await userEvent.click(notify)
    expect(onValueChange).toHaveBeenLastCalledWith({
      ...SAVED,
      async_subagents: {
        agents: { [RESEARCHER.id]: { notify_parent: true, update_strategy: 'interrupt' } },
      },
    })
  })

  it('leaves past conversations to the agent when only I turned it off for myself', async () => {
    api.mine.mockResolvedValue({
      settings: [
        mySetting('chat.past_conversations', 'user'),
        mySetting('chat.conversation_messages', 'organization'),
      ],
    })
    const onValueChange = vi.fn()
    render(<RuntimePolicySettings {...DEFAULT_PROPS} value={SAVED} onValueChange={onValueChange} />)

    const past = screen.getByRole('switch', { name: '과거 대화 참조 연결' })
    await waitFor(() =>
      expect(screen.getByRole('switch', { name: '다른 대화에 요청 보내기 연결' })).toHaveAttribute(
        'aria-disabled',
        'true',
      ),
    )
    expect(past).not.toHaveAttribute('aria-disabled', 'true')
    expect(past).not.toHaveAccessibleDescription()
    await userEvent.click(past)
    expect(onValueChange).toHaveBeenCalledExactlyOnceWith({
      ...SAVED,
      reference: { conversation_messages: true },
    })
  })
})
