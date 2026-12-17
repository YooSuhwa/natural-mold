import { useRef } from 'react'
import { http, HttpResponse } from 'msw'
import { afterEach, it, expect, vi } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import { server } from '../../../../tests/setup'
import { ChatConversationContext } from '../conversation-context'
import { MessageOrigin } from '../message-origin'
import { useOriginalMessage } from '../use-original-message'

const { push } = vi.hoisted(() => ({ push: vi.fn() }))
vi.mock('next/navigation', () => ({ useRouter: () => ({ push }) }))
const id = 'fd16797a-e2bf-4aff-80dd-8b086c7c511f'
const route = '/agents/agent/conversations/child#message=' + id
afterEach(() => {
  history.replaceState(null, '', '/')
  push.mockClear()
})
it.each([false, true])('rechecks the source at click time, revoked=%s', async (revoked) => {
  let clicked = false
  server.use(
    http.get('http://localhost:8001/api/conversations/root/message-origins', () =>
      HttpResponse.json(
        clicked && revoked
          ? {}
          : {
              key: {
                source: 'subagent_result',
                agent_id: 'agent',
                conversation_id: 'child',
                message_id: id,
                title: '연구 기록',
              },
            },
      ),
    ),
  )
  const user = userEvent.setup()
  render(
    <ChatConversationContext value="root">
      <MessageOrigin owner="u" ids={['key']} />
    </ChatConversationContext>,
  )
  const action = await screen.findByRole('button', { name: /연구 기록/ })
  clicked = true
  await user.click(action)
  if (revoked) {
    await waitFor(() => expect(screen.queryByText(/연구 기록/)).toBeNull())
    expect(push).not.toHaveBeenCalled()
  } else {
    await waitFor(() => expect(push).toHaveBeenCalledWith(route))
  }
})

function Thread({ load }: { load: () => Promise<boolean> }) {
  const ref = useRef<HTMLDivElement>(null)
  useOriginalMessage(ref, 'child', load)
  return <div ref={ref} data-testid="viewport" />
}
it.each([true, false])(
  'focuses the previous page only on the requested conversation, moved=%s',
  async (moved) => {
    history.replaceState(null, '', route)
    const load = vi.fn(async (): Promise<boolean> => {
      if (moved) history.replaceState(null, '', '/agents/agent/conversations/different')
      const row = document.createElement('div')
      row.dataset.moldyWireMessageId = id
      row.dataset.moldyMessageRole = 'user'
      row.textContent = '이전 위임'
      row.scrollIntoView = vi.fn()
      screen.getByTestId('viewport').appendChild(row)
      return load.mock.calls.length === 1
    })
    render(<Thread load={load} />)
    const found = await screen.findByText('이전 위임')
    if (moved) {
      await new Promise((resolve) => requestAnimationFrame(resolve))
      expect(found).not.toHaveFocus()
    } else {
      await waitFor(() => expect(found).toHaveFocus())
    }
    expect(load).toHaveBeenCalledTimes(1)
  },
)
