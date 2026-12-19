import { webcrypto } from 'node:crypto'
import { afterEach, expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import { independentJobsApi } from '@/lib/api/independent-chat-jobs'
import type { IndependentChatJob } from '@/lib/types/independent-chat-job'
import { IndependentJobHandoff } from '../independent-job-handoff'

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  sessionStorage.clear()
})

it('hands off only the authorized child on its original run even if a sibling has the same display name', async () => {
  vi.stubGlobal('crypto', webcrypto)
  vi.spyOn(independentJobsApi, 'list').mockResolvedValue({
    enabled: true,
    parent_job: null,
    jobs: [],
    targets: [
      { id: 'first', name: '조사 담당' },
      { id: 'second', name: '조사 담당' },
    ],
  })
  const start = vi
    .spyOn(independentJobsApi, 'start')
    .mockResolvedValue({ id: 'job', parent_conversation_id: 'chat' } as IndependentChatJob)
  render(
    <IndependentJobHandoff
      conversationId="chat"
      runId="original"
      childTaskId="task-2"
      childAgentId="second"
    />,
  )
  const user = userEvent.setup()
  await user.click(await screen.findByRole('button', { name: '별도 작업으로 계속' }))
  await user.type(screen.getByRole('textbox', { name: '맡길 일' }), '자료 마무리')
  await user.click(screen.getByRole('button', { name: '작업 시작' }))
  await waitFor(() =>
    expect(start).toHaveBeenCalledWith(
      'chat',
      'original',
      expect.objectContaining({ target_id: 'second', source_child_task_id: 'task-2' }),
    ),
  )
})

it('hides the handoff for a source task without a proven registered agent or eligible current target', async () => {
  const list = vi
    .spyOn(independentJobsApi, 'list')
    .mockResolvedValue({ enabled: true, parent_job: null, jobs: [], targets: [] })
  const view = render(
    <IndependentJobHandoff
      conversationId="chat"
      runId="old"
      childTaskId="task"
      childAgentId={null}
    />,
  )
  expect(list).not.toHaveBeenCalled()
  view.rerender(
    <IndependentJobHandoff
      conversationId="chat"
      runId="old"
      childTaskId="task"
      childAgentId="revoked"
    />,
  )
  await waitFor(() => expect(list).toHaveBeenCalled())
  expect(screen.queryByRole('button', { name: '별도 작업으로 계속' })).toBeNull()
})

it('keeps late job listings scoped to their run and aborts requests on organization switch', async () => {
  const { beginOrgSwitch, finishOrgSwitch } = await import('@/lib/org-scope/org-scope-signal')
  const target = '67013891-0907-4529-a633-5a1ae9299196'
  const pending = new Map<string, { signal: AbortSignal; resolve: (r: Response) => void }>()
  vi.stubGlobal('fetch', (input: string, options: RequestInit) => {
    const run = new URL(input, 'https://test.invalid').searchParams.get('run_id')
    const signal = options.signal
    if (!run || !signal) throw new Error('Expected a run and organization-scoped request')
    return new Promise<Response>((resolve, reject) => {
      pending.set(run, { signal, resolve })
      signal.addEventListener('abort', () => reject(signal.reason), { once: true })
    })
  })
  const handoff = (runId: string) => (
    <IndependentJobHandoff
      conversationId="chat"
      runId={runId}
      childTaskId="task"
      childAgentId={target}
    />
  )
  const view = render(handoff('initial'))
  await waitFor(() => expect(pending.has('initial')).toBe(true))
  view.rerender(handoff('resumed'))
  await waitFor(() => expect(pending.has('resumed')).toBe(true))
  const initial = pending.get('initial')
  expect(initial?.signal.aborted).toBe(false)
  const empty = { enabled: true, jobs: [], targets: [], parent_job: null }
  pending
    .get('resumed')
    ?.resolve(Response.json({ ...empty, targets: [{ id: target, name: '담당자' }] }))
  const button = await screen.findByRole('button', { name: '별도 작업으로 계속' })
  const late = Response.json(empty)
  initial?.resolve(late)
  await waitFor(() => expect(late.bodyUsed).toBe(true))
  expect(button).toBeVisible()
  view.rerender(handoff('next'))
  await waitFor(() => expect(pending.has('next')).toBe(true))
  expect(screen.queryByRole('button', { name: '별도 작업으로 계속' })).toBeNull()
  try {
    beginOrgSwitch()
    expect(pending.get('next')?.signal.aborted).toBe(true)
  } finally {
    finishOrgSwitch()
  }
})
