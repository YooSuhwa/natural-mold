import { afterEach, it, expect, vi } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import * as client from '@/lib/api/client'
import { ProposedAction } from '../proposal'

const props = {
  owner: 'owner',
  orgId: 'org',
  execution: 'successor',
  refresh: vi.fn().mockResolvedValue(undefined),
  main: {
    main_conversation_id: 'main',
    main_generation: 1,
    context_revision: 2,
    checkpoint_id: null,
  },
}
const ref = { request_id: 'suggestion', source: 'original' }
afterEach(() => {
  vi.restoreAllMocks()
  vi.clearAllMocks()
})

it('never starts research without a user click and replays a lost response against its original source', async () => {
  const user = userEvent.setup()
  const api = vi
    .spyOn(client, 'apiFetch')
    .mockRejectedValueOnce(new Error('response lost'))
    .mockResolvedValue({})
  render(<ProposedAction {...props} proposal={{ ...ref, kind: 'self' }} />)
  expect(api).not.toHaveBeenCalled()
  const start = screen.getByRole('button', { name: '조사 시작하기' })
  await user.click(start)
  expect(await screen.findByText(/접수 여부/)).toBeVisible()
  await user.click(start)
  expect(await screen.findByText(/조사를 접수/)).toBeVisible()
  expect(api.mock.calls.map(([path, init]) => [path, JSON.parse(String(init?.body))])).toEqual(
    Array(2).fill([
      '/api/moldy/work',
      {
        main: props.main,
        conversation_id: 'successor',
        operation: 'task.start',
        request_id: 'suggestion',
        typed_args: { format: 'text', instruction_ref: 'original' },
      },
    ]),
  )
})
it('requires an inspected delegation preview and an explicit second action', async () => {
  const user = userEvent.setup()
  const api = vi
    .spyOn(client, 'apiFetch')
    .mockResolvedValueOnce({
      name: '한별',
      target_id: 'researcher',
      action: 'delegate',
      instruction: '공개 자료 요약',
      confirmation_id: 'receipt',
    })
    .mockResolvedValueOnce({})
  render(
    <ProposedAction
      {...props}
      proposal={{ ...ref, kind: 'delegate', target_id: 'researcher', name: '한별' }}
    />,
  )
  expect(api).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '조사를 맡길 수 있는지 확인' }))
  expect(await screen.findByText('공개 자료 요약')).toBeVisible()
  expect(api).toHaveBeenCalledTimes(1)
  await user.click(screen.getByRole('button', { name: '이 내용으로 조사 맡기기' }))
  await waitFor(() => expect(api).toHaveBeenCalledTimes(2))
  const [preview, accepted] = api.mock.calls.map(([, opts]) => JSON.parse(String(opts?.body)))
  expect(preview).toMatchObject({
    operation: 'review',
    target_id: 'researcher',
    request_id: 'suggestion',
    instruction_ref: 'original',
  })
  expect(accepted).toMatchObject({
    main: props.main,
    request_id: 'suggestion',
    typed_args: {
      instruction_ref: 'original',
      delegation: { target_id: 'researcher', confirmation_id: 'receipt' },
    },
  })
})
it('explains unsupported monitoring without a schedule or retry control', () => {
  const api = vi.spyOn(client, 'apiFetch')
  render(<ProposedAction {...props} proposal={{ ...ref, kind: 'monitor' }} />)
  expect(screen.getByRole('status')).toHaveTextContent(/지원하지 않아요/)
  expect(screen.queryByRole('button')).toBeNull()
  expect(api).not.toHaveBeenCalled()
})
