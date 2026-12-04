import { act, fireEvent } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import { roomFilesApi } from '@/lib/api/room-files'
import { ApiError } from '@/lib/api/errors'
import type { RoomFileVersion } from '@/lib/types/room-file'
import { RoomFilesUpload } from './room-files-upload'

vi.mock('@/lib/api/room-files', () => ({ roomFilesApi: { register: vi.fn() } }))
const register = vi.mocked(roomFilesApi.register)
const first: RoomFileVersion = {
  id: '84600909-f8d5-4186-a572-a796d875b1e3',
  file_id: '412cbbc0-4eca-446e-96f2-68862d555bc6',
  name: 'approved.txt',
  version: 1,
  media_type: 'text/plain',
  sha256: '0'.repeat(64),
  byte_size: 13,
  created_at: '2026-12-03T03:00:00Z',
}
const second = { ...first, id: '1b73b20b-6675-4a79-a1b8-58ce0810f3fb', version: 2 }
const update = new File(['a revision'], 'revision.txt', { type: 'text/plain' })
const roomId = 'd023ba9d-429d-49be-a1c5-07e4e76eec67'
const props = { roomId, onChanged: vi.fn(), versions: [first] }

function upload() {
  fireEvent.change(screen.getByLabelText('올릴 파일'), { target: { files: [update] } })
}

async function selectFirst() {
  const target = screen.getByRole('combobox', { name: '등록 대상' })
  fireEvent.keyDown(target, { key: 'ArrowDown' })
  await userEvent.click(await screen.findByRole('option', { name: 'approved.txt · 버전 1' }))
}

beforeEach(() => {
  register.mockReset()
  props.onChanged.mockClear()
})

it('replays the same file and expected version after an uncertain response even when the head has advanced', async () => {
  register.mockRejectedValueOnce(new Error('lost response')).mockResolvedValueOnce(second)
  const view = render(<RoomFilesUpload {...props} />)
  await selectFirst()
  upload()
  fireEvent.click(screen.getByRole('button', { name: '새 버전 등록' }))
  await screen.findByRole('button', { name: '등록 다시 시도' })
  expect(props.onChanged).not.toHaveBeenCalled()

  view.rerender(<RoomFilesUpload {...props} versions={[second, first]} />)
  expect(screen.getByRole('combobox')).toHaveTextContent('버전 1')
  fireEvent.click(screen.getByRole('button', { name: '등록 다시 시도' }))
  await waitFor(() => expect(props.onChanged).toHaveBeenCalledTimes(1))
  expect(register).toHaveBeenCalledTimes(2)
  const [firstCall, retry] = register.mock.calls
  expect(firstCall.slice(0, 4)).toEqual([roomId, update, expect.any(String), first])
  expect(retry.slice(0, 4)).toEqual(firstCall.slice(0, 4))
  expect(screen.getByRole('button', { name: '등록' })).toBeDisabled()
})

it('requires an explicit selection before writing against a changed head', async () => {
  register.mockResolvedValue(second)
  const view = render(<RoomFilesUpload {...props} />)
  await selectFirst()
  upload()
  view.rerender(<RoomFilesUpload {...props} versions={[second, first]} />)
  expect(screen.getByRole('button', { name: '새 버전 등록' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '최신 버전 선택' }))
  fireEvent.click(screen.getByRole('button', { name: '새 버전 등록' }))
  await waitFor(() => expect(register.mock.calls[0]?.[3]).toEqual(second))
})

it('omits rejected data and service error details from feedback', async () => {
  register.mockRejectedValue(new ApiError(422, 'blocked', 'sensitive server detail'))
  render(<RoomFilesUpload {...props} />)
  upload()
  fireEvent.click(screen.getByRole('button', { name: '등록' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('공개 정책')
  expect(document.body).not.toHaveTextContent('sensitive server detail')
  expect(document.body).not.toHaveTextContent(update.name)
  expect(props.onChanged).not.toHaveBeenCalled()
})

it('aborts an in-flight write and drops its late confirmation on room change', async () => {
  let complete!: (version: RoomFileVersion) => void
  register.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        complete = resolve
      }),
  )
  const view = render(<RoomFilesUpload {...props} />)
  upload()
  fireEvent.click(screen.getByRole('button', { name: '등록' }))
  const signal = register.mock.calls[0][4]
  view.rerender(<RoomFilesUpload {...props} roomId="another-room" />)
  expect(signal?.aborted).toBe(true)
  await act(async () => complete(first))
  expect(props.onChanged).not.toHaveBeenCalled()
  expect(screen.getByRole('button', { name: '등록' })).toBeDisabled()
})
