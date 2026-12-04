import { useState } from 'react'
import { beforeEach, expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import { roomFilesApi } from '@/lib/api/room-files'
import { ApiError } from '@/lib/api/errors'
import type { RoomTimelineAssignment } from '@/lib/ag-ui/room-types'
import type { RoomFileVersion } from '@/lib/types/room-file'
import { RestoreRoomFileReview, RoomFileSelectionProvider } from './room-file-selection'
import { RoomFilesList } from './room-files-list'

const fetchCandidates = vi.hoisted(() => vi.fn())
vi.mock('@/lib/hooks/use-room-files', () => ({ useRoomFileCandidates: fetchCandidates }))
vi.mock('@/lib/api/room-files', () => ({ roomFilesApi: { preview: vi.fn(), publish: vi.fn() } }))
const original: RoomFileVersion = {
  id: 'v1',
  file_id: 'file',
  name: 'summary.md',
  version: 1,
  media_type: 'text/markdown',
  byte_size: 4,
  sha256: '1'.repeat(64),
  created_at: '2026-12-03T00:00:00Z',
}
const next: RoomFileVersion = { ...original, id: 'v2', version: 2, sha256: '2'.repeat(64) }
const attempt: RoomTimelineAssignment = {
  id: 'a1',
  requestId: 'request',
  messageId: 'root',
  taskId: 'task',
  attemptNo: 1,
  version: 1,
  status: 'completed',
  waitReason: null,
  assignee: { v: 1, kind: 'agent', id: 'agent', displayName: 'writer', isSelf: false },
  detailAllowed: true,
  canPublish: true,
  canCancel: false,
  canFollowup: false,
  canRetry: false,
}
function Restored() {
  const [selected, select] = useState<string | null>(null)
  return selected === attempt.id ? (
    <RoomFilesList
      roomId="room"
      versions={[next, original]}
      assignmentId={attempt.id}
      candidate
      onChanged={() => {}}
    />
  ) : (
    <RestoreRoomFileReview
      roomId="room"
      assignments={[attempt]}
      generation={1}
      onRestore={select}
    />
  )
}

function page(phase: 'initial' | 'refresh' | 'restored') {
  const show = () => (
    <RoomFilesList
      roomId="room"
      versions={phase === 'initial' ? [original] : [next, original]}
      assignmentId={attempt.id}
      candidate
      onChanged={() => {}}
    />
  )
  return (
    <RoomFileSelectionProvider>
      {phase === 'initial' ? show() : phase === 'restored' ? <Restored /> : null}
    </RoomFileSelectionProvider>
  )
}
beforeEach(() => vi.resetAllMocks())
it('wipes bytes on reset, reauthorizes the original private version, then preserves its publication receipt on retry', async () => {
  vi.mocked(roomFilesApi.preview)
    .mockResolvedValueOnce('before reset')
    .mockResolvedValueOnce('after reauthorization')
  vi.mocked(roomFilesApi.publish)
    .mockRejectedValueOnce(new Error('connection lost'))
    .mockResolvedValueOnce(original)
  const display = render(page('initial'))
  await userEvent.click(screen.getByRole('button', { name: '미리보기' }))
  await screen.findByText('before reset')
  await userEvent.click(screen.getByRole('button', { name: '이 버전 공개' }))
  await screen.findByRole('alert')
  display.rerender(page('refresh'))
  expect(screen.queryByText('before reset')).not.toBeInTheDocument()
  fetchCandidates.mockReturnValue({ data: undefined, error: null })
  display.rerender(page('restored'))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  fetchCandidates.mockReturnValue({ data: { items: [next, original] }, error: null })
  display.rerender(page('restored'))
  expect(await screen.findByText('after reauthorization')).toHaveAttribute(
    'data-moldy-preview-version-id',
    original.id,
  )
  expect(fetchCandidates).toHaveBeenCalledWith('room', attempt.id, true, 1)
  await userEvent.click(screen.getByRole('button', { name: '이 버전 공개' }))
  const attempts = vi.mocked(roomFilesApi.publish).mock.calls
  expect(attempts).toHaveLength(2)
  expect(attempts[0].slice(0, 3)).toEqual(['room', original, expect.any(String)])
  expect(attempts[1].slice(0, 3)).toEqual(attempts[0].slice(0, 3))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(screen.getAllByRole('listitem')).toHaveLength(2)
})
it('forgets the original review on denial and never substitutes V2 or reopens it after rejoin', async () => {
  vi.mocked(roomFilesApi.preview).mockResolvedValue("prior member's content")
  const display = render(page('initial'))
  await userEvent.click(screen.getByRole('button', { name: '미리보기' }))
  await screen.findByText("prior member's content")
  display.rerender(page('refresh'))
  fetchCandidates.mockReturnValue({
    data: undefined,
    error: new ApiError(404, 'not_found', 'missing'),
  })
  display.rerender(page('restored'))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  fetchCandidates.mockReturnValue({ data: { items: [next, original] }, error: null })
  display.rerender(page('restored'))
  expect(roomFilesApi.preview).toHaveBeenCalledTimes(1)
  expect(screen.queryByText("prior member's content")).not.toBeInTheDocument()
})

it('abandons V1 when a fresh authorized list offers only V2', async () => {
  vi.mocked(roomFilesApi.preview).mockResolvedValue('first version')
  const display = render(page('initial'))
  await userEvent.click(screen.getByRole('button', { name: '미리보기' }))
  await screen.findByText('first version')
  display.rerender(page('refresh'))
  fetchCandidates.mockReturnValue({ data: { items: [next] }, error: null })
  display.rerender(page('restored'))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  fetchCandidates.mockReturnValue({ data: { items: [original, next] }, error: null })
  display.rerender(page('restored'))
  expect(roomFilesApi.preview).toHaveBeenCalledTimes(1)
  expect(screen.queryByRole('button', { name: '이 버전 공개' })).not.toBeInTheDocument()
})
