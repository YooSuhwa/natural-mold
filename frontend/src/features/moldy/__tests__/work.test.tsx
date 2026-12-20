import { describe, it, expect, vi } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import * as client from '@/lib/api/client'
import { WorkSheet } from '../work'

describe('Moldy work', () => {
  it.each([
    ['canceled', 'timeout', '실행 시간 한도에 도달해 작업을 중지했어요.'],
    ['failed', 'quota_exceeded', '사용 한도에 도달해 작업을 중지했어요. 한도를 확인해 주세요.'],
    ['failed', 'unavailable', '작업을 계속할 수 없어요. 권한과 설정을 다시 확인해 주세요.'],
  ])(
    'explains a stopped task without offering another stop or resubmission (%s %s)',
    async (state, reason, text) => {
      const execution = crypto.randomUUID()
      const api = vi.spyOn(client, 'apiFetch').mockResolvedValue({
        items: [
          {
            work_id: crypto.randomUUID(),
            revision: 2,
            state,
            reason_code: reason,
            allowed_actions: [],
            steps: [
              {
                step_id: crypto.randomUUID(),
                original_run_id: crypto.randomUUID(),
                independent_job_id: crypto.randomUUID(),
              },
            ],
          },
        ],
        next_cursor: null,
      })
      try {
        render(
          <WorkSheet
            execution={execution}
            main={{
              main_conversation_id: execution,
              main_generation: 1,
              context_revision: 1,
              checkpoint_id: null,
            }}
            owner="owner"
            orgId="org"
            source={null}
            refresh={async () => null}
          />,
        )
        await userEvent.setup().click(screen.getByRole('button', { name: '맡긴 일' }))
        await screen.findByText(text)
        expect(screen.queryByRole('button', { name: '이 작업 중지' })).toBeNull()
        expect(api).toHaveBeenCalledTimes(1)
      } finally {
        api.mockRestore()
      }
    },
  )

  it.each([null, 'serial', 'capacity'])(
    'starts only from a server reference and cancels the selected revision (%s)',
    async (waiting) => {
      const source = crypto.randomUUID()
      const execution = crypto.randomUUID()
      const main = {
        main_conversation_id: execution,
        main_generation: 1,
        context_revision: 2,
        checkpoint_id: null,
      }
      const row = {
        work_id: crypto.randomUUID(),
        revision: 4,
        state: waiting ? 'queued' : 'running',
        waiting_for: waiting,
        allowed_actions: ['cancel'],
        steps: [
          {
            step_id: crypto.randomUUID(),
            independent_job_id: waiting ? null : crypto.randomUUID(),
            original_run_id: source,
          },
        ],
      }
      const post: Array<{ path: string; body: unknown }> = []
      const api = vi.spyOn(client, 'apiFetch').mockImplementation(async (path, init) => {
        if (init?.method === 'POST') {
          post.push({ path, body: JSON.parse(String(init.body)) })
          return row
        }
        return {
          items: post.length
            ? [post.length === 1 ? row : { ...row, state: 'canceled', allowed_actions: [] }]
            : [],
          next_cursor: null,
        }
      })
      const user = userEvent.setup()
      try {
        render(
          <WorkSheet
            execution={execution}
            main={main}
            owner="owner"
            orgId="org"
            source={source}
            refresh={async () => null}
          />,
        )
        await user.click(screen.getByRole('button', { name: '맡긴 일' }))
        await screen.findByText('아직 맡긴 일이 없어요.')
        expect(post).toHaveLength(0)
        await user.click(screen.getByRole('button', { name: '마지막 요청을 별도 업무로 시작' }))
        await screen.findByText(
          waiting === 'serial'
            ? '한 번에 하나만 실행할 수 있어요. 앞선 실행이 끝나면 시작해요.'
            : waiting
              ? '메인 대화에 필요한 자리를 남겨 두고 순서를 기다리고 있어요.'
              : '진행 중',
        )
        expect(post).toEqual([
          {
            path: '/api/moldy/work',
            body: {
              main,
              conversation_id: execution,
              request_id: source,
              operation: 'task.start',
              typed_args: { instruction_ref: source, format: 'text' },
            },
          },
        ])
        expect(screen.getByRole('button', { name: '이미 맡긴 요청이에요' })).toBeDisabled()
        await user.click(screen.getByRole('button', { name: '이 작업 중지' }))
        await waitFor(() => expect(post).toHaveLength(2))
        expect(post[1]).toEqual({
          path: '/api/moldy/work/' + row.work_id + '/actions',
          body: {
            main,
            action_id: expect.any(String),
            expected_revision: 4,
            action: 'cancel',
            step_id: row.steps[0].step_id,
          },
        })
        await screen.findByText('중지됨')
      } finally {
        api.mockRestore()
      }
    },
  )
})

it('keeps a blocked draft for explicit editing, reuses uncertain requests and stays on the selected task', async () => {
  const execution = crypto.randomUUID()
  const main = {
    main_conversation_id: execution,
    main_generation: 3,
    context_revision: 2,
    checkpoint_id: null,
  }
  const row = {
    work_id: crypto.randomUUID(),
    revision: 7,
    allowed_actions: ['update'],
    state: 'running',
    steps: [{ step_id: crypto.randomUUID(), independent_job_id: crypto.randomUUID() }],
  }
  const requests: Array<Record<string, unknown>> = []
  const api = vi.spyOn(client, 'apiFetch').mockImplementation(async (path, init) => {
    if (init?.method !== 'POST') return { items: [row], next_cursor: null }
    expect(path).toBe('/api/moldy/work/' + row.work_id + '/actions')
    requests.push(JSON.parse(String(init.body)))
    if (requests.length === 1)
      throw new client.ApiError(422, 'CONVERSATION_GATE_POLICY_BLOCKED', 'not shown')
    if (requests.length === 2) throw new Error('timeout')
    return { ...row, revision: 8, receipt_id: crypto.randomUUID() }
  })
  try {
    render(
      <WorkSheet
        execution={execution}
        main={main}
        owner="owner"
        orgId="org"
        source={null}
        allowUpdate
        refresh={async () => null}
      />,
    )
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '맡긴 일' }))
    const field = await screen.findByRole('textbox', { name: '추가 지시' })
    const send = screen.getByRole('button', { name: '지시 보내기' })
    await user.type(field, 'blocked')
    await user.click(send)
    await screen.findByText(/개인정보 보호 정책/)
    expect(field).toHaveValue('blocked')
    expect(send).toBeDisabled()
    await user.clear(field)
    await user.type(field, 'corrected')
    await user.click(send)
    await screen.findByText(/접수 여부/)
    await user.click(send)
    await screen.findByText(/지시를 접수했어요/)
    expect(field).toHaveValue('')
    expect(requests[0].action_id).not.toEqual(requests[1].action_id)
    expect(requests[1]).toEqual({
      action_id: expect.any(String),
      action: 'update',
      main,
      expected_revision: 7,
      change_text: 'corrected',
      step_id: row.steps[0].step_id,
    })
    expect(requests[1]).toEqual(requests[2])
  } finally {
    api.mockRestore()
  }
})

it('keeps completion, main summary and explicit reading separate', async () => {
  const execution = crypto.randomUUID()
  const main = {
    main_conversation_id: execution,
    main_generation: 1,
    context_revision: 7,
    checkpoint_id: null,
  }
  const row = {
    work_id: crypto.randomUUID(),
    revision: 4,
    state: 'completed',
    waiting_for: null,
    allowed_actions: ['mark_read'],
    steps: [
      {
        step_id: crypto.randomUUID(),
        independent_job_id: crypto.randomUUID(),
        original_run_id: crypto.randomUUID(),
      },
    ],
    read_at: null,
    summary_state: 'waiting',
  }
  const post: unknown[] = []
  const api = vi.spyOn(client, 'apiFetch').mockImplementation(async (path, init) => {
    if (init?.method === 'POST') {
      expect(path).toBe('/api/moldy/work/' + row.work_id + '/actions')
      post.push(JSON.parse(String(init.body)))
      return row
    }
    return {
      items: [
        post.length ? { ...row, allowed_actions: [], read_at: new Date().toISOString() } : row,
      ],
      next_cursor: null,
    }
  })
  const user = userEvent.setup()
  try {
    render(
      <WorkSheet
        execution={execution}
        main={main}
        owner="owner"
        orgId="org"
        source={null}
        refresh={async () => null}
      />,
    )
    await user.click(screen.getByRole('button', { name: '맡긴 일' }))
    expect(
      await screen.findByText('메인 대화에서 결과를 정리할 차례를 기다리고 있어요.'),
    ).toBeVisible()
    expect(post).toEqual([])
    await user.click(screen.getByRole('button', { name: '읽음으로 표시' }))
    expect(await screen.findByText('읽음')).toBeVisible()
    expect(post).toEqual([
      {
        action: 'mark_read',
        action_id: expect.any(String),
        step_id: row.steps[0].step_id,
        expected_revision: 4,
        main,
      },
    ])
    expect(screen.queryByRole('button', { name: '읽음으로 표시' })).toBeNull()
  } finally {
    api.mockRestore()
  }
})

it('distinguishes collapsed tasks without reading their progress or revealing internal IDs', async () => {
  const execution = crypto.randomUUID()
  const titles = ['회의 안건 비교', '독서 모임 질문', null]
  const rows = titles.map((task_title, index) => ({
    task_title,
    work_id: crypto.randomUUID(),
    created_at: `2026-12-20T08:0${index}:00Z`,
    revision: 1,
    state: 'completed',
    steps: [{ step_id: crypto.randomUUID(), independent_job_id: crypto.randomUUID() }],
    allowed_actions: [],
  }))
  const api = vi.spyOn(client, 'apiFetch').mockResolvedValue({ items: rows, next_cursor: null })
  try {
    const user = userEvent.setup()
    render(
      <WorkSheet
        execution={execution}
        owner="owner"
        orgId="org"
        main={{
          main_conversation_id: execution,
          main_generation: 1,
          context_revision: 2,
          checkpoint_id: null,
        }}
        source={null}
        refresh={async () => null}
      />,
    )
    await user.click(screen.getByRole('button', { name: '맡긴 일' }))
    const cards = await screen.findAllByRole('article')
    expect(cards).toHaveLength(3)
    expect(screen.queryByText(/별도 업무를 지원하는 모델/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '마지막 요청을 별도 업무로 시작' })).toBeNull()
    for (const [index, card] of cards.entries()) {
      expect(card).toHaveAccessibleName(titles[index] ?? '별도 업무')
      expect(card.querySelector('time')).toHaveAttribute('datetime', rows[index].created_at)
      expect(card).not.toHaveTextContent(rows[index].work_id)
      expect(card).not.toHaveTextContent(rows[index].steps[0].independent_job_id)
      expect(card.querySelector('[aria-expanded]')).toHaveAttribute('aria-expanded', 'false')
    }
    expect(api).toHaveBeenCalledTimes(1)
  } finally {
    api.mockRestore()
  }
})
