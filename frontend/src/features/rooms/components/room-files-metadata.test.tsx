import { beforeEach, expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor, within } from '../../../../tests/test-utils'
import { ApiError } from '@/lib/api/errors'
import { roomFilesApi } from '@/lib/api/room-files'
import type { RoomFileVersion } from '@/lib/types/room-file'
import { RoomFilesList } from './room-files-list'

vi.mock('@/lib/api/room-files', () => ({ roomFilesApi: { rename: vi.fn() } }))

const roomId = '69f586c9-63d2-41dd-ab65-e076cf1f6811'
const assignmentId = '7ae4bbd5-03b2-4df8-9ac9-ba14c153b685'
const original = {
  id: '4e440f73-4258-43ef-9fc8-a4a302a45d31',
  file_id: 'fd85e0db-5e38-4bbd-a653-4f23350f7ce8',
  name: '회의록.md',
  version: 1,
  media_type: 'text/markdown',
  byte_size: 6,
  sha256: 'a'.repeat(64),
  created_at: '2026-12-03T10:21:00Z',
  source_kind: 'reference',
  can_revoke: false,
  author: {
    v: 1,
    kind: 'user',
    id: '119d3a7a-3501-4a30-9e1c-a0413053539f',
    displayName: '한서윤',
    isSelf: false,
  },
  related_assignment_id: null,
} satisfies RoomFileVersion
const second = {
  ...original,
  id: '979d9dd0-a58e-453a-99ec-d9602b6e6897',
  name: '검토본.md',
  version: 2,
}
const changed = vi.fn()
const rename = vi.mocked(roomFilesApi.rename)
beforeEach(() => vi.resetAllMocks())

function editor(versions: RoomFileVersion[]) {
  return <RoomFilesList roomId={roomId} versions={versions} canEdit onChanged={changed} />
}

async function changeDraft(name: string) {
  const input = screen.getByRole('textbox', { name: '새 파일 이름' })
  await userEvent.clear(input)
  await userEvent.type(input, name)
}

it('shows projected source, author and exact version time, and opens only an allowed assignment', async () => {
  const open = vi.fn()
  const result: RoomFileVersion = {
    ...second,
    file_id: '6750f8fd-4a82-46f7-ad26-54607716bab3',
    source_kind: 'shared_result',
    author: null,
    related_assignment_id: assignmentId,
  }
  const view = (allowed: boolean) => (
    <RoomFilesList
      roomId={roomId}
      versions={[original, result]}
      onChanged={changed}
      onOpenAssignment={open}
      canOpenAssignment={(id) => allowed && id === assignmentId}
    />
  )
  const list = render(view(true))
  const [reference, shared] = screen.getAllByRole('listitem')
  expect(reference).toHaveTextContent('참고 파일')
  expect(reference).toHaveTextContent('한서윤')
  expect(reference.querySelector('time')).toHaveAttribute('datetime', original.created_at)
  expect(within(reference).queryByRole('button', { name: '관련 작업' })).not.toBeInTheDocument()
  expect(shared).toHaveTextContent('공유 결과')
  expect(shared).not.toHaveTextContent('한서윤')
  expect(screen.queryByRole('button', { name: '이름 변경' })).not.toBeInTheDocument()
  await userEvent.click(within(shared).getByRole('button', { name: '관련 작업' }))
  expect(open.mock.calls).toEqual([[assignmentId]])
  list.rerender(view(false))
  expect(screen.queryByRole('button', { name: '관련 작업' })).not.toBeInTheDocument()
})

it('retries the reviewed rename with the same command ID after loss of the response', async () => {
  rename.mockRejectedValueOnce(new TypeError('network failure')).mockResolvedValueOnce(second)
  const list = render(editor([original]))
  await userEvent.click(screen.getByRole('button', { name: '이름 변경' }))
  await changeDraft(second.name)
  await userEvent.click(screen.getByRole('button', { name: '저장' }))
  await screen.findByRole('alert')
  list.rerender(editor([second, original]))
  await userEvent.click(screen.getByRole('button', { name: '저장' }))
  await waitFor(() => expect(rename).toHaveBeenCalledTimes(2))
  const [initial, retry] = rename.mock.calls
  expect(initial.slice(0, 4)).toEqual([
    roomId,
    original,
    second.name,
    expect.stringMatching(/^[0-9a-f-]{36}$/i),
  ])
  expect(retry.slice(0, 4)).toEqual(initial.slice(0, 4))
})

it('uses a fresh command ID when the editor changes the proposed name after an uncertain result', async () => {
  rename.mockRejectedValueOnce(new TypeError('network failure')).mockResolvedValueOnce(second)
  render(editor([original]))
  await userEvent.click(screen.getByRole('button', { name: '이름 변경' }))
  await changeDraft('검토.md')
  await userEvent.click(screen.getByRole('button', { name: '저장' }))
  await screen.findByRole('alert')
  await changeDraft(second.name)
  await userEvent.click(screen.getByRole('button', { name: '저장' }))
  await waitFor(() => expect(rename).toHaveBeenCalledTimes(2))
  const [initial, edited] = rename.mock.calls
  expect(edited.slice(0, 3)).toEqual([roomId, original, second.name])
  expect(edited[3]).not.toBe(initial[3])
})

it('keeps a conflicting edit bound to V1 when the refreshed collection contains a new head', async () => {
  rename.mockRejectedValueOnce(
    new ApiError(409, 'ROOM_FILE_VERSION_MISMATCH', 'internal-conflict-detail'),
  )
  const list = render(editor([original]))
  await userEvent.click(screen.getByRole('button', { name: '이름 변경' }))
  await changeDraft('기존-버전.md')
  await userEvent.click(screen.getByRole('button', { name: '저장' }))
  await screen.findByRole('alert')
  list.rerender(editor([second, original]))
  expect(rename).toHaveBeenCalledTimes(1)
  expect(rename.mock.calls[0]?.[1]).toEqual(original)
  expect(document.body).not.toHaveTextContent('internal-conflict-detail')
  const submit = screen.queryByRole('button', { name: '저장' })
  if (submit) expect(submit).toBeDisabled()
})
