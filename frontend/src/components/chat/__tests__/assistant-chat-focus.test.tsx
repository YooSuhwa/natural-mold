import { expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '../../../../tests/test-utils'
import { AssistantAgUiRuntime } from '../presets/assistant-chat'

vi.mock('@/hooks/use-mobile', () => ({ useIsMobile: () => true }))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'user' } }) }))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: { id: 'org' } }),
}))
vi.mock('@/lib/hooks/use-private-chat', () => ({
  useAssistantChatBinding: () => ({ data: { conversation_id: 'conversation' } }),
}))
vi.mock('@/lib/ag-ui/use-chat-history-display', () => ({
  useChatHistoryDisplay: () => ({ display: { messages: [] } }),
}))
vi.mock('@/components/chat/ag-ui-runtime-section', () => ({
  AgUiRuntimeSection: () => (
    <textarea aria-label="메시지 입력" data-moldy-composer-input="true" disabled />
  ),
}))

it('focuses a mobile Assistant composer that becomes editable after the history frame', async () => {
  render(<AssistantAgUiRuntime agentId="agent" panel="global" />)
  const input = screen.getByRole('textbox')
  await new Promise(requestAnimationFrame)
  expect(input).not.toHaveFocus()
  input.removeAttribute('disabled')
  await waitFor(() => expect(input).toHaveFocus())
})

it('respects keyboard navigation while the composer is loading', async () => {
  render(
    <div role="dialog">
      <button>닫기</button>
      <AssistantAgUiRuntime agentId="agent" panel="global" />
    </div>,
  )
  const close = screen.getByRole('button')
  close.focus()
  await new Promise(requestAnimationFrame)
  close.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true }))
  screen.getByRole('textbox').removeAttribute('disabled')
  await new Promise(requestAnimationFrame)
  expect(close).toHaveFocus()
})

it('leaves focus alone if the Assistant closes while input is disabled', async () => {
  const { rerender } = render(<AssistantAgUiRuntime agentId="agent" panel="global" />)
  const input = screen.getByRole('textbox')
  await new Promise(requestAnimationFrame)
  rerender(<AssistantAgUiRuntime agentId="agent" panel="global" active={false} />)
  input.removeAttribute('disabled')
  await new Promise(requestAnimationFrame)
  expect(input).not.toHaveFocus()
})
