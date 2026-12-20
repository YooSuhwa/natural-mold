import { webcrypto } from 'node:crypto'
import { focusManager, QueryClient } from '@tanstack/react-query'
import { act } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor, within } from '../../../../tests/test-utils'
import type { ApprovalView } from '@/lib/types/approval'
import type { IndependentChatJob } from '@/lib/types/independent-chat-job'
import { approvalsApi } from '@/lib/api/approvals'
import { independentJobsApi } from '@/lib/api/independent-chat-jobs'
import { IndependentJobPanel } from '../independent-job-panel'

const parentId = 'c1c67576-9d6f-4909-9ceb-a1943003369a'
const runId = '4e84f7d1-50be-43de-8c90-76304d4e60e0'
const job: IndependentChatJob = {
  id: 'c2305194-4b16-4c2b-88c4-69cb33198ba1',
  parent_agent_id: '710f2e6b-cb27-4e79-b71f-49deb06471ee',
  parent_conversation_id: parentId,
  parent_run_id: runId,
  child_agent_id: '48cd7b2e-a918-403c-a796-471cd63640d5',
  child_agent_name: '조사 담당',
  child_conversation_id: '7a587681-b123-409b-9359-08004986fa8c',
  child_run_id: 'fd930aa4-d110-4f8a-8fea-9f0116ed8777',
  status: 'waiting_for_approval',
}
const base = {
  enabled: true,
  parent_job: null,
  jobs: [],
  targets: [{ id: job.child_agent_id, name: job.child_agent_name }],
}

function mailRequest(overrides: Partial<ApprovalView> = {}): ApprovalView {
  return {
    id: 'apr-mail',
    status: 'pending',
    source: 'subagent',
    agent_id: job.child_agent_id,
    agent_name: job.child_agent_name,
    kind: 'tool',
    conversation_id: job.child_conversation_id,
    workflow_run_id: null,
    trigger_id: null,
    actions: [
      {
        name: 'send_email',
        args: { to: 'kim@example.com', subject: '가격 조사 결과' },
        description: null,
        allowed_decisions: ['approve', 'reject'],
      },
    ],
    attempt: 1,
    policy_version: 1,
    channel: null,
    reason: null,
    created_at: '2026-11-07T00:00:00Z',
    expires_at: '2099-11-08T00:00:00Z',
    decided_at: null,
    ...overrides,
  }
}

function numbered(index: number, status: IndependentChatJob['status']): IndependentChatJob {
  const tail = String(index).padStart(12, '0')
  return {
    ...job,
    id: `43e981ec-cb5e-4126-b5e0-${tail}`,
    child_conversation_id: `383edbfc-80a6-47de-922e-${tail}`,
    status,
  }
}

describe('IndependentJobPanel', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    sessionStorage.clear()
    vi.stubGlobal('crypto', webcrypto)
    vi.spyOn(approvalsApi, 'list').mockResolvedValue({ items: [] })
  })

  it('keeps a self task inside the parent without a hidden child chat link', () => {
    const self = { ...job, child_agent_id: job.parent_agent_id, status: 'running' as const }
    render(
      <IndependentJobPanel
        conversationId={parentId}
        runId={runId}
        list={{ ...base, jobs: [self] }}
        onJob={vi.fn()}
      />,
    )
    expect(screen.getByText(job.child_agent_name)).toBeVisible()
    expect(document.querySelector('a[href*="' + job.child_conversation_id + '"]')).toBeNull()
  })

  it('keeps the request ID when a start response is lost and the user reloads, then clears it after confirmation', async () => {
    const start = vi
      .spyOn(independentJobsApi, 'start')
      .mockRejectedValueOnce(new TypeError('lost connection'))
      .mockResolvedValueOnce(job)
    const onJob = vi.fn()
    const panel = (
      <IndependentJobPanel conversationId={parentId} runId={runId} list={base} onJob={onJob} />
    )
    const user = userEvent.setup()
    const original = render(panel)
    async function request() {
      await user.click(screen.getByRole('button', { name: '별도 작업으로 계속' }))
      await user.type(screen.getByRole('textbox', { name: '맡길 일' }), '지역별 가격 조사')
      await user.click(screen.getByRole('button', { name: '작업 시작' }))
    }

    await request()
    expect(await screen.findByRole('alert')).toBeVisible()
    expect(Object.keys(sessionStorage).join()).not.toContain('지역별')
    original.unmount()
    render(panel)
    await request()
    await waitFor(() => expect(onJob).toHaveBeenCalledWith(job))
    expect(start).toHaveBeenCalledTimes(2)
    expect(start.mock.calls[1]).toEqual(start.mock.calls[0])
    expect(start.mock.calls[0][2]).toMatchObject({
      request_id: expect.any(String),
      target_id: job.child_agent_id,
      instruction: '지역별 가격 조사',
    })
    expect(
      Object.keys(sessionStorage).filter((key) => key.startsWith('moldy.independent-job:')),
    ).toHaveLength(0)
  })

  it('restores separate result and approval links and cancels only the selected child', async () => {
    const done = {
      ...job,
      id: '43e981ec-cb5e-4126-b5e0-17b88b05a9d4',
      child_conversation_id: '383edbfc-80a6-47de-922e-abd61aa8b64d',
      status: 'completed' as const,
    }
    const cancel = vi
      .spyOn(independentJobsApi, 'cancel')
      .mockResolvedValue({ ...job, status: 'canceled' })
    render(
      <IndependentJobPanel
        conversationId={parentId}
        runId={runId}
        list={{ ...base, enabled: false, jobs: [done, job] }}
        onJob={vi.fn()}
      />,
    )
    expect(screen.queryByRole('button', { name: '별도 작업으로 계속' })).toBeNull()
    expect(screen.getByRole('link', { name: '결과 열기' })).toHaveAttribute(
      'href',
      `/agents/${done.child_agent_id}/conversations/${done.child_conversation_id}`,
    )
    const awaiting = screen.getByRole('link', { name: '응답·승인 요청 열기' })
    expect(awaiting).toHaveAttribute(
      'href',
      `/agents/${job.child_agent_id}/conversations/${job.child_conversation_id}`,
    )
    const row = awaiting.closest('li')
    if (!row) throw new Error('Missing job row')
    await userEvent.setup().click(within(row).getByRole('button', { name: '이 작업 중지' }))
    expect(cancel).toHaveBeenCalledExactlyOnceWith(parentId, job.id)
  })

  it('shows steps and results without exposing the model or job identifier', async () => {
    const done = {
      ...job,
      status: 'completed' as const,
      model_name: 'GPT-5 mini',
      task_title: '업체 비교',
      created_at: '2026-08-12T01:02:03Z',
      ended_at: '2026-08-12T01:04:05Z',
    }
    const progress = vi.spyOn(independentJobsApi, 'progress').mockResolvedValue({
      job: done,
      steps: ['web_search', 'read_file'],
      step_count: 4,
      answer: '세 곳을 비교했습니다.',
    })
    const user = userEvent.setup()
    render(
      <IndependentJobPanel
        conversationId={parentId}
        runId={runId}
        list={{ ...base, jobs: [done] }}
        onJob={vi.fn()}
      />,
    )
    const row = screen.getByText('조사 담당').closest('li') as HTMLElement
    expect(row).not.toHaveTextContent('모델 GPT-5 mini')
    expect(row).not.toHaveTextContent(job.id.slice(0, 8))
    expect(row).toHaveTextContent('업체 비교')
    expect(row).toHaveTextContent('2분 2초')
    expect(progress).not.toHaveBeenCalled()
    await user.click(within(row).getByRole('button', { name: '진행·결과 보기' }))
    expect(await within(row).findByText('세 곳을 비교했습니다.')).toBeVisible()
    expect(row).not.toHaveTextContent(done.model_name)
    expect(row).not.toHaveTextContent(job.id.slice(0, 8))
    expect(row).toHaveTextContent('웹 검색')
    expect(row).not.toHaveTextContent('read_file')
    expect(progress).toHaveBeenCalledWith(parentId, job.id, expect.anything())
    await user.click(within(row).getByRole('button', { name: '접기' }))
    expect(within(row).queryByText('세 곳을 비교했습니다.')).not.toBeInTheDocument()
  })

  it('marks the tasks the agent started, next to the ones the user started', () => {
    const background = {
      ...job,
      id: '43e981ec-cb5e-4126-b5e0-17b88b05a9d4',
      child_agent_name: '백그라운드 조사',
      status: 'running' as const,
      origin: 'agent' as const,
    }
    render(
      <IndependentJobPanel
        conversationId={parentId}
        runId={runId}
        list={{
          ...base,
          jobs: [background, { ...numbered(1, job.status), origin: 'user' as const }, job],
        }}
        onJob={vi.fn()}
      />,
    )
    const marks = screen.getAllByText('에이전트가 시작')
    expect(marks).toHaveLength(1)
    expect(marks[0].closest('li')).toHaveTextContent('백그라운드 조사')
  })

  it('sums the tasks up by state in a fixed order and leaves empty groups out', () => {
    const done = Array.from({ length: 9 }, (_, index) => numbered(index, 'completed'))
    const { unmount } = render(
      <IndependentJobPanel
        conversationId={parentId}
        runId={runId}
        list={{ ...base, jobs: [job, ...done] }}
        onJob={vi.fn()}
      />,
    )
    const summary = screen.getByRole('status')
    expect(summary).toHaveTextContent('완료 9 · 승인 대기 1')
    expect(summary.textContent).toBe('완료 9 · 승인 대기 1')
    unmount()

    render(
      <IndependentJobPanel
        conversationId={parentId}
        runId={runId}
        list={{
          ...base,
          jobs: [
            numbered(1, 'canceled'),
            numbered(2, 'needs_review'),
            numbered(3, 'failed'),
            numbered(4, 'queued'),
            numbered(5, 'canceling'),
            numbered(6, 'running'),
          ],
        }}
        onJob={vi.fn()}
      />,
    )
    expect(screen.getByRole('status').textContent).toBe('진행 중 2 · 차례 대기 1 · 실패 2 · 중지 1')
  })

  it('shows what a waiting task asks for and approves it with the inbox decision call', async () => {
    const list = vi.spyOn(approvalsApi, 'list').mockResolvedValue({ items: [mailRequest()] })
    const decide = vi
      .spyOn(approvalsApi, 'decide')
      .mockResolvedValue(mailRequest({ status: 'approved' }))
    const invalidate = vi.spyOn(QueryClient.prototype, 'invalidateQueries')
    render(
      <IndependentJobPanel
        conversationId={parentId}
        runId={runId}
        list={{ ...base, jobs: [job, numbered(1, 'completed')] }}
        onJob={vi.fn()}
      />,
    )

    expect(await screen.findByRole('heading', { name: '승인이 필요한 작업' })).toBeVisible()
    expect(list).toHaveBeenCalledWith('pending', parentId)
    expect(screen.getByRole('heading', { name: '조사 담당' })).toBeVisible()
    expect(screen.getByRole('group', { name: '메일 보내기 결정' })).toBeVisible()
    expect(screen.getByText('kim@example.com')).toBeVisible()
    expect(screen.getByText('가격 조사 결과')).toBeVisible()
    await userEvent.setup().click(screen.getByRole('button', { name: '승인' }))
    expect(screen.getByRole('link', { name: '대화 열기' })).toHaveAttribute(
      'href',
      `/agents/${job.child_agent_id}/conversations/${job.child_conversation_id}`,
    )

    await waitFor(() =>
      expect(decide).toHaveBeenCalledExactlyOnceWith('apr-mail', [{ type: 'approve' }]),
    )
    await waitFor(() =>
      expect(invalidate).toHaveBeenCalledWith({
        queryKey: ['conversations', parentId, 'independent-jobs'],
      }),
    )
  })

  it('rejects a waiting task request and names the agent when no task matches it', async () => {
    vi.spyOn(approvalsApi, 'list').mockResolvedValue({
      items: [
        mailRequest({
          conversation_id: '11111111-1111-4111-8111-111111111111',
          agent_name: '메일 담당',
        }),
      ],
    })
    const decide = vi
      .spyOn(approvalsApi, 'decide')
      .mockResolvedValue(mailRequest({ status: 'rejected' }))
    render(
      <IndependentJobPanel
        conversationId={parentId}
        runId={runId}
        list={{ ...base, jobs: [job] }}
        onJob={vi.fn()}
      />,
    )

    expect(await screen.findByRole('heading', { name: '메일 담당' })).toBeVisible()
    await userEvent.setup().click(screen.getByRole('button', { name: '거절' }))
    expect(decide).not.toHaveBeenCalled()
    await userEvent.setup().click(screen.getByRole('button', { name: '거절 확인' }))
    await waitFor(() =>
      expect(decide).toHaveBeenCalledExactlyOnceWith('apr-mail', [{ type: 'reject' }]),
    )
  })

  it('hides a cached approval if access revalidation fails', async () => {
    vi.spyOn(approvalsApi, 'list')
      .mockResolvedValueOnce({ items: [mailRequest()] })
      .mockRejectedValue(new Error('unavailable'))
    const decide = vi.spyOn(approvalsApi, 'decide')
    render(
      <IndependentJobPanel
        conversationId={parentId}
        runId={runId}
        list={{ ...base, jobs: [job] }}
        onJob={vi.fn()}
      />,
    )
    await screen.findByText('kim@example.com')
    try {
      await act(async () => {
        focusManager.setFocused(false)
        focusManager.setFocused(true)
      })
      await waitFor(() => expect(approvalsApi.list).toHaveBeenCalledTimes(2))
      await waitFor(() => expect(screen.queryByText('kim@example.com')).toBeNull())
      expect(screen.queryByRole('button', { name: '승인' })).toBeNull()
      expect(decide).not.toHaveBeenCalled()
    } finally {
      focusManager.setFocused(undefined)
    }
  })

  it('distinguishes team replies and decisions without loading approval cards', async () => {
    const list = vi.spyOn(approvalsApi, 'list').mockResolvedValue({ items: [mailRequest()] })
    render(
      <IndependentJobPanel
        conversationId={parentId}
        runId={runId}
        list={{
          ...base,
          jobs: [numbered(1, 'waiting_for_reply'), numbered(2, 'waiting_for_decision')],
        }}
        onJob={vi.fn()}
      />,
    )
    expect(screen.getByRole('status')).toHaveTextContent('동료 답변 대기 1 · 내 답변 대기 1')
    expect(screen.getByText('동료 답변 대기').closest('li')).toHaveTextContent('작업 2')
    expect(screen.getByText('내 답변 대기').closest('li')).toHaveTextContent('작업 1')
    expect(screen.getByText('동료 답변 대기')).toBeVisible()
    expect(screen.getByText('내 답변 대기')).toBeVisible()
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(list).not.toHaveBeenCalled()
    expect(screen.queryByRole('heading', { name: '승인이 필요한 작업' })).toBeNull()
  })

  it('does not ask for approval requests while no task waits for one', async () => {
    const list = vi.spyOn(approvalsApi, 'list').mockResolvedValue({ items: [mailRequest()] })
    render(
      <IndependentJobPanel
        conversationId={parentId}
        runId={runId}
        list={{ ...base, jobs: [numbered(1, 'running'), numbered(2, 'completed')] }}
        onJob={vi.fn()}
      />,
    )

    expect(screen.getByRole('status')).toHaveTextContent('완료 1 · 진행 중 1')
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(list).not.toHaveBeenCalled()
    expect(screen.queryByRole('heading', { name: '승인이 필요한 작업' })).toBeNull()
  })

  it('offers a parent link on the child page and suppresses another delegation', () => {
    render(
      <IndependentJobPanel
        conversationId={job.child_conversation_id}
        runId={job.child_run_id}
        list={{ ...base, parent_job: job }}
        onJob={vi.fn()}
      />,
    )
    expect(screen.getByRole('link', { name: '원래 대화 열기' })).toHaveAttribute(
      'href',
      `/agents/${job.parent_agent_id}/conversations/${parentId}`,
    )
    expect(screen.queryByRole('button', { name: '별도 작업으로 계속' })).toBeNull()
  })
})
