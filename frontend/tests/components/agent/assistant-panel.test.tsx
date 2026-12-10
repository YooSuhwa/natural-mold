import type { ChatModelAdapter } from '@assistant-ui/react'
import type { ComponentProps } from 'react'
import { render, screen } from '../../test-utils'
import { AssistantPanel } from '@/components/agent/assistant-panel'
import type { AssistantAgUiRuntime } from '@/components/chat/presets/assistant-chat'

const mocks = vi.hoisted(() => ({
  localRuntime: vi.fn<(adapter: ChatModelAdapter) => void>(),
  boundRuntime: vi.fn<(props: ComponentProps<typeof AssistantAgUiRuntime>) => void>(),
}))

vi.mock('@assistant-ui/react', async (importOriginal) => ({
  ...await importOriginal<typeof import('@assistant-ui/react')>(),
  useAui: () => ({ optional: { composer: undefined } }),
  useLocalRuntime: (adapter: ChatModelAdapter) => {
    mocks.localRuntime(adapter)
    return { kind: 'local' }
  },
}))
vi.mock('@/components/chat/moldy-chat-view', () => ({
  MoldyChatView: ({ threadProps }: { threadProps: { emptyContent: React.ReactNode } }) => (
    <div>{threadProps.emptyContent}</div>
  ),
}))
vi.mock('@/components/chat/presets/assistant-chat', () => ({
  AssistantAgUiRuntime: (props: ComponentProps<typeof AssistantAgUiRuntime>) => {
    mocks.boundRuntime(props)
    return <div>{props.agentName}</div>
  },
}))

describe('AssistantPanel', () => {
  beforeEach(() => vi.clearAllMocks())

  it('binds the target agent and its global Assistant panel to AG-UI', () => {
    render(<AssistantPanel agentId="agent-1" agentName="Test Agent" panel="global" />)
    expect(screen.getByText('Test Agent')).toBeInTheDocument()
    expect(mocks.boundRuntime.mock.lastCall?.[0]).toMatchObject({
      agentId: 'agent-1',
      agentName: 'Test Agent',
      panel: 'global',
      active: true,
    })
    expect(mocks.localRuntime).not.toHaveBeenCalled()
  })

  it('keeps the creation welcome after a new agent has a bound assistant', () => {
    render(<AssistantPanel agentId="agent-1" agentName="Test Agent" createMode />)
    expect(mocks.boundRuntime.mock.lastCall?.[0]).toMatchObject({ agentId: 'agent-1', createMode: true })
    expect(mocks.localRuntime).not.toHaveBeenCalled()
  })

  it('uses the local composer to hand off a manual draft before an agent exists', () => {
    const submit = vi.fn()
    render(<AssistantPanel agentId="" agentName="" createMode onCreateModeFirstMessage={submit} />)
    expect(mocks.localRuntime).toHaveBeenCalled()
    expect(mocks.boundRuntime).not.toHaveBeenCalled()
    expect(submit).not.toHaveBeenCalled()
  })
})
