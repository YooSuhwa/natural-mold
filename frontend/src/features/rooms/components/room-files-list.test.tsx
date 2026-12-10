import { act } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor, within } from '../../../../tests/test-utils'
import { roomFilesApi } from '@/lib/api/room-files'
import { ApiError } from '@/lib/api/errors'
import type { RoomFileVersion } from '@/lib/types/room-file'
import { RoomFilesList } from './room-files-list'
import { RoomSharedFilePreview } from './room-files-preview'

const publicVersions = vi.hoisted(() => vi.fn())
vi.mock('@/lib/hooks/use-room-files', () => ({ useRoomFileVersions: publicVersions }))

vi.mock('@/lib/api/room-files', () => ({
  roomFilesApi: { preview: vi.fn(), publish: vi.fn(), withdraw: vi.fn(), download: vi.fn() },
}))
const version: RoomFileVersion = {
  id: '2dae712a-3deb-4572-ac50-79abeffe5146',
  file_id: 'fc5642ad-1251-430f-a0cd-f5aba429d1cc',
  name: 'draft.md',
  version: 1,
  media_type: 'text/markdown',
  byte_size: 5,
  sha256: '1'.repeat(64),
  created_at: '2026-12-03T00:00:00Z',
}
const newer: RoomFileVersion = {
  ...version,
  id: '05fd5708-6ad4-43b9-97c1-f75519faaa45',
  version: 2,
  sha256: '2'.repeat(64),
}
const changed = vi.fn()
const renderList = (versions: RoomFileVersion[], candidate = true) => (
  <RoomFilesList roomId="room" versions={versions} candidate={candidate} onChanged={changed} />
)
beforeEach(() => vi.resetAllMocks())

it('opens and downloads the linked older version, and clears its bytes if download access was revoked', async () => {
  publicVersions.mockReturnValue({ data: { items: [newer, version] } })
  vi.mocked(roomFilesApi.preview).mockResolvedValue('Exact V1')
  vi.mocked(roomFilesApi.download).mockRejectedValue(new ApiError(404, 'ROOM_FILE_UNAVAILABLE', ''))
  render(<RoomSharedFilePreview roomId="room" versionId={version.id} onClose={vi.fn()} />)
  const dialog = within(await screen.findByRole('dialog', { name: '미리보기' }))
  expect(await dialog.findByText('Exact V1')).toHaveAttribute(
    'data-moldy-preview-version-id',
    version.id,
  )
  await userEvent.click(dialog.getByRole('button', { name: '다운로드' }))
  expect(roomFilesApi.download).toHaveBeenCalledWith('room', version, expect.any(AbortSignal))
  expect(await screen.findByText('파일을 열 수 없습니다.')).toBeVisible()
  expect(screen.queryByText('Exact V1')).not.toBeInTheDocument()
  expect(screen.queryByText('draft.md · 버전 1')).not.toBeInTheDocument()
})

it('does not substitute another published version when the requested version is absent or invalid', () => {
  publicVersions.mockReturnValue({ data: { items: [newer] } })
  const close = vi.fn()
  const page = render(
    <RoomSharedFilePreview roomId="room" versionId={version.id} onClose={close} />,
  )
  expect(screen.getByText('파일을 열 수 없습니다.')).toBeVisible()
  page.rerender(<RoomSharedFilePreview roomId="room" versionId={null} onClose={close} />)
  expect(publicVersions).toHaveBeenLastCalledWith('room', false, 0)
  expect(screen.getByText('파일을 열 수 없습니다.')).toBeVisible()
  expect(roomFilesApi.preview).not.toHaveBeenCalled()
  expect(roomFilesApi.download).not.toHaveBeenCalled()
})

it('publishes only the exact previewed version and retries an uncertain result with the same receipt id', async () => {
  let finish!: (value: string) => void
  vi.mocked(roomFilesApi.preview).mockReturnValue(
    new Promise((resolve) => {
      finish = resolve
    }),
  )
  vi.mocked(roomFilesApi.publish)
    .mockRejectedValueOnce(new Error('private storage failure'))
    .mockResolvedValueOnce(version)
  const page = render(renderList([version]))
  await userEvent.click(screen.getByRole('button', { name: '미리보기' }))
  const dialog = within(await screen.findByRole('dialog', { name: '미리보기' }))
  const accept = dialog.getByRole('button', { name: '이 버전 공개' })
  expect(accept).toBeDisabled()
  await act(async () => finish('V1 text'))
  page.rerender(renderList([newer, version]))
  expect(dialog.getByText('V1 text')).toHaveAttribute('data-moldy-preview-version-id', version.id)
  await userEvent.click(accept)
  expect(await dialog.findByRole('alert')).not.toHaveTextContent('private storage failure')
  await userEvent.click(accept)
  await waitFor(() => expect(changed).toHaveBeenCalledTimes(1))
  const attempts = vi.mocked(roomFilesApi.publish).mock.calls
  expect(attempts).toHaveLength(2)
  expect(attempts[0].slice(0, 3)).toEqual(['room', version, expect.any(String)])
  expect(attempts[1].slice(0, 3)).toEqual(attempts[0].slice(0, 3))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

it('discards a protected preview with the row when the projection withdraws V1', async () => {
  let finish!: (value: string) => void
  vi.mocked(roomFilesApi.preview).mockReturnValue(
    new Promise((resolve) => {
      finish = resolve
    }),
  )
  const page = render(renderList([version]))
  await userEvent.click(screen.getByRole('button', { name: '미리보기' }))
  const signal = vi.mocked(roomFilesApi.preview).mock.calls[0][3]
  page.rerender(renderList([newer]))
  expect(signal?.aborted).toBe(true)
  await act(async () => finish('withdrawn private bytes'))
  expect(screen.queryByText('withdrawn private bytes')).not.toBeInTheDocument()
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

it('revalidates and withdraws only the selected public version after explicit confirmation', async () => {
  const page = render(renderList([newer, version], false))
  expect(screen.queryByRole('button', { name: '공개 철회' })).not.toBeInTheDocument()
  page.rerender(
    renderList(
      [
        { ...newer, can_revoke: false },
        { ...version, can_revoke: true },
      ],
      false,
    ),
  )
  expect(screen.getAllByRole('button', { name: '공개 철회' })).toHaveLength(1)
  const target = screen
    .getAllByRole('listitem')
    .find((node) => node.getAttribute('data-moldy-file-version-id') === version.id)
  if (!target) throw new Error('Missing V1')
  await userEvent.click(within(target).getByRole('button', { name: '공개 철회' }))
  expect(roomFilesApi.withdraw).not.toHaveBeenCalled()
  const dialog = within(await screen.findByRole('alertdialog'))
  await userEvent.click(dialog.getByRole('button', { name: '공개 철회' }))
  await waitFor(() => expect(changed).toHaveBeenCalledTimes(1))
  expect(roomFilesApi.withdraw).toHaveBeenCalledWith(
    'room',
    version.id,
    expect.any(String),
    expect.any(AbortSignal),
  )
})
