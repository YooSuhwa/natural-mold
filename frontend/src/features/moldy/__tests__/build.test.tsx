import { it, expect, vi, afterEach } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import * as client from '@/lib/api/client'
import { BuildSheet, type Build } from '../build'
vi.mock('@/components/chat/moldy-chat', () => ({
  MoldyChat: ({ sessionId, onCompleted }: { sessionId: string; onCompleted: () => void }) => (
    <button onClick={onCompleted}>{sessionId}</button>
  ),
}))
afterEach(() => {
  vi.restoreAllMocks()
})
const main = {
  main_conversation_id: crypto.randomUUID(),
  main_generation: 1,
  context_revision: 1,
  checkpoint_id: null,
}
const execution = crypto.randomUUID()
const source = crypto.randomUUID()
const build: Build = {
  work_id: crypto.randomUUID(),
  session_id: crypto.randomUUID(),
  status: 'building',
  agent_id: null,
}
it('only starts after confirmation, sends a scoped reference and restores a lost response', async () => {
  const user = userEvent.setup()
  const api = vi.spyOn(client, 'apiFetch').mockRejectedValue(new Error('response lost'))
  const refresh = vi.fn().mockResolvedValue(undefined)
  const props = { main, execution, source, refresh, builder: null }
  const tree = render(<BuildSheet {...props} />)
  await user.click(screen.getByRole('button', { name: '/에이전트 만들기' }))
  expect(api).not.toHaveBeenCalled()
  await user.click(await screen.findByRole('button', { name: '마지막 요청으로 초안 만들기' }))
  await waitFor(() => expect(api).toHaveBeenCalledTimes(1))
  expect(api.mock.calls[0][0]).toBe('/api/moldy/builds')
  expect(JSON.parse(String(api.mock.calls[0][1]?.body))).toEqual({
    operation: 'agent.draft',
    request_id: expect.any(String),
    conversation_id: execution,
    main,
    typed_args: { instruction_ref: source },
  })
  tree.rerender(<BuildSheet {...props} builder={build} source={null} />)
  expect(screen.queryByText(build.session_id)).toBeNull()
  await user.click(await screen.findByRole('button', { name: '이어서 검토하기' }))
  await user.click(await screen.findByRole('button', { name: build.session_id }))
  expect(refresh).toHaveBeenCalledTimes(3)
  const agent = crypto.randomUUID()
  tree.rerender(
    <BuildSheet
      {...props}
      builder={{ ...build, status: 'completed', agent_id: agent }}
      source={null}
    />,
  )
  expect(await screen.findByRole('link', { name: '만든 에이전트 보기' })).toHaveAttribute(
    'href',
    '/agents/' + agent,
  )
  expect(screen.queryByText(build.session_id)).toBeNull()
  expect(api).toHaveBeenCalledTimes(1)
})
