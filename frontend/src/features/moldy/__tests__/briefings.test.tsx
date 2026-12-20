import { it, expect, vi, afterEach } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import * as client from '@/lib/api/client'
import { BriefingSheet } from '../briefings'

const authorize = vi.hoisted(() => vi.fn().mockResolvedValue('started'))
vi.mock('@/lib/hooks/use-oauth-completion', () => ({
  useOAuthAuthorize: () => ({ authorize, starting: false }),
  useOAuthCompletion: () => null,
}))
afterEach(() => {
  vi.restoreAllMocks()
  vi.clearAllMocks()
})

it.each([false, true])(
  'shows only personal read-only calendars and confirms the reviewed plan once (suggested=%s)',
  async (suggested) => {
    const user = userEvent.setup()
    const owner = crypto.randomUUID()
    const execution = crypto.randomUUID()
    const account = crypto.randomUUID()
    const main = {
      main_conversation_id: execution,
      main_generation: 1,
      context_revision: 1,
      checkpoint_id: null,
    }
    const requests: Record<string, unknown>[] = []
    const selected = {
      user_id: owner,
      id: account,
      definition_key: 'google_calendar_read_oauth2',
      status: 'active',
      name: '내 계정',
    }
    vi.spyOn(client, 'apiFetch').mockImplementation(async (path, options) => {
      if (path === '/api/credentials')
        return [
          selected,
          { ...selected, name: '다른 사람', user_id: 'other' },
          { ...selected, name: '일정 쓰기', definition_key: 'google_workspace_oauth2' },
        ]
      if (path !== '/api/moldy/briefings') throw new Error('unexpected call')
      const body = JSON.parse(String(options?.body)) as Record<string, unknown>
      requests.push(body)
      if (body.operation === 'preview')
        return {
          confirmation_id: 'card',
          account: '내 계정',
          next_at: '2030-03-01T00:00:00Z',
          following_at: '2030-03-04T00:00:00Z',
        }
      return { briefings: [], calendars: [{ ref: 'calendar', label: '첫 캘린더' }] }
    })
    const suggestion = suggested
      ? { request_id: 'proposal', recurrence: 'daily' as const, local_time: '08:15' }
      : undefined
    render(
      <BriefingSheet
        suggestion={suggestion}
        owner={owner}
        orgId="org"
        main={main}
        execution={execution}
      />,
    )
    expect(requests).toHaveLength(0)
    await user.click(
      screen.getByRole('button', { name: suggested ? '브리핑 설정 확인' : '개인 브리핑' }),
    )
    await user.click(await screen.findByRole('combobox', { name: '계정 선택' }))
    expect(screen.queryByRole('option', { name: '다른 사람' })).toBeNull()
    expect(screen.queryByRole('option', { name: '일정 쓰기' })).toBeNull()
    await user.click(await screen.findByRole('option', { name: '내 계정' }))
    await user.click(await screen.findByRole('button', { name: '캘린더 목록 불러오기' }))
    expect(authorize).not.toHaveBeenCalled()
    await user.click(await screen.findByRole('combobox', { name: '캘린더 선택' }))
    await user.click(await screen.findByRole('option', { name: '첫 캘린더' }))
    await user.click(screen.getByRole('button', { name: '예약 내용 확인' }))
    const confirm = await screen.findByRole('button', { name: '이대로 예약하기' })
    expect(screen.getByText(/그다음 브리핑/)).toBeVisible()
    expect(requests.map((row) => row.operation)).toEqual(['list', 'calendars', 'preview'])
    await user.click(confirm)
    await waitFor(() =>
      expect(requests.map((row) => row.operation)).toEqual([
        'list',
        'calendars',
        'preview',
        'confirm',
        'list',
      ]),
    )
    if (suggested) {
      for (const req of requests.slice(2, 4)) {
        expect(req).toMatchObject({
          request_id: 'proposal',
          plan: { recurrence: 'daily', local_time: '08:15' },
        })
      }
    }
    expect(requests[3]).toMatchObject({
      conversation_id: execution,
      main,
      confirmation_id: 'card',
      plan: requests[2].plan,
    })
  },
)

it.each([
  ['reconnect', '캘린더 연결이 끊겨'],
  ['reconfirm', '계정이나 실행 조건이 바뀌어'],
  ['unavailable', '일정을 확인하지 못했어요'],
])(
  'explains a paused schedule without automatically accessing the calendar (%s)',
  async (reason, message) => {
    const user = userEvent.setup()
    const requests: string[] = []
    vi.spyOn(client, 'apiFetch').mockImplementation(async (path, options) => {
      if (path === '/api/credentials') return []
      requests.push(JSON.parse(String(options?.body)).operation)
      return {
        briefings: [
          {
            trigger_id: 'trigger',
            revision: 2,
            plan: {
              credential_id: 'removed',
              calendar_ref: 'calendar',
              local_time: '09:00',
              timezone: 'Asia/Seoul',
              recurrence: 'daily',
            },
            active: false,
            next_at: null,
            summary: null,
            last_status: 'failed',
            result_ref: 'result',
            reason,
          },
        ],
      }
    })
    render(
      <BriefingSheet
        owner="me"
        orgId="org"
        execution="chat"
        main={{
          main_conversation_id: 'chat',
          main_generation: 1,
          context_revision: 1,
          checkpoint_id: null,
        }}
      />,
    )
    await user.click(screen.getByRole('button', { name: '개인 브리핑' }))
    expect(await screen.findByText(new RegExp(message))).toBeVisible()
    await user.click(screen.getByRole('button', { name: '재개 조건 확인' }))
    expect(screen.queryByText('removed')).toBeNull()
    expect(screen.queryByRole('button', { name: '이대로 예약하기' })).toBeNull()
    expect(requests).toEqual(['list'])
    expect(authorize).not.toHaveBeenCalled()
  },
)
