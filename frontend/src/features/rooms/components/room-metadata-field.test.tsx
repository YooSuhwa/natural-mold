import { fireEvent } from '@testing-library/react'
import { QueryClientProvider, QueryObserver } from '@tanstack/react-query'
import { beforeEach, expect, it, vi } from 'vitest'
import {
  createTestQueryClient,
  render,
  screen,
  userEvent,
  waitFor,
} from '../../../../tests/test-utils'
import { submitRoomMetadata } from '@/components/chat/presets/room-metadata-command'
import { ApiError } from '@/lib/api/errors'
import type { RoomDetail } from '@/lib/types/room'
import { roomQueryKeys } from '@/lib/query-keys/rooms'
import { RoomOverview } from './room-overview'
import { RoomMetadataField } from './room-metadata-field'

vi.mock('@/components/chat/presets/room-metadata-command', () => ({ submitRoomMetadata: vi.fn() }))
vi.mock('@/lib/hooks/use-rooms', () => ({
  useRoomsAvailability: () => ({ orgId: 'org', userId: 'member' }),
  useUpdateRoom: () => ({ isPending: false }),
}))
const publicVersions = vi.hoisted(() => vi.fn())
vi.mock('@/lib/hooks/use-room-files', () => ({ useRoomFileVersions: publicVersions }))
const save = vi.mocked(submitRoomMetadata)
const room: RoomDetail = {
  id: '80183740-1231-48fa-a422-0d6308a47702',
  owner_user_id: '1549f4e8-63db-47b2-a3f1-58436f394418',
  permissions: ['can_edit_room'],
  name: null,
  purpose: null,
  instructions: '기존 지침',
  metadata_version: 0,
  instruction_version: 1,
  response_mode: 'mention_only',
  archived_at: null,
  created_at: '2026-12-03T00:00:00Z',
  updated_at: '2026-12-03T00:00:00Z',
  last_activity_at: '2026-12-03T00:00:00Z',
  textCommandsAvailable: true,
}
const refresh = vi.fn(async () => {})
const edit = (name: string) => userEvent.click(screen.getByRole('button', { name: name + ' 수정' }))
const submit = () => userEvent.click(screen.getByRole('button', { name: '저장' }))
const fill = (text: string) =>
  fireEvent.change(screen.getByRole('textbox'), { target: { value: text } })

beforeEach(() => {
  save.mockReset()
  refresh.mockClear()
  publicVersions.mockReset()
})

it('uses the same command and expected version after a lost reply and a newer public projection', async () => {
  save.mockRejectedValueOnce(new Error('lost HTTP receipt')).mockResolvedValueOnce()
  const view = render(<RoomMetadataField field="name" room={room} onRefresh={refresh} />)
  await edit('룸 이름')
  fill('unreviewed text')
  await submit()
  expect(await screen.findByRole('status')).toHaveTextContent('저장을 확인하지 못했습니다.')
  view.rerender(
    <RoomMetadataField
      field="name"
      room={{ ...room, name: '[검사 결과]', metadata_version: 1 }}
      onRefresh={refresh}
    />,
  )
  await submit()
  await waitFor(() => expect(refresh).toHaveBeenCalledOnce())
  expect(save.mock.calls[0].slice(0, 3)).toEqual(save.mock.calls[1].slice(0, 3))
  expect(save.mock.calls[1][1]).toEqual({
    field: 'name',
    expectedVersion: 0,
    text: 'unreviewed text',
  })
  expect(screen.getByText('[검사 결과]')).toBeVisible()
  expect(screen.queryByDisplayValue('unreviewed text')).not.toBeInTheDocument()
})

it('requires an explicit reread and a fresh command after a conflict', async () => {
  save
    .mockRejectedValueOnce(new ApiError(409, 'CONFLICT', 'sensitive server detail'))
    .mockResolvedValueOnce()
  const view = render(<RoomMetadataField field="instructions" room={room} onRefresh={refresh} />)
  await edit('룸 지침')
  fill('로컬 편집')
  await submit()
  const reload = await screen.findByRole('button', { name: '최신 내용으로 다시 편집' })
  expect(screen.queryByText('sensitive server detail')).not.toBeInTheDocument()
  view.rerender(
    <RoomMetadataField
      field="instructions"
      room={{ ...room, instructions: '새 버전', instruction_version: 2 }}
      onRefresh={refresh}
    />,
  )
  await userEvent.click(reload)
  expect(screen.getByRole('textbox')).toHaveValue('새 버전')
  fill('검토 후 변경')
  await submit()
  expect(save.mock.calls[1][1].expectedVersion).toBe(2)
  expect(save.mock.calls[1][2]).not.toBe(save.mock.calls[0][2])
})

it('discards a previously visible value when an unchanged revision receives a new policy projection', async () => {
  const view = render(<RoomMetadataField field="instructions" room={room} onRefresh={refresh} />)
  await edit('룸 지침')
  view.rerender(
    <RoomMetadataField
      field="instructions"
      room={{ ...room, instructions: null }}
      onRefresh={refresh}
    />,
  )
  expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
  expect(screen.queryByText('기존 지침')).not.toBeInTheDocument()
  expect(save).not.toHaveBeenCalled()
})

it.each([
  { permissions: ['can_post'] },
  { archived_at: '2026-12-03T12:00:00Z' },
  { textCommandsAvailable: false },
  { textCommandsAvailable: undefined },
  { metadata_version: undefined },
])(
  'requires a live membership, capability and version before showing a text edit control',
  (overrides) => {
    render(
      <RoomMetadataField field="purpose" room={{ ...room, ...overrides }} onRefresh={refresh} />,
    )
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  },
)

it('never copies a denied submitted value or the server error into the public field', async () => {
  save.mockRejectedValueOnce(new ApiError(404, 'ROOM_NOT_FOUND', 'private response detail'))
  render(<RoomMetadataField field="purpose" room={room} onRefresh={refresh} />)
  await edit('룸 목적')
  fill('unpublished purpose text')
  await submit()
  await waitFor(() => expect(refresh).toHaveBeenCalledOnce())
  expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
  expect(screen.queryByText('unpublished purpose text')).not.toBeInTheDocument()
  expect(screen.queryByText('private response detail')).not.toBeInTheDocument()
})

it('keeps a complete 200-character name when its symbols occupy two UTF-16 code units', async () => {
  save.mockResolvedValueOnce()
  render(<RoomMetadataField field="name" room={room} onRefresh={refresh} />)
  await edit('룸 이름')
  fill('🌱'.repeat(201))
  expect(screen.getByRole('textbox')).toHaveValue('🌱'.repeat(200))
  await submit()
  expect(save.mock.calls[0][1].text).toBe('🌱'.repeat(200))
})

it('refetches current detail and pinned sidebar after a conflict and expires cached lists only for this viewer', async () => {
  const client = createTestQueryClient()
  const key = (...parts: readonly unknown[]) => roomQueryKeys.query('org', 'member', ...parts)
  const detailKey = key('detail', room.id)
  const pinnedKey = key('list', { include_room_id: room.id, limit: 8 })
  const listKey = key('list', { search: 'prior view', limit: 50 })
  const otherKey = roomQueryKeys.query('org', 'other-member', 'list', { include_room_id: room.id })
  for (const queryKey of [detailKey, pinnedKey, listKey, otherKey]) {
    client.setQueryData(queryKey, 'old projection')
  }
  const readDetail = vi.fn(async () => 'new room detail')
  const readPinned = vi.fn(async () => 'new pinned summary')
  const observe = (queryKey: readonly unknown[], queryFn: () => Promise<string>) =>
    new QueryObserver(client, { queryKey, queryFn, staleTime: Infinity }).subscribe(() => {})
  const stopDetail = observe(detailKey, readDetail)
  const stopPinned = observe(pinnedKey, readPinned)
  try {
    save.mockRejectedValueOnce(new ApiError(409, 'VERSION_CONFLICT', ''))
    render(
      <QueryClientProvider client={client}>
        <RoomOverview room={room} />
      </QueryClientProvider>,
    )
    await edit('룸 이름')
    fill('proposed concurrent change')
    await submit()
    await waitFor(() => expect(client.getQueryData(pinnedKey)).toBe('new pinned summary'))
    expect(client.getQueryData(detailKey)).toBe('new room detail')
    expect(readDetail).toHaveBeenCalledOnce()
    expect(readPinned).toHaveBeenCalledOnce()
    expect(client.getQueryState(listKey)?.isInvalidated).toBe(true)
    expect(client.getQueryState(otherKey)?.isInvalidated).toBe(false)
  } finally {
    stopDetail()
    stopPinned()
    client.clear()
  }
})

const fileOne = { id: '038aaacd-3651-4219-8e1b-03691020f110', name: 'handbook.txt', version: 1 }
const fileTwo = { id: 'b086ed32-854a-4ea4-b41b-1baacbb23e3d', name: 'handbook.txt', version: 2 }
const pinnedRoom = { ...room, instruction_file_version_ids: [fileOne.id] }
const refetchFiles = vi.fn()
const filesAre = (items: { id: string; name: string; version: number }[]) =>
  publicVersions.mockReturnValue({ data: { items }, isError: false, refetch: refetchFiles })

it('shows the exact pinned version, omits unchanged pins and sends only approved explicit replacements', async () => {
  filesAre([fileOne, fileTwo])
  save.mockResolvedValue()
  render(<RoomMetadataField field="instructions" room={pinnedRoom} onRefresh={refresh} />)
  expect(screen.getByText('handbook.txt · 버전 1')).toBeVisible()
  expect(screen.queryByText('handbook.txt · 버전 2')).not.toBeInTheDocument()
  await edit('룸 지침')
  await submit()
  expect(save.mock.calls[0][1]).not.toHaveProperty('fileVersionIds')
  await edit('룸 지침')
  const first = screen.getByRole('checkbox', { name: 'handbook.txt · 버전 1' })
  expect(first).toBeChecked()
  await userEvent.click(first)
  await userEvent.click(screen.getByRole('checkbox', { name: 'handbook.txt · 버전 2' }))
  fill('확인된 새 버전 사용')
  await submit()
  expect(save.mock.calls[1][1]).toEqual({
    field: 'instructions',
    text: '확인된 새 버전 사용',
    expectedVersion: 1,
    fileVersionIds: [fileTwo.id],
  })
})

it('drops revoked names and requires a visible replacement or explicit empty pins', async () => {
  filesAre([fileOne])
  save.mockResolvedValue()
  const view = render(
    <RoomMetadataField field="instructions" room={pinnedRoom} onRefresh={refresh} />,
  )
  await edit('룸 지침')
  fill('파일이 철회된 지침')
  filesAre([])
  view.rerender(
    <RoomMetadataField
      field="instructions"
      room={{ ...room, instruction_file_version_ids: [] }}
      onRefresh={refresh}
    />,
  )
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
  expect(screen.queryByText('handbook.txt · 버전 1')).not.toBeInTheDocument()
  expect(new XMLSerializer().serializeToString(document.body)).not.toContain(fileOne.id)
  expect(screen.getByRole('button', { name: '저장' })).toBeDisabled()
  await userEvent.click(screen.getByRole('button', { name: '파일 고정 모두 해제' }))
  await submit()
  expect(save.mock.calls[0][1]).toEqual({
    field: 'instructions',
    text: '파일이 철회된 지침',
    expectedVersion: 1,
    fileVersionIds: [],
  })
})

it('requires removal before selecting a seventeenth version, including several versions of one file', async () => {
  const options = Array.from({ length: 17 }, (_, i) => ({
    ...fileOne,
    id: crypto.randomUUID(),
    version: i + 1,
  }))
  filesAre(options)
  render(
    <RoomMetadataField
      field="instructions"
      room={{ ...room, instruction_file_version_ids: options.slice(0, 16).map((x) => x.id) }}
      onRefresh={refresh}
    />,
  )
  await edit('룸 지침')
  const extra = screen.getByRole('checkbox', { name: 'handbook.txt · 버전 17' })
  expect(extra).toHaveAttribute('aria-disabled', 'true')
  await userEvent.click(screen.getByRole('checkbox', { name: 'handbook.txt · 버전 1' }))
  expect(extra).not.toHaveAttribute('aria-disabled', 'true')
})
