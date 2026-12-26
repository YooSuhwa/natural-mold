import { ApiError } from '@/lib/api/client'
import { act } from 'react'
import { ConnectionSetupDialog } from '@/features/connections/connection-setup-dialog'
import { connectionsApi } from '@/lib/api/connections'
import * as browser from '@/lib/browser/window-open'
import type { Connection, ConnectionStep } from '@/lib/types/connections'
import { render, screen, userEvent, waitFor } from '../../test-utils'

const service = {
  provider_key: 'demo',
  definition_key: 'notes',
  name: '허브',
  display_name: '메모',
}
const version = '"list"'
const profile: Connection = {
  version,
  id: 'p1',
  provider_key: 'demo',
  definition_key: 'notes',
  label: '업무용',
  account_hint: null,
  status: 'active',
  used_by: [],
  is_default: false,
}
const redirect: ConnectionStep = {
  kind: 'redirect',
  version: '"redirect"',
  connection_id: profile.id,
  authorization_url: 'https://login.example.test/authorize',
  state: 'state',
}
const active: ConnectionStep = { kind: 'active', version: '"active"', connection_id: profile.id }
const field: ConnectionStep = {
  kind: 'form',
  version: '"form"',
  connection_id: profile.id,
  fields: [{ name: 'workspace', display_name: '작업 공간', kind: 'string', required: true }],
}

afterEach(() => {
  vi.restoreAllMocks()
})

async function start() {
  const user = userEvent.setup()
  const done = vi.fn()
  const tree = render(
    <ConnectionSetupDialog
      version={version}
      services={[service]}
      onClose={vi.fn()}
      onConnected={done}
    />,
  )
  const next = screen.getByRole('button', { name: '연결 시작' })
  expect(next).toBeDisabled()
  await user.type(screen.getByRole('textbox', { name: '계정 이름' }), '업무용')
  await user.click(next)
  return { tree, user, done }
}

it('등록된 외부 공급자의 안내에 따라 입력 양식을 검증하고 연결 상태를 확인한다', async () => {
  const begin = vi.spyOn(connectionsApi, 'start').mockResolvedValue(field)
  const complete = vi.spyOn(connectionsApi, 'complete').mockResolvedValue(active)
  vi.spyOn(connectionsApi, 'get').mockResolvedValue(profile)
  const { user, done } = await start()
  expect(begin).toHaveBeenCalledWith(
    {
      provider_key: 'demo',
      definition_key: 'notes',
      label: '업무용',
    },
    version,
  )
  const next = await screen.findByRole('button', { name: '입력 완료' })
  expect(next).toBeDisabled()
  await user.type(screen.getByRole('textbox', { name: /작업 공간/ }), 'workspace')
  await user.click(next)
  await waitFor(() =>
    expect(complete).toHaveBeenCalledWith('p1', { workspace: 'workspace' }, '"form"'),
  )
  expect(connectionsApi.get).toHaveBeenCalledWith('p1')
  expect(done).toHaveBeenCalledWith(profile)
})

it('프로필에 다시 로그인할 때 사용자가 입력한 권한만 추가한다', async () => {
  const reconnect = vi.spyOn(connectionsApi, 'reconnect').mockResolvedValue(redirect)
  const done = vi.fn()
  render(
    <ConnectionSetupDialog
      version={version}
      services={[service]}
      profile={profile}
      onClose={vi.fn()}
      onConnected={done}
    />,
  )
  await userEvent.type(screen.getByRole('textbox', { name: /추가 권한/ }), 'calendar read calendar')
  await userEvent.click(screen.getByRole('button', { name: '다시 연결' }))
  await waitFor(() => expect(reconnect).toHaveBeenCalledWith('p1', ['calendar', 'read'], version))
  expect(await screen.findByRole('button', { name: '로그인 창 열기' })).toBeVisible()
  expect(done).not.toHaveBeenCalled()
})

it('팝업을 열 수 없으면 입력을 유지하고 다시 로그인할 수 있다', async () => {
  vi.spyOn(connectionsApi, 'start').mockResolvedValue(redirect)
  vi.spyOn(browser, 'openNamedPopupWindow').mockReturnValue(null)
  const { user, done } = await start()
  const login = await screen.findByRole('button', { name: '로그인 창 열기' })
  await user.click(login)
  expect(await screen.findByRole('alert')).toHaveTextContent('팝업을 허용')
  expect(login).toBeEnabled()
  expect(done).not.toHaveBeenCalled()
})

it('현재 팝업과 프로필의 로그인 완료 후에도 서버에서 활성 상태를 확인해야 끝난다', async () => {
  vi.spyOn(connectionsApi, 'start').mockResolvedValue(redirect)
  const get = vi
    .spyOn(connectionsApi, 'get')
    .mockResolvedValueOnce({ ...profile, status: 'pending' })
    .mockResolvedValue(profile)
  vi.spyOn(browser, 'openNamedPopupWindow').mockReturnValue(window)
  vi.spyOn(browser, 'navigateOpenedWindow').mockReturnValue(true)
  vi.spyOn(window, 'close').mockImplementation(() => {})
  const { user, done } = await start()
  await user.click(await screen.findByRole('button', { name: '로그인 창 열기' }))
  const send = (id: string) =>
    window.dispatchEvent(
      new MessageEvent('message', {
        origin: window.location.origin,
        source: window,
        data: { type: 'moldy.oauth.completed', connectionId: id },
      }),
    )
  act(() => {
    send('another-window')
  })
  expect(get).not.toHaveBeenCalled()
  act(() => {
    send(profile.id)
  })
  expect(await screen.findByRole('alert')).toHaveTextContent('활성화되지 않았습니다')
  expect(done).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '연결 확인' }))
  await waitFor(() => expect(done).toHaveBeenCalledWith(profile))
})

it('사용자가 창을 닫은 뒤 완료된 요청은 이전 도구에 계정을 연결하지 않는다', async () => {
  const finished = Promise.withResolvers<typeof field>()
  vi.spyOn(connectionsApi, 'start').mockReturnValue(finished.promise)
  const get = vi.spyOn(connectionsApi, 'get')
  const { tree, done } = await start()
  tree.unmount()
  await act(async () => {
    finished.resolve(field)
    await finished.promise
  })
  expect(get).not.toHaveBeenCalled()
  expect(done).not.toHaveBeenCalled()
})

it('다시 연결 요청과 다른 프로필 응답은 수락하지 않는다', async () => {
  vi.spyOn(connectionsApi, 'reconnect').mockResolvedValue({ ...redirect, connection_id: 'another' })
  const done = vi.fn()
  render(
    <ConnectionSetupDialog
      version={version}
      services={[service]}
      profile={profile}
      onClose={vi.fn()}
      onConnected={done}
    />,
  )
  await userEvent.click(screen.getByRole('button', { name: '다시 연결' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('연결을 완료하지 못했습니다')
  expect(screen.queryByRole('button', { name: '로그인 창 열기' })).not.toBeInTheDocument()
  expect(done).not.toHaveBeenCalled()
})

it('재인증을 취소하면 기존 계정의 활성 상태를 로그인 성공으로 해석하지 않는다', async () => {
  vi.spyOn(connectionsApi, 'reconnect').mockResolvedValue(redirect)
  const get = vi.spyOn(connectionsApi, 'get').mockResolvedValue(profile)
  vi.spyOn(browser, 'openNamedPopupWindow').mockReturnValue(window)
  vi.spyOn(browser, 'navigateOpenedWindow').mockReturnValue(true)
  vi.spyOn(window, 'close').mockImplementation(() => {})
  const done = vi.fn()
  render(
    <ConnectionSetupDialog
      version={version}
      services={[service]}
      profile={profile}
      onClose={vi.fn()}
      onConnected={done}
    />,
  )
  await userEvent.click(screen.getByRole('button', { name: '다시 연결' }))
  const open = await screen.findByRole('button', { name: '로그인 창 열기' })
  await userEvent.click(open)
  act(() => {
    window.dispatchEvent(
      new MessageEvent('message', {
        origin: window.location.origin,
        source: window,
        data: { type: 'moldy.oauth.failed', connectionId: profile.id },
      }),
    )
  })
  expect(await screen.findByRole('alert')).toHaveTextContent('로그인을 마치지 못했습니다')
  expect(open).toBeDisabled()
  expect(get).not.toHaveBeenCalled()
  expect(done).not.toHaveBeenCalled()
})

it('양식을 연 뒤 버전이 달라지면 새 확인 없이 저장하지 않는다', async () => {
  vi.spyOn(connectionsApi, 'start').mockResolvedValue(field)
  vi.spyOn(connectionsApi, 'complete').mockRejectedValue(
    new ApiError(409, 'stale_version', 'changed'),
  )
  const { user, done } = await start()
  await user.type(await screen.findByRole('textbox', { name: /작업 공간/ }), 'workspace')
  const save = screen.getByRole('button', { name: '입력 완료' })
  await user.click(save)
  expect(await screen.findByRole('alert')).toHaveTextContent('연결 정보가 변경')
  expect(save).toBeDisabled()
  expect(done).not.toHaveBeenCalled()
})
