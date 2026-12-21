import { it, expect, vi, afterEach } from 'vitest'
import { render, screen, userEvent } from '../../../../tests/test-utils'
import * as client from '@/lib/api/client'
import { Delegation } from '../delegation'

const props = {
  main: {
    main_conversation_id: 'main',
    main_generation: 2,
    context_revision: 1,
    checkpoint_id: null,
  },
  execution: 'run-chat',
  source: 'turn',
  target: 'agent',
  refresh: vi.fn().mockResolvedValue(undefined),
}
const proposal = { target_id: 'agent', name: '조사 담당', confirmation_id: 'card' }
afterEach(() => {
  vi.restoreAllMocks()
})
it('links only after confirmation and waits for a new turn', async () => {
  const user = userEvent.setup()
  const api = vi
    .spyOn(client, 'apiFetch')
    .mockResolvedValueOnce({ ...proposal, action: 'link' })
    .mockResolvedValueOnce({ ...proposal, action: 'next_turn' })
  render(<Delegation {...props} />)
  expect(api).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '조사를 맡길 수 있는지 확인' }))
  expect(await screen.findByText(/지금은 메시지를 보내지/)).toBeVisible()
  expect(api).toHaveBeenCalledTimes(1)
  await user.click(screen.getByRole('button', { name: '담당자 연결' }))
  expect(await screen.findByText(/연결했어요/)).toBeVisible()
  expect(api.mock.calls.map(([path]) => path)).toEqual([
    '/api/moldy/delegations',
    '/api/moldy/delegations',
  ])
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toMatchObject({
    operation: 'link',
    target_id: 'agent',
    confirmation_id: 'card',
    instruction_ref: 'turn',
    main: props.main,
  })
  expect(screen.queryByRole('button', { name: '이 내용으로 조사 맡기기' })).toBeNull()
})
it('shows inspected text and retries a lost response using only the same references', async () => {
  const user = userEvent.setup()
  const api = vi
    .spyOn(client, 'apiFetch')
    .mockResolvedValueOnce({ ...proposal, action: 'delegate', instruction: '검사한 문구' })
    .mockRejectedValueOnce(new Error('lost'))
    .mockResolvedValueOnce({})
  render(<Delegation {...props} />)
  await user.click(screen.getByRole('button', { name: '조사를 맡길 수 있는지 확인' }))
  expect(await screen.findByText('검사한 문구')).toBeVisible()
  const start = screen.getByRole('button', { name: '이 내용으로 조사 맡기기' })
  await user.click(start)
  expect(await screen.findByRole('alert')).toHaveTextContent('접수 여부')
  await user.click(start)
  expect(await screen.findByText(/조사를 접수했어요/)).toBeVisible()
  expect(api.mock.calls[1][0]).toBe('/api/moldy/work')
  expect(api.mock.calls[1][1]?.body).toEqual(api.mock.calls[2][1]?.body)
  expect(JSON.parse(String(api.mock.calls[1][1]?.body))).toEqual({
    main: props.main,
    conversation_id: props.execution,
    request_id: expect.any(String),
    operation: 'task.start',
    typed_args: {
      format: 'text',
      instruction_ref: 'turn',
      delegation: { target_id: 'agent', confirmation_id: 'card' },
    },
  })
  expect(screen.queryByText('검사한 문구')).toBeNull()
})
it('lets the user inspect the full recipient before sharing and submits only the reviewed id', async () => {
  const user = userEvent.setup()
  const target = 'ab3290fd-6dde-45fa-967f-65b8116bca11'
  const api = vi
    .spyOn(client, 'apiFetch')
    .mockResolvedValueOnce({
      ...proposal,
      target_id: target,
      action: 'delegate',
      instruction: '조사할 문구',
    })
    .mockResolvedValueOnce({ work_id: 'assigned' })
  render(<Delegation {...props} target={target} />)
  await user.click(screen.getByRole('button', { name: '조사를 맡길 수 있는지 확인' }))
  expect(await screen.findByText('담당자 조사 담당 · ab3290fd')).toBeVisible()
  const recipient = screen.getByRole('button', { name: /담당자 조사 담당 · ab3290fd 전체 ID/ })
  expect(recipient).toHaveAttribute('aria-expanded', 'false')
  expect(screen.getByText(target)).not.toBeVisible()
  await user.click(recipient)
  expect(recipient).toHaveAttribute('aria-expanded', 'true')
  expect(screen.getByText(target)).toBeVisible()
  expect(api).toHaveBeenCalledTimes(1)
  await user.keyboard('{Enter}')
  expect(screen.getByText(target)).not.toBeVisible()
  await user.click(screen.getByRole('button', { name: '이 내용으로 조사 맡기기' }))
  expect(await screen.findByText(/조사를 접수했어요/)).toBeVisible()
  expect(api).toHaveBeenCalledTimes(2)
  expect(JSON.parse(String(api.mock.calls[1][1]?.body)).typed_args.delegation).toEqual({
    target_id: target,
    confirmation_id: 'card',
  })
})
it('never submits a job for a declined proposal', async () => {
  const user = userEvent.setup()
  const api = vi
    .spyOn(client, 'apiFetch')
    .mockResolvedValueOnce({ ...proposal, action: 'delegate', instruction: '취소할 조사' })
    .mockResolvedValueOnce({ ...proposal, action: 'rejected' })
  render(<Delegation {...props} />)
  await user.click(screen.getByRole('button', { name: '조사를 맡길 수 있는지 확인' }))
  await user.click(await screen.findByRole('button', { name: '진행하지 않기' }))
  expect(await screen.findByText('요청을 취소했어요.')).toBeVisible()
  expect(api.mock.calls[1][0]).toBe('/api/moldy/delegations')
  expect(JSON.parse(String(api.mock.calls[1][1]?.body)).operation).toBe('reject')
  expect(screen.queryByText('취소할 조사')).toBeNull()
})

it.each([
  [409, 'MOLDY_RESEARCH_RUNTIME', /직접 설정/, true],
  [409, 'MOLDY_RESEARCH_MEMORY', /저장 안 함/, true],
  [403, 'ACCESS_READ_ONLY', /기본 액세스에서 조사할 내용을 새로/, false],
  [404, 'MOLDY_DELEGATION_UNAVAILABLE', /지금은 이 담당자에게/, false],
] as const)(
  'identifies %s %s without changing settings or sending the task',
  async (status, code, message, settings) => {
    const user = userEvent.setup()
    const api = vi
      .spyOn(client, 'apiFetch')
      .mockRejectedValueOnce(new client.ApiError(status, code, ''))
    render(<Delegation {...props} />)
    await user.click(screen.getByRole('button', { name: '조사를 맡길 수 있는지 확인' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(message)
    const link = screen.queryByRole('link')
    if (settings) {
      expect(link).toHaveAttribute('href', '/agents/agent/settings')
      expect(link).toHaveAttribute('target', '_blank')
    } else expect(link).toBeNull()
    expect(api).toHaveBeenCalledTimes(1)
    expect(screen.queryByText('이 내용으로 조사 맡기기')).toBeNull()
  },
)
