import type { ComponentProps } from 'react'
import { useContext } from 'react'
import type { AgUiRuntimeSection } from '@/components/chat/ag-ui-runtime-section'
import { WorkflowEditorReviewContext } from '@/components/chat/tool-ui/workflow-editor-proposal'
import { AiEditPanel } from '@/features/workflows/components/ai-edit-panel'
import type { WorkflowAssistResponse } from '@/lib/types/workflow'
import { render, screen, userEvent, waitFor } from '../../test-utils'

const state = vi.hoisted(() => ({
  binding: vi.fn(),
  getProposal: vi.fn(),
}))

vi.mock('@/lib/auth/session', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/auth/session')>()),
  useSession: () => ({ data: { id: 'user-1' } }),
}))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: { id: 'org-1' } }),
}))
vi.mock('@/lib/hooks/use-workflows', () => ({
  useWorkflowEditorBinding: (...args: unknown[]) => state.binding(...args),
  useWorkflowEditProposal: () => ({ isPending: false, mutateAsync: state.getProposal }),
}))
vi.mock('@/components/chat/ag-ui-runtime-section', () => ({
  AgUiRuntimeSection: ({
    conversationId,
    workflowDraftRevision,
    sendDisabled,
  }: ComponentProps<typeof AgUiRuntimeSection>) => {
    const review = useContext(WorkflowEditorReviewContext)
    return (
      <div
        data-testid="workflow-chat"
        data-conversation={conversationId}
        data-revision={workflowDraftRevision}
      >
        <button type="button" disabled={sendDisabled}>
          Send
        </button>
        <button type="button" onClick={() => review?.review('proposal-1', 4)}>
          Review
        </button>
      </div>
    )
  },
}))

const proposal = {
  kind: 'proposal',
  message: '조사 흐름을 만듭니다.',
  plan: ['조사 단계 추가'],
  definition: { schema_version: 'moldy.workflow.v1', inputs: [], nodes: [], edges: [] },
  issues: [],
  base_revision: 4,
  proposal_id: 'proposal-1',
} satisfies WorkflowAssistResponse & { proposal_id: string }

const defaults: ComponentProps<typeof AiEditPanel> = {
  workflowId: 'wf-1',
  revision: 4,
  authorized: true,
  canSend: true,
  proposal: null,
  onProposal: vi.fn(),
  onReview: vi.fn(),
}

describe('AiEditPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    state.binding.mockReturnValue({
      data: { conversation_id: 'workflow-chat-1', runtime_agent_id: 'runtime-1' },
    })
  })

  it('uses the scoped conversation and saved draft revision', () => {
    render(<AiEditPanel {...defaults} />)
    expect(state.binding).toHaveBeenCalledWith('wf-1', 'org-1', 'user-1', true)
    expect(screen.getByTestId('workflow-chat')).toHaveAttribute(
      'data-conversation',
      'workflow-chat-1',
    )
    expect(screen.getByTestId('workflow-chat')).toHaveAttribute('data-revision', '4')
    expect(state.getProposal).not.toHaveBeenCalled()
    expect(defaults.onProposal).not.toHaveBeenCalled()
  })

  it('fetches the saved proposal only when the user opens the review', async () => {
    state.getProposal.mockResolvedValue({ proposal, draftRevision: 4 })
    render(<AiEditPanel {...defaults} />)
    await userEvent.click(screen.getByRole('button', { name: 'Review' }))
    expect(state.getProposal).toHaveBeenCalledExactlyOnceWith('proposal-1')
    await waitFor(() => expect(defaults.onProposal).toHaveBeenCalledExactlyOnceWith(proposal))
    expect(defaults.onReview).toHaveBeenCalledOnce()
  })

  it('keeps an outdated proposal out of the editor', async () => {
    state.getProposal.mockResolvedValue({ proposal, draftRevision: 5 })
    render(<AiEditPanel {...defaults} />)
    await userEvent.click(screen.getByRole('button', { name: 'Review' }))
    expect(state.getProposal).toHaveBeenCalledOnce()
    expect(defaults.onProposal).not.toHaveBeenCalled()
    expect(defaults.onReview).not.toHaveBeenCalled()
  })

  it('holds new requests while a draft is unsaved or a proposal is open', () => {
    const view = render(<AiEditPanel {...defaults} canSend={false} />)
    expect(screen.getByText('저장이 끝나면 보낼 수 있어요.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled()
    view.rerender(<AiEditPanel {...defaults} proposal={{ response: proposal, reviewing: true }} />)
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled()
  })
})
