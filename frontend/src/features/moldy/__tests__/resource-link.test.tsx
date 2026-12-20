import { it, expect, vi, afterEach } from 'vitest'
import { render, screen, userEvent } from '../../../../tests/test-utils'
import * as client from '@/lib/api/client'
import { ResourceLink } from '../resource-link'

const props = {
  main: {
    main_conversation_id: 'main',
    main_generation: 2,
    context_revision: 1,
    checkpoint_id: null,
  },
  conversation: 'current',
  target: 'selected',
  kind: 'mcp_tool' as const,
  revision: 'published',
  refresh: vi.fn(),
}
const card = {
  agent_id: null,
  agent_name: null,
  confirmation_id: 'reviewed',
  name: '회의 목록',
  source: '일정 도구',
  version: 'published',
}
afterEach(() => {
  vi.restoreAllMocks()
  props.refresh.mockClear()
})

it('reviews without connecting and reuses a single confirmation after response loss', async () => {
  const user = userEvent.setup()
  const api = vi
    .spyOn(client, 'apiFetch')
    .mockResolvedValueOnce({ ...card, state: 'connect' })
    .mockRejectedValueOnce(new Error('response lost'))
    .mockResolvedValueOnce({ ...card, state: 'connected' })
  render(<ResourceLink {...props} />)
  expect(api).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '연결 상태 확인' }))
  expect(await screen.findByText(/회의 목록/)).toBeVisible()
  expect(screen.getByText('일정 도구')).toBeVisible()
  expect(api).toHaveBeenCalledTimes(1)
  await user.click(screen.getByRole('button', { name: '몰디에 연결' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('결과를 확인할 수 없어요')
  await user.click(screen.getByRole('button', { name: '결과 확인' }))
  expect(await screen.findByRole('status')).toHaveTextContent('연결했어요')
  const calls = api.mock.calls.map(([path, options]) => {
    expect(path).toBe('/api/moldy/links')
    return JSON.parse(String(options?.body))
  })
  expect(calls[0].operation).toBe('review')
  expect(calls[1]).toMatchObject({
    operation: 'confirm',
    confirmation_id: 'reviewed',
    target_id: 'selected',
    revision: 'published',
    main: props.main,
  })
  expect(calls[1].request_id).not.toBe(calls[0].request_id)
  expect(calls[1]).toEqual(calls[2])
  expect(props.refresh).toHaveBeenCalledTimes(1)
})

it.each([403, 404, 409])('clears stale identity and approval after %s', async (status) => {
  const user = userEvent.setup()
  vi.spyOn(client, 'apiFetch')
    .mockResolvedValueOnce({ ...card, state: 'disconnect' })
    .mockRejectedValueOnce(new client.ApiError(status, 'CHANGED', 'internal'))
  render(<ResourceLink {...props} kind="skill" />)
  await user.click(screen.getByRole('button', { name: '연결 상태 확인' }))
  await user.click(await screen.findByRole('button', { name: '연결 해제' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('다시 확인')
  expect(screen.queryByText(/회의 목록/)).toBeNull()
  expect(screen.queryByText('일정 도구')).toBeNull()
  expect(screen.queryByRole('button', { name: '결과 확인' })).toBeNull()
  expect(props.refresh).toHaveBeenCalledTimes(1)
})

it('keeps agent creation separate from a retried skill change', async () => {
  const user = userEvent.setup()
  const review = { ...card, state: 'connect', agent_id: 'new-agent', agent_name: '회의 도우미' }
  const api = vi
    .spyOn(client, 'apiFetch')
    .mockResolvedValueOnce(review)
    .mockRejectedValueOnce(new Error('connection lost'))
    .mockResolvedValueOnce({ ...review, state: 'connected' })
  render(
    <ResourceLink
      {...props}
      kind="skill"
      created={{ workId: 'created-work', agentId: 'new-agent' }}
    />,
  )
  await user.click(screen.getByRole('button', { name: '연결 상태 확인' }))
  expect(await screen.findByText(/회의 도우미/)).toBeVisible()
  expect(screen.queryByRole('button', { name: '몰디에 연결' })).toBeNull()
  await user.click(screen.getByRole('button', { name: '새 에이전트에 연결' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('결과를 확인할 수 없어요')
  await user.click(screen.getByRole('button', { name: '결과 확인' }))
  expect(await screen.findByRole('status')).toHaveTextContent('연결했어요')
  const requests = api.mock.calls.map(([url, options]) => {
    expect(url).toBe('/api/moldy/links')
    return JSON.parse(String(options?.body))
  })
  expect(requests[1]).toEqual(requests[2])
  expect(requests[1].build_work_id).toBe('created-work')
})

it('rejects a card for a different created agent', async () => {
  const user = userEvent.setup()
  vi.spyOn(client, 'apiFetch').mockResolvedValueOnce({
    ...card,
    state: 'connect',
    agent_id: 'other',
    agent_name: '다른 주체',
  })
  render(
    <ResourceLink
      {...props}
      kind="skill"
      created={{ workId: 'created-work', agentId: 'new-agent' }}
    />,
  )
  await user.click(screen.getByRole('button', { name: '연결 상태 확인' }))
  expect(await screen.findByRole('alert')).toBeVisible()
  expect(screen.queryByText(/다른 주체/)).toBeNull()
  expect(screen.queryByRole('button', { name: '새 에이전트에 연결' })).toBeNull()
})

it.each([{ agent_id: 'swapped' }, { version: 'other-skill' }])(
  'discards a mismatched recipient review (%j)',
  async (swap) => {
    const user = userEvent.setup()
    const api = vi.spyOn(client, 'apiFetch').mockResolvedValueOnce({
      ...card,
      state: 'connect',
      agent_id: 'reviewed',
      agent_name: '기술 리서처',
      ...swap,
    })
    render(<ResourceLink {...props} kind="skill" recipient={{ id: 'reviewed', revision: '7' }} />)
    await user.click(screen.getByRole('button', { name: '연결 상태 확인' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('권한이나 항목이 변경됐어요')
    expect(screen.queryByRole('button', { name: '담당자에게 연결' })).toBeNull()
    expect(api).toHaveBeenCalledTimes(1)
  },
)
