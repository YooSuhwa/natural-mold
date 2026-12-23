import { focusManager } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { it, expect, vi } from 'vitest'
import { render, screen, userEvent, waitFor, within } from '../../../../tests/test-utils'
import { server } from '../../../../tests/setup'
import { TeamMessages } from '../team-messages'
vi.mock('@/lib/auth/session', () => ({
  useSession: () => ({ data: { id: 'owner' }, isSuccess: true }),
}))
const path = 'http://localhost:8001/api/conversations/example/team-messages'
const base = {
  team_id: 'team',
  from_id: 'a',
  to_id: 'b',
  sender: '리서처 1',
  recipient: '리서처 2',
  version: 3,
  expires_at: '2030-12-17T00:10:00Z',
  status: 'next',
}
it.each([true, false])(
  'retains decisions outside the latest three and enforces required=%s',
  async (required) => {
    let posted: unknown
    let done = false
    server.use(
      http.get(path, () =>
        HttpResponse.json({
          messages: [
            {
              ...base,
              id: 'q',
              text: '어디까지 조사할까요?',
              kind: 'question',
              pending: !done,
              reason: '범위를 정해 주세요.',
              required,
            },
            ...[1, 2, 3].map((i) => ({
              ...base,
              id: 'm' + i,
              from_id: 'b',
              to_id: 'c',
              sender: '리서처 2',
              recipient: '제품 기획자',
              text: '보고 ' + i,
              kind: 'report',
            })),
          ],
          before: null,
        }),
      ),
      http.post(path + '/team/q/decision', async ({ request }) => {
        posted = await request.json()
        done = true
        return HttpResponse.json({ accepted: true })
      }),
    )
    const user = userEvent.setup()
    render(<TeamMessages id="example" running={false} />)
    const trigger = await screen.findByRole('button', { name: /내 답변이 필요한 질문/ })
    expect(trigger).not.toHaveTextContent('어디까지')
    await user.click(trigger)
    const dialog = within(await screen.findByRole('dialog'))
    await user.click(dialog.getByRole('button', { name: '리서처 1' }))
    expect(dialog.getAllByRole('article')).toHaveLength(1)
    const skip = dialog.queryByRole('button', { name: '답변 없이 계속' })
    if (required) {
      expect(skip).toBeNull()
      await user.type(dialog.getByRole('textbox'), '국내')
      await user.click(dialog.getByRole('button', { name: '답변 보내기' }))
    } else {
      await user.click(dialog.getByRole('button', { name: '답변 없이 계속' }))
    }
    await waitFor(() =>
      expect(posted).toEqual({
        version: 3,
        action: required ? 'answer' : 'skip',
        text: required ? '국내' : '',
      }),
    )
    await waitFor(() => expect(dialog.queryByRole('textbox')).toBeNull())
  },
)

it('shows delayed messages outside the summary and deduplicates replayed events', async () => {
  const entries = Array.from({ length: 40 }, (_, i) => ({
    ...base,
    id: String(i + 1),
    kind: 'share',
    text: '자료 ' + (i + 1),
    status: i === 0 ? 'review' : i === 1 ? 'hold' : 'consumed',
  }))
  server.use(
    http.get(path, () =>
      HttpResponse.json({
        messages: [...entries, entries[39]],
        before: null,
      }),
    ),
  )
  const user = userEvent.setup()
  render(<TeamMessages id="example" running={false} />)
  const trigger = await screen.findByRole('button', { name: /40건 보기/ })
  expect(trigger).toHaveTextContent('확인할 항목 2건')
  expect(trigger).toHaveTextContent('자료 38')
  expect(trigger).not.toHaveTextContent('자료 37')
  await user.click(trigger)
  const dialog = within(await screen.findByRole('dialog'))
  expect(dialog.getAllByRole('article')).toHaveLength(40)
  await user.click(dialog.getByRole('button', { name: /리서처 1.*반영 여부 확인 필요/ }))
  await waitFor(() => expect(dialog.getByText('자료 1').closest('article')).toHaveFocus())
})

it('recovers a gap once and drops previously visible rows after a cursor reset', async () => {
  const messages = Array.from({ length: 40 }, (_, i) => ({
    ...base,
    id: String(i + 1),
    text: '공유 ' + (i + 1),
    kind: 'share',
    status: 'consumed',
  }))
  const calls: (string | null)[] = []
  const first = { before: null, messages: messages.slice(0, 38), cursor: 'c38' }
  const event = { message_id: '40', previous: 'c39', cursor: 'c40' }
  server.use(
    http.get(path, ({ request }) => {
      calls.push(new URL(request.url).searchParams.get('after'))
      if (calls.length === 1) return HttpResponse.json(first)
      if (calls.length === 2) {
        return HttpResponse.json({
          previous: 'c38',
          cursor: 'c40',
          events: [event, event],
          messages: [messages[39], messages[39]],
          before: null,
        })
      }
      if (calls.length === 3) return HttpResponse.json({ ...first, messages, cursor: 'c40' })
      return HttpResponse.json({
        previous: null,
        cursor: 'new',
        messages: messages.filter((row) => row.id !== '39'),
        before: null,
      })
    }),
  )
  const user = userEvent.setup()
  render(<TeamMessages id="example" running={false} />)
  await user.click(await screen.findByRole('button', { name: /38건 보기/ }))
  const dialog = within(await screen.findByRole('dialog'))
  await waitFor(() => expect(dialog.getAllByRole('article')).toHaveLength(40))
  expect(calls).toEqual([null, 'c38', null])
  await user.keyboard('{Escape}')
  await user.click(await screen.findByRole('button', { name: /40건 보기/ }))
  const refreshed = within(await screen.findByRole('dialog'))
  await waitFor(() => expect(refreshed.getAllByRole('article')).toHaveLength(39))
  expect(refreshed.queryByText('공유 39')).toBeNull()
  expect(calls).toEqual([null, 'c38', null, 'c40'])
})

it('opens the authorized invocation and hides a missing peer link', async () => {
  const { useAtomValue } = await import('jotai')
  const { chatRightRailAtom } = await import('@/lib/stores/chat-right-rail')
  function CurrentRail() {
    const rail = useAtomValue(chatRightRailAtom)
    return <output>{rail.mode === 'subagent' && rail.subagent.childTaskId}</output>
  }
  const row = {
    ...base,
    id: 'peer',
    text: '해외 표본 수는?',
    kind: 'question',
    from_child_task_id: 'removed',
    to_child_task_id: 'overseas',
    pending: false,
  }
  server.use(http.get(path, () => HttpResponse.json({ messages: [row] })))
  render(
    <>
      <TeamMessages
        id="example"
        running={false}
        tasks={[{ id: 'overseas', tool_call_id: 'second' }]}
      />
      <CurrentRail />
    </>,
  )
  const user = userEvent.setup()
  await user.click(await screen.findByRole('button', { name: /해외 표본 수는/ }))
  const article = within(await screen.findByRole('article'))
  expect(article.queryByRole('button', { name: /리서처 1/ })).toBeNull()
  await user.click(article.getByRole('button', { name: '리서처 2 상세 보기' }))
  expect(await screen.findByText('overseas')).toBeVisible()
})

it('reuses an in-flight refresh when opening the message sheet', async () => {
  let calls = 0
  const aborted: number[] = []
  let finish = () => {}
  const pending = new Promise<void>((resolve) => {
    finish = resolve
  })
  server.use(
    http.get(path, async ({ request }) => {
      const number = ++calls
      request.signal.addEventListener('abort', () => aborted.push(number))
      if (number === 2) await pending
      return HttpResponse.json({
        messages: [{ ...base, id: 'm', kind: 'share', text: '자료 ' + number }],
        before: null,
      })
    }),
  )
  const user = userEvent.setup()
  render(<TeamMessages id="example" running={true} />)
  const trigger = await screen.findByRole('button', { name: /자료 1/ })
  try {
    focusManager.setFocused(false)
    focusManager.setFocused(true)
    await waitFor(() => expect(calls).toBe(2))
    await user.click(trigger)
    await screen.findByRole('dialog')
  } finally {
    finish()
    focusManager.setFocused(undefined)
  }
  expect(aborted).toEqual([])
  expect(calls).toBe(2)
  await within(screen.getByRole('dialog')).findByText('자료 2')
})
