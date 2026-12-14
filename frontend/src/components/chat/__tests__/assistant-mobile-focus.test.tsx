import { act, render } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { AssistantAgUiRuntime } from '../presets/assistant-chat'

const history = vi.hoisted(() => ({ ready: false }))
vi.mock('next-intl', () => ({ useTranslations: () => (key: string) => key }))
vi.mock('@/hooks/use-mobile', () => ({ useIsMobile: () => true }))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'user' } }) }))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: { id: 'org' } }),
}))
vi.mock('@/lib/org-scope/org-scope-signal', () => ({
  currentOrgScope: () => ({ generation: 1 }),
  isOrgScopeCurrent: () => true,
}))
vi.mock('@tanstack/react-query', () => ({ useQueryClient: () => ({}) }))
vi.mock('@/lib/hooks/use-private-chat', () => ({
  useAssistantChatBinding: () => ({ data: { conversation_id: 'chat', runtime_agent_id: 'agent' } }),
}))
vi.mock('@/lib/ag-ui/use-chat-history-display', () => ({
  useChatHistoryDisplay: () => ({ display: history.ready ? { messages: [] } : undefined }),
}))
vi.mock('../ag-ui-runtime-section', () => ({
  AgUiRuntimeSection: () => <textarea aria-label="Message" data-moldy-composer-input="true" />,
}))

afterEach(() => {
  history.ready = false
  vi.useRealTimers()
})

it('focuses the mobile composer before history arrives and respects subsequent keyboard navigation', () => {
  vi.useFakeTimers()
  const panel = () => (
    <div role="dialog">
      <button type="button">Close</button>
      <AssistantAgUiRuntime agentId="agent" panel="global" />
    </div>
  )
  const view = render(panel())
  const close = view.getByRole('button', { name: 'Close' })
  close.focus()
  act(() => vi.advanceTimersToNextFrame())
  expect(view.getByRole('textbox', { name: 'Message' })).toHaveFocus()
  close.focus()
  history.ready = true
  view.rerender(panel())
  act(() => vi.advanceTimersToNextFrame())
  expect(close).toHaveFocus()
})
